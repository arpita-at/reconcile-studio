const form = document.getElementById("recon-form");
const settlementInput = document.getElementById("settlement-input");
const ledgerInput = document.getElementById("ledger-input");
const settlementLabel = document.getElementById("settlement-label");
const ledgerLabel = document.getElementById("ledger-label");
const runBtn = document.getElementById("run-btn");
const demoBtn = document.getElementById("demo-btn");
const downloadBtn = document.getElementById("download-btn");
const layout = document.getElementById("layout");
const agentEl = document.getElementById("agent");
const results = document.getElementById("results");
const failureEl = document.getElementById("failure");
const failureText = document.getElementById("failure-text");
const filtersEl = document.getElementById("filters");
const discList = document.getElementById("disc-list");
const matchedBody = document.querySelector("#matched-table tbody");
const matchedSummary = document.getElementById("matched-summary");
const emptyFilter = document.getElementById("empty-filter");
const llmPill = document.getElementById("llm-pill");
const dateTol = document.getElementById("date-tol");
const amountTol = document.getElementById("amount-tol");
const liveDot = document.getElementById("live-dot");
const agentTitle = document.getElementById("agent-title");
const agentKicker = document.getElementById("agent-kicker");
const statsEl = document.getElementById("stats");
const matchRateEl = document.getElementById("match-rate");
const matchCaption = document.getElementById("match-caption");
const heroFiles = document.getElementById("hero-files");
const llmBanner = document.getElementById("llm-banner");
const warningsBanner = document.getElementById("warnings-banner");
const gaugeArc = document.getElementById("gauge-arc");
const auditList = document.getElementById("audit-list");
const auditSummary = document.getElementById("audit-summary");
const askForm = document.getElementById("ask-form");
const askInput = document.getElementById("ask-input");
const askBtn = document.getElementById("ask-btn");
const askAnswer = document.getElementById("ask-answer");
const timelineEl = document.getElementById("timeline");

const REDUCE = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const MIN_STAGE_MS = REDUCE ? 0 : 520;
const GAUGE_C = 2 * Math.PI * 52;

let lastReport = null;
let activeFilter = "all";
let fileNames = { settlement: "", ledger: "" };
let runStartedAt = 0;
let metricToken = 0;

const LABEL_COPY = {
  short_paid: "Short paid",
  amount_mismatch: "Amount mismatch",
  fee_mismatch: "Fee mismatch",
  currency: "Currency",
  date_mismatch: "Date mismatch",
  duplicate: "Duplicate",
  missing_from_ledger: "Missing from ledger",
  missing_from_settlement: "Missing from settlement",
};

function query() {
  const params = new URLSearchParams();
  params.set("date_tolerance_days", dateTol.value || "2");
  params.set("amount_tolerance", amountTol.value || "0.01");
  return params.toString();
}

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function looksLikeTrace(text) {
  return /traceback \(most recent call last\)/i.test(text) || /file "\/.+", line \d+/i.test(text);
}

function errorMessage(payload, fallback) {
  const detail = payload && payload.detail;
  let message = fallback || "Reconcile failed.";
  if (typeof detail === "string") message = detail;
  else if (Array.isArray(detail) && detail[0] && typeof detail[0].msg === "string") {
    message = detail[0].msg;
  }
  if (looksLikeTrace(message)) {
    return "Something went wrong while reading the files. Try the demo, or check that both CSVs have an amount column.";
  }
  return message;
}

function bindDrop(labelEl, input) {
  const drop = labelEl.closest(".drop");
  ["dragenter", "dragover"].forEach((eventName) => {
    drop.addEventListener(eventName, (event) => {
      event.preventDefault();
      drop.classList.add("drag");
    });
  });
  ["dragleave", "drop"].forEach((eventName) => {
    drop.addEventListener(eventName, (event) => {
      event.preventDefault();
      drop.classList.remove("drag");
    });
  });
  drop.addEventListener("drop", (event) => {
    const file = event.dataTransfer.files[0];
    if (!file) return;
    const transfer = new DataTransfer();
    transfer.items.add(file);
    input.files = transfer.files;
    input.dispatchEvent(new Event("change"));
  });
  input.addEventListener("change", () => {
    if (input.files[0]) {
      labelEl.textContent = input.files[0].name;
      drop.classList.add("has-file");
    } else {
      drop.classList.remove("has-file");
    }
  });
}

