"use strict";

const root = document.querySelector("#poly-monitor");
const get = (key) => root.querySelector("[data-" + key + "]");
const pages = [...root.querySelectorAll("[data-page]")];
const tabs = [...root.querySelectorAll("[data-screen]")];
const titles = {
  live: "Live strategy performance", orders: "Orders & fills", discovery: "Discovery",
  backtests: "Backtests", trials: "Trials",
};
const statusLabels = {
  unconfigured: "Feed not connected", unavailable: "Unavailable", waiting: "Awaiting data",
  running: "Running", halted: "Halted", stale: "Stale", reconciling: "Reconciling", eligible: "Eligible",
  failed: "Failed", incomplete: "Incomplete", pending: "Pending", submitted: "Submitted",
  empty: "Unfilled", settled: "Settled",
};
const usd = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD"});
const axisUsd = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD", maximumFractionDigits: 0});
const localTime = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Shanghai", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false,
});
const axisTime = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Shanghai", hour: "2-digit", minute: "2-digit", hour12: false,
});
const money = (value) => Number.isFinite(value) ? usd.format(value) : "—";
const signed = (value) => Number.isFinite(value) ? (value > 0 ? "+" : "") + money(value) : "—";
const stamp = (value) => Number.isFinite(value) ? localTime.format(value * 1000) : "—";
const text = (key, value) => { get(key).textContent = value; };

function element(tag, value) {
  const node = document.createElement(tag);
  if (value != null) node.textContent = value;
  return node;
}

function status(value, label) {
  const node = element("span", label ?? statusLabels[value] ?? value ?? "—");
  node.className = "status";
  if (["running", "eligible", "settled"].includes(value)) node.classList.add("ready");
  if (["stale", "halted", "reconciling", "unavailable", "blocked", "failed"].includes(value)) {
    node.classList.add("waiting");
  }
  return node;
}

function setStatus(key, value, label) {
  const target = get(key);
  const updated = status(value, label);
  target.className = updated.className;
  target.textContent = updated.textContent;
}

function table(key, headers, rows, empty) {
  const target = get(key);
  const grid = element("table");
  const head = grid.createTHead().insertRow();
  for (const label of headers) {
    const column = element("th", label);
    column.scope = "col";
    head.append(column);
  }
  const body = grid.createTBody();
  for (const row of rows) {
    const tr = body.insertRow();
    for (const value of row) {
      const cell = tr.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? "—";
    }
  }
  if (!rows.length) {
    const cell = body.insertRow().insertCell();
    cell.colSpan = headers.length;
    cell.className = "table-empty";
    cell.textContent = empty;
  }
  target.replaceChildren(grid);
}

const chartRows = new Map();
const svgNamespace = "http://www.w3.org/2000/svg";
function drawChart(svg, samples) {
  if (svg.hidden || !svg.clientWidth || !samples.length) return;
  const w = svg.clientWidth;
  const h = svg.clientHeight;
  const left = w < 350 ? 55 : 70;
  const right = w - 12;
  const top = 15;
  const bottom = h - 25;
  const timestamps = samples.map((sample) => sample.ts);
  const span = Math.max(1, timestamps.at(-1) - timestamps[0]);
  const values = samples.map((sample) => sample.equity);
  const minimum = Math.min(...values);
  const maximum = Math.max(...values);
  const pad = Math.max(0.5, (maximum - minimum) * 0.08);
  const low = minimum - pad;
  const high = maximum + pad;
  const x = (value) => left + (value - timestamps[0]) / span * (right - left);
  const y = (value) => bottom - (value - low) / (high - low) * (bottom - top);
  svg.setAttribute("viewBox", "0 0 " + w + " " + h);
  svg.setAttribute("aria-label", "Equity in USD from " + stamp(timestamps[0]) + " to " + stamp(timestamps.at(-1)) +
                   ". Latest equity " + money(values.at(-1)) + ".");
  svg.replaceChildren();
  function mark(type, attributes, label) {
    const node = document.createElementNS(svgNamespace, type);
    for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
    if (label) node.textContent = label;
    svg.append(node);
  }
  for (let i = 0; i < 4; i++) {
    const value = low + (high - low) * i / 3;
    mark("line", {x1: left, y1: y(value), x2: right, y2: y(value), class: "grid"});
    mark("text", {x: left - 7, y: y(value) + 4, "text-anchor": "end"}, axisUsd.format(value));
  }
  mark("polyline", {points: samples.map((s) => x(s.ts) + "," + y(s.equity)).join(" "), class: "track"});
  mark("circle", {cx: x(timestamps.at(-1)), cy: y(values.at(-1)), r: 4, class: "dot"});
  mark("text", {x: left, y: h - 5}, axisTime.format(timestamps[0] * 1000));
  if (samples.length > 1) {
    mark("text", {x: right, y: h - 5, "text-anchor": "end"}, axisTime.format(timestamps.at(-1) * 1000));
  }
}

