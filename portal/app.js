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
  empty: "Unfilled", settled: "Settled", paused: "Paused", stopped: "Stopped",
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
  if (["stale", "halted", "reconciling", "unavailable", "blocked", "failed", "paused", "stopped"].includes(value)) {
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
  if (svg.hasAttribute("hidden") || !svg.clientWidth || !samples.length) return;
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
  svg.toggleAttribute("hidden", !valid.length);  // SVG elements have no hidden property
  empty.hidden = Boolean(valid.length);
  if (emptyMessage) empty.firstElementChild.textContent = emptyMessage;
  chartRows.set(svg, valid);
  drawChart(svg, valid);
}

// The live dashboard: every live strategy's book, one strategy or all together, over a chosen range.
const ranges = {"1h": "1H", "24h": "24H", "7d": "7D", "30d": "30D", all: "All"};
function remembered(key, fallback, allowed) {
  try {
    const value = localStorage.getItem(key);
    return value != null && (!allowed || allowed(value)) ? value : fallback;
  } catch (error) {
    return fallback;
  }
}
function remember(key, value) {
  try { localStorage.setItem(key, value); } catch (error) { /* storage unavailable: the choice lasts this visit */ }
}
let liveRange = remembered("live.range", "24h", (value) => Object.hasOwn(ranges, value));
let liveScope = remembered("live.scope", "all");
let liveData = null;
let liveChart = null;
const percent = new Intl.NumberFormat("en-US", {style: "percent", minimumFractionDigits: 1, maximumFractionDigits: 1,
                                                 signDisplay: "exceptZero"});
const dayTime = new Intl.DateTimeFormat("en-GB", {timeZone: "Asia/Shanghai", day: "2-digit", month: "short"});

function tone(node, value) {
  node.classList.toggle("positive", value > 0);
  node.classList.toggle("negative", value < 0);
  return node;
}
const toned = (value, format = signed) => tone(element("span", format(value)), value);
const funded = (book) => Number.isFinite(book.funding) ? book.funding
  : Number.isFinite(book.latest?.equity) && Number.isFinite(book.pnl) ? book.latest.equity - book.pnl : null;
const ratio = (part, whole) => Number.isFinite(part) && whole > 0 ? percent.format(part / whole) : "—";

function liveOrder() {
  const known = liveData.history?.order ?? [];
  return [...known, ...liveData.strategies.map((book) => book.name).filter((name) => !known.includes(name))];
}
function colorOf(name) {
  const slot = liveOrder().indexOf(name);
  return slot >= 0 && slot < 8 ? "var(--series-" + (slot + 1) + ")" : "var(--dim)";
}
function key(name) {
  const node = element("span");
  node.className = "key";
  node.style.background = colorOf(name);
  return node;
}
function scopedBooks() {
  return liveScope === "all" ? liveData.strategies : liveData.strategies.filter((book) => book.name === liveScope);
}
function rangeChange(values) {
  const known = (values ?? []).filter(Number.isFinite);
  return known.length ? known.at(-1) - known[0] : null;
}
function rangePnl(name) {
  const history = liveData.history;
  return rangeChange(name === "all" ? history?.total.pnl : history?.series[name]?.pnl);
}

function setScope(name) {
  liveScope = name;
  remember("live.scope", name);
  renderLiveBooks();
}

function renderLive(data) {
  liveData = data;
  get("live-chart-panel").classList.remove("loading");
  if (liveScope !== "all" && !data.strategies.some((book) => book.name === liveScope)) liveScope = "all";
  const scopes = get("live-scope");
  scopes.hidden = data.strategies.length < 2;
  scopes.replaceChildren(...["all", ...data.strategies.map((book) => book.name)].map((name) => {
    const button = element("button", name === "all" ? "All strategies" : name);
    button.type = "button";
    button.dataset.scope = name;
    button.addEventListener("click", () => setScope(name));
    return button;
  }));
  for (const button of get("live-range").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.dataset.range === liveRange));
  }

  const books = data.strategies;
  const newest = (pick) => books.map(pick).filter(Number.isFinite).reduce((a, b) => Math.max(a, b), -Infinity);
  text("live-stamp", stamp(newest((book) => book.latest?.ts)));  // -Infinity when there is none, shown as a dash
  text("last-fill", stamp(newest((book) => book.last_fill)));
  setStatus("live-status", data.status);
  const worker = data.worker;
  setStatus("worker-status", worker?.fresh ? "running" : worker ? "stale" : "unconfigured",
    worker?.fresh ? stamp(worker.sent_at) : worker ? "Stale" : "Not connected");
  const check = worker?.fresh ? worker.preflight : null;
  const checks = {eligible: "Eligible", blocked: "Blocked", mismatch: "Location mismatch", unavailable: "Unavailable"};
  setStatus("worker-eligibility", check?.status === "mismatch" ? "blocked" : check?.status || "waiting",
    check ? checks[check.status] + (check.country ? " · " + check.country : "") : "Unverified");
  renderLiveBooks();
}

