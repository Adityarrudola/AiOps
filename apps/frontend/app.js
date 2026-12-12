/* Sentinel AIOps console: dependency-free SPA (ECharts for charts). */
"use strict";

const C = {
  ink: "#2A211D", ink2: "#5B4F48", muted: "#9A8C82", line: "#E6DCD0", grid: "#EFE6DB",
  rose: "#C94F6D", coral: "#E0866A", peach: "#F0B48A", sand: "#F6DDB5", cream: "#FBF3EA",
  ok: "#5E9E7E", warn: "#E3A04B", crit: "#C2403F",
};
const SEV = { critical: C.rose, high: C.coral, medium: C.peach, low: C.sand };
const SIGNAL_LABELS = { cpu: "CPU", memory: "Memory", rps: "Requests", error_ratio: "Errors", p95_latency: "p95 latency", queue: "Queue" };
const SIGNAL_ORDER = ["cpu", "memory", "rps", "error_ratio", "p95_latency", "queue"];
const API_FILTER = 'endpoint=~"/api/.*"';

// ---------------------------------------------------------------- utilities
const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtTime = (epoch, withDate = false) => new Date(epoch * 1000).toLocaleString([], withDate
  ? { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }
  : { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
const fmtHM = (epoch) => new Date(epoch * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
const pct = (v, d = 1) => `${(v * 100).toFixed(d)}%`;
const fmtDur = (s) => s < 60 ? `${Math.round(s)}s` : s < 3600 ? `${(s / 60).toFixed(1)}m` : `${(s / 3600).toFixed(1)}h`;
const sevPill = (sev) => `<span class="pill pill-${sev === "critical" ? "crit" : sev}">${esc(sev)}</span>`;

async function getJSON(url, opts = {}) {
  const r = await fetch(url, opts);
  if (!r.ok) throw new Error(`${r.status} ${url}`);
  return r.json();
}
const ml = (path) => getJSON(`/ml${path}`);
const backend = (path, method = "GET") => getJSON(`/backend${path}`, { method });
async function promInstant(query) {
  const d = await getJSON(`/prom/api/v1/query?query=${encodeURIComponent(query)}`);
  return d.data.result;
}

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg; t.hidden = false;
  clearTimeout(toast._t); toast._t = setTimeout(() => (t.hidden = true), 2600);
}

// ---------------------------------------------------------------- charts
const charts = {};
function chart(id) {
  const el = document.getElementById(id);
  if (!charts[id] || charts[id].isDisposed()) charts[id] = echarts.init(el, null, { renderer: "canvas" });
  return charts[id];
}
window.addEventListener("resize", () => Object.values(charts).forEach((c) => c.resize()));

const baseAxis = {
  axisLine: { lineStyle: { color: C.line } }, axisTick: { show: false },
  axisLabel: { color: C.muted, fontSize: 10.5 }, splitLine: { lineStyle: { color: C.grid, type: "dashed" } },
};
const tooltip = {
  trigger: "axis", backgroundColor: "#FFFCF8", borderColor: C.line, textStyle: { color: C.ink, fontSize: 12 },
  axisPointer: { lineStyle: { color: C.muted, type: "dashed" } },
};
const timeAxis = (extra = {}) => ({ type: "time", ...baseAxis, splitLine: { show: false },
  axisLabel: { ...baseAxis.axisLabel, formatter: (v) => fmtHM(v / 1000) }, ...extra });
const valAxis = (extra = {}) => ({ type: "value", ...baseAxis, ...extra });
const area = (color, op = 0.22) => ({ color: new echarts.graphic.LinearGradient(0, 0, 0, 1,
  [{ offset: 0, color: color + Math.round(op * 255).toString(16).padStart(2, "0") }, { offset: 1, color: color + "00" }]) });
const line = (name, data, color, extra = {}) => ({ name, type: "line", data, showSymbol: false, smooth: 0.25,
  lineStyle: { width: 2.2, color }, itemStyle: { color }, ...extra });
const legend = { top: 0, right: 0, icon: "roundRect", itemWidth: 10, itemHeight: 10, textStyle: { color: C.ink2, fontSize: 11 } };

// ---------------------------------------------------------------- state & routing
const state = { view: "overview", timer: null, signals: null, overview: null, fcMetric: "memory", fcHorizon: 30,
  logLevels: new Set(["critical", "error", "warning"]), incidents: [] };

const VIEWS = { overview: loadOverview, anomalies: loadAnomalies, forecast: loadForecast, incidents: loadIncidents,
  logs: loadLogs, chaos: loadChaos, alerts: loadAlerts };

function route() {
  const v = location.hash.replace("#", "") || "overview";
  state.view = VIEWS[v] ? v : "overview";
  $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.view === state.view));
  $$(".view").forEach((s) => (s.hidden = s.id !== `view-${state.view}`));
  refresh();
  requestAnimationFrame(() => Object.values(charts).forEach((c) => c.resize()));
}

