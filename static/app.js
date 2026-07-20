"use strict";

const $ = (sel) => document.querySelector(sel);

const BASE_STAGES = [
  ["queries", "Generate search queries"],
  ["search", "Search literature databases"],
];
const SCITE_STAGES = [
  ["scite", "Fetch scite citation contexts"],
];
const FULLTEXT_STAGES = [
  ["fulltext", "Retrieve full texts (Zotero + open access)"],
  ["mine", "Extract author-flagged future research"],
  ["verify", "Check candidates against the literature"],
];
const FINAL_STAGES = [
  ["analyze", "Synthesize and identify gaps"],
];

let papers = [];        // corpus sent by the server
let report = null;      // final report JSON
let question = "";
let eventSource = null;

function escapeHtml(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

function paragraphs(text) {
  return String(text ?? "").split(/\n{2,}|\n/).filter(Boolean)
    .map((p) => `<p>${escapeHtml(p)}</p>`).join("");
}

function citeChips(ids) {
  return (ids || []).map((i) => `<a class="cite" href="#ref-${i}">[${i}]</a>`).join("");
}

// ---------------------------------------------------------------- progress UI

// Text label per state — shown next to the colour dot so progress is legible to
// screen readers (and anyone who can't distinguish the dot colours), not colour-only.
const STAGE_STATE_WORDS = {
  running: "Running", done: "Done", skipped: "Skipped", error: "Error",
};

function resetProgress(withFulltext, withScite) {
  const ul = $("#stages");
  ul.innerHTML = "";
  const stages = [
    ...BASE_STAGES,
    ...(withScite ? SCITE_STAGES : []),
    ...(withFulltext ? FULLTEXT_STAGES : []),
    ...FINAL_STAGES,
  ];
  for (const [key, label] of stages) {
    const li = document.createElement("li");
    li.id = `stage-${key}`;
    li.innerHTML = `<span class="dot"></span><span class="stage-label">${escapeHtml(label)}</span>` +
      `<span class="stage-state">Pending</span>`;
    ul.appendChild(li);
  }
  $("#log").innerHTML = "";
  $("#step-indicator").classList.remove("hidden");
  updateStepIndicator();
}

// "Step N of M" bar: N is the running (or last-finished) stage; the fill tracks
// how many stages have finished (done / skipped / error).
function updateStepIndicator() {
  const el = $("#step-indicator");
  if (!el) return;
  const lis = [...document.querySelectorAll("#stages li")];
  const total = lis.length;
  const finished = lis.filter((li) => ["done", "skipped", "error"].includes(li.className)).length;
  const runningIdx = lis.findIndex((li) => li.className === "running");
  const current = runningIdx >= 0 ? runningIdx + 1 : finished;
  el.querySelector(".step-count").textContent = `Step ${current} of ${total}`;
  el.querySelector(".step-fill").style.width = total ? `${(finished / total) * 100}%` : "0%";
}

function setStage(stage, state, message) {
  const li = $(`#stage-${stage}`);
  if (!li) return;
  li.className = state;
  if (message) li.querySelector(".stage-label").textContent = message;
  const stateEl = li.querySelector(".stage-state");
  if (stateEl) stateEl.textContent = STAGE_STATE_WORDS[state] || state;
  updateStepIndicator();
}

function logLine(text, cls = "") {
  const div = document.createElement("div");
  if (cls) div.className = cls;
  div.textContent = text;
  $("#log").appendChild(div);
}

// ------------------------------------------------------------------- run flow

function startRun() {
  if (eventSource) return;  // a run is already streaming — don't start a second
  question = $("#question").value.trim();
  if (question.length < 8) {
    $("#question").focus();
    return;
  }
  const sources = [...document.querySelectorAll(".sources input:checked")].map((c) => c.value);
  if (sources.length === 0 && !$("#zotero-collection").value) {
    alert("Select at least one source (or a Zotero collection).");
    return;
  }

  const withFulltext = $("#fulltext").checked;
  const withScite = $("#scite").checked;
  papers = [];
  report = null;
  $("#go").disabled = true;
  $("#go").textContent = "Working…";
  $("#report-section").classList.add("hidden");
  $("#progress-card").classList.remove("hidden");
  $("#cancel").classList.remove("hidden");
  resetProgress(withFulltext, withScite);

  const params = new URLSearchParams({
    question,
    sources: sources.join(","),
    corpus: $("#corpus-size").value,
    fulltext: withFulltext ? "1" : "0",
    scite: withScite ? "1" : "0",
    zotero_collection: $("#zotero-collection").value,
    quality: $("#quality").value,
  });
  eventSource = new EventSource(`/api/analyze?${params}`);
  eventSource.onmessage = (e) => handleEvent(JSON.parse(e.data));
  eventSource.onerror = () => {
    // Always close: EventSource auto-reconnects on error, and every reconnect
    // re-fires the whole (paid) pipeline. finishRun() closes the stream.
    const finished = report !== null;
    finishRun();
    if (finished) return;  // normal end-of-stream after the report rendered
    setStageError();
    logLine("Connection to the server was lost. Reload the page to try again.", "error-line");
  };
}

function finishRun() {
  if (eventSource) { eventSource.close(); eventSource = null; }
  $("#cancel").classList.add("hidden");
  $("#go").disabled = false;
  $("#go").textContent = "Find the gaps";
}

function handleEvent(ev) {
  switch (ev.type) {
    case "status":
      setStage(ev.stage, ev.state, ev.message);
      break;
    case "queries":
      logLine(`Keyword query: ${ev.queries.keyword}`);
      logLine(`PubMed query: ${ev.queries.pubmed}`);
      break;
    case "source_result":
      logLine(`${ev.source}: ${ev.count} papers`);
      break;
    case "source_error":
      logLine(ev.message, "warn");
      break;
    case "corpus":
      papers = ev.papers;
      logLine(`Corpus: ${ev.total_found} found, ${ev.unique} unique, ${ev.analyzed} selected for analysis.`);
      break;
    case "fulltext_done":
      for (const p of papers) {
        if (ev.paper_ids.includes(p.id)) p.has_fulltext = true;
      }
      if (ev.paper_ids.length) {
        logLine(`Full text sections extracted from papers: ${ev.paper_ids.map((i) => `[${i}]`).join(" ")}`);
      }
      break;
    case "library_matched":
      for (const p of papers) {
        if (ev.paper_ids.includes(p.id)) p.in_library = true;
      }
      break;
    case "candidates":
      for (const c of ev.candidates) {
        logLine(`Candidate: ${c.question}`);
      }
      break;
    case "verification_corpus":
      papers = papers.concat(ev.papers);
      logLine(`Verification searches added ${ev.papers.length} papers.`);
      break;
    case "scite_done":
      for (const p of papers) {
        if (ev.papers[p.id]) p.scite = ev.papers[p.id];
      }
      break;
    case "log":
      logLine(ev.message);
      break;
    case "analysis_note":
      logLine(ev.message);
      break;
    case "analysis_progress":
      setStage("analyze", "running",
        `Synthesizing and identifying gaps… (~${Math.round(ev.chars / 1000)}k characters written)`);
      break;
    case "report":
      report = ev.report;
      // The server emits the analyze "done" status *after* this event, but the
      // stream closes on `report` before that frame is handled — so mark the
      // analyze stage done here or it stays visually stuck on "running".
      setStage("analyze", "done", "Analysis complete.");
      if (ev.usage) {
        logLine(`Tokens used — input: ${ev.usage.input_tokens.toLocaleString()}, output: ${ev.usage.output_tokens.toLocaleString()}.`);
      }
      // finishRun() must run even if rendering throws, or the still-open stream
      // auto-reconnects and re-runs the whole pipeline.
      try {
        renderReport();
      } finally {
        finishRun();
      }
      break;
    case "error":
      setStageError();
      logLine(ev.message, "error-line");
      finishRun();
      break;
  }
}

function setStageError() {
  const running = document.querySelector("#stages li.running");
  if (running) {
    running.className = "error";
    const s = running.querySelector(".stage-state");
    if (s) s.textContent = "Error";
  }
  updateStepIndicator();
}

function cancelRun() {
  if (!eventSource) return;  // nothing running
  finishRun();               // closes the stream; the server stops at its next yield
  const running = document.querySelector("#stages li.running");
  if (running) {
    running.className = "skipped";
    const s = running.querySelector(".stage-state");
    if (s) s.textContent = "Cancelled";
  }
  updateStepIndicator();
  logLine("Run cancelled. The server stops shortly after the connection closes.", "warn");
}

// ------------------------------------------------------------------ rendering

const STATUS_LABELS = {
  open: "Still open",
  partially_addressed: "Partially addressed",
  already_answered: "Already answered",
};

const GAP_TYPE_LABELS = {
  theoretical: "Theoretical",
  methodological: "Methodological",
  population: "Population",
  contextual: "Contextual",
  temporal: "Temporal",
  measurement: "Measurement",
  evidence_contradiction: "Contradictory evidence",
  interdisciplinary: "Interdisciplinary",
  practical: "Practical / translational",
};

function renderReport() {
  $("#overview").innerHTML = paragraphs(report.field_overview);

  $("#themes").innerHTML = (report.themes || []).map((t) => `
    <div class="theme">
      <div class="name">${escapeHtml(t.name)}</div>
      <div>${escapeHtml(t.summary)} ${citeChips(t.paper_ids)}</div>
    </div>`).join("");

  $("#gaps").innerHTML = (report.gaps || []).map((g) => `
    <div class="card gap">
      <div class="gap-top">
        <h4>${escapeHtml(g.title)}</h4>
        <span class="badge type-${escapeHtml(g.gap_type)}">${escapeHtml(GAP_TYPE_LABELS[g.gap_type] || g.gap_type)}</span>
        <span class="badge impact-${escapeHtml(g.impact)}">${escapeHtml(g.impact)} impact</span>
      </div>
      <div class="gap-desc">${escapeHtml(g.description)}</div>
      <div class="evidence">
        <span class="label">Evidence from the corpus</span>
        ${escapeHtml(g.evidence)} ${citeChips(g.supporting_paper_ids)}
      </div>
      <span class="rq-label">Suggested research questions</span>
      <ul>${(g.research_questions || []).map((q) => `<li>${escapeHtml(q)}</li>`).join("")}</ul>
    </div>`).join("");

  const flagged = report.author_flagged_gaps || [];
  $("#author-gaps-block").classList.toggle("hidden", flagged.length === 0);
  $("#author-gaps").innerHTML = flagged.map((f) => `
    <div class="card gap flagged status-${escapeHtml(f.status)}">
      <div class="gap-top">
        <h4>${escapeHtml(f.question)}</h4>
        <span class="badge fstatus-${escapeHtml(f.status)}">${escapeHtml(STATUS_LABELS[f.status] || f.status)}</span>
        <span class="flagged-by">Flagged by ${citeChips(f.source_paper_ids)}</span>
      </div>
      ${(f.quotes || []).map((q) => `
        <blockquote class="author-quote">“${escapeHtml(q.quote)}” ${citeChips([q.paper_id])}</blockquote>`).join("")}
      <div class="evidence">
        <span class="label">Verdict — checked against the literature</span>
        ${escapeHtml(f.verdict)} ${citeChips(f.evidence_paper_ids)}
      </div>
      <span class="rq-label">Recommendation</span>
      <div>${escapeHtml(f.recommendation)}</div>
    </div>`).join("");

  $("#limitations").innerHTML = paragraphs(report.limitations);

  $("#ref-count").textContent = `(${papers.length} papers)`;
  $("#references").innerHTML = papers.map((p) => {
    const authors = p.authors.join(", ");
    const meta = [authors, p.year, p.venue].filter(Boolean).join(" · ");
    const cites = p.citations != null ? ` · ${p.citations} citations` : "";
    const title = p.link
      ? `<a href="${escapeHtml(p.link)}" target="_blank" rel="noopener">${escapeHtml(p.title)}</a>`
      : escapeHtml(p.title);
    const tags = [
      p.role === "verification" ? "verification search" : null,
      p.in_library ? "in your Zotero library" : null,
      p.has_fulltext ? "full text read" : null,
    ].filter(Boolean).map((t) => ` · <em>${t}</em>`).join("");
    let sciteTag = "";
    if (p.scite && p.scite.total_cites) {
      const cls = p.scite.contradicting >= 2 ? "scite-tally disputed" : "scite-tally";
      sciteTag = ` · <a class="${cls}" href="https://scite.ai/reports/${encodeURIComponent(p.doi || "")}"
        target="_blank" rel="noopener" title="scite citation contexts: supporting / contradicting / mentioning">scite
        ${p.scite.supporting}✓ ${p.scite.contradicting}✗ ${p.scite.mentioning}·</a>`;
    }
    return `<li id="ref-${p.id}" value="${p.id}">${title}<br>
      <span class="ref-meta">${escapeHtml(meta)}${escapeHtml(cites)} · ${escapeHtml(p.source)}${tags}${sciteTag}</span></li>`;
  }).join("");

  // ---- summary strip (four stat tiles, computed from the data) ----
  const highImpact = (report.gaps || []).filter((g) => g.impact === "high").length;
  const contradicted = papers.filter((p) => p.scite && p.scite.contradicting >= 2).length;
  const tiles = [
    [(report.gaps || []).length, "Gaps identified"],
    [highImpact, "High-impact"],
    [papers.length, "Papers analyzed"],
    [contradicted, "Contradicted findings"],
  ];
  $("#report-summary").innerHTML = tiles.map(([value, label]) => `
    <div class="stat-tile">
      <span class="stat-value">${value}</span>
      <span class="stat-label">${label}</span>
    </div>`).join("");

  // ---- sticky table of contents (author-flagged link only when present) ----
  const tocItems = [
    ["sec-overview", "State of the field"],
    ["sec-themes", "Major themes"],
    ["sec-gaps", "Identified gaps"],
    ...(flagged.length ? [["sec-author-gaps", "Author-flagged"]] : []),
    ["sec-limitations", "Limitations"],
    ["sec-references", "Corpus"],
  ];
  $("#report-toc").innerHTML = tocItems
    .map(([id, label]) => `<a class="toc-link" href="#${id}">${label}</a>`).join("");

  $("#report-section").classList.remove("hidden");
  $("#report-section").scrollIntoView({ behavior: "smooth" });
}

// ------------------------------------------------------------- markdown export

function mdSafe(s) {
  // Escape characters that could be read as markdown syntax in titles/quotes.
  return String(s ?? "").replace(/\s+/g, " ").replace(/([\\`*_[\]<>#|])/g, "\\$1");
}

function toMarkdown() {
  const lines = [];
  const refs = (ids) => (ids || []).map((i) => `[${i}]`).join(" ");
  lines.push(`# Research Gap Report`);
  lines.push(`\n**Question:** ${question}\n`);
  lines.push(`_Generated by Lit-Gap on ${new Date().toLocaleDateString()}_\n`);
  lines.push(`## State of the field\n\n${report.field_overview}\n`);
  lines.push(`## Major themes\n`);
  for (const t of report.themes || []) {
    lines.push(`### ${mdSafe(t.name)}\n\n${t.summary} ${refs(t.paper_ids)}\n`);
  }
  lines.push(`## Identified gaps\n`);
  for (const g of report.gaps || []) {
    lines.push(`### ${mdSafe(g.title)}`);
    lines.push(`\n**Type:** ${GAP_TYPE_LABELS[g.gap_type] || g.gap_type} · **Impact:** ${g.impact}\n`);
    lines.push(`${g.description}\n`);
    lines.push(`**Evidence from the corpus:** ${g.evidence} ${refs(g.supporting_paper_ids)}\n`);
    lines.push(`**Suggested research questions:**\n`);
    for (const q of g.research_questions || []) lines.push(`- ${q}`);
    lines.push("");
  }
  const flagged = report.author_flagged_gaps || [];
  if (flagged.length) {
    lines.push(`## Author-flagged future research (validated against the literature)\n`);
    for (const f of flagged) {
      lines.push(`### ${mdSafe(f.question)}`);
      lines.push(`\n**Status:** ${STATUS_LABELS[f.status] || f.status} · **Flagged by:** ${refs(f.source_paper_ids)}\n`);
      for (const q of f.quotes || []) lines.push(`> "${mdSafe(q.quote)}" [${q.paper_id}]`);
      lines.push(`\n**Verdict:** ${f.verdict} ${refs(f.evidence_paper_ids)}\n`);
      lines.push(`**Recommendation:** ${f.recommendation}\n`);
    }
  }
  lines.push(`## Limitations\n\n${report.limitations}\n`);
  lines.push(`## Corpus analyzed\n`);
  for (const p of papers) {
    const meta = [p.authors.join(", "), p.year, p.venue].filter(Boolean).join(". ");
    const notes = [
      p.role === "verification" ? "found during candidate verification" : null,
      p.scite && p.scite.total_cites
        ? `scite: ${p.scite.supporting} supporting / ${p.scite.contradicting} contradicting`
        : null,
    ].filter(Boolean);
    const tag = notes.length ? ` _(${notes.join("; ")})_` : "";
    lines.push(`${p.id}. ${mdSafe(p.title)}. ${mdSafe(meta)}.${p.link ? ` <${p.link}>` : ""}${tag}`);
  }
  return lines.join("\n");
}

function download() {
  if (!report) return;
  const blob = new Blob([toMarkdown()], { type: "text/markdown" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "research-gap-report.md";
  a.click();
  URL.revokeObjectURL(a.href);
}

// ------------------------------------------------------------- zotero startup

async function loadZoteroCollections() {
  try {
    const resp = await fetch("/api/zotero/collections");
    const data = await resp.json();
    if (!data.available) {
      if (data.message) {
        const hint = $("#zotero-hint");
        hint.textContent = `Zotero: ${data.message}`;
        hint.classList.remove("hidden");
      }
      return;
    }
    const select = $("#zotero-collection");
    for (const c of data.collections) {
      const opt = document.createElement("option");
      opt.value = c.key;
      opt.textContent = `${c.name} (${c.count})`;
      select.appendChild(opt);
    }
    $("#zotero-row").classList.remove("hidden");
  } catch {
    /* Zotero support is optional; stay hidden on any failure */
  }
}
loadZoteroCollections();

async function loadMendeleyStatus() {
  try {
    const resp = await fetch("/api/mendeley/status");
    const data = await resp.json();
    if (data.available) {
      $("#mendeley-count").textContent = `(${data.count.toLocaleString()})`;
      const label = $("#mendeley-label");
      label.classList.remove("hidden");
      label.querySelector("input").checked = true;
    }
  } catch {
    /* Mendeley support is optional; stay hidden on any failure */
  }
}
loadMendeleyStatus();

// -------------------------------------------------------------------- wire up

$("#go").addEventListener("click", startRun);
$("#cancel").addEventListener("click", cancelRun);
$("#export").addEventListener("click", download);
$("#question").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) startRun();
});