function renderLiveBooks() {
  const data = liveData;
  for (const button of get("live-scope").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.dataset.scope === liveScope));
  }
  const books = scopedBooks();
  const sum = (pick) => books.some((book) => Number.isFinite(pick(book)))
    ? books.reduce((total, book) => total + (Number.isFinite(pick(book)) ? pick(book) : 0), 0) : null;
  const pnl = sum((book) => book.pnl);
  const allocated = sum(funded);
  tone(get("live-pnl"), pnl).textContent = signed(pnl);
  text("live-return", Number.isFinite(pnl) && allocated > 0 ? percent.format(pnl / allocated) : "");
  tone(get("live-return"), pnl);
  const change = rangePnl(liveScope);
  text("live-change-label", "P&L · " + ranges[liveRange]);
  tone(get("live-change"), change).textContent = signed(change);
  text("live-equity", money(sum((book) => book.latest?.equity)));
  text("live-allocated", money(allocated));

  renderPnlChart();
  renderBudgets(books);

  const several = data.strategies.length > 1;
  const asked = data.pause_requests ?? {};
  table("live-strategies", ["Strategy", "Status", "Tier", "Allocated", "Equity", "Net P&L", "Return",
    "P&L · " + ranges[liveRange], "Drawdown", "Trades", "Win rate", "Last fill", ""],
    data.strategies.map((book) => {
      const requested = !book.paused && Object.hasOwn(asked, book.name);
      const waiting = waitingAction(book.name);
      const signed = operatorState?.passkey;
      const resume = (label) => signed ? actionButton(label, () => operate({kind: "resume", strategy: book.name})) : "";
      const reactivate = signed && book.reactivate && book.status !== "halted"
        ? actionButton("Re-activate", () => operate({kind: "reactivate", strategy: book.name, version: book.reactivate}))
        : null;
      const reconcile = signed && book.reconcile && book.status === "halted"
        ? actionButton("Reconcile", () => operate({kind: "reconcile", strategy: book.name, version: book.reconcile}))
        : "";
      const control = waiting ? waiting : book.status === "halted" ? reconcile
        : book.status === "stopped" ? reactivate ?? resume(book.paused ? "Resume" : "Start")
        : controls(reactivate, requested ? null : book.paused ? resume("Resume") : pauseButton(book.name));
      let name = book.name;
      if (several) {
        name = element("button");
        name.type = "button";
        name.className = "link";
        name.setAttribute("aria-pressed", String(liveScope === book.name));
        name.append(key(book.name), document.createTextNode(book.name));
        name.addEventListener("click", () => setScope(liveScope === book.name ? "all" : book.name));
      }
      const trades = book.trades;
      return [name, requested ? status("paused", "Pause requested") : titled(status(book.status), book.halt), book.tier ?? "—",
        money(funded(book)), money(book.latest?.equity), toned(book.pnl), tone(element("span", ratio(book.pnl, funded(book))), book.pnl),
        toned(rangePnl(book.name)), money(book.drawdown), trades ? trades.closed : "—",
        trades?.closed ? percent.format(trades.won / trades.closed).replace("+", "") : "—", stamp(book.last_fill), control];
    }),
    "No live strategy data is connected.");
  const rows = get("live-strategies").querySelectorAll("tbody tr");
  data.strategies.forEach((book, index) => rows[index]?.classList.toggle("selected", several && book.name === liveScope));

  const positions = books.flatMap((book) => (book.positions ?? []).map((position) => ({...position, strategy: book.name})));
  const named = several && liveScope === "all";
  table("live-positions", [...(named ? ["Strategy"] : []), "Market", "Side", "Shares", "Cost", "Value", "Unrealized"],
    positions.map((position) => {
      let strategy = position.strategy;
      if (named) {
        strategy = element("span");
        strategy.append(key(position.strategy), document.createTextNode(position.strategy));
      }
      return [...(named ? [strategy] : []), position.market,
      position.side === "yes" ? "Yes" : "No", position.shares.toFixed(2), money(position.cost), money(position.value),
      toned(position.value - position.cost)];
    }),
    books.length ? "No open positions." : "No live strategy data is connected.");
}