bindDrop(settlementLabel, settlementInput);
bindDrop(ledgerLabel, ledgerInput);

function txnId(txn) {
  if (!txn) return "No row";
  return txn.transaction_id || `row ${txn.row_number}`;
}

function txnMeta(txn) {
  if (!txn) return "Not present on this side";
  const bits = [txn.date, txn.currency, txn.description].filter(Boolean);
  return bits.join(" · ") || "No date or description";
}

function amount(txn, diffs, side) {
  if (diffs && diffs[`${side}_gross`] != null) return diffs[`${side}_gross`];
  if (txn && txn.gross != null) return txn.gross;
  if (diffs && diffs[`${side}_net`] != null) return diffs[`${side}_net`];
  if (txn && txn.net != null) return txn.net;
  return "n/a";
}

function badge(label) {
  const text = LABEL_COPY[label] || label;
  return `<span class="badge ${escapeHtml(label)}">${escapeHtml(text)}</span>`;
}

function setBusy(busy) {
  runBtn.disabled = busy;
  demoBtn.disabled = busy;
}

function syncTimelineProgress() {
  if (!timelineEl) return;
  const items = [...timelineEl.querySelectorAll("[data-step]")];
  const first = items[0]?.querySelector(".step-marker");
  let target = null;
  items.forEach((el) => {
    if (el.dataset.state === "done" || el.dataset.state === "running" || el.dataset.state === "error") {
      target = el.querySelector(".step-marker");
    }
  });
  if (!first || !target) {
    timelineEl.style.setProperty("--progress-h", "0px");
    return;
  }
  const listRect = timelineEl.getBoundingClientRect();
  const a = first.getBoundingClientRect();
  const b = target.getBoundingClientRect();
  const top = a.top + a.height / 2 - listRect.top;
  const height = b.top + b.height / 2 - listRect.top - top;
  timelineEl.style.setProperty("--progress-t", `${top}px`);
  timelineEl.style.setProperty("--progress-h", `${Math.max(0, height)}px`);
}

function resetTimeline() {
  document.querySelectorAll("#timeline [data-step]").forEach((el) => {
    el.dataset.state = "pending";
    el.classList.remove("is-thinking");
    const detail = el.querySelector("[data-detail]");
    if (detail) detail.textContent = "Waiting";
  });
  if (timelineEl) {
    timelineEl.style.setProperty("--progress-h", "0px");
  }
}

function updateStep(id, status, detailText) {
  const el = document.querySelector(`#timeline [data-step="${id}"]`);
  if (!el) return;
  el.dataset.state = status;
  el.classList.toggle("is-thinking", id === "explain" && status === "running");
  const detail = el.querySelector("[data-detail]");
  if (detail && detailText) detail.textContent = detailText;
  syncTimelineProgress();
}

async function tickMatched(data) {
  const el = document.querySelector('#timeline [data-step="match"] [data-detail]');
  if (!el) return;
  const to = Number(data.matched) || 0;
  if (REDUCE || to === 0) {
    el.textContent = `${to} clean matches`;
    return;
  }
  const duration = 520;
  const start = performance.now();
  await new Promise((resolve) => {
    function frame(now) {
      const t = Math.min(1, (now - start) / duration);
      const eased = 1 - (1 - t) ** 3;
      el.textContent = `${Math.round(eased * to)} clean matches`;
      if (t < 1) requestAnimationFrame(frame);
      else resolve();
    }
    requestAnimationFrame(frame);
  });
}

function stageDetail(id, data) {
  if (id === "read") {
    if (data.status === "running") return "Parsing both CSVs.";
    if (data.settlement_rows != null) {
      return `${data.settlement_rows} settlement rows · ${data.ledger_rows} ledger rows`;
    }
  }
  if (id === "match") {
    if (data.status === "running") return "Pairing by transaction id, then amount and date.";
    if (data.matched != null) {
      return `${data.matched} clean matches`;
    }
  }
  if (id === "analyze") {
    if (data.status === "running") return "Categorizing gaps.";
    if (data.discrepancies != null) {
      return `${data.discrepancies} issues held for review`;
    }
  }
  if (id === "explain") {
    if (data.status === "running") {
      return data.llm_configured
        ? "Waiting on the model layer. Matcher results are already fixed."
        : "Writing rule-based explanations.";
    }
    if (data.fallback) return "Model unavailable. Rule-based sentences kept.";
    if (data.llm_used) return `Model explanations${data.llm_model ? ` · ${data.llm_model}` : ""}`;
    return `Rule-based explanations${data.count != null ? ` · ${data.count} issues` : ""}`;
  }
  return "";
}

