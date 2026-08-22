const form = document.getElementById("recon-form");
const settlementInput = document.getElementById("settlement-input");
const ledgerInput = document.getElementById("ledger-input");
const settlementLabel = document.getElementById("settlement-label");
const ledgerLabel = document.getElementById("ledger-label");
const runBtn = document.getElementById("run-btn");
const demoBtn = document.getElementById("demo-btn");
const downloadBtn = document.getElementById("download-btn");
const statusEl = document.getElementById("status");
const results = document.getElementById("results");
const summaryEl = document.getElementById("summary");
const filtersEl = document.getElementById("filters");
const discBody = document.querySelector("#disc-table tbody");
const matchedBody = document.querySelector("#matched-table tbody");
const matchedSummary = document.getElementById("matched-summary");
const emptyFilter = document.getElementById("empty-filter");
const llmPill = document.getElementById("llm-pill");
const dateTol = document.getElementById("date-tol");
const amountTol = document.getElementById("amount-tol");

let lastReport = null;
let activeFilter = "all";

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

function setStatus(message, kind) {
  if (!message) {
    statusEl.hidden = true;
    statusEl.textContent = "";
    statusEl.className = "status";
    return;
  }
  statusEl.hidden = false;
  statusEl.textContent = message;
  statusEl.className = `status ${kind || ""}`.trim();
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
  if (!txn) return "n/a";
  return txn.transaction_id || `row ${txn.row_number}`;
}

function txnMeta(txn) {
  if (!txn) return "";
  const bits = [txn.date, txn.currency, txn.description].filter(Boolean);
  return bits.join(" · ");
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
  return `<span class="badge ${label}">${text}</span>`;
}

function renderSummary(report) {
  const s = report.summary;
  summaryEl.innerHTML = `
    <div class="stat">
      <b>${s.matched}</b>
      <span>Matched pairs</span>
    </div>
    <div class="stat">
      <b>${s.unmatched}</b>
      <span>Unmatched (${s.unmatched_settlement} settlement, ${s.unmatched_ledger} ledger)</span>
    </div>
    <div class="stat issues">
      <b>${s.discrepancies}</b>
      <span>Discrepancies to review</span>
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
      const label = key === "all" ? `All (${report.discrepancies.length})` : `${LABEL_COPY[key]} (${counts[key]})`;
      const pressed = key === activeFilter ? "true" : "false";
      const cls = key === activeFilter ? "chip active" : "chip";
      return `<button type="button" class="${cls}" data-filter="${key}" aria-pressed="${pressed}">${label}</button>`;
    })
    .join("");
}

function renderDiscrepancies(report) {
  const rows = report.discrepancies.filter((item) => activeFilter === "all" || item.label === activeFilter);
  discBody.innerHTML = rows
    .map((item) => {
      const source = item.explanation_source === "llm" ? "Model explanation" : "Rule-based explanation";
      return `<tr>
        <td>${badge(item.label)}</td>
        <td>
          <div class="mono">${txnId(item.settlement)}</div>
          <div class="muted">${txnMeta(item.settlement)}</div>
        </td>
        <td>
          <div class="mono">${txnId(item.ledger)}</div>
          <div class="muted">${txnMeta(item.ledger)}</div>
        </td>
        <td class="num">${amount(item.settlement, item.differences, "settlement")}</td>
        <td class="num">${amount(item.ledger, item.differences, "ledger")}</td>
        <td>
          ${item.explanation}
          <div class="explain-src">${source}</div>
        </td>
      </tr>`;
    })
    .join("");
  emptyFilter.hidden = rows.length > 0;
  document.getElementById("disc-table").hidden = rows.length === 0;
}

function renderMatched(report) {
  matchedSummary.textContent = `Matched pairs (${report.matched.length})`;
  matchedBody.innerHTML = report.matched
    .map((pair) => {
      const method = pair.match_method === "transaction_id" ? "Transaction id" : "Amount and date";
      return `<tr>
        <td>${method}</td>
        <td>
          <div class="mono">${txnId(pair.settlement)}</div>
          <div class="muted">${txnMeta(pair.settlement)}</div>
        </td>
        <td>
          <div class="mono">${txnId(pair.ledger)}</div>
          <div class="muted">${txnMeta(pair.ledger)}</div>
        </td>
        <td class="num">${amount(pair.settlement, pair.differences, "settlement")}</td>
        <td>${pair.settlement.date || "n/a"}</td>
      </tr>`;
    })
    .join("");
}

function showReport(report) {
  lastReport = report;
  results.hidden = false;
  renderSummary(report);
  renderFilters(report);
  renderDiscrepancies(report);
  renderMatched(report);
  results.scrollIntoView({ behavior: "smooth", block: "start" });
}

async function runReconcile(event) {
  event.preventDefault();
  if (!settlementInput.files[0] || !ledgerInput.files[0]) {
    setStatus("Add both a settlement file and a ledger file, or try the demo.", "error");
    return;
  }
  const data = new FormData();
  data.append("settlement", settlementInput.files[0]);
  data.append("ledger", ledgerInput.files[0]);
  await fetchReport(`/reconcile?${query()}`, {
    method: "POST",
    body: data,
  });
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
  await fetchReport(`/demo?${query()}`);
}

async function fetchReport(url, options) {
  runBtn.disabled = true;
  demoBtn.disabled = true;
  setStatus("Matching files…", "busy");
  try {
    const response = await fetch(url, options);
    const payload = await response.json();
    if (!response.ok) {
      const detail = payload.detail;
      const message = typeof detail === "string" ? detail : "Reconcile failed.";
      throw new Error(message);
    }
    setStatus("");
    activeFilter = "all";
    showReport(payload);
  } catch (error) {
    setStatus(error.message || "Reconcile failed.", "error");
  } finally {
    runBtn.disabled = false;
    demoBtn.disabled = false;
  }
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

loadHealth();