async function refresh() {
  try {
    await loadHeader();          // views read state.overview, so fetch it first
    await VIEWS[state.view]();
    $("#updated").textContent = `Updated ${fmtTime(Date.now() / 1000)}`;
  } catch (e) {
    console.error(e);
    $("#updated").textContent = "Connection problem; retrying";
  }
}

function schedule() {
  clearInterval(state.timer);
  const s = Number($("#refresh").value);
  if (s > 0) state.timer = setInterval(refresh, s * 1000);
}

// ---------------------------------------------------------------- header
async function loadHeader() {
  const ov = await ml("/api/overview");
  state.overview = ov;
  const h = ov.health, latest = ov.latest || {};
  const pill = $("#status-pill");
  pill.className = `pill ${{ healthy: "pill-ok", degraded: "pill-warn", critical: "pill-crit" }[h.status] || "pill-muted"}`;
  pill.textContent = ov.updated_at ? h.status : "warming up";
  $("#k-health").textContent = Math.round(h.score);
  const pen = Object.values(h.penalties).reduce((a, b) => a + b, 0);
  $("#k-health-d").textContent = pen ? `−${Math.round(pen)}` : "";
  $("#k-rps").textContent = (latest.rps ?? 0).toFixed(1);
  $("#k-err").textContent = pct(latest.error_ratio ?? 0);
  const base = ov.baseline?.error_ratio;
  $("#k-err-d").textContent = base !== undefined && latest.error_ratio > base + 0.02 ? "▲ above baseline" : "";
  $("#k-p95").textContent = Math.round((latest.p95_latency ?? 0) * 1000);
  const badge = $("#tab-inc-count");
  badge.hidden = !ov.open_incidents; badge.textContent = ov.open_incidents;
}

// ---------------------------------------------------------------- overview
async function loadOverview() {
  const [sig, inc, ep] = await Promise.all([ml("/api/signals"), ml("/api/incidents?limit=200"), loadEndpoints()]);
  state.signals = sig;
  const ov = state.overview;
  renderHeatmap(sig);
  renderHealth(ov.health);
  renderTraffic(sig);
  renderCompute(sig, ov.baseline || {});
  renderLatency(sig);
  renderRcaMini(ov.root_causes || []);
  renderIncidentsMini(inc.incidents);
  renderEndpoints(ep);
}

const series = (sig, name, scale = 1) => (sig.series[name]?.values || []).map((v, i) => [sig.timestamps[i] * 1000, v * scale]);

function renderHeatmap(sig) {
  const ts = sig.timestamps;
  if (!ts.length) return chart("c-heatmap").clear();
  // bucket into 1-minute columns, keeping the largest |z| per bucket
  const buckets = new Map();
  ts.forEach((t, i) => {
    const key = Math.floor(t / 60) * 60;
    if (!buckets.has(key)) buckets.set(key, {});
    const b = buckets.get(key);
    SIGNAL_ORDER.forEach((s) => {
      const z = Math.abs(sig.series[s]?.z[i] ?? 0);
      b[s] = Math.max(b[s] ?? 0, z);
    });
  });
  const cols = [...buckets.keys()].sort().slice(-30);
  const data = []; let peak = { z: 0 };
  cols.forEach((c, x) => SIGNAL_ORDER.forEach((s, y) => {
    const z = buckets.get(c)[s] ?? 0;
    data.push([x, y, Math.min(z, 10)]);
    if (z > peak.z) peak = { z, s, c };
  }));
  $("#heat-peak").textContent = peak.z >= 3.5 ? `Peak: ${SIGNAL_LABELS[peak.s]} ${peak.z.toFixed(1)}σ at ${fmtHM(peak.c)}` : "All signals within baseline";
  chart("c-heatmap").setOption({
    grid: { left: 78, right: 6, top: 6, bottom: 22 },
    tooltip: { backgroundColor: "#FFFCF8", borderColor: C.line, textStyle: { color: C.ink, fontSize: 12 },
      formatter: (p) => `${SIGNAL_LABELS[SIGNAL_ORDER[p.value[1]]]} · ${fmtHM(cols[p.value[0]])}<br><b>|z| = ${p.value[2].toFixed(1)}</b>` },
    xAxis: { type: "category", data: cols.map(fmtHM), ...baseAxis, splitLine: { show: false },
      axisLabel: { ...baseAxis.axisLabel, interval: 4 } },
    yAxis: { type: "category", data: SIGNAL_ORDER.map((s) => SIGNAL_LABELS[s]), ...baseAxis, inverse: true, splitLine: { show: false },
      axisLabel: { color: C.ink, fontWeight: 700, fontSize: 10.5 } },
    visualMap: { show: false, min: 0, max: 8, inRange: { color: [C.cream, C.sand, C.peach, C.coral, C.rose] } },
    series: [{ type: "heatmap", data, itemStyle: { borderColor: "#FBF8F4", borderWidth: 3, borderRadius: 4 },
      emphasis: { itemStyle: { borderColor: C.ink, borderWidth: 1 } } }],
  }, true);
}