class StagePlayer {
  constructor() {
    this.minMs = MIN_STAGE_MS;
    this.lastAt = 0;
    this.chain = Promise.resolve();
  }

  play(id, status, data) {
    this.chain = this.chain.then(async () => {
      const wait = Math.max(0, this.minMs - (Date.now() - this.lastAt));
      if (wait) await sleep(wait);
      updateStep(id, status, stageDetail(id, data || {}));
      if (id === "match" && status === "done" && data && data.matched != null) {
        await tickMatched(data);
      }
      this.lastAt = Date.now();
    });
    return this.chain;
  }

  fail() {
    this.chain = this.chain.then(() => {
      const running = document.querySelector('#timeline [data-state="running"]');
      if (running) running.dataset.state = "error";
      syncTimelineProgress();
    });
    return this.chain;
  }

  finish() {
    return this.chain;
  }
}

function showAgent() {
  agentEl.hidden = false;
  results.hidden = true;
  results.classList.remove("is-in");
  failureEl.hidden = true;
  layout.classList.remove("split");
  document.body.classList.add("is-working");
  liveDot.className = "live-dot on";
  agentKicker.textContent = "Live";
  agentTitle.textContent = "Working through the files";
  resetTimeline();
  requestAnimationFrame(syncTimelineProgress);
}

function markAgentDone(ok) {
  liveDot.className = ok ? "live-dot done" : "live-dot err";
  agentKicker.textContent = ok ? "Finished" : "Stopped";
  const elapsed = runStartedAt ? ((Date.now() - runStartedAt) / 1000).toFixed(1) : "";
  agentTitle.textContent = ok
    ? elapsed
      ? `Finished in ${elapsed}s`
      : "Run complete"
    : "Could not finish this run";
  syncTimelineProgress();
}

function showFailure(message) {
  results.hidden = true;
  results.classList.remove("is-in");
  failureEl.hidden = false;
  failureText.textContent = message;
  layout.classList.remove("split");
}

function matchRate(summary) {
  if (summary.match_rate != null && summary.match_rate !== "") return Number(summary.match_rate);
  const total = (summary.matched || 0) + (summary.discrepancies || 0);
  if (!total) return 0;
  return Math.round((summary.matched / total) * 1000) / 10;
}

function setGauge(percent, animate) {
  const p = Math.max(0, Math.min(100, percent)) / 100;
  gaugeArc.style.strokeDasharray = String(GAUGE_C);
  if (!animate) {
    gaugeArc.style.transition = "none";
  } else {
    gaugeArc.style.transition = REDUCE ? "none" : "stroke-dashoffset 900ms cubic-bezier(0.22, 1, 0.36, 1)";
  }
  gaugeArc.style.strokeDashoffset = String(GAUGE_C * (1 - p));
}

function animateNumber(el, to, { decimals = 1, suffix = "%", duration = 900 } = {}) {
  const token = ++metricToken;
  const endText = `${to.toFixed(decimals)}${suffix}`;
  if (REDUCE) {
    el.textContent = endText;
    return;
  }
  const start = performance.now();
  function frame(now) {
    if (token !== metricToken) return;
    const t = Math.min(1, (now - start) / duration);
    const eased = 1 - (1 - t) ** 3;
    el.textContent = `${(eased * to).toFixed(decimals)}${suffix}`;
    if (t < 1) requestAnimationFrame(frame);
    else el.textContent = endText;
  }
  requestAnimationFrame(frame);
}

function renderStats(report) {
  const s = report.summary;
  const net = s.net_difference != null ? s.net_difference : "n/a";
  const netClass = String(net).startsWith("-") ? "issues" : "";
  statsEl.innerHTML = `
    <div class="stat">
      <b>${escapeHtml(s.matched)}</b>
      <span>Matched pairs</span>
    </div>
    <div class="stat">
      <b>${escapeHtml(s.unmatched)}</b>
      <span>Unmatched (${escapeHtml(s.unmatched_settlement)} settlement, ${escapeHtml(s.unmatched_ledger)} ledger)</span>
    </div>
    <div class="stat issues">
      <b>${escapeHtml(s.discrepancies)}</b>
      <span>Discrepancies</span>
    </div>
    <div class="stat ${netClass}">
      <b>${escapeHtml(net)}</b>
      <span>Net difference</span>
    </div>
  `;
}

