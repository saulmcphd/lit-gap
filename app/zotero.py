"""Direct Zotero data-folder integration.

Reads zotero.sqlite and the storage/ folder directly — no Zotero API, works
whether or not Zotero is running. Read-only throughout.

Provides:
  - list_collections()          → for the UI dropdown
  - collection_papers(key)      → a collection's items as corpus Papers
  - match_library(papers)       → attach local PDF / full-text-cache paths to any
                                  corpus paper that exists in the user's library

All functions are synchronous (sqlite3) — call via asyncio.to_thread.
"""

from __future__ import annotations

import contextlib
import os
import pathlib
import re
import shutil
import sqlite3
import tempfile
import uuid

from .models import Paper, normalize_doi, normalize_title

EXCLUDED_TYPES = ("attachment", "note", "annotation")
SQL_CHUNK = 900  # stay far below any SQLite build's bound-variable limit


_data_dir_sentinel = object()
_data_dir_cache = _data_dir_sentinel


def data_dir() -> pathlib.Path:
    """The Zotero data folder (holds zotero.sqlite and storage/).

    Precedence: the ZOTERO_DATA_DIR env override, then a custom data directory set
    in the Zotero profile (extensions.zotero.dataDir in prefs.js), then the default
    ~/Zotero. Users who move their library off the default path set the pref, not an
    env var, so without this the picker silently reads an empty/absent default."""
    env = os.getenv("ZOTERO_DATA_DIR")
    if env:
        return pathlib.Path(env)
    global _data_dir_cache
    if _data_dir_cache is _data_dir_sentinel:
        pref = _read_profile_pref("extensions.zotero.dataDir")
        _data_dir_cache = pathlib.Path(pref) if pref else None
    if _data_dir_cache is not None:
        return _data_dir_cache
    return pathlib.Path.home() / "Zotero"


def available() -> bool:
    return (data_dir() / "zotero.sqlite").exists()


@contextlib.contextmanager
def _connect():
    """Read-only connection, always closed on exit. If Zotero is running it holds
    a lock, so fall back to a per-call temp snapshot (deleted afterwards). The
    snapshot may miss the last few minutes of un-checkpointed edits — fine here."""
    db = data_dir() / "zotero.sqlite"
    tmp: pathlib.Path | None = None
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=3)
        try:
            conn.execute("SELECT COUNT(*) FROM items")  # force a real read to hit any lock
        except sqlite3.OperationalError:
            conn.close()
            raise
    except sqlite3.OperationalError:
        tmp = pathlib.Path(tempfile.gettempdir()) / f"lit-gap-zotero-{uuid.uuid4().hex}.sqlite"
        shutil.copy2(db, tmp)
        # Copy the WAL/journal siblings too. Copying only zotero.sqlite and opening
        # it with immutable=1 (which tells SQLite to ignore the journal) yields a
        # torn read if Zotero is mid-commit — "database disk image is malformed".
        for suffix in ("-wal", "-shm", "-journal"):
            sib = db.with_name(db.name + suffix)
            if sib.exists():
                with contextlib.suppress(OSError):
                    shutil.copy2(sib, tmp.with_name(tmp.name + suffix))
        # Open the private copy read-write so SQLite can fold in the WAL / roll back
        # the journal before we read; query_only keeps our own statements read-only.
        conn = sqlite3.connect(tmp.as_posix(), timeout=5)
        conn.execute("PRAGMA query_only = ON")
    try:
        yield conn
    finally:
        conn.close()
        if tmp:
            for suffix in ("", "-wal", "-shm", "-journal"):
                with contextlib.suppress(OSError):
                    tmp.with_name(tmp.name + suffix).unlink()


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _not_deleted(conn: sqlite3.Connection, column: str = "i.itemID") -> str:
    """WHERE fragment excluding trashed items; empty on very old Zotero schemas."""
    if _table_exists(conn, "deletedItems"):
        return f"AND {column} NOT IN (SELECT itemID FROM deletedItems)"
    return ""


def _chunks(seq: list):
    for i in range(0, len(seq), SQL_CHUNK):
        yield seq[i:i + SQL_CHUNK]


def _item_fields(conn: sqlite3.Connection, item_ids: list[int]) -> dict[int, dict]:
    """fieldName -> value per item, for the fields we care about."""
    out: dict[int, dict] = {}
    for chunk in _chunks(item_ids):
        marks = ",".join("?" * len(chunk))
        rows = conn.execute(f"""
            SELECT id.itemID, f.fieldName, idv.value
            FROM itemData id
            JOIN fields f ON f.fieldID = id.fieldID
            JOIN itemDataValues idv ON idv.valueID = id.valueID
            WHERE id.itemID IN ({marks})
              AND f.fieldName IN ('title','abstractNote','DOI','date','publicationTitle','url')
        """, chunk).fetchall()
        for item_id, field, value in rows:
            out.setdefault(item_id, {})[field] = value
    return out