function renderHealth(h) {
  const color = h.status === "healthy" ? C.ok : h.status === "degraded" ? C.warn : C.rose;
  chart("c-health").setOption({
    series: [{ type: "pie", radius: ["68%", "88%"], silent: true, label: { show: false },
      data: [{ value: h.score, itemStyle: { color } }, { value: 100 - h.score, itemStyle: { color: "#EFE6DB" } }] }],
    graphic: [
      { type: "text", left: "center", top: "38%", style: { text: "HEALTH", fill: C.muted, fontSize: 10, fontWeight: 800 } },
      { type: "text", left: "center", top: "48%", style: { text: `${Math.round(h.score)}`, fill: C.ink, fontSize: 30, fontWeight: 800 } },
    ],
  }, true);
  const colors = [C.rose, C.coral, C.peach, "#E7BF86", C.sand];
  const entries = Object.entries(h.penalties).sort((a, b) => b[1] - a[1]);
  $("#health-penalties").innerHTML = entries.length
    ? entries.map(([k, v], i) => `<div class="pill-row"><span class="label" style="background:${colors[i % colors.length]}">${esc(k)}</span><span class="val">−${v.toFixed(0)} pts</span></div>`).join("")
    : `<div class="pill-row"><span class="label" style="background:${C.ok}">No penalties</span><span class="val">100</span></div>`;
}

function renderTraffic(sig) {
  const rps = series(sig, "rps"), err = series(sig, "error_ratio", 100);
  const peak = Math.max(0, ...err.map((d) => d[1]));
  $("#traffic-note").textContent = err.length ? `Peak error ratio in window: ${peak.toFixed(1)}%` : "Waiting for data…";
  chart("c-traffic").setOption({
    grid: { left: 36, right: 44, top: 30, bottom: 22 }, tooltip, legend,
    xAxis: timeAxis(),
    yAxis: [valAxis(), valAxis({ splitLine: { show: false }, max: (v) => Math.max(10, Math.ceil(v.max)),
      axisLabel: { ...baseAxis.axisLabel, formatter: "{value}%" } })],
    series: [line("Requests/s", rps, C.coral, { areaStyle: area(C.coral) }),
      line("Error %", err, C.rose, { yAxisIndex: 1, lineStyle: { width: 2, color: C.rose } })],
  }, true);
}

function renderCompute(sig, baseline) {
  const mk = (v) => v === undefined ? undefined : { silent: true, symbol: "none", lineStyle: { type: "dashed", color: C.muted }, label: { show: false }, data: [{ yAxis: v }] };
  chart("c-compute").setOption({
    grid: { left: 36, right: 12, top: 28, bottom: 22 }, tooltip, legend,
    xAxis: timeAxis(), yAxis: valAxis({ max: 100, axisLabel: { ...baseAxis.axisLabel, formatter: "{value}%" } }),
    series: [line("CPU", series(sig, "cpu"), C.coral, { areaStyle: area(C.coral, 0.15), markLine: mk(baseline.cpu) }),
      line("Memory", series(sig, "memory"), C.rose, { areaStyle: area(C.rose, 0.15), markLine: mk(baseline.memory) })],
  }, true);
}

function renderLatency(sig) {
  chart("c-latency").setOption({
    grid: { left: 44, right: 36, top: 28, bottom: 22 }, tooltip, legend,
    xAxis: timeAxis(),
    yAxis: [valAxis({ axisLabel: { ...baseAxis.axisLabel, formatter: "{value} ms" } }), valAxis({ splitLine: { show: false } })],
    series: [line("p95 latency", series(sig, "p95_latency", 1000), C.rose, { areaStyle: area(C.rose, 0.15) }),
      line("Queue depth", series(sig, "queue"), C.peach, { yAxisIndex: 1, step: "middle", smooth: false })],
  }, true);
}

