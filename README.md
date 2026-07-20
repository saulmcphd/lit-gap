# Lit-Gap — Research Gap Finder

A local web app that finds gaps in the academic literature, in the style of
[AnswerThis's research gap finder](https://answerthis.io/ai/research-gap-finder):

1. You enter a research question or topic.
2. Claude turns it into database-appropriate search queries.
3. It searches **Semantic Scholar, OpenAlex, PubMed, arXiv — and your local
   Mendeley library** (auto-detected, searched with relevance ranking, no
   export needed) in parallel, deduplicates the results, and ranks the best
   ~80 papers.
4. **Full-text mining (optional, on by default):** it fetches full texts —
   **your own Zotero PDFs first** (works for paywalled papers), then Europe PMC
   XML, then open-access PDFs — extracts each paper's *Discussion / Limitations /
   Future-research* sections, and has Claude pull out the **authors' own
   future-research statements** with verbatim quotes.
5. **Validation:** a future-research statement comes from a single study, so each
   consolidated candidate gets its own fresh literature search, and Claude judges
   whether it is **still open, partially addressed, or already answered** — with
   evidence citations.
6. Claude reads everything and produces a structured report: state of the field,
   major themes, **typed research gaps** (theoretical, methodological, population,
   contextual, temporal, measurement, contradictory evidence, interdisciplinary,
   practical) — each with corpus evidence, citations, an impact rating, and
   concrete suggested research questions — plus the validated author-flagged list.
7. Export the whole report as Markdown.

Two integrations enrich all of this:

- **Zotero** — Lit-Gap reads your Zotero data folder directly (no setup, works
  whether or not Zotero is running, read-only). You can add a **collection** to
  the corpus from the dropdown, and independently, any corpus paper that exists
  in your library has its PDF (or Zotero's own extracted text) used for
  full-text mining — including paywalled papers the open-access route can't
  reach.
- **scite.ai** — each corpus paper with a DOI gets its Smart Citation tallies:
  how many citing papers *support* vs *contradict* its claims. Contradicted
  findings are flagged to Claude as anchors for contradictory-evidence gaps, and
  each reference links to its scite report.

## Setup (one time)

Requirements: Python 3.10+ and either an
[Anthropic API key](https://platform.claude.com/settings/keys) or a Claude
subscription you can sign into with `ant auth login`.

```powershell
cd lit-gap
.\run.ps1
```

> On Windows, PowerShell blocks unsigned scripts by default. If `.\run.ps1` is
> blocked, run it with a one-off bypass:
> `powershell -ExecutionPolicy Bypass -File .\run.ps1`

The first run creates a `.venv`, installs dependencies, copies `.env.example` to
`.env`, and opens the app in your browser. Then authenticate with Claude one of
two ways and restart `run.ps1`:

- **API key** — paste it into `.env`: `ANTHROPIC_API_KEY=sk-ant-...`, or
- **Claude subscription** — run `ant auth login` and leave the key commented out.

Optional `.env` settings:

- `CONTACT_EMAIL` — sent to OpenAlex/PubMed as a courtesy; gets you faster,
  more reliable rate limits.
- `S2_API_KEY` — Semantic Scholar key for higher limits (free to request).
- `LITGAP_MODEL` — defaults to `claude-opus-4-8`.

## Everyday use

```powershell
.\run.ps1
```

Then open http://127.0.0.1:8756 (it opens automatically), type a question, and
click **Find the gaps**. A full run takes roughly 2–5 minutes; most of that is
Claude reading the corpus.

## Cost

Each report makes up to three Claude calls (query generation, future-research
mining, gap analysis). The **Models** selector in the UI controls the cost:

| Preset | Query gen + mining | Gap analysis | Typical cost/report (80 papers, full-text on) |
|---|---|---|---|
| Highest quality | Opus 4.8 | Opus 4.8 | ~$0.50–$1.20 |
| **Balanced** (default) | Haiku 4.5 | Opus 4.8 | ~$0.25–$0.60 |
| Budget | Haiku 4.5 | Haiku 4.5 | ~$0.10–$0.25 |

Haiku 4.5 is $1/$5 per million tokens vs Opus 4.8's $5/$25. Mining reads the
most input tokens, so moving it to Haiku captures most of the saving; the final
gap analysis is the judgment-heavy step, which Balanced keeps on Opus. Override
the underlying models with `LITGAP_MODEL` / `LITGAP_FAST_MODEL` in `.env`.
The literature searches and full-text downloads themselves are free.

## Troubleshooting

- **`.\run.ps1` won't run** ("running scripts is disabled on this system"): Windows
  blocks unsigned scripts by default. Use a one-off bypass:
  `powershell -ExecutionPolicy Bypass -File .\run.ps1`.
- **Use your Claude subscription instead of an API key**: leave `ANTHROPIC_API_KEY`
  commented out / unset in `.env`, then run `ant auth login`. The app picks up that
  login automatically. A *blank* `ANTHROPIC_API_KEY=` line is treated as unset, so it
  won't shadow your login.
- **Dependencies aren't pinned to exact versions yet**, so a future release of a
  dependency could, in principle, break a fresh install. If that happens, freeze the
  working versions: `.\.venv\Scripts\pip freeze > requirements.txt`.

## Project layout

```
app/
  main.py         FastAPI server + SSE progress stream
  pipeline.py     Orchestration: query gen → search → dedupe/rank → full text →
                  mine → verify → analysis
  analysis.py     Claude calls (query gen, future-research mining, gap analysis)
  fulltext.py     Open-access full-text retrieval (Europe PMC XML, OA PDFs) and
                  Discussion/Future-research section extraction
  models.py       Paper dataclass, dedupe helpers
  sources/        One connector per database (S2, OpenAlex, PubMed, arXiv)
static/           The web UI (no build step; plain HTML/CSS/JS)
```

## Honest limitations

- The model-derived gap analysis is based on **abstracts**; full texts are read
  only for the author-flagged mining, and only where an open-access copy exists.
  Treat gaps as leads to verify, not conclusions.
- Author-flagged candidates are validated with one targeted OpenAlex search each —
  a good screen, but not a systematic review.
- A "gap" may reflect what these four databases returned for this query rather
  than the literature as a whole; the report's Limitations section flags this.
- PubMed and arXiv don't expose citation counts, so ranking leans on
  relevance/recency for those sources.
