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

Requirements: Python 3.10+ and an API key for one AI provider — **Anthropic
(Claude)**, **OpenAI**, or **Google Gemini** (see [Providers & models](#providers--models)).

```powershell
cd lit-gap
.\run.ps1
```

> On Windows, PowerShell blocks unsigned scripts by default. If `.\run.ps1` is
> blocked, run it with a one-off bypass:
> `powershell -ExecutionPolicy Bypass -File .\run.ps1`

The first run creates a `.venv`, installs dependencies, copies `.env.example` to
`.env`, and opens the app in your browser. Then open `.env`, set `LLM_PROVIDER`,
paste that provider's API key, and restart `run.ps1`.

Optional `.env` settings:

- `CONTACT_EMAIL` — sent to OpenAlex/PubMed as a courtesy; gets you faster,
  more reliable rate limits.
- `S2_API_KEY` — Semantic Scholar key for higher limits (free to request).
- `LITGAP_MODEL` / `LITGAP_FAST_MODEL` — override the models (see below).

## Providers & models

Set `LLM_PROVIDER` to `anthropic`, `openai`, or `gemini`, and provide the matching
key (`ANTHROPIC_API_KEY` / `OPENAI_API_KEY` / `GEMINI_API_KEY`). Claude also accepts
an `ant auth login` profile instead of a key. Only the selected provider's key is read.

The app makes three calls. Two are cheap and easy — search-query generation and
full-text mining — and use `LITGAP_FAST_MODEL`. The third, the gap analysis, is the
judgment-heavy step and uses `LITGAP_MODEL`. Leave both blank to use these
cost-conscious defaults (all comfortably under ~$0.50 per report):

| Provider | Fast model (query gen + mining) | Analysis model |
|---|---|---|
| `anthropic` | `claude-haiku-4-5` | `claude-sonnet-5` (set `LITGAP_MODEL=claude-opus-4-8` for max quality) |
| `openai` | `gpt-5.4-mini` | `gpt-5.6-luna` |
| `gemini` | `gemini-2.5-flash-lite` | `gemini-2.5-pro` |

Model names and prices change often — `.env.example` lists current picks and cheaper
alternatives; verify IDs at the provider if a call reports an unknown model. The
literature searches and full-text downloads themselves are always free.

> OpenAI and Gemini go through the OpenAI SDK (Gemini via its OpenAI-compatible
> endpoint, which is in beta). If a specific model rejects the request, try the
> provider's flagship chat model or check your account's model access.

## Everyday use

```powershell
.\run.ps1
```

Then open http://127.0.0.1:8756 (it opens automatically), type a question, and
click **Find the gaps**. A full run takes roughly 2–5 minutes; most of that is
Claude reading the corpus.

## Cost

Each report makes up to three model calls (query generation, future-research
mining, gap analysis). The **Model tier** selector in the UI controls which of your
two configured models runs each step:

| Tier | Query gen + mining | Gap analysis |
|---|---|---|
| Highest | analysis model | analysis model |
| **Balanced** (default) | fast model | analysis model |
| Budget | fast model | fast model |

Mining reads the most input tokens, so running it on the cheap **fast model**
captures most of the saving; the judgment-heavy gap analysis is what Balanced keeps
on the stronger **analysis model**. Which models those are depends on `LLM_PROVIDER`
and the `LITGAP_MODEL` / `LITGAP_FAST_MODEL` overrides — see
[Providers & models](#providers--models). With the default picks a full report
(80 papers, full-text mining on) runs well under ~$0.50 on any provider, and a few
cents on the cheapest models. The literature searches and full-text downloads are free.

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
