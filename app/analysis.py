"""Claude-powered steps: search-query generation and the gap analysis itself."""

from __future__ import annotations

import json
import os
from typing import AsyncIterator

import anthropic
from anthropic import AsyncAnthropic

from .models import Paper, PipelineError

_client: AsyncAnthropic | None = None


def client() -> AsyncAnthropic:
    global _client
    if _client is None:
        _client = AsyncAnthropic()
    return _client


def model() -> str:
    """Premium model — used for the final gap analysis."""
    return os.getenv("LITGAP_MODEL", "claude-opus-4-8")


def economy_model() -> str:
    """Cheaper model — used for query generation and full-text mining in the
    balanced/budget presets. Haiku 4.5 is 5x cheaper than Opus."""
    return os.getenv("LITGAP_FAST_MODEL", "claude-haiku-4-5")


def _thinking(model_name: str) -> dict:
    """Adaptive thinking where supported; Haiku 4.5 doesn't accept it."""
    if "haiku" in model_name:
        return {}
    return {"thinking": {"type": "adaptive"}}


AUTH_HELP = (
    "Could not authenticate with the Anthropic API. Add your API key to the .env file "
    "(ANTHROPIC_API_KEY=sk-ant-...) — create one at https://platform.claude.com/settings/keys — "
    "then restart the server."
)

# ---------------------------------------------------------------------------
# Step 1: turn the research question into database-appropriate search queries
# ---------------------------------------------------------------------------

QUERY_SCHEMA = {
    "type": "object",
    "properties": {
        "keyword_query": {
            "type": "string",
            "description": "3-8 core terms for general scholarly search engines "
                           "(Semantic Scholar, OpenAlex). No boolean operators.",
        },
        "pubmed_query": {
            "type": "string",
            "description": "A PubMed query. May use OR between synonyms and AND between "
                           "concepts. Keep it broad enough to return results.",
        },
        "arxiv_query": {
            "type": "string",
            "description": "2-6 keywords suitable for arXiv full-text search. "
                           "No boolean operators, no quotes.",
        },
    },
    "required": ["keyword_query", "pubmed_query", "arxiv_query"],
    "additionalProperties": False,
}

QUERYGEN_SYSTEM = (
    "You convert a researcher's natural-language question into effective literature-search "
    "queries. Favor recall over precision: the results will be filtered later, so broad, "
    "well-chosen terms beat narrow exact phrases. Use standard terminology from the field "
    "the question belongs to."
)


async def generate_queries(question: str, model_name: str | None = None) -> dict:
    try:
        msg = await client().messages.create(
            model=model_name or model(),
            max_tokens=1000,
            system=QUERYGEN_SYSTEM,
            output_config={"format": {"type": "json_schema", "schema": QUERY_SCHEMA}},
            messages=[{"role": "user", "content": f"Research question: {question}"}],
        )
    except (anthropic.AuthenticationError, TypeError):
        # The SDK raises TypeError when it finds no credentials at all.
        raise PipelineError(AUTH_HELP)
    except anthropic.APIConnectionError:
        raise PipelineError("Could not reach the Anthropic API. Check your internet connection.")
    text = next((b.text for b in msg.content if b.type == "text"), None)
    if not text:
        raise PipelineError("Query generation returned no output. Try again.")
    q = json.loads(text)
    return {"keyword": q["keyword_query"], "pubmed": q["pubmed_query"], "arxiv": q["arxiv_query"]}


# ---------------------------------------------------------------------------
# Step 2: mine author-flagged future-research statements from full texts
# ---------------------------------------------------------------------------