function renderBudgets(books) {
  const several = liveData.strategies.length > 1;
  get("live-budgets").replaceChildren(...books.map((book) => {
    const item = element("li");
    const label = element("span");
    if (several) label.append(key(book.name));
    label.append(document.createTextNode(book.name));
    const limit = book.loss_limit;
    const used = Number.isFinite(book.drawdown) && limit > 0 ? book.drawdown / limit : null;
    const amount = element("span", Number.isFinite(limit) ? money(book.drawdown) + " of " + money(limit) : money(book.drawdown));
    amount.className = "numeric muted";
    const bar = element("span");
    bar.className = "bar";
    const fill = element("i");
    fill.style.width = (used == null ? 0 : Math.min(100, used * 100)) + "%";
    if (used >= 0.75) bar.classList.add("near");
    bar.append(fill);
    bar.setAttribute("role", "meter");
    bar.setAttribute("aria-label", book.name + " drawdown against its loss limit");
    bar.setAttribute("aria-valuemin", "0");
    bar.setAttribute("aria-valuemax", String(limit ?? 0));
    bar.setAttribute("aria-valuenow", String(book.drawdown ?? 0));
    item.append(label, amount, bar);
    return item;
  }));
  if (!books.length) get("live-budgets").replaceChildren(element("li", "No live strategy is running."));
}

function renderPnlChart() {
  const history = liveData.history;
  const names = Object.keys(history?.series ?? {}).sort((a, b) => liveOrder().indexOf(a) - liveOrder().indexOf(b));
  let lines = [];
  if (liveScope !== "all") {
    if (history?.series[liveScope]) lines = [{name: liveScope, values: history.series[liveScope].pnl, area: true}];
  } else if (names.length === 1) {
    lines = [{name: names[0], values: history.series[names[0]].pnl, area: true}];
  } else if (names.length) {
    lines = [...names.map((name) => ({name, values: history.series[name].pnl})),
      {name: "Total", values: history.total.pnl, total: true}];
  }
  for (const line of lines) line.color = line.total ? "var(--ink)" : colorOf(line.name);
  text("live-chart-title", liveScope === "all" ? "P&L" : "P&L · " + liveScope);
  const legend = get("live-legend");
  legend.replaceChildren(...(lines.length > 1 ? lines.map((line) => {
    const item = element("li");
    const swatch = element("span");
    swatch.className = "key" + (line.total ? " total" : "");
    swatch.style.background = line.color;
    const value = line.values.filter(Number.isFinite).at(-1);
    item.append(swatch, element("span", line.name), element("strong", signed(value)));
    return item;
  }) : []));
  const svg = get("live-chart");
  const shown = lines.some((line) => line.values.some(Number.isFinite));
  svg.toggleAttribute("hidden", !shown);
  get("live-empty").hidden = shown;
  get("live-tooltip").hidden = true;
  get("live-empty").firstElementChild.textContent = liveData.strategies.length
    ? "No equity recorded in this range" : "Live journal feed is not connected";
  liveChart = shown ? {ts: history.ts, lines, cursor: null} : null;
  drawPnl();
}

function niceTicks(minimum, maximum, count = 4) {
  // Round steps (1, 2, 2.5 or 5 times a power of ten) covering the values, zero always among them.
  const raw = Math.max(maximum - minimum, 0.01) / count;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((candidate) => candidate >= raw);
  const low = Math.floor(minimum / step) * step;
  const high = Math.max(Math.ceil(maximum / step) * step, low + step);
  const ticks = [];
  for (let i = 0; low + i * step <= high + step / 1e6; i++) ticks.push(Number((low + i * step).toFixed(6)) || 0);
  return {ticks, low, high, step};
}