function chart(key, rows, emptyMessage) {
  const svg = get(key + "-chart");
  const empty = get(key + "-empty");
  const valid = rows.filter((r) => Number.isFinite(r.ts) && Number.isFinite(r.equity)).sort((a, b) => a.ts - b.ts);
  svg.hidden = !valid.length;
  empty.hidden = Boolean(valid.length);
  if (emptyMessage) empty.firstElementChild.textContent = emptyMessage;
  chartRows.set(svg, valid);
  drawChart(svg, valid);
}

function renderLive(data) {
  const current = data.strategies[0];
  text("live-pnl", signed(current?.pnl));
  text("live-capital", money(current?.exposure));
  text("live-count", current ? Number(["running", "reconciling"].includes(current.status)) : "—");
  text("live-stamp", stamp(current?.latest?.ts));
  text("last-fill", stamp(current?.last_fill));
  text("live-tier", current ? "Tier " + current.tier : "—");
  setStatus("live-status", data.status);
  const worker = data.worker;
  setStatus("worker-status", worker?.fresh ? "running" : worker ? "stale" : "unconfigured",
    worker?.fresh ? stamp(worker.sent_at) : worker ? "Stale" : "Not connected");
  const check = worker?.fresh ? worker.preflight : null;
  const checks = {eligible: "Eligible", blocked: "Blocked", mismatch: "Location mismatch", unavailable: "Unavailable"};
  setStatus("worker-eligibility", check?.status === "mismatch" ? "blocked" : check?.status || "waiting",
    check ? checks[check.status] + (check.country ? " · " + check.country : "") : "Unverified");
  chart("live", data.equity, current ? "Awaiting live equity snapshots" : "Live journal feed is not connected");
  table("live-strategies", ["Strategy", "Status", "Net P&L", "Exposure", "Drawdown", "Last fill"],
    data.strategies.map((run) => [run.name, status(run.status), signed(run.pnl), money(run.exposure),
      money(run.drawdown), stamp(run.last_fill)]), "No live strategy data is connected.");
}

function renderTrials(data) {
  const selected = data.runs.find((run) => run.key === get("source").value);
  const original = data.original ?? data.runs.find((run) => run.key === "original");
  const trial = data.trial;
  const view = get("trial-view").value;
  const validBaseline = trial && Number.isFinite(trial.start_ts) && Number.isFinite(trial.baseline_equity);
  const elapsed = validBaseline ? Math.max(0, Math.min(data.now - trial.start_ts, trial.duration_s)) : null;
  const deadline = validBaseline ? trial.start_ts + trial.duration_s : null;
  const finished = deadline != null && data.now >= deadline;
  const eligible = data.evidence?.status;
  const observedVersion = original?.version;
  const comparableVersion = Boolean(trial?.version && observedVersion && observedVersion !== "unknown");
  const matchesVersion = comparableVersion && trial.version.startsWith(observedVersion);
  const versionChanged = comparableVersion && !matchesVersion;
  const observed = original?.latest?.equity;
  const inWindow = Number.isFinite(original?.latest?.ts) && original.latest.ts >= trial?.start_ts && original.latest.ts <= deadline;
  const delta = Number.isFinite(data.evidence?.net_pnl) ? data.evidence.net_pnl
    : validBaseline && matchesVersion && inWindow && Number.isFinite(observed) ? observed - trial.baseline_equity : null;
  text("trial-elapsed", elapsed == null ? "—" : Math.floor(elapsed / 3600) + " h " + Math.floor(elapsed % 3600 / 60) + " m");
  text("trial-deadline", deadline == null ? "" : "Ends " + stamp(deadline));
  text("trial-pnl", signed(delta));
  get("trial-pnl").classList.toggle("positive", delta > 0);
  get("trial-pnl").classList.toggle("negative", delta < 0);
  text("trial-baseline", validBaseline ? "From " + money(trial.baseline_equity) + " baseline" : "");
  text("trial-count", data.runs.filter((run) => ["running", "halted"].includes(run.status)).length);
  setStatus("trial-window", finished ? "eligible" : "pending", finished ? "Ended" : "In progress");
  setStatus("trial-version", versionChanged ? "blocked" : matchesVersion ? "eligible" : "pending",
    versionChanged ? "Changed" : matchesVersion ? "Matches baseline" : "Unverified");
  setStatus("trial-evidence", eligible || "pending", eligible ? undefined : "Awaiting full review");
  const venue = trial?.venue_check;
  setStatus("venue", venue || "unconfigured", venue === "blocked" ? "Last check blocked" : "Unverified");
  const blocked = versionChanged || venue === "blocked";
  setStatus("evidence-status", blocked ? "blocked" : eligible || "pending",
    versionChanged ? "Version changed" : blocked ? "Blocked" : undefined);
  text("trial-cap", trial ? money(trial.capital_limit) + " capital cap" : "");
  text("trial-loss", trial ? money(trial.loss_limit) + " loss limit" : "");

  text("trial-chart-title", view === "equity" ? "Paper equity" : "Paper activity");
  get("trial-activity").hidden = view !== "activity";
  if (view === "equity") {
    const empty = selected.feed_warning || statusLabels[selected.status] || "Awaiting paper equity data";
    chart("trial", selected.equity, empty);
  } else {
    get("trial-chart").hidden = true;
    get("trial-empty").hidden = true;
    table("paper-fills", ["Time", "Market", "Side", "Shares", "Price", "Fee"], selected.fills.slice().reverse().map(
      (r) => [stamp(r.ts), r.slug, r.side, r.shares, money(r.price), money(r.fee)]), "No recent simulated fills.");
    table("paper-positions", ["Market", "Shares (YES terms)", "Midpoint"], selected.positions.map(
      (r) => [r.question || r.slug, Number(r.pos).toFixed(2), money(r.last_mid)]), "No open paper positions.");
  }
  table("paper-services", ["Service", "Strategy", "Status", "Equity", "Last poll", "Build"],
    data.runs.map((run) => [run.service, run.run, status(run.status), money(run.latest?.equity),
      stamp(run.latest?.ts), run.version || "—"]), "No paper runs found.");
}