function uniqueLabels(items) {
  const counts = {};
  for (const item of items) {
    counts[item.label] = (counts[item.label] || 0) + 1;
  }
  return counts;
}

function renderFilters(report) {
  const counts = uniqueLabels(report.discrepancies);
  const keys = ["all", ...Object.keys(LABEL_COPY).filter((key) => counts[key])];
  filtersEl.innerHTML = keys
    .map((key) => {
      const label =
        key === "all"
          ? `All (${report.discrepancies.length})`
          : `${LABEL_COPY[key]} (${counts[key]})`;
      const cls = key === activeFilter ? "chip active" : "chip";
      return `<button type="button" class="${cls}" data-filter="${escapeHtml(key)}" aria-pressed="${
        key === activeFilter ? "true" : "false"
      }">${escapeHtml(label)}</button>`;
    })
    .join("");
}

function renderDiscrepancies(report) {
  if (!report.discrepancies.length && activeFilter === "all") {
    discList.innerHTML =
      '<p class="empty">All rows matched within tolerance. Nothing held for review.</p>';
    emptyFilter.hidden = true;
    return;
  }
  const rows = report.discrepancies.filter(
    (item) => activeFilter === "all" || item.label === activeFilter
  );
  discList.innerHTML = rows
    .map((item) => {
      const source = item.explanation_source === "llm" ? "Model explanation" : "Rule-based explanation";
      const sAmt = amount(item.settlement, item.differences, "settlement");
      const lAmt = amount(item.ledger, item.differences, "ledger");
      return `<article class="issue">
        <div class="issue-head">
          ${badge(item.label)}
          <span class="review">Needs review</span>
        </div>
        <div class="sides">
          <div>
            <div class="side-kicker">Settlement</div>
            <div class="mono">${escapeHtml(txnId(item.settlement))}</div>
            <div class="muted">${escapeHtml(txnMeta(item.settlement))}</div>
            <div class="side-amt">${escapeHtml(sAmt)}</div>
          </div>
          <div>
            <div class="side-kicker">Ledger</div>
            <div class="mono">${escapeHtml(txnId(item.ledger))}</div>
            <div class="muted">${escapeHtml(txnMeta(item.ledger))}</div>
            <div class="side-amt">${escapeHtml(lAmt)}</div>
          </div>
        </div>
        <p class="explain">${escapeHtml(item.explanation)}</p>
        <div class="explain-src">${escapeHtml(source)}</div>
      </article>`;
    })
    .join("");
  emptyFilter.hidden = rows.length > 0;
}

function renderMatched(report) {
  matchedSummary.textContent = `Matched pairs (${report.matched.length})`;
  matchedBody.innerHTML = report.matched
    .map((pair) => {
      const method = pair.match_method === "transaction_id" ? "Transaction id" : "Amount and date";
      return `<tr>
        <td>${escapeHtml(method)}</td>
        <td>
          <div class="mono">${escapeHtml(txnId(pair.settlement))}</div>
          <div class="muted">${escapeHtml(txnMeta(pair.settlement))}</div>
        </td>
        <td>
          <div class="mono">${escapeHtml(txnId(pair.ledger))}</div>
          <div class="muted">${escapeHtml(txnMeta(pair.ledger))}</div>
        </td>
        <td class="num">${escapeHtml(amount(pair.settlement, pair.differences, "settlement"))}</td>
        <td>${escapeHtml(pair.settlement.date || "n/a")}</td>
      </tr>`;
    })
    .join("");
}