def _item_creators(conn: sqlite3.Connection, item_ids: list[int]) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    for chunk in _chunks(item_ids):
        marks = ",".join("?" * len(chunk))
        rows = conn.execute(f"""
            SELECT ic.itemID, c.firstName, c.lastName
            FROM itemCreators ic
            JOIN creators c ON c.creatorID = ic.creatorID
            WHERE ic.itemID IN ({marks})
            ORDER BY ic.itemID, ic.orderIndex
        """, chunk).fetchall()
        for item_id, first, last in rows:
            name = " ".join(x for x in (first, last) if x)
            if name:
                out.setdefault(item_id, []).append(name)
    return out


def _profile_roots() -> list[pathlib.Path]:
    """Directories that contain Zotero profile folders (each with a prefs.js)."""
    roots = []
    appdata = os.getenv("APPDATA")
    if appdata:
        roots.append(pathlib.Path(appdata) / "Zotero" / "Zotero" / "Profiles")
    roots.append(pathlib.Path.home() / ".zotero" / "zotero")  # linux, just in case
    return roots


def _read_profile_pref(key: str) -> str | None:
    """Value of a user_pref("<key>", "…") from any profile's prefs.js, or None.
    Windows paths are stored with doubled backslashes; collapse them."""
    pattern = re.compile(r'user_pref\("' + re.escape(key) + r'",\s*"(.+?)"\)')
    for root in _profile_roots():
        if not root.is_dir():
            continue
        for prefs in root.glob("*/prefs.js"):
            try:
                text = prefs.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            m = pattern.search(text)
            if m:
                return m.group(1).replace("\\\\", "\\")
    return None


_base_dir_sentinel = object()
_base_dir_cache = _base_dir_sentinel


def _attachment_base_dir() -> pathlib.Path | None:
    """Zotero's 'Linked Attachment Base Directory' (for attachments: paths),
    read from the profile's prefs.js. Cached after first lookup."""
    global _base_dir_cache
    if _base_dir_cache is not _base_dir_sentinel:
        return _base_dir_cache
    _base_dir_cache = None
    pref = _read_profile_pref("extensions.zotero.baseAttachmentPath")
    if pref:
        path = pathlib.Path(pref)
        if path.is_dir():
            _base_dir_cache = path
    return _base_dir_cache


def _pdf_attachments(conn: sqlite3.Connection, item_ids: list[int]) -> dict[int, dict]:
    """parentItemID -> {'pdf': absolute path or None, 'ft_cache': path or None}."""
    storage = data_dir() / "storage"
    not_deleted = _not_deleted(conn, "ia.itemID")
    out: dict[int, dict] = {}
    for chunk in _chunks(item_ids):
        marks = ",".join("?" * len(chunk))
        rows = conn.execute(f"""
            SELECT ia.parentItemID, i.key, ia.path
            FROM itemAttachments ia
            JOIN items i ON i.itemID = ia.itemID
            WHERE ia.parentItemID IN ({marks})
              AND ia.contentType = 'application/pdf'
              {not_deleted}
        """, chunk).fetchall()
        for parent_id, att_key, path in rows:
            if parent_id in out:
                continue  # first PDF per item is enough
            pdf = None
            if path and path.startswith("storage:"):
                pdf = storage / att_key / path[len("storage:"):]
            elif path and path.startswith("attachments:"):
                base = _attachment_base_dir()
                if base:
                    pdf = base / path[len("attachments:"):]
            elif path:
                pdf = pathlib.Path(path)  # linked file with absolute path
            ft_cache = storage / att_key / ".zotero-ft-cache"
            entry = {
                "pdf": str(pdf) if pdf and pdf.exists() else None,
                "ft_cache": str(ft_cache) if ft_cache.exists() else None,
            }
            if entry["pdf"] or entry["ft_cache"]:
                out[parent_id] = entry
    return out


def _year_from(date_str: str | None) -> int | None:
    if not date_str:
        return None
    for token in date_str.replace("-", " ").replace("/", " ").split():
        if len(token) == 4 and token.isdigit():
            return int(token)
    return None