function renderOrders(data) {
  table("order-list", ["Time", "Market", "Side", "Status", "Price", "Shares"],
    data.orders.map((row) => [stamp(row.ts), row.market, row.side, status(row.status), money(row.price), row.shares]),
    "No live order activity is available.");
}

function renderDiscovery(data) {
  const scan = data.scan;
  const timestamp = scan?.ts ? Date.parse(scan.ts) / 1000 : null;
  text("scan-time", scan ? "Last scan " + stamp(timestamp) + " · " + scan.candidates + " candidates checked" : "Awaiting scan output");
  table("candidate-list", ["Market", "Strategy", "Estimated profit", "Complete sets"],
    (scan?.opportunities ?? []).map((row) => [row.title || row.slug, row.kind, money(row.profit), row.sets]),
    "No candidates available.");
  table("maker-list", ["Market", "Spread", "24 h volume"],
    (scan?.maker_watchlist ?? []).map((row) => [row.question || row.slug, money(row.spread), money(row.volume24hr)]),
    "No watchlist available.");
}

function renderBacktests(data) {
  table("replay-list", ["Replay", "Method", "Result rows", "Simulated fills", "Updated"],
    data.results.map((row) => [row.name, row.kind, row.rows, row.fills, stamp(row.updated)]), "Awaiting historical replay exports.");
}

const renderers = {live: renderLive, trials: renderTrials, orders: renderOrders, discovery: renderDiscovery, backtests: renderBacktests};
let current = "live";
let request;
async function refresh(page) {
  if (request) request.abort();
  const active = new AbortController();
  request = active;
  const query = page === "trials" ? "?" + new URLSearchParams({
    source: get("source").value, run: get("run").value, view: get("trial-view").value,
  }) : "";
  try {
    const response = await fetch("/api/" + page + query, {signal: active.signal});
    if (!response.ok) throw new Error("Portal API unavailable");
    const data = await response.json();
    if (active.signal.aborted) return;
    renderers[page](data);
    text("message", page === "trials" && data.runs.some((run) => run.feed_warning)
      ? "Some paper data could not be refreshed." : "");
  } catch (error) {
    if (!active.signal.aborted) text("message", "Data refresh failed. Previously loaded data may be stale.");
  }
}

function navigate(page) {
  current = Object.hasOwn(renderers, page) ? page : "live";
  document.querySelector("#screen-title").textContent = titles[current];
  for (const section of pages) section.hidden = section.dataset.page !== current;
  for (const button of tabs) {
    if (button.dataset.screen === current) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  text("message", "Loading…");
  refresh(current);
}

for (const tab of tabs) {
  tab.addEventListener("click", () => { location.hash = tab.dataset.screen; });
}
for (const key of ["source", "run", "trial-view"]) {
  get(key).addEventListener("change", () => refresh("trials"));
}
const observer = new ResizeObserver((entries) => {
  for (const {target} of entries) drawChart(target, chartRows.get(target) ?? []);
});
for (const svg of [get("live-chart"), get("trial-chart")]) observer.observe(svg);
window.addEventListener("hashchange", () => navigate(location.hash.slice(1)));
navigate(location.hash.slice(1));
setInterval(() => { if (!document.hidden) refresh(current); }, 30_000);