function drawPnl() {
  const svg = get("live-chart");
  const model = liveChart;
  if (!model || svg.hasAttribute("hidden") || !svg.clientWidth) return;
  const {ts, lines} = model;
  const w = svg.clientWidth;
  const h = svg.clientHeight;
  const values = lines.flatMap((line) => line.values).filter(Number.isFinite);
  const {ticks, low, high, step} = niceTicks(Math.min(0, ...values), Math.max(0, ...values));
  const digits = Number.isInteger(step) ? 0 : 2;
  const axis = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD", signDisplay: "exceptZero",
                                               minimumFractionDigits: digits, maximumFractionDigits: digits});
  const left = w < 350 ? 60 : 74;
  const right = w - 14;
  const top = 12;
  const bottom = h - 24;
  const span = Math.max(1, ts.at(-1) - ts[0]);
  const x = (t) => left + (t - ts[0]) / span * (right - left);
  const y = (v) => bottom - (v - low) / (high - low) * (bottom - top);
  model.x = x;
  model.y = y;
  svg.setAttribute("viewBox", "0 0 " + w + " " + h);
  svg.replaceChildren();
  const mark = (type, attributes, label, parent = svg) => {
    const node = document.createElementNS(svgNamespace, type);
    for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
    if (label != null) node.textContent = label;
    parent.append(node);
    return node;
  };
  for (const value of ticks) {
    mark("line", {x1: left, y1: y(value), x2: right, y2: y(value), class: value === 0 ? "zero" : "grid"});
    mark("text", {x: left - 8, y: y(value) + 4, "text-anchor": "end"}, axis.format(value));
  }
  const clock = span > 36 * 3600 ? dayTime : span > 12 * 3600 ? localTime : axisTime;
  const times = w < 420 ? [ts[0], ts.at(-1)] : [ts[0], ts[0] + span / 2, ts.at(-1)];
  times.forEach((t, i) => mark("text", {x: x(t), y: h - 5, "text-anchor": i === 0 ? "start" : i === times.length - 1 ? "end" : "middle"},
    clock.format(t * 1000)));
  for (const line of lines) {
    let path = "";
    let open = false;
    const known = [];
    line.values.forEach((value, i) => {
      if (!Number.isFinite(value)) { open = false; return; }
      path += (open ? "L" : "M") + x(ts[i]).toFixed(1) + " " + y(value).toFixed(1);
      open = true;
      known.push(i);
    });
    if (!known.length) continue;
    if (line.area) {
      const first = known[0];
      const last = known.at(-1);
      const area = mark("path", {d: path + "L" + x(ts[last]).toFixed(1) + " " + y(0).toFixed(1) + "L" +
        x(ts[first]).toFixed(1) + " " + y(0).toFixed(1) + "Z", class: "area"});
      area.style.fill = line.color;
    }
    const track = mark("path", {d: path, class: line.total ? "track total" : "track"});
    track.style.stroke = line.color;
    const end = known.at(-1);
    const dot = mark("circle", {cx: x(ts[end]), cy: y(line.values[end]), r: 4, class: "dot"});
    dot.style.fill = line.color;
  }
  const latest = lines.map((line) => line.name + " " + signed(line.values.filter(Number.isFinite).at(-1))).join(", ");
  svg.setAttribute("aria-label", "P&L in USD from " + stamp(ts[0]) + " to " + stamp(ts.at(-1)) + ". Latest: " + latest + ".");
  model.cursorLayer = mark("g", {class: "cursor"});
  if (model.cursor != null) showCursor(model.cursor);
}

function showCursor(index) {
  const model = liveChart;
  if (!model?.cursorLayer) return;
  index = Math.max(0, Math.min(model.ts.length - 1, index));
  model.cursor = index;
  const svg = get("live-chart");
  const layer = model.cursorLayer;
  layer.replaceChildren();
  const at = model.x(model.ts[index]);
  const line = document.createElementNS(svgNamespace, "line");
  for (const [name, value] of Object.entries({x1: at, x2: at, y1: 12, y2: svg.clientHeight - 24, class: "crosshair"})) {
    line.setAttribute(name, value);
  }
  layer.append(line);
  const tip = get("live-tooltip");
  const rows = [element("div", stamp(model.ts[index]))];
  rows[0].className = "when";
  for (const series of [...model.lines].sort((a, b) => Boolean(b.total) - Boolean(a.total))) {  // the total first
    const value = series.values[index];
    if (!Number.isFinite(value)) continue;
    const point = document.createElementNS(svgNamespace, "circle");
    for (const [name, v] of Object.entries({cx: at, cy: model.y(value), r: 4, class: "point"})) point.setAttribute(name, v);
    point.style.fill = series.color;
    layer.append(point);
    const row = element("div");
    const swatch = element("span");
    swatch.className = "key" + (series.total ? " total" : "");
    swatch.style.background = series.color;
    row.append(element("strong", signed(value)), swatch, element("span", series.name));
    rows.push(row);
  }
  tip.replaceChildren(...rows);
  tip.hidden = false;
  const frame = tip.parentElement.clientWidth;
  const place = at + 14 + tip.offsetWidth > frame ? at - 14 - tip.offsetWidth : at + 14;
  tip.style.left = Math.max(0, place) + "px";
}

function hideCursor() {
  if (liveChart) liveChart.cursor = null;
  liveChart?.cursorLayer?.replaceChildren();
  get("live-tooltip").hidden = true;
}