function rcaBars(causes) {
  return `<div class="bars">${causes.map((c, i) => `<div class="bar-row"><div><div class="bar-label">${esc(c.title)}</div>
    <div class="bar"><span style="width:${c.confidence * 100}%;background:${[C.rose, C.coral, C.peach][i] || C.sand}"></span></div></div>
    <div class="bar-val">${Math.round(c.confidence * 100)}%</div></div>`).join("")}</div>`;
}

function renderRcaMini(causes) {
  const el = $("#rca-mini");
  if (!causes.length) {
    el.innerHTML = `<div class="headline"><span class="big" style="color:${C.ok}">OK</span><span class="what">No active anomaly<small>signals match baseline</small></span></div>
      <div class="empty">Inject a fault in the <a href="#chaos">Chaos Lab</a> to see root-cause ranking.</div>`;
    return;
  }
  const top = causes[0];
  el.innerHTML = `<div class="headline"><span class="big">${Math.round(top.confidence * 100)}%</span>
    <span class="what">${esc(top.title)}<small>most likely root cause</small></span></div>${rcaBars(causes)}`;
}

function renderIncidentsMini(all) {
  state.incidents = all;
  const open = all.filter((i) => i.status === "open");
  const recent = open.length ? open : all.slice(0, 3);
  $("#inc-mini").innerHTML = recent.length ? recent.slice(0, 3).map((i) => `
    <div class="person"><div class="avatar av-${i.severity}">${i.severity.slice(0, 2).toUpperCase()}</div>
      <div><div class="name">${esc(i.title)}</div><div class="meta">#${i.id} · opened ${fmtTime(i.opened_at)} · ${i.status}</div></div>
      <div class="right">${Math.round(i.confidence * 100)}%<small>${fmtDur(i.duration_s)}</small></div></div>`).join("")
    : `<div class="empty"><b>No incidents yet</b>The engine opens one when it finds an anomaly with a probable cause.</div>`;
  if (open.length === 0 && all.length) $("#inc-mini").insertAdjacentHTML("afterbegin", `<div class="muted small">No open incidents · most recent:</div>`);
  const resolved = all.filter((i) => i.status === "resolved");
  $("#mttr-mini").textContent = resolved.length ? fmtDur(resolved.reduce((a, i) => a + i.duration_s, 0) / resolved.length) : "–";
}

async function loadEndpoints() {
  const [rps, err, p95] = await Promise.all([
    promInstant(`sum by (endpoint) (rate(http_requests_total{${API_FILTER}}[2m]))`),
    promInstant(`sum by (endpoint) (rate(http_requests_total{${API_FILTER},status=~"5..|429"}[2m]))`),
    promInstant(`histogram_quantile(0.95, sum by (endpoint, le) (rate(http_request_duration_seconds_bucket{${API_FILTER}}[2m])))`),
  ]);
  const by = {};
  rps.forEach((r) => (by[r.metric.endpoint] = { rps: +r.value[1], err: 0, p95: 0 }));
  err.forEach((r) => by[r.metric.endpoint] && (by[r.metric.endpoint].err = +r.value[1]));
  p95.forEach((r) => by[r.metric.endpoint] && (by[r.metric.endpoint].p95 = +r.value[1] || 0));
  return Object.entries(by).sort((a, b) => b[1].rps - a[1].rps);
}

function renderEndpoints(rows) {
  $("#t-endpoints tbody").innerHTML = rows.length ? rows.map(([ep, m]) => {
    const ratio = m.rps ? m.err / m.rps : 0;
    const status = ratio >= 0.15 || m.p95 >= 1 ? ["crit", "failing"] : ratio >= 0.05 || m.p95 >= 0.5 ? ["warn", "degraded"] : ["ok", "healthy"];
    const errCell = ratio >= 0.05 ? `<span class="pill pill-rose">${pct(ratio, 0)}</span>` : pct(ratio, 1);
    return `<tr><td class="strong mono">${esc(ep)}</td><td class="r">${m.rps.toFixed(2)}</td>
      <td class="r ${m.p95 >= 0.5 ? "num-hot" : ""}">${Math.round(m.p95 * 1000)} ms</td><td class="r">${errCell}</td>
      <td class="r"><span class="pill pill-${status[0]}">${status[1]}</span></td></tr>`;
  }).join("") : `<tr><td colspan="5" class="empty">Waiting for traffic…</td></tr>`;
}

