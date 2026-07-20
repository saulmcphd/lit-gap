"""Mendeley Reference Manager local-library connector.

The current Mendeley desktop app keeps a local SQLite search index at
%APPDATA%/Mendeley Reference Manager/mrm/databases/*.db with an FTS5 table
(documents_fts: id, title, authors, source, year, abstract, citation_key,
tags, identifiers). We search it read-only with bm25 relevance ranking —
no export, no API key, works whether or not Mendeley is running.

PDFs are not exposed on disk by the app, so full text for these papers comes
from the usual routes (Zotero match, Europe PMC, open access).
"""

from __future__ import annotations

import asyncio
import contextlib
import glob
import os
import pathlib
import re
import shutil
import sqlite3
import tempfile
import uuid

import httpx

from ..models import Paper, normalize_doi

DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"'}\]]+")


def _db_path() -> str | None:
    override = os.getenv("MENDELEY_DB")
    if override:
        return override if os.path.exists(override) else None
    appdata = os.getenv("APPDATA")
    if not appdata:
        return None
    hits = glob.glob(os.path.join(appdata, "Mendeley Reference Manager",
                                  "mrm", "databases", "*.db"))
    return max(hits, key=os.path.getsize) if hits else None


@contextlib.contextmanager
def _connect(path: str):
    """Read-only connection, always closed on exit.

    Prefer a plain read-only open (respects the WAL, so no torn read). If Mendeley
    holds a write lock, fall back to a per-call temp snapshot — copied with its
    WAL/journal siblings and opened read-write so SQLite can fold the WAL in before
    we read, then deleted. (Opening the live file with immutable=1 skips the WAL and
    can read a torn page mid-commit — "database disk image is malformed".)"""
    src = pathlib.Path(path)
    tmp: pathlib.Path | None = None
    try:
        conn = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True, timeout=3)
        try:
            conn.execute("SELECT count(*) FROM sqlite_master")  # force a real read to hit any lock
        except sqlite3.OperationalError:
            conn.close()
            raise
    except sqlite3.OperationalError:
        tmp = pathlib.Path(tempfile.gettempdir()) / f"lit-gap-mendeley-{uuid.uuid4().hex}.db"
        shutil.copy2(src, tmp)
        for suffix in ("-wal", "-shm", "-journal"):
            sib = src.with_name(src.name + suffix)
            if sib.exists():
                with contextlib.suppress(OSError):
                    shutil.copy2(sib, tmp.with_name(tmp.name + suffix))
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


def available() -> bool:
    """True only if the picked *.db is a readable SQLite file with the FTS index.
    Guards against the largest *.db being an encrypted or unrelated database."""
    path = _db_path()
    if not path:
        return False
    try:
        with _connect(path) as conn:
            return conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') "
                "AND name = 'documents_fts'").fetchone() is not None
    except sqlite3.DatabaseError:
        return False  # not a database / encrypted / corrupt


def doc_count() -> int:
    path = _db_path()
    if not path:
        return 0
    with _connect(path) as conn:
        return conn.execute("SELECT COUNT(1) FROM documents_fts").fetchone()[0]


def _search_sync(query: str, limit: int) -> list[Paper]:
    path = _db_path()
    if not path:
        return []
    tokens = re.findall(r"[A-Za-z0-9]{2,}", query)
    if not tokens:
        return []
    # OR the terms; bm25 ranks documents matching more of them higher. Wrap each
    # term in double quotes so a token that is itself an FTS5 operator (OR/AND/NOT/
    # NEAR) or a column name is parsed as a string literal, not syntax — otherwise
    # a query like "sleep AND memory" is a MATCH syntax error. Tokens are already
    # [A-Za-z0-9] only, so there's no embedded quote to escape.
    match_expr = " OR ".join(f'"{t}"' for t in tokens)

    with _connect(path) as conn:
        rows = conn.execute(
            "SELECT title, authors, source, year, abstract, identifiers "
            "FROM documents_fts WHERE documents_fts MATCH ? "
            "ORDER BY bm25(documents_fts) LIMIT ?",
            (match_expr, limit),
        ).fetchall()

    papers = []
    for rank, (title, authors, venue, year, abstract, identifiers) in enumerate(rows):
        title = (title or "").strip()
        if not title:
            continue
        if not (year or abstract or authors):
            continue  # stray non-reference rows (imported file lists, etc.)
        yr = None
        try:
            yr = int(float(year)) if year else None
        except (TypeError, ValueError):
            pass
        doi = None
        if identifiers:
            m = DOI_RE.search(str(identifiers))
            if m:
                doi = normalize_doi(m.group(0))
        papers.append(Paper(
            title=title,
            abstract=(abstract or "").strip() or None,
            year=yr,
            venue=(venue or "").strip() or None,
            # Mendeley stores all authors as one space-joined string; keep as-is.
            authors=[authors.strip()] if authors and authors.strip() else [],
            citations=None,
            doi=doi,
            url=None,
            source="Mendeley",
            relevance_rank=rank,
        ))
    return papers


async def search(http: httpx.AsyncClient, queries: dict, limit: int) -> list[Paper]:
    return await asyncio.to_thread(_search_sync, queries["keyword"], limit)