{
  const svg = get("live-chart");
  svg.addEventListener("pointermove", (event) => {
    const model = liveChart;
    if (!model?.x) return;
    const bounds = svg.getBoundingClientRect();
    const pointer = event.clientX - bounds.left;
    let nearest = 0;
    model.ts.forEach((t, i) => { if (Math.abs(model.x(t) - pointer) < Math.abs(model.x(model.ts[nearest]) - pointer)) nearest = i; });
    showCursor(nearest);
  });
  svg.addEventListener("pointerleave", hideCursor);
  svg.addEventListener("blur", hideCursor);
  svg.addEventListener("focus", () => { if (liveChart) showCursor(liveChart.ts.length - 1); });
  svg.addEventListener("keydown", (event) => {
    if (!liveChart || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const last = liveChart.ts.length - 1;
    const now = liveChart.cursor ?? last;
    showCursor({ArrowLeft: now - 1, ArrowRight: now + 1, Home: 0, End: last}[event.key]);
  });
  for (const button of get("live-range").querySelectorAll("button")) {
    button.addEventListener("click", () => {
      if (button.dataset.range === liveRange) return;
      liveRange = button.dataset.range;
      remember("live.range", liveRange);
      for (const other of get("live-range").querySelectorAll("button")) {
        other.setAttribute("aria-pressed", String(other === button));
      }
      get("live-chart-panel").classList.add("loading");
      refresh("live");
    });
  }
}

// Operator actions: the owner's passkey signs each one in this page, and only the worker can check the signature.
let operatorState = null;
const b64url = (buffer) => btoa(String.fromCharCode(...new Uint8Array(buffer)))
  .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const fromB64url = (value) => Uint8Array.from(atob(value.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
const actionLabels = {promote: "Promote", resume: "Resume", reactivate: "Re-activate", reconcile: "Reconcile", trial: "Start trial",
  score: "Score trial"};
const waitingLabels = {promote: "Promoting…", resume: "Resuming…", reactivate: "Re-activating…", reconcile: "Reconciling…",
  trial: "Opening trial…"};

function actionButton(label, run) {
  const button = element("button", label);
  button.className = "action";
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      await run();
    } catch (error) {
      text("message", error.name === "NotAllowedError" ? "Cancelled." : error.message);
    } finally {
      button.disabled = false;
    }
  });
  return button;
}

function waitingAction(strategy) {
  const waiting = (operatorState?.pending ?? []).find((item) => item.strategy === strategy);
  return waiting ? status("pending", waitingLabels[waiting.kind]) : null;
}

async function loadOperator() {
  try {
    const response = await fetch("/api/operator");
    if (response.ok) operatorState = await response.json();
  } catch (error) {
    // keep the last state; the page's own refresh reports a failure
  }
  renderOperator();
}

function renderOperator() {
  const target = get("operator");
  const state = operatorState;
  if (!state) return target.replaceChildren();
  if (state.passkey) return target.replaceChildren(status("running", "Passkey active"));
  if (state.registered) {
    const waiting = status("waiting", "Passkey awaiting the worker");
    waiting.title = "Fingerprint " + state.registered.fingerprint;
    return target.replaceChildren(waiting);
  }
  target.replaceChildren(window.PublicKeyCredential ? actionButton("Set up passkey", setUpPasskey)
    : status("unconfigured", "This browser has no passkeys"));
}

async function post(path, action, body) {
  const response = await fetch(path, {method: "POST", body: JSON.stringify(body),
    headers: {"Content-Type": "application/json", "X-Portal-Action": action}});
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(answer.error || "The portal refused the request.");
  return answer;
}

async function setUpPasskey() {
  const credential = await navigator.credentials.create({publicKey: {
    rp: {id: location.hostname, name: "PolyTrading"},
    user: {id: crypto.getRandomValues(new Uint8Array(16)), name: "operator", displayName: "PolyTrading operator"},
    challenge: crypto.getRandomValues(new Uint8Array(32)),
    pubKeyCredParams: [{type: "public-key", alg: -7}],
    authenticatorSelection: {residentKey: "preferred", userVerification: "required"},
    attestation: "none", timeout: 120000,
  }});
  const key = credential.response.getPublicKey?.();
  if (!key || credential.response.getPublicKeyAlgorithm?.() !== -7) {
    throw new Error("This browser cannot give the worker a passkey it can check. Try Safari or Chrome.");
  }
  const answer = await post("/api/passkey", "passkey", {credential_id: b64url(credential.rawId), public_key: b64url(key)});
  text("message", "Passkey " + answer.fingerprint + " registered. The worker trusts it once it is installed over SSH.");
  await loadOperator();
}

async function operate(fields) {
  const passkey = operatorState?.passkey;
  if (!passkey) throw new Error("Set up a passkey first.");
  const action = JSON.stringify({...fields, issued_at: Math.floor(Date.now() / 1000),
    nonce: b64url(crypto.getRandomValues(new Uint8Array(18)))});
  const challenge = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(action));
  const credential = await navigator.credentials.get({publicKey: {
    challenge, rpId: location.hostname, userVerification: "required", timeout: 120000,
    allowCredentials: [{type: "public-key", id: fromB64url(passkey.credential_id)}],
  }});
  const signature = credential.response;
  await post("/api/action", "operate", {action, assertion: {credential_id: b64url(credential.rawId),
    authenticator_data: b64url(signature.authenticatorData), client_data: b64url(signature.clientDataJSON),
    signature: b64url(signature.signature)}});
  await refresh(current);
}

const dialog = get("dialog");
const form = get("dialog-form");
let submitDialog = null;
function openDialog(title, fields, label, submit) {
  text("dialog-title", title);
  for (const field of dialog.querySelectorAll("[data-field]")) field.hidden = !fields.includes(field.dataset.field);
  text("dialog-submit", label);
  text("dialog-error", "");
  submitDialog = submit;
  dialog.showModal();
}
get("dialog-cancel").addEventListener("click", () => dialog.close());
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = get("dialog-submit");
  button.disabled = true;
  try {
    await submitDialog();
    dialog.close();
  } catch (error) {
    text("dialog-error", error.name === "NotAllowedError" ? "Cancelled." : error.message);
  } finally {
    button.disabled = false;
  }
});