function formatAuditTime(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleTimeString(undefined, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

function renderAudit(report) {
  const events = report.audit_trail || [];
  auditSummary.textContent = `Audit trail (${events.length})`;
  auditList.innerHTML = events
    .map((event) => {
      return `<li>
        <span class="audit-time">${escapeHtml(formatAuditTime(event.timestamp))}</span>
        <span class="audit-stage">${escapeHtml(event.stage)}</span>
        <span>${escapeHtml(event.action)}</span>
      </li>`;
    })
    .join("");
}

function showReport(report) {
  lastReport = report;
  failureEl.hidden = true;
  results.hidden = false;
  results.classList.remove("is-in");
  layout.classList.add("split");
  const rate = matchRate(report.summary);
  setGauge(0, false);
  matchRateEl.textContent = "0.0%";
  const total = (report.summary.matched || 0) + (report.summary.discrepancies || 0);
  matchCaption.textContent = `${report.summary.matched} of ${total} items matched cleanly`;
  const sName = fileNames.settlement || "settlement.csv";
  const lName = fileNames.ledger || "ledger.csv";
  heroFiles.textContent = `${sName} · ${lName}`;
  if (report.llm_model && !report.llm_used) {
    llmBanner.hidden = false;
    llmBanner.textContent =
      "The model layer did not return explanations. Labels, amounts, and pairings still come from the matcher. Rule-based sentences are shown instead.";
  } else {
    llmBanner.hidden = true;
  }
  if (report.parse_warnings && report.parse_warnings.length) {
    warningsBanner.hidden = false;
    warningsBanner.textContent = report.parse_warnings.join(" ");
  } else {
    warningsBanner.hidden = true;
  }
  renderStats(report);
  renderFilters(report);
  renderDiscrepancies(report);
  renderMatched(report);
  renderAudit(report);
  askAnswer.hidden = true;
  askAnswer.textContent = "";
  askInput.value = "";
  requestAnimationFrame(() => {
    requestAnimationFrame(() => {
      results.classList.add("is-in");
      setGauge(rate, true);
      animateNumber(matchRateEl, Number.isFinite(rate) ? rate : 0);
      syncTimelineProgress();
    });
  });
}

function parseSseBlock(raw) {
  let event = "message";
  const dataLines = [];
  for (const line of raw.split("\n")) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).trimStart());
  }
  if (!dataLines.length) return null;
  try {
    return { event, data: JSON.parse(dataLines.join("\n")) };
  } catch {
    return { event, data: { detail: "Could not read a progress event." } };
  }
}

async function* readSSE(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let idx;
    while ((idx = buf.indexOf("\n\n")) >= 0) {
      const raw = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      const parsed = parseSseBlock(raw);
      if (parsed) yield parsed;
    }
  }
  if (buf.trim()) {
    const parsed = parseSseBlock(buf);
    if (parsed) yield parsed;
  }
}

function isEventStream(response) {
  const type = response.headers.get("content-type") || "";
  return type.includes("text/event-stream");
}

async function consumeStream(response, player) {
  let report = null;
  let error = null;
  for await (const { event, data } of readSSE(response)) {
    if (event === "stage") {
      player.play(data.id, data.status, data);
    } else if (event === "report") {
      report = data;
    } else if (event === "error") {
      error = data;
      player.fail();
    }
  }
  await player.finish();
  return { report, error };
}

async function animateFromReport(report, player) {
  const s = report.summary || {};
  await player.play("read", "running", {});
  await player.play("read", "done", {
    settlement_rows: s.settlement_rows,
    ledger_rows: s.ledger_rows,
  });
  await player.play("match", "running", {});
  await player.play("match", "done", { matched: s.matched });
  await player.play("analyze", "running", {});
  const labels = uniqueLabels(report.discrepancies || []);
  await player.play("analyze", "done", { discrepancies: s.discrepancies, labels });
  await player.play("explain", "running", { llm_configured: Boolean(report.llm_model) });
  await player.play("explain", "done", {
    llm_used: report.llm_used,
    llm_model: report.llm_model,
    llm_configured: Boolean(report.llm_model),
    count: (report.discrepancies || []).length,
    fallback: Boolean(report.llm_model && !report.llm_used && (report.discrepancies || []).length),
  });
}