// ---------------------------------------------------------------- anomalies
async function loadAnomalies() {
  const [sig, an, logs] = await Promise.all([ml("/api/signals"), ml("/api/anomalies?minutes=15"), ml("/api/logs?minutes=3&limit=1")]);
  const ov = state.overview;
  $("#anom-model").textContent = `model: ${an.model.replaceAll("_", " ")}`;

  const marks = an.anomalies.map((a) => ({ value: [a.timestamp * 1000, (a.values.error_ratio || 0) * 100], sev: a.severity, a }));
  chart("c-timeline").setOption({
    grid: { left: 44, right: 56, top: 34, bottom: 24 }, legend, tooltip: { ...tooltip, trigger: "item",
      formatter: (p) => p.seriesName === "Anomaly"
        ? `<b>${fmtTime(p.data.a.timestamp)}</b> · ${p.data.sev}<br>${Object.entries(p.data.a.signals).map(([k, v]) => `${SIGNAL_LABELS[k]}: ${v > 0 ? "+" : ""}${v}σ`).join("<br>")}`
        : `${p.seriesName}: ${p.value[1].toFixed(1)}` },
    xAxis: timeAxis(),
    color: [C.peach, C.rose, C.coral, C.rose],
    yAxis: [valAxis({ axisLabel: { ...baseAxis.axisLabel, formatter: "{value}%" } }),
      valAxis({ splitLine: { show: false }, axisLabel: { ...baseAxis.axisLabel, formatter: "{value} ms" } })],
    series: [
      line("CPU %", series(sig, "cpu"), C.peach),
      line("Error %", series(sig, "error_ratio", 100), C.rose, { areaStyle: area(C.rose, 0.12) }),
      line("p95 ms", series(sig, "p95_latency", 1000), C.coral, { yAxisIndex: 1, lineStyle: { width: 1.5, type: "dashed", color: C.coral } }),
      { name: "Anomaly", type: "scatter", data: marks, symbolSize: (v, p) => 8 + (p.data.a.score || 0) * 12,
        itemStyle: { color: (p) => SEV[p.data.sev], borderColor: "#fff", borderWidth: 1.5 }, z: 10 },
    ],
  }, true);

  const z = ov.z || {};
  const zs = SIGNAL_ORDER.filter((s) => s in z).map((s) => [SIGNAL_LABELS[s], +z[s].toFixed(2)]).reverse();
  chart("c-zbars").setOption({
    grid: { left: 80, right: 24, top: 22, bottom: 22 }, tooltip: { ...tooltip, trigger: "item", formatter: (p) => `${p.name}: ${p.value}σ` },
    xAxis: valAxis({ min: (v) => Math.min(-4, Math.floor(v.min)), max: (v) => Math.max(5, Math.ceil(v.max)) }),
    yAxis: { type: "category", data: zs.map((d) => d[0]), ...baseAxis, splitLine: { show: false }, axisLabel: { color: C.ink, fontWeight: 700, fontSize: 11 } },
    series: [{ type: "bar", data: zs.map((d) => ({ value: d[1], itemStyle: { color: Math.abs(d[1]) >= 3.5 ? C.rose : C.sand, borderRadius: 6 } })),
      barWidth: 14, markLine: { silent: true, symbol: "none", label: { color: C.rose, formatter: "3.5σ", fontSize: 10 },
        lineStyle: { color: C.rose, type: "dashed" }, data: [{ xAxis: 3.5 }] } }],
  }, true);

  const causes = ov.root_causes || [];
  $("#rca-full").innerHTML = causes.length ? causes.map((c, i) => `
    <div class="hyp ${i === 0 ? "top" : ""}"><div class="hyp-head"><div><div class="muted small">${i === 0 ? "MOST LIKELY" : `ALTERNATIVE #${i}`}</div>
      <div class="hyp-title">${esc(c.title)}</div></div><div class="hyp-conf">${Math.round(c.confidence * 100)}%</div></div>
      <ul>${c.evidence.map((e) => `<li>${esc(e)}</li>`).join("")}</ul>
      <div class="action"><b>Suggested action</b> · ${esc(c.action)}</div></div>`).join("")
    : `<div class="empty"><b>No active anomaly</b>Hypotheses appear here while the system is degraded.</div>`;

  const et = Object.entries(logs.error_types || {}).sort((a, b) => a[1] - b[1]);
  chart("c-errtypes").setOption({
    grid: { left: 130, right: 30, top: 8, bottom: 22 }, tooltip: { ...tooltip, trigger: "item" },
    xAxis: valAxis(), yAxis: { type: "category", data: et.map((d) => d[0]), ...baseAxis, splitLine: { show: false },
      axisLabel: { color: C.ink, fontSize: 11, fontFamily: "ui-monospace, Menlo, monospace" } },
    series: [{ type: "bar", barWidth: 14, data: et.map((d, i) => ({ value: d[1], itemStyle: { borderRadius: 6,
      color: i === et.length - 1 ? C.rose : i === et.length - 2 ? C.coral : C.peach } })),
      label: { show: true, position: "right", color: C.ink2, fontSize: 11, fontWeight: 700 } }],
    graphic: et.length ? [] : [{ type: "text", left: "center", top: "middle", style: { text: "No errors in the last 3 minutes", fill: C.muted, fontSize: 12 } }],
  }, true);

  $("#t-anoms tbody").innerHTML = an.anomalies.length ? an.anomalies.slice().reverse().slice(0, 60).map((a) => `
    <tr><td>${fmtTime(a.timestamp)}</td><td>${sevPill(a.severity)}</td>
      <td><div class="bar" style="width:90px;height:10px"><span style="width:${a.score * 100}%;background:${SEV[a.severity]}"></span></div></td>
      <td>${Object.entries(a.signals).map(([k, v]) => `<span class="pill pill-muted"><span>${SIGNAL_LABELS[k]}</span><span class="nocase">${v > 0 ? "+" : ""}${v}σ</span></span>`).join(" ")}</td>
      <td class="r">${(a.values.cpu ?? 0).toFixed(0)}%</td><td class="r">${pct(a.values.error_ratio ?? 0)}</td>
      <td class="r">${Math.round((a.values.p95_latency ?? 0) * 1000)} ms</td></tr>`).join("")
    : `<tr><td colspan="7" class="empty">No anomalies in the last 15 minutes.</td></tr>`;
}

// ---------------------------------------------------------------- forecast
async function loadForecast() {
  const fc = await ml(`/api/forecast?metric=${state.fcMetric}&horizon_min=${state.fcHorizon}&threshold=90`);
  const color = state.fcMetric === "memory" ? C.rose : C.coral;
  const hist = (fc.history || []).map((p) => [p.timestamp * 1000, p.value]);
  const pts = fc.points || [];
  if (!pts.length) {
    chart("c-forecast").setOption({ graphic: [{ type: "text", left: "center", top: "middle",
      style: { text: "Collecting history: the forecast needs about 10 minutes of data", fill: C.muted, fontSize: 13 } }],
      xAxis: timeAxis(), yAxis: valAxis(), series: [line("Observed", hist, color)] }, true);
    ["#fc-end", "#fc-breach", "#fc-model"].forEach((s) => ($(s).textContent = "–"));
    $("#fc-now").textContent = hist.length ? `${hist.at(-1)[1].toFixed(1)}%` : "–";
    return;
  }
  const lower = pts.map((p) => [p.timestamp * 1000, p.lower]);
  const band = pts.map((p) => [p.timestamp * 1000, p.upper - p.lower]);
  const pred = [[hist.at(-1)[0], hist.at(-1)[1]], ...pts.map((p) => [p.timestamp * 1000, p.value])];
  chart("c-forecast").setOption({
    grid: { left: 44, right: 20, top: 34, bottom: 26 }, legend, tooltip,
    xAxis: timeAxis(), yAxis: valAxis({ max: 100, axisLabel: { ...baseAxis.axisLabel, formatter: "{value}%" } }),
    series: [
      line("Observed", hist, color, { areaStyle: area(color, 0.18) }),
      { name: "lower", type: "line", data: lower, stack: "band", lineStyle: { opacity: 0 }, showSymbol: false, silent: true, tooltip: { show: false } },
      { name: "80% band", type: "line", data: band, stack: "band", lineStyle: { opacity: 0 }, showSymbol: false, silent: true,
        areaStyle: { color: color + "26" }, itemStyle: { color: color + "55" }, tooltip: { show: false } },
      line("Forecast", pred, color, { lineStyle: { width: 2.2, type: "dashed", color },
        markLine: { silent: true, symbol: "none", label: { formatter: "90% threshold", color: C.crit, fontSize: 10, position: "insideEndTop" },
          lineStyle: { color: C.crit, type: "dotted" }, data: [{ yAxis: 90 }] } }),
    ],
  }, true);
  const now = hist.at(-1)[1], end = pts.at(-1).value;
  $("#fc-now").textContent = `${now.toFixed(1)}%`;
  $("#fc-end").textContent = `${end.toFixed(1)}%`;
  $("#fc-end-sub").textContent = `in ${state.fcHorizon} min (${end - now >= 0 ? "+" : ""}${(end - now).toFixed(1)} pts)`;
  $("#fc-breach").textContent = fc.breach_at ? `~${Math.max(0, Math.round((fc.breach_at - Date.now() / 1000) / 60))} min` : "None";
  $("#fc-model").textContent = fc.model.replaceAll("_", " ");
  $("#fc-rmse").textContent = `residual σ ${fc.rmse}`;
}

// ---------------------------------------------------------------- incidents
async function loadIncidents() {
  const { incidents } = await ml("/api/incidents?limit=200");
  state.incidents = incidents;
  const open = incidents.filter((i) => i.status === "open");
  const resolved = incidents.filter((i) => i.status === "resolved");
  $("#i-open").textContent = open.length;
  $("#i-crit").textContent = incidents.filter((i) => i.severity === "critical").length;
  $("#i-mttr").textContent = resolved.length ? fmtDur(resolved.reduce((a, i) => a + i.duration_s, 0) / resolved.length) : "–";
  $("#i-total").textContent = incidents.length;

  $("#inc-open").innerHTML = open.length ? open.map((i) => `
    <div class="hyp top" style="border-left-color:${SEV[i.severity]}"><div class="hyp-head">
      <div><div class="muted small">${sevPill(i.severity)} &nbsp;#${i.id} · opened ${fmtTime(i.opened_at)} · active ${fmtDur(i.duration_s)}</div>
      <div class="hyp-title" style="margin-top:6px">${esc(i.title)}</div></div>
      <div style="display:flex;gap:14px;align-items:center"><div class="hyp-conf">${Math.round(i.confidence * 100)}%</div>
      <button class="btn small" data-resolve="${i.id}">Resolve</button></div></div>
      <ul>${i.evidence.map((e) => `<li>${esc(e)}</li>`).join("")}</ul>
      <div class="action"><b>Suggested action</b> · ${esc(i.action)}</div></div>`).join("")
    : `<div class="empty"><b>All clear</b>No open incidents right now.</div>`;

  $("#t-incidents tbody").innerHTML = incidents.length ? incidents.map((i) => `
    <tr><td class="muted">${i.id}</td><td>${fmtTime(i.opened_at, true)}</td><td>${sevPill(i.severity)}</td>
      <td class="strong">${esc(i.title)}</td>
      <td><div style="display:flex;gap:8px;align-items:center"><div class="bar" style="width:80px;height:10px"><span style="width:${i.confidence * 100}%;background:${C.rose}"></span></div>${Math.round(i.confidence * 100)}%</div></td>
      <td class="r">${fmtDur(i.duration_s)}</td>
      <td><span class="pill ${i.status === "open" ? "pill-crit" : "pill-ok"}">${i.status}</span></td></tr>`).join("")
    : `<tr><td colspan="7" class="empty">No incidents recorded yet.</td></tr>`;
}

// ---------------------------------------------------------------- logs
async function loadLogs() {
  const levels = [...state.logLevels].join(",");
  const d = await ml(`/api/logs?minutes=15&limit=300&levels=${levels}`);
  ["critical", "error", "warning", "info"].forEach((l) => ($(`#l-${l}`).textContent = (d.levels[l] || 0).toLocaleString()));
  const q = $("#log-search").value.trim().toLowerCase();
  const rows = d.logs.filter((r) => !q || JSON.stringify(r).toLowerCase().includes(q));
  $("#t-logs tbody").innerHTML = rows.length ? rows.map((r) => `
    <tr class="lv-${esc(r.level)}"><td class="mono">${fmtTime(r.timestamp)}</td>
      <td><span class="pill ${{ critical: "pill-crit", error: "pill-crit", warning: "pill-warn" }[r.level] || "pill-muted"}">${esc(r.level)}</span></td>
      <td>${esc(r.category)}</td><td>${esc(r.message)}</td><td class="mono">${esc(r.endpoint || "")}</td>
      <td class="mono">${esc(r.error_type || "")}</td></tr>`).join("")
    : `<tr><td colspan="6" class="empty">No log lines match.</td></tr>`;
}

// ---------------------------------------------------------------- chaos
async function loadChaos() {
  const s = await backend("/chaos");
  $("#chaos-rate").textContent = `${s.request_rate.toFixed(1)} req/s`;
  const active = s.faults.filter((f) => f.active).length;
  const badge = $("#tab-chaos-count"); badge.hidden = !active; badge.textContent = active;
  $("#chaos-grid").innerHTML = s.faults.map((f) => `
    <article class="card fault ${f.active ? "active" : ""}">
      <div class="fault-head"><h2>${esc(f.id.replace("-", " "))}</h2>
        <label class="switch"><input type="checkbox" data-fault="${esc(f.id)}" ${f.active ? "checked" : ""}><span></span></label></div>
      <p>${esc(f.description)}</p>
      <div>${f.active ? '<span class="pill pill-rose">● injected</span>' : '<span class="pill pill-muted">idle</span>'}</div>
    </article>`).join("");
}

// ---------------------------------------------------------------- alerts
async function loadAlerts() {
  const s = await ml("/api/alerts");
  const st = (on) => on ? '<span class="pill pill-ok">enabled</span>' : '<span class="pill pill-muted">not configured</span>';
  $("#a-email").innerHTML = `${st(s.email.enabled)}<dl class="kv"><dt>Recipient</dt><dd>${esc(s.email.to || "–")}</dd><dt>SMTP host</dt><dd>${esc(s.email.host)}</dd></dl>`;
  $("#a-webhook").innerHTML = `${st(s.webhook.enabled)}<dl class="kv"><dt>Payload</dt><dd class="mono">{"text": "…"}</dd><dt>Env var</dt><dd class="mono">ALERT_WEBHOOK_URL</dd></dl>`;
  $("#a-policy").innerHTML = `${sevPill(s.min_severity)} <span class="muted small">and above</span>
    <dl class="kv"><dt>Triggers</dt><dd>incident opened, escalated, resolved</dd><dt>Configure</dt><dd class="mono">.env → docker compose up -d</dd></dl>`;
  $("#t-alerts tbody").innerHTML = s.recent.length ? s.recent.map((r) => `
    <tr><td>${fmtTime(r.time, true)}</td><td>${esc(r.channel)}</td><td>${esc(r.subject)}</td>
      <td>${r.ok ? '<span class="pill pill-ok">delivered</span>' : `<span class="pill pill-crit">failed</span> <span class="muted small">${esc(r.error || "")}</span>`}</td></tr>`).join("")
    : `<tr><td colspan="4" class="empty">Nothing sent yet.</td></tr>`;
}

// ---------------------------------------------------------------- events
function bindSeg(id, onPick, multi = false) {
  $(`#${id}`).addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    if (multi) b.classList.toggle("on");
    else { $$(`#${id} button`).forEach((x) => x.classList.remove("on")); b.classList.add("on"); }
    onPick(b.dataset.v, b.classList.contains("on"));
    refresh();
  });
}