const amount = (name) => Number(form.elements[name].value);
function openPromote(record, plan) {
  const select = get("basis");
  const label = (basis) => basis.capital != null ? "Approved as " + basis.name
    : basis.basis === "manual" ? "No trial" : "Trial " + basis.name;
  fill("basis", plan.bases.map((basis) => [basis.basis, label(basis)]), plan.bases[0].basis);
  const chosen = () => plan.bases.find((basis) => basis.basis === select.value);
  const sync = () => {
    const basis = chosen();
    const fixed = basis.capital != null;
    for (const name of ["capital", "loss_limit"]) {
      form.elements[name].value = fixed ? basis[name] : "";
      form.elements[name].readOnly = fixed;
    }
    form.elements.reason.value = basis.reason ?? "";
    form.elements.reason.readOnly = fixed;
    dialog.querySelector("[data-field=reason]").hidden = basis.basis !== "manual";
  };
  select.onchange = sync;
  openDialog("Promote " + record.id + " to tier " + plan.next,
    [...(plan.bases.length > 1 ? ["basis"] : []), "capital", "loss_limit", "reason"], "Promote", async () => {
      const capital = amount("capital");
      const lossLimit = amount("loss_limit");
      const reason = form.elements.reason.value.trim();
      if (!(capital > 0)) throw new Error("Enter the capital.");
      if (!(lossLimit > 0 && lossLimit <= capital)) throw new Error("The loss limit must be above zero and no more than the capital.");
      if (select.value === "manual" && !reason) throw new Error("Give the reason for promoting without a trial.");
      await operate({kind: "promote", strategy: record.id, tier: plan.next, capital, loss_limit: lossLimit,
        basis: select.value, reason: select.value === "manual" ? reason : ""});
    });
  sync();
}

function openTrial(record, plan) {
  form.elements.hours.value = 72;
  form.elements.max_drawdown.value = "";
  openDialog("Start a trial of " + record.id, plan.live ? ["hours", "max_drawdown"] : ["hours"], "Start trial", async () => {
    const hours = amount("hours");
    const drawdown = amount("max_drawdown");
    if (!(hours >= 1 && hours <= 720)) throw new Error("A trial runs from 1 to 720 hours.");
    if (plan.live && !(drawdown > 0)) throw new Error("Enter the drawdown that fails the trial.");
    await operate({kind: "trial", strategy: record.id, hours, max_drawdown: plan.live ? drawdown : null});
  });
}

function strategyActions(record, plan) {
  const waiting = waitingAction(record.id);
  if (waiting) return waiting;
  if (!operatorState?.passkey || !plan) return "";
  const cell = element("div");
  cell.className = "row-actions";
  if (plan.next) cell.append(actionButton("Promote", () => openPromote(record, plan)));
  if (plan.trial) cell.append(actionButton("Start trial", () => openTrial(record, plan)));
  return cell;
}

function renderActions() {
  const now = Date.now() / 1000;
  const state = operatorState ?? {pending: [], results: []};
  table("operator-actions", ["Time", "Action", "Subject", "Result", "Detail"], [
    ...state.pending.map((item) => [stamp(item.created_at), actionLabels[item.kind], item.strategy,
      now - item.created_at > 900 ? status("stale", "No answer") : status("pending", "Waiting for the worker"), ""]),
    ...state.results.map((item) => [stamp(item.at), actionLabels[item.kind], item.subject,
      item.status === "done" ? status("running", "Done") : status("failed"), item.detail]),
  ], "No operator actions yet.");
}

function titled(node, title) {
  if (title) node.title = title;
  return node;
}

function controls(...buttons) {
  const box = element("span");
  box.className = "controls";
  box.append(...buttons.filter(Boolean));
  return box;
}

function pauseButton(name) {
  const button = element("button", "Pause");
  button.className = "action";
  button.addEventListener("click", async () => {
    if (!confirm("Pause " + name + "? It stops sending new orders and keeps its positions.")) return;
    button.disabled = true;
    try {
      const response = await fetch("/api/pause", {method: "POST", body: JSON.stringify({strategy: name}),
        headers: {"Content-Type": "application/json", "X-Portal-Action": "pause"}});
      if (!response.ok) throw new Error("pause refused");
      refresh("live");
    } catch (error) {
      button.disabled = false;
      text("message", "The pause could not be sent. Try again, or pause from the operator's machine.");
    }
  });
  return button;
}

