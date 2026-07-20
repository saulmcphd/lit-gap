"""FastAPI app: serves the UI and streams pipeline progress over SSE."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import pathlib
from urllib.parse import urlsplit

from dotenv import load_dotenv

load_dotenv()  # must run before pipeline/analysis read env vars

# A blank ANTHROPIC_API_KEY (e.g. the placeholder line copied from .env.example)
# otherwise *wins* the SDK's credential resolution and authenticates with an empty
# key — an immediate 401 — shadowing an `ant auth login` profile / Claude
# subscription login. Treat a blank/whitespace key as unset so the profile is used.
if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
    os.environ.pop("ANTHROPIC_API_KEY", None)

from fastapi import FastAPI, Query  # noqa: E402
from fastapi.responses import StreamingResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from starlette.middleware.base import BaseHTTPMiddleware  # noqa: E402
from starlette.responses import PlainTextResponse  # noqa: E402

from . import zotero  # noqa: E402
from .models import PipelineError  # noqa: E402
from .pipeline import run_pipeline  # noqa: E402

log = logging.getLogger("lit-gap")
app = FastAPI(title="Lit-Gap")

STATIC_DIR = pathlib.Path(__file__).resolve().parent.parent / "static"

# Loopback hostnames this server is willing to answer to. Everything runs locally.
_LOCAL_HOSTNAMES = {"localhost", "127.0.0.1", "::1"}


def _hostname(value: str) -> str:
    """Lower-cased hostname from a Host header or an Origin/Referer URL, port removed."""
    value = value.strip()
    if "://" in value:
        value = urlsplit(value).netloc
    value = value.rsplit("@", 1)[-1]            # drop any user:pass@
    if value.startswith("["):                   # IPv6 literal, e.g. [::1]:8756
        return value[1:value.find("]")].lower()
    return (value.rsplit(":", 1)[0] if ":" in value else value).lower()


class LocalGuardMiddleware(BaseHTTPMiddleware):
    """Keep this local tool local.

    1. Host allow-list — rejects any request whose Host isn't a loopback name.
       Defeats DNS rebinding: a rebound attacker domain resolves to 127.0.0.1 but
       still sends its own Host, so it can't read /api responses.
    2. Cross-origin guard on /api — rejects requests carrying a non-loopback
       Origin/Referer. Defeats the CSRF where any page you visit fires
       /api/analyze to burn Anthropic credits: a cross-site fetch always sends the
       attacker's Origin, while the app's own EventSource/fetch send a loopback
       Origin/Referer and pass. (EventSource can't set custom headers, so this is
       the CSRF defense that keeps SSE working.)
    """

    async def dispatch(self, request, call_next):
        if _hostname(request.headers.get("host", "")) not in _LOCAL_HOSTNAMES:
            return PlainTextResponse("Invalid host.", status_code=400)
        if request.url.path.startswith("/api/"):
            for header in ("origin", "referer"):
                value = request.headers.get(header)
                if value and _hostname(value) not in _LOCAL_HOSTNAMES:
                    return PlainTextResponse(
                        "Cross-origin requests are not allowed.", status_code=403)
        return await call_next(request)


app.add_middleware(LocalGuardMiddleware)


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


@app.get("/api/analyze")
async def analyze(
    question: str = Query(..., min_length=8),
    sources: str = Query("s2,openalex,pubmed,arxiv"),
    per_source: int = Query(40, ge=5, le=100),
    corpus: int = Query(80, ge=10, le=120),
    fulltext: int = Query(1, ge=0, le=1),
    zotero_collection: str = Query("", max_length=32),
    scite: int = Query(1, ge=0, le=1),
    quality: str = Query("balanced", pattern="^(best|balanced|budget)$"),
):
    source_keys = [s.strip() for s in sources.split(",") if s.strip()]

    async def event_stream():
        try:
            async for event in run_pipeline(question, source_keys, per_source, corpus,
                                            fulltext_enabled=bool(fulltext),
                                            zotero_collection=zotero_collection,
                                            scite_enabled=bool(scite),
                                            quality=quality):
                yield _sse(event)
        except PipelineError as e:
            yield _sse({"type": "error", "message": str(e)})
        except Exception:
            log.exception("pipeline failed")
            yield _sse({"type": "error",
                        "message": "Unexpected server error — check the terminal for details."})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/mendeley/status")
async def mendeley_status():
    from .sources import mendeley

    # available() globs %APPDATA% and opens the SQLite index — keep it off the loop.
    if not await asyncio.to_thread(mendeley.available):
        return {"available": False, "count": 0}
    try:
        return {"available": True, "count": await asyncio.to_thread(mendeley.doc_count)}
    except Exception:
        log.exception("mendeley status failed")
        return {"available": False, "count": 0}


@app.get("/api/zotero/collections")
async def zotero_collections():
    # available() → data_dir() can read prefs.js (glob) on first call; offload it.
    if not await asyncio.to_thread(zotero.available):
        return {"available": False, "collections": [],
                "message": "No Zotero data folder found. Install Zotero, or set "
                           "ZOTERO_DATA_DIR in .env if yours is in a custom location."}
    try:
        collections = await asyncio.to_thread(zotero.list_collections)
        return {"available": True, "collections": collections, "message": None}
    except Exception as e:
        log.exception("zotero collections failed")
        return {"available": False, "collections": [],
                "message": f"Could not read the Zotero library ({type(e).__name__})."}


app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
