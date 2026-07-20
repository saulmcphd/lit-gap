"""scite.ai citation-context enrichment.

For each corpus paper with a DOI, fetch scite's Smart Citation tallies: how many
citing papers SUPPORT, CONTRADICT, or merely MENTION its claims. High
contradicting counts flag disputed findings — prime gap territory.

Uses the public tallies endpoint (no key required); an optional SCITE_API_KEY is
sent as a bearer token for higher limits if the user has a subscription.
"""

from __future__ import annotations

import asyncio
import os
from urllib.parse import quote

import httpx

from .models import Paper

TALLIES_URL = "https://api.scite.ai/tallies/{doi}"
CONCURRENCY = 6


def _headers() -> dict:
    headers = {"User-Agent": "lit-gap/1.0 (research tool)"}
    key = os.getenv("SCITE_API_KEY")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


async def enrich(http: httpx.AsyncClient, papers: list[Paper]) -> int:
    """Populate paper.scite for papers with a DOI. Returns how many got data.
    Best-effort: individual failures are skipped silently."""
    targets = [p for p in papers if p.doi]
    if not targets:
        return 0
    sem = asyncio.Semaphore(CONCURRENCY)
    headers = _headers()

    async def one(p: Paper) -> bool:
        async with sem:
            try:
                # DOIs contain '/', '<', '>', etc. — percent-encode into the path.
                resp = await http.get(TALLIES_URL.format(doi=quote(p.doi, safe="")),
                                      headers=headers)
                if resp.status_code != 200:
                    return False
                data = resp.json()
            except Exception:
                # httpx errors, malformed JSON, or anything unexpected for one DOI
                # must not abort enrichment for the rest of the corpus.
                return False
        p.scite = {
            "supporting": data.get("supporting", 0),
            "contradicting": data.get("contradicting", 0),
            "mentioning": data.get("mentioning", 0),
            "total_cites": data.get("citingPublications", 0),
        }
        return True

    results = await asyncio.gather(*[one(p) for p in targets], return_exceptions=True)
    return sum(1 for r in results if r is True)