function fill(key, items, value) {
  const select = get(key);
  if (select.dataset.items !== JSON.stringify(items)) {
    select.replaceChildren(...items.map(([option, label]) => {
      const node = element("option", label);
      node.value = option;
      return node;
    }));
    select.dataset.items = JSON.stringify(items);
  }
  if (value != null && items.some(([option]) => option === value)) select.value = value;
}

const changes = {
  "registry.init": "Registry created", "record.add": "Strategy added", "record.stage": "Stage changed",
  "trial.start": "Trial started", "trial.score": "Trial scored", "approval.add": "Tier approved",
  "approval.manual": "Promoted without a trial",
};

function change(entry) {
  if (entry.action === "record.stage") return entry.from + " → " + entry.to;
  if (entry.action === "trial.score") return (statusLabels[entry.status] ?? entry.status) + " · " + signed(entry.pnl);
  if (entry.action === "approval.add" || entry.action === "approval.manual") {
    return "Tier " + entry.tier + " · " + money(entry.capital_limit) + " cap · " + money(entry.loss_limit) + " loss limit";
  }
  if (entry.action === "trial.start") return entry.run + " on " + entry.service;
  if (entry.action === "record.add") return entry.kind + " · " + entry.stage;
  return "";
}

function renderTrials(data) {
  const selected = data.runs[0];
  const observedRun = data.trial_run;
  const trial = data.trial;
  const view = get("trial-view").value;
  fill("run", data.records.map((r) => [r.id, r.stage === "paper" ? r.id + " · " + r.kind : r.id + " · " + r.stage]), data.run);
  fill("trial", data.trials.map((id) => [id, id]), trial?.id);
  const validBaseline = trial && Number.isFinite(trial.start_ts) && Number.isFinite(trial.baseline_equity);
  const elapsed = validBaseline ? Math.max(0, Math.min(data.now - trial.start_ts, trial.duration_s)) : null;
  const deadline = validBaseline ? trial.start_ts + trial.duration_s : null;
  const finished = deadline != null && data.now >= deadline;
  const eligible = data.evidence?.status;
  const strategyVersion = observedRun?.strategy?.version;
  const build = observedRun?.version && observedRun.version !== "unknown" ? observedRun.version : null;
  const comparableVersion = Boolean(trial?.version && (strategyVersion || build));
  const matchesVersion = comparableVersion && (trial.version === strategyVersion || Boolean(build && trial.version.startsWith(build)));
  const versionChanged = comparableVersion && !matchesVersion;
  const observed = observedRun?.latest?.equity;
  const inWindow = Number.isFinite(observedRun?.latest?.ts) && observedRun.latest.ts >= trial?.start_ts && observedRun.latest.ts <= deadline;
  const delta = Number.isFinite(data.evidence?.pnl) ? data.evidence.pnl
    : validBaseline && matchesVersion && inWindow && Number.isFinite(observed) ? observed - trial.baseline_equity : null;
  text("trial-elapsed", elapsed == null ? "—" : Math.floor(elapsed / 3600) + " h " + Math.floor(elapsed % 3600 / 60) + " m");
  text("trial-deadline", deadline == null ? "" : "Ends " + stamp(deadline));
  text("trial-pnl", signed(delta));
  get("trial-pnl").classList.toggle("positive", delta > 0);
  get("trial-pnl").classList.toggle("negative", delta < 0);
  text("trial-baseline", validBaseline ? "From " + money(trial.baseline_equity) + " baseline" : "");
  text("trial-count", data.runs.filter((run) => ["running", "halted"].includes(run.status)).length);
  setStatus("trial-window", trial ? (finished ? "eligible" : "pending") : "unconfigured", trial ? (finished ? "Ended" : "In progress") : "No trial");
  setStatus("trial-version", versionChanged && !eligible ? "blocked" : matchesVersion ? "eligible" : "pending",
    versionChanged && !eligible ? "Changed" : matchesVersion ? "Matches trial" : eligible ? "Recorded" : "Unverified");
  setStatus("trial-evidence", eligible || "pending", eligible ? undefined : "Awaiting full review");
  const venue = data.venue?.status;
  setStatus("venue", venue === "mismatch" ? "blocked" : venue || "unconfigured",
    venue ? {eligible: "Eligible", blocked: "Blocked", mismatch: "Location mismatch", unavailable: "Unavailable"}[venue] : "Unverified");
  const blocked = (versionChanged && !eligible) || venue === "blocked";
  setStatus("evidence-status", blocked ? "blocked" : eligible || "pending",
    versionChanged && !eligible ? "Version changed" : blocked ? "Blocked" : undefined);
  text("trial-cap", data.approval ? money(data.approval.capital_limit) + " capital cap" : "");
  text("trial-loss", data.approval ? money(data.approval.loss_limit) + " loss limit" : "");

  text("trial-chart-title", view === "equity" ? "Paper equity" : "Paper activity");
  get("trial-activity").hidden = view !== "activity";
  if (view === "equity") {
    const empty = selected.feed_warning || statusLabels[selected.status] || "Awaiting paper equity data";
    chart("trial", selected.equity, empty);
  } else {
    get("trial-chart").toggleAttribute("hidden", true);
    get("trial-empty").hidden = true;
    table("paper-fills", ["Time", "Market", "Side", "Shares", "Price", "Fee"], selected.fills.slice().reverse().map(
      (r) => [stamp(r.ts), r.slug, r.side, r.shares, money(r.price), money(r.fee)]), "No recent simulated fills.");
    table("paper-positions", ["Market", "Shares (YES terms)", "Midpoint"], selected.positions.map(
      (r) => [r.question || r.slug, Number(r.pos).toFixed(2), money(r.last_mid)]), "No open paper positions.");
  }
  const services = Object.values(data.services);
  const plans = data.plans ?? {};
  table("strategies", ["Strategy", "Kind", "Stage", "Version", ...services.map((s) => s.service), ""], data.records.map((r) => [
    r.id, r.kind, plans[r.id]?.tier ? r.stage + " · tier " + plans[r.id].tier : r.stage, r.version || "—",
    ...services.map((s) => s.running.includes(r.id) ? status("running")
      : s.refused[r.id] ? status("blocked", "Refused") : r.stage === "paper" ? status("pending", "Not running") : "—"),
    strategyActions(r, plans[r.id]),
  ]), "Strategy registry is not connected.");
  renderActions();
  table("paper-services", ["Service", "Strategy", "Status", "Equity", "Last poll", "Version", "Build", "Registry"],
    data.runs.map((run) => [run.service, run.strategy?.id ?? run.run, status(run.status), money(run.latest?.equity),
      stamp(run.latest?.ts), run.strategy?.version || "—", run.version || "—", run.registry?.slice(0, 7) || "—"]),
    "No paper runs found.");
  table("registry-log", ["Time", "Change", "Subject", "Detail"], data.log.map((entry) => [
    stamp(entry.ts), changes[entry.action] ?? entry.action, entry.subject, change(entry)]), "No registry changes recorded.");
}