MINE_SCHEMA = {
    "type": "object",
    "properties": {
        "candidates": {
            "type": "array",
            "description": "At most 10 consolidated future-research candidates.",
            "items": {
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "The candidate gap, phrased as one specific, "
                                       "researchable question.",
                    },
                    "rationale": {
                        "type": "string",
                        "description": "Why the authors flagged this (1-2 sentences).",
                    },
                    "source_paper_ids": {"type": "array", "items": {"type": "integer"}},
                    "quotes": {
                        "type": "array",
                        "description": "1-3 short verbatim quotes (max ~40 words each) "
                                       "from the papers' text supporting this candidate.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "paper_id": {"type": "integer"},
                                "quote": {"type": "string"},
                            },
                            "required": ["paper_id", "quote"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["question", "rationale", "source_paper_ids", "quotes"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["candidates"],
    "additionalProperties": False,
}

MINE_SYSTEM = """You extract future-research statements from the Discussion, Limitations, Future Directions, and Conclusion sections of academic papers.

You will receive excerpts of these sections from several papers, each numbered [id]. Identify the places where the AUTHORS THEMSELVES point to open questions, limitations that future work should address, or explicit calls for further research.

Rules:
- Only include what authors actually flagged — do not invent gaps yourself. Every candidate needs at least one supporting verbatim quote.
- Quotes must be copied exactly from the provided text (light truncation with ellipses is fine), each at most ~40 words, with the correct paper id.
- Consolidate: when several papers flag essentially the same open question, merge them into one candidate listing all source papers.
- Phrase each candidate as a single specific, researchable question — not "more research is needed on X" but a question a study could answer.
- Ignore boilerplate ("future research should replicate these findings") unless the authors give it specific substance.
- Return at most 10 candidates, ordered from most to least substantive. If the text contains no substantive future-research statements, return an empty list.
- The text comes from PDF extraction and may contain artifacts (broken words, page headers); read through the noise."""

MAX_MINE_CHARS_PER_PAPER = 6500


async def mine_future_research(papers: list[Paper],
                               model_name: str | None = None) -> tuple[list[dict], str | None]:
    """papers: corpus entries that have future_text.
    Returns (consolidated candidates, warning message or None)."""
    m = model_name or model()
    blocks = []
    for p in papers:
        text = p.future_text or ""
        if len(text) > MAX_MINE_CHARS_PER_PAPER:
            half = MAX_MINE_CHARS_PER_PAPER // 2
            text = text[:half] + "\n[…]\n" + text[-half:]
        blocks.append(f"[{p.id}] {p.title} ({p.year or 'n.d.'})\n{text}\n")
    user_message = (
        "Extract and consolidate the author-flagged future-research statements from "
        f"these {len(blocks)} papers:\n\n" + "\n---\n".join(blocks)
    )

    try:
        async with client().messages.stream(
            model=m,
            max_tokens=12000,
            **_thinking(m),
            system=MINE_SYSTEM,
            output_config={"format": {"type": "json_schema", "schema": MINE_SCHEMA}},
            messages=[{"role": "user", "content": user_message}],
        ) as stream:
            final = await stream.get_final_message()
    except (anthropic.AuthenticationError, TypeError):
        raise PipelineError(AUTH_HELP)
    except anthropic.RateLimitError:
        raise PipelineError("Anthropic API rate limit hit. Wait a minute and try again.")
    except anthropic.APIConnectionError:
        raise PipelineError("Lost connection to the Anthropic API during full-text mining.")

    # Mining is best-effort — the main analysis still runs — but say so honestly.
    if final.stop_reason == "refusal":
        return [], "Claude declined to mine the full texts; skipping author-flagged analysis."
    if final.stop_reason == "max_tokens":
        return [], ("Full-text mining hit its output limit and was discarded; "
                    "author-flagged analysis skipped for this run.")
    text = "".join(b.text for b in final.content if b.type == "text")
    try:
        candidates = json.loads(text).get("candidates", [])
    except json.JSONDecodeError:
        return [], "Full-text mining returned unparseable output; author-flagged analysis skipped."

    valid_ids = {p.id for p in papers}
    cleaned = []
    dropped = 0
    for c in candidates[:10]:
        c["source_paper_ids"] = [i for i in c.get("source_paper_ids", []) if i in valid_ids]
        c["quotes"] = [q for q in c.get("quotes", []) if q.get("paper_id") in valid_ids][:3]
        if c["source_paper_ids"]:
            cleaned.append(c)
        else:
            dropped += 1
    warning = (f"{dropped} mined candidate(s) cited papers outside the corpus and were "
               "dropped." if dropped else None)
    return cleaned, warning


# ---------------------------------------------------------------------------
# Step 3: synthesize the corpus into a structured gap report
# ---------------------------------------------------------------------------

GAP_TYPES = [
    "theoretical", "methodological", "population", "contextual", "temporal",
    "measurement", "evidence_contradiction", "interdisciplinary", "practical",
]

REPORT_SCHEMA = {
    "type": "object",
    "properties": {
        "field_overview": {
            "type": "string",
            "description": "2-3 paragraphs summarizing the state of research on this "
                           "question as reflected in the corpus.",
        },
        "themes": {
            "type": "array",
            "description": "The 3-6 major research themes/clusters in the corpus.",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "summary": {"type": "string"},
                    "paper_ids": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["name", "summary", "paper_ids"],
                "additionalProperties": False,
            },
        },
        "gaps": {
            "type": "array",
            "description": "4-8 distinct, well-evidenced research gaps.",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Short, specific gap statement."},
                    "gap_type": {"type": "string", "enum": GAP_TYPES},
                    "impact": {"type": "string", "enum": ["high", "medium", "low"]},
                    "description": {
                        "type": "string",
                        "description": "What is missing, and why it matters.",
                    },
                    "evidence": {
                        "type": "string",
                        "description": "How the corpus supports this being a gap: what the "
                                       "cited papers did and did not cover, contradictions, "
                                       "or explicit calls for future research.",
                    },
                    "supporting_paper_ids": {"type": "array", "items": {"type": "integer"}},
                    "research_questions": {
                        "type": "array",
                        "description": "2-4 concrete, answerable research questions that "
                                       "would address this gap.",
                        "items": {"type": "string"},
                    },
                },
                "required": ["title", "gap_type", "impact", "description", "evidence",
                             "supporting_paper_ids", "research_questions"],
                "additionalProperties": False,
            },
        },
        "author_flagged_gaps": {
            "type": "array",
            "description": "One entry per author-flagged future-research candidate you were "
                           "given, in the same order. Empty array if no candidates were given.",
            "items": {
                "type": "object",
                "properties": {
                    "question": {"type": "string",
                                 "description": "The candidate question, possibly sharpened."},
                    "status": {
                        "type": "string",
                        "enum": ["open", "partially_addressed", "already_answered"],
                        "description": "Verdict after checking the corpus and the "
                                       "verification searches.",
                    },
                    "verdict": {
                        "type": "string",
                        "description": "The reasoning: what the verification papers show, "
                                       "citing them by id. Be concrete about what has and "
                                       "has not been done since the authors flagged this.",
                    },
                    "source_paper_ids": {
                        "type": "array", "items": {"type": "integer"},
                        "description": "Papers whose authors flagged this.",
                    },
                    "evidence_paper_ids": {
                        "type": "array", "items": {"type": "integer"},
                        "description": "Papers (from the corpus or verification searches) "
                                       "that informed the verdict.",
                    },
                    "recommendation": {
                        "type": "string",
                        "description": "What a researcher should do with this: pursue it, "
                                       "narrow it, or skip it — and why.",
                    },
                },
                "required": ["question", "status", "verdict", "source_paper_ids",
                             "evidence_paper_ids", "recommendation"],
                "additionalProperties": False,
            },
        },
        "limitations": {
            "type": "string",
            "description": "Honest caveats about this analysis: corpus coverage, databases "
                           "searched, abstract-only reading, etc.",
        },
    },
    "required": ["field_overview", "themes", "gaps", "author_flagged_gaps", "limitations"],
    "additionalProperties": False,
}

ANALYSIS_SYSTEM = """You are an expert research methodologist who identifies gaps in academic literature — the kind of analysis a senior scholar performs when writing the "future directions" section of a systematic review.

You will receive a research question and a numbered corpus of papers (titles, metadata, abstracts) retrieved from scholarly databases. Produce a research-gap report as structured JSON.

Rules:
- Ground every claim in the corpus. Cite papers by their [number] via the paper_ids fields. Never cite a number that is not in the corpus.
- A gap must be a genuine absence, contradiction, or weakness evidenced by the corpus — not a generic "more research is needed." Be specific about populations, methods, contexts, measures, or theory.
- Distinguish carefully between "absent from this corpus" and "absent from the literature." When a gap might simply reflect retrieval limits, say so in the evidence field and in limitations.
- Prefer gaps that are researchable: a competent PhD student or research team could act on your suggested research questions.
- Weigh contradictory findings across papers highly — resolving them is often the most valuable kind of gap.
- Some papers carry scite citation-context tallies: counts of later papers whose citations SUPPORT, CONTRADICT, or merely mention that paper's claims. A notable contradicting count means the finding is disputed in the literature — treat those papers as anchors for evidence_contradiction gaps and say so in the evidence field.
- Use plain prose (no markdown formatting) inside JSON string fields.
- Write for a reader who has not seen the corpus: spell out constructs and abbreviations on first use.

You may also receive AUTHOR-FLAGGED FUTURE-RESEARCH CANDIDATES — open questions that individual papers' authors raised in their Discussion/Limitations/Future-research sections — each accompanied by a targeted verification search of the wider literature. A statement from a single study is a lead, not a gap: it may have been answered since, or by work the authors did not know. For each candidate, in the author_flagged_gaps field and in the same order:
- Judge its status against BOTH the main corpus and its verification search results: "already_answered" if published work substantially answers it, "partially_addressed" if some but not all of it has been studied, "open" if it remains genuinely unaddressed.
- Justify the verdict citing specific paper ids, and give a concrete recommendation.
- If a candidate is confirmed open and important, you may also feature it (reworked) in your main gaps list — note the connection in that gap's evidence.
If no candidates are provided, return an empty author_flagged_gaps array."""

MAX_ABSTRACT_CHARS = 1600


def _format_corpus(papers: list[Paper]) -> str:
    lines = []
    for p in papers:
        authors = ", ".join(p.authors[:3]) + (" et al." if len(p.authors) > 3 else "")
        scite_note = None
        if p.scite and p.scite.get("total_cites"):
            scite_note = (f"scite citation contexts: {p.scite['supporting']} supporting, "
                          f"{p.scite['contradicting']} contradicting, "
                          f"{p.scite['mentioning']} mentioning")
        meta = " | ".join(str(x) for x in [authors or None, p.year, p.venue,
                          f"{p.citations} citations" if p.citations is not None else None,
                          scite_note, p.source] if x)
        abstract = (p.abstract or "").strip()
        if len(abstract) > MAX_ABSTRACT_CHARS:
            abstract = abstract[:MAX_ABSTRACT_CHARS] + "…"
        lines.append(f"[{p.id}] {p.title}\n({meta})\nAbstract: {abstract or 'Not available.'}\n")
    return "\n".join(lines)


def _format_candidates(candidates: list[dict], verification_papers: list[Paper]) -> str:
    if not candidates:
        return ""
    parts = ["\n\nAUTHOR-FLAGGED FUTURE-RESEARCH CANDIDATES\n"
             "(mined from the papers' Discussion/Limitations/Future-research sections; "
             "judge each against the corpus and the verification search results):\n"]
    for i, c in enumerate(candidates, start=1):
        quotes = "; ".join(f"[{q['paper_id']}] \"{q['quote']}\"" for q in c.get("quotes", []))
        parts.append(
            f"Candidate {i}: {c['question']}\n"
            f"  Flagged by papers: {c['source_paper_ids']}\n"
            f"  Rationale: {c['rationale']}\n"
            f"  Quotes: {quotes or 'n/a'}\n"
            f"  Verification search found papers: {c.get('evidence_paper_ids') or 'none'}\n"
        )
    if verification_papers:
        parts.append(f"\nVERIFICATION SEARCH RESULTS ({len(verification_papers)} additional "
                     "papers, retrieved specifically to test the candidates above):\n")
        parts.append(_format_corpus(verification_papers))
    return "\n".join(parts)


async def analyze_gaps(question: str, papers: list[Paper],
                       candidates: list[dict] | None = None,
                       verification_papers: list[Paper] | None = None,
                       model_name: str | None = None) -> AsyncIterator[dict]:
    """Yields progress events, then a final {"type": "report", ...} event."""
    m = model_name or model()
    candidates = candidates or []
    verification_papers = verification_papers or []
    user_message = (
        f"Research question:\n{question}\n\n"
        f"Corpus ({len(papers)} papers):\n\n{_format_corpus(papers)}"
        f"{_format_candidates(candidates, verification_papers)}"
    )

    chars_seen = 0
    last_reported = 0
    thinking_announced = False

    try:
        async with client().messages.stream(
            model=m,
            max_tokens=32000,
            **_thinking(m),
            system=ANALYSIS_SYSTEM,
            output_config={"format": {"type": "json_schema", "schema": REPORT_SCHEMA}},
            messages=[{"role": "user", "content": user_message}],
        ) as stream:
            async for event in stream:
                if event.type == "content_block_start" and event.content_block.type == "thinking":
                    if not thinking_announced:
                        thinking_announced = True
                        yield {"type": "analysis_note",
                               "message": "Claude is reading and reasoning over the corpus…"}
                elif event.type == "content_block_delta" and event.delta.type == "text_delta":
                    chars_seen += len(event.delta.text)
                    if chars_seen - last_reported >= 2000:
                        last_reported = chars_seen
                        yield {"type": "analysis_progress", "chars": chars_seen}
            final = await stream.get_final_message()
    except (anthropic.AuthenticationError, TypeError):
        raise PipelineError(AUTH_HELP)
    except anthropic.RateLimitError:
        raise PipelineError("Anthropic API rate limit hit. Wait a minute and try again.")
    except anthropic.APIConnectionError:
        raise PipelineError("Lost connection to the Anthropic API mid-analysis. Try again.")

    if final.stop_reason == "refusal":
        raise PipelineError("Claude declined to analyze this topic for safety reasons. "
                            "Try rephrasing the research question.")
    if final.stop_reason == "max_tokens":
        raise PipelineError("The analysis exceeded the output limit. Try analyzing fewer papers.")

    text = "".join(b.text for b in final.content if b.type == "text")
    try:
        report = json.loads(text)
    except json.JSONDecodeError:
        raise PipelineError("The analysis output could not be parsed. Try again.")

    valid_ids = {p.id for p in papers} | {p.id for p in verification_papers}
    for theme in report.get("themes", []):
        theme["paper_ids"] = [i for i in theme["paper_ids"] if i in valid_ids]
    for gap in report.get("gaps", []):
        gap["supporting_paper_ids"] = [i for i in gap["supporting_paper_ids"] if i in valid_ids]
    for flagged in report.get("author_flagged_gaps", []):
        flagged["source_paper_ids"] = [i for i in flagged["source_paper_ids"] if i in valid_ids]
        flagged["evidence_paper_ids"] = [i for i in flagged["evidence_paper_ids"] if i in valid_ids]
    # Attach the miners' verbatim quotes so the UI can show provenance. The schema
    # asks for one entry per candidate in order, but don't trust that: pair by
    # index and give any surplus entries an empty quotes list rather than
    # truncating silently (zip would drop them).
    flagged_list = report.get("author_flagged_gaps", [])
    for i, flagged in enumerate(flagged_list):
        flagged["quotes"] = candidates[i].get("quotes", []) if i < len(candidates) else []

    yield {"type": "report", "report": report,
           "usage": {"input_tokens": final.usage.input_tokens,
                     "output_tokens": final.usage.output_tokens}}