document.addEventListener("DOMContentLoaded", () => {
  bindSeg("fc-metric", (v) => (state.fcMetric = v));
  bindSeg("fc-horizon", (v) => (state.fcHorizon = Number(v)));
  bindSeg("log-levels", (v, on) => (on ? state.logLevels.add(v) : state.logLevels.delete(v)), true);
  let searchT; $("#log-search").addEventListener("input", () => { clearTimeout(searchT); searchT = setTimeout(loadLogs, 250); });
  $("#refresh").addEventListener("change", schedule);

  document.addEventListener("change", async (e) => {
    const f = e.target.dataset?.fault; if (!f) return;
    await backend(`/chaos/${f}?active=${e.target.checked}`, "POST");
    toast(`${f.replace("-", " ")} ${e.target.checked ? "injected" : "cleared"}`);
    loadChaos();
  });
  document.addEventListener("click", async (e) => {
    const id = e.target.dataset?.resolve;
    if (id) { await getJSON(`/ml/api/incidents/${id}/resolve`, { method: "POST" }); toast(`Incident #${id} resolved`); refresh(); }
  });
  $("#chaos-reset").addEventListener("click", async () => { await backend("/chaos/reset", "POST"); toast("All faults cleared"); loadChaos(); });
  $("#alert-test").addEventListener("click", async (e) => {
    e.target.disabled = true; e.target.textContent = "Sending…";
    try { await getJSON("/ml/api/alerts/test", { method: "POST" }); toast("Test alert dispatched"); } finally {
      e.target.disabled = false; e.target.textContent = "Send test alert"; loadAlerts(); }
  });
  $("#inc-export").addEventListener("click", () => {
    const rows = [["id", "opened", "severity", "title", "confidence", "duration_s", "status"],
      ...state.incidents.map((i) => [i.id, new Date(i.opened_at * 1000).toISOString(), i.severity, `"${i.title}"`, i.confidence, i.duration_s, i.status])];
    const a = Object.assign(document.createElement("a"), { href: URL.createObjectURL(new Blob([rows.map((r) => r.join(",")).join("\n")], { type: "text/csv" })), download: "incidents.csv" });
    a.click();
  });

  window.addEventListener("hashchange", route);
  route();
  schedule();
});