function renderOrders(data) {
  table("order-list", ["Time", "Market", "Side", "Status", "Price", "Shares"],
    data.orders.map((row) => [stamp(row.ts), row.market, row.side, status(row.status), money(row.price), row.shares]),
    "No live order activity is available.");
}

const funnelLabels = {available: "Up to date", stale: "Last good copy", unavailable: "Unavailable", unconfigured: "Not connected"};
function renderFunnel(funnel) {
  const stages = Object.fromEntries(funnel.stages.map((stage) => [stage.key, stage]));
  const known = funnel.stages.length > 0;
  const count = (key) => known ? String(stages[key]?.rows.length ?? 0) : "—";
  const states = Object.entries(funnel.pool).sort((a, b) => b[1] - a[1]).map(([state, n]) => n + " " + state);
  text("funnel-pool-count", count("pool"));
  text("funnel-pool-states", states.join(" · "));
  text("funnel-backtest-count", count("backtest"));
  text("funnel-paper-count", count("paper"));
  text("funnel-dropped-count", known ? count("dropped") + " dropped so far" : "");
  setStatus("funnel-status", funnel.status === "available" ? "running" : funnel.status, funnelLabels[funnel.status]);
  text("funnel-note", known ? "From research/IDEAS.md · read " + stamp(funnel.fetched)
    : "The research notes could not be read.");
  for (const key of ["pool", "backtest", "paper", "dropped"]) {
    const stage = stages[key];
    table("funnel-" + key, stage?.columns ?? ["Idea"], stage?.rows ?? [],
      known ? "Nothing at this stage." : "The research notes could not be read.");
  }
}

function renderDiscovery(data) {
  renderFunnel(data.funnel);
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
  const query = page === "trials" ? "?" + new URLSearchParams(Object.entries({
    run: get("run").value, trial: get("trial").value, view: get("trial-view").value,
  }).filter(([, value]) => value)) : page === "live" ? "?range=" + liveRange : "";
  try {
    const [response] = await Promise.all([fetch("/api/" + page + query, {signal: active.signal}), loadOperator()]);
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
  if (dialog.open) dialog.close();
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
for (const key of ["run", "trial", "trial-view"]) {
  get(key).addEventListener("change", () => refresh("trials"));
}
const observer = new ResizeObserver((entries) => {
  for (const {target} of entries) {
    if (target === get("live-chart")) drawPnl();
    else drawChart(target, chartRows.get(target) ?? []);
  }
});
for (const svg of [get("live-chart"), get("trial-chart")]) observer.observe(svg);
window.addEventListener("hashchange", () => navigate(location.hash.slice(1)));
navigate(location.hash.slice(1));
setInterval(() => { if (!document.hidden) refresh(current); }, 30_000);