async function runJob(url, options) {
  setBusy(true);
  runStartedAt = Date.now();
  showAgent();
  const player = new StagePlayer();
  updateStep("read", "running", "Parsing both CSVs.");
  player.lastAt = Date.now();
  try {
    const response = await fetch(url, options);
    if (isEventStream(response)) {
      const { report, error } = await consumeStream(response, player);
      if (error) {
        markAgentDone(false);
        showFailure(
          error.detail || "Reconcile failed. Check that both files are CSVs with an amount column."
        );
        return;
      }
      if (!report) {
        markAgentDone(false);
        showFailure("No report came back from this run.");
        return;
      }
      await sleep(REDUCE ? 0 : 220);
      markAgentDone(true);
      activeFilter = "all";
      showReport(report);
      return;
    }
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      await player.fail();
      markAgentDone(false);
      showFailure(errorMessage(payload));
      return;
    }
    await animateFromReport(payload, player);
    markAgentDone(true);
    activeFilter = "all";
    showReport(payload);
  } catch (error) {
    await player.fail();
    markAgentDone(false);
    showFailure(error.message || "Could not reach the server. Check that the app is running.");
  } finally {
    setBusy(false);
  }
}

async function runReconcile(event) {
  event.preventDefault();
  if (!settlementInput.files[0] || !ledgerInput.files[0]) {
    document.body.classList.remove("is-working");
    agentEl.hidden = true;
    results.hidden = true;
    showFailure("Add both a settlement file and a ledger file, or run the demo.");
    return;
  }
  fileNames = {
    settlement: settlementInput.files[0].name,
    ledger: ledgerInput.files[0].name,
  };
  const data = new FormData();
  data.append("settlement", settlementInput.files[0]);
  data.append("ledger", ledgerInput.files[0]);
  await runJob(`/reconcile/stream?${query()}`, { method: "POST", body: data });
}

async function loadSample(name) {
  const response = await fetch(`/samples/${name}`);
  if (!response.ok) throw new Error(`Could not load ${name}.`);
  const blob = await response.blob();
  return new File([blob], name, { type: "text/csv" });
}

function assignFile(input, labelEl, file) {
  const transfer = new DataTransfer();
  transfer.items.add(file);
  input.files = transfer.files;
  labelEl.textContent = file.name;
  input.closest(".drop").classList.add("has-file");
}

async function runDemo() {
  const [settlementFile, ledgerFile] = await Promise.all([
    loadSample("settlement.csv"),
    loadSample("ledger.csv"),
  ]);
  assignFile(settlementInput, settlementLabel, settlementFile);
  assignFile(ledgerInput, ledgerLabel, ledgerFile);
  fileNames = { settlement: "settlement.csv", ledger: "ledger.csv" };
  await runJob(`/demo/stream?${query()}`);
}

filtersEl.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-filter]");
  if (!button || !lastReport) return;
  activeFilter = button.getAttribute("data-filter");
  renderFilters(lastReport);
  renderDiscrepancies(lastReport);
});

downloadBtn.addEventListener("click", () => {
  if (!lastReport) return;
  const blob = new Blob([JSON.stringify(lastReport, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "reconcile-report.json";
  link.click();
  URL.revokeObjectURL(url);
});

form.addEventListener("submit", runReconcile);
demoBtn.addEventListener("click", runDemo);

askForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!lastReport) return;
  const question = askInput.value.trim();
  if (!question) {
    askAnswer.hidden = false;
    askAnswer.textContent = "Type a question about this run, for example a transaction id.";
    return;
  }
  askBtn.disabled = true;
  askAnswer.hidden = false;
  askAnswer.textContent = "Looking at this report…";
  try {
    const response = await fetch("/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question,
        summary: lastReport.summary,
        discrepancies: lastReport.discrepancies,
      }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      askAnswer.textContent = errorMessage(payload, "Could not answer that question.");
      return;
    }
    const source = payload.llm_used ? "Model answer" : "From this report";
    askAnswer.textContent = `${payload.answer} (${source})`;
  } catch {
    askAnswer.textContent = "Could not reach the server for a follow-up.";
  } finally {
    askBtn.disabled = false;
  }
});

async function loadHealth() {
  try {
    const response = await fetch("/health");
    const payload = await response.json();
    if (payload.llm_configured) {
      llmPill.textContent = `Model explanations · ${payload.llm_model}`;
      llmPill.classList.add("llm");
    } else {
      llmPill.textContent = "Rule-based explanations";
    }
  } catch {
    llmPill.textContent = "Rule-based explanations";
  }
}

window.addEventListener("resize", syncTimelineProgress);
if (typeof ResizeObserver !== "undefined" && timelineEl) {
  new ResizeObserver(() => syncTimelineProgress()).observe(timelineEl);
}

setGauge(0, false);
loadHealth();