def list_collections() -> list[dict]:
    with _connect() as conn:
        not_deleted_coll = ""
        if _table_exists(conn, "deletedCollections"):
            not_deleted_coll = ("AND c.collectionID NOT IN "
                                "(SELECT collectionID FROM deletedCollections)")
        # Count only real, non-trashed items so the picker's count matches what
        # collection_papers() actually loads — a bare COUNT(*) over collectionItems
        # also counts child attachments, notes, annotations, and trashed items,
        # overstating every collection's size.
        items_not_deleted = _not_deleted(conn)
        rows = conn.execute(f"""
            SELECT c.key, c.collectionName,
                   (SELECT COUNT(*)
                      FROM collectionItems ci
                      JOIN items i ON i.itemID = ci.itemID
                      JOIN itemTypes it ON it.itemTypeID = i.itemTypeID
                     WHERE ci.collectionID = c.collectionID
                       AND it.typeName NOT IN ('attachment','note','annotation')
                       {items_not_deleted})
            FROM collections c
            WHERE c.libraryID = 1
              {not_deleted_coll}
            ORDER BY c.collectionName COLLATE NOCASE
        """).fetchall()
    return [{"key": k, "name": n, "count": cnt} for k, n, cnt in rows]


def collection_papers(collection_key: str) -> list[Paper]:
    with _connect() as conn:
        item_rows = conn.execute(f"""
            SELECT i.itemID
            FROM collectionItems ci
            JOIN collections c ON c.collectionID = ci.collectionID
            JOIN items i ON i.itemID = ci.itemID
            JOIN itemTypes it ON it.itemTypeID = i.itemTypeID
            WHERE c.key = ? AND c.libraryID = 1
              AND it.typeName NOT IN ('attachment','note','annotation')
              {_not_deleted(conn)}
        """, (collection_key,)).fetchall()
        item_ids = [r[0] for r in item_rows]
        fields = _item_fields(conn, item_ids)
        creators = _item_creators(conn, item_ids)
        attachments = _pdf_attachments(conn, item_ids)

    papers = []
    for item_id in item_ids:
        f = fields.get(item_id, {})
        title = f.get("title")
        if not title:
            continue
        att = attachments.get(item_id, {})
        papers.append(Paper(
            title=title,
            abstract=f.get("abstractNote") or None,
            year=_year_from(f.get("date")),
            venue=f.get("publicationTitle") or None,
            authors=creators.get(item_id, []),
            citations=None,
            doi=normalize_doi(f.get("DOI")),
            url=f.get("url") or None,
            source="Zotero",
            relevance_rank=0,  # user-curated: give them the full relevance bonus
            local_pdf=att.get("pdf"),
            local_ft_cache=att.get("ft_cache"),
        ))
    return papers


def match_library(papers: list[Paper]) -> int:
    """Attach local PDF/full-text paths to corpus papers that exist anywhere in
    the user's library (matched by DOI, else normalized title). Returns count."""
    with _connect() as conn:
        rows = conn.execute(f"""
            SELECT i.itemID,
                   MAX(CASE WHEN f.fieldName = 'DOI' THEN idv.value END),
                   MAX(CASE WHEN f.fieldName = 'title' THEN idv.value END)
            FROM items i
            JOIN itemTypes it ON it.itemTypeID = i.itemTypeID
            LEFT JOIN itemData id ON id.itemID = i.itemID
            LEFT JOIN fields f ON f.fieldID = id.fieldID
            LEFT JOIN itemDataValues idv ON idv.valueID = id.valueID
            WHERE i.libraryID = 1
              AND it.typeName NOT IN ('attachment','note','annotation')
              {_not_deleted(conn)}
            GROUP BY i.itemID
        """).fetchall()
        by_doi: dict[str, int] = {}
        by_title: dict[str, int] = {}
        for item_id, doi, title in rows:
            d = normalize_doi(doi)
            if d:
                by_doi.setdefault(d, item_id)
            tkey = normalize_title(title or "")
            if tkey:  # normalize_title drops short/generic titles → skip the "" key
                by_title.setdefault(tkey, item_id)

        wanted_ids = set()
        matches: dict[int, int] = {}  # paper index -> itemID
        for idx, p in enumerate(papers):
            if p.local_pdf or p.local_ft_cache:
                continue  # already linked (came from a Zotero collection)
            tkey = normalize_title(p.title)
            item_id = (by_doi.get(p.doi) if p.doi else None) or (by_title.get(tkey) if tkey else None)
            if item_id:
                matches[idx] = item_id
                wanted_ids.add(item_id)
        attachments = _pdf_attachments(conn, list(wanted_ids))

    matched = 0
    for idx, item_id in matches.items():
        att = attachments.get(item_id)
        if att:
            papers[idx].local_pdf = att.get("pdf")
            papers[idx].local_ft_cache = att.get("ft_cache")
            matched += 1
    return matched
