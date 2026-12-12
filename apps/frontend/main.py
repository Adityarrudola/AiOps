"""AIOps Observability dashboard (Streamlit)."""
import os
import time
from datetime import timedelta
from typing import Optional

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st

ML_URL = os.getenv("ML_URL", "http://ml-model:8200")
BACKEND_URL = os.getenv("BACKEND_URL", "http://backend:8000")
PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://prometheus:9090")
GRAFANA_URL = os.getenv("GRAFANA_PUBLIC_URL", "http://localhost:3000")
DISPLAY_TZ = os.getenv("DISPLAY_TZ", "UTC")

COLORS = {"primary": "#6366F1", "cpu": "#38BDF8", "memory": "#F472B6", "rps": "#34D399",
          "errors": "#F87171", "latency": "#FBBF24", "queue": "#A78BFA", "muted": "#64748B"}
SEV_COLORS = {"critical": "#EF4444", "high": "#F97316", "medium": "#EAB308", "low": "#64748B"}
STATUS_COLORS = {"healthy": "#22C55E", "degraded": "#EAB308", "critical": "#EF4444"}

st.set_page_config(page_title="AIOps Observability", page_icon="◉", layout="wide")
st.markdown("""
<style>
  .block-container {padding-top: 1.6rem; padding-bottom: 2rem; max-width: 1500px;}
  [data-testid="stMetric"] {background: #111827; border: 1px solid #1F2937; border-radius: 10px; padding: 14px 16px;}
  [data-testid="stMetricLabel"] p {color: #94A3B8; font-size: 0.8rem; text-transform: uppercase; letter-spacing: .04em;}
  .pill {display:inline-block; padding:2px 10px; border-radius:999px; font-size:.75rem; font-weight:600;}
  .card {background:#111827; border:1px solid #1F2937; border-radius:10px; padding:14px 16px; margin-bottom:10px;}
  .card h4 {margin:0 0 4px 0; font-size:1rem;}
  .muted {color:#94A3B8; font-size:.85rem;}
  .ev {color:#CBD5E1; font-size:.85rem; margin:2px 0;}
  h1, h2, h3 {letter-spacing: -.01em;}
</style>""", unsafe_allow_html=True)


# --- data access -------------------------------------------------------------------------
def api(base: str, path: str, method: str = "get", timeout: float = 5, **params) -> Optional[dict]:
    try:
        r = requests.request(method, f"{base}{path}", params=params, timeout=timeout)
        r.raise_for_status()
        return r.json()
    except requests.RequestException:
        return None


def prom_range(query: str, minutes: int = 15, step: int = 15) -> pd.DataFrame:
    end = time.time()
    data = api(PROMETHEUS_URL, "/api/v1/query_range", query=query, start=end - minutes * 60, end=end, step=step)
    try:
        values = data["data"]["result"][0]["values"]
    except (TypeError, KeyError, IndexError):
        return pd.DataFrame(columns=["time", "value"])
    df = pd.DataFrame(values, columns=["time", "value"])
    df["time"] = to_local(df["time"].astype(float))
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    return df


def to_local(epoch_seconds) -> pd.Series:
    return pd.to_datetime(epoch_seconds, unit="s", utc=True).dt.tz_convert(DISPLAY_TZ)


def ts_local(epoch: float, fmt: str = "%H:%M:%S") -> str:
    return pd.Timestamp(epoch, unit="s", tz="UTC").tz_convert(DISPLAY_TZ).strftime(fmt)


def rgba(hex_color: str, alpha: float) -> str:
    h = hex_color.lstrip("#")
    return f"rgba({int(h[0:2], 16)},{int(h[2:4], 16)},{int(h[4:6], 16)},{alpha})"


def pill(text: str, color: str) -> str:
    return f'<span class="pill" style="background:{color}22;color:{color};border:1px solid {color}55">{text}</span>'


# --- charts ------------------------------------------------------------------------------
def style(fig: go.Figure, height: int = 260, title: str = "") -> go.Figure:
    fig.update_layout(
        template="plotly_dark", height=height, title=dict(text=title, font=dict(size=14), x=0, xanchor="left"),
        margin=dict(l=8, r=8, t=36 if title else 8, b=8), paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)", hovermode="x unified", showlegend=False,
        xaxis=dict(gridcolor="#1F2937"), yaxis=dict(gridcolor="#1F2937", zeroline=False),
    )
    return fig


def line_chart(df: pd.DataFrame, title: str, color: str, suffix: str = "", height: int = 240,
               baseline: Optional[float] = None) -> None:
    if df.empty:
        st.markdown(f'<div class="card"><h4>{title}</h4><div class="muted">Waiting for data…</div></div>',
                    unsafe_allow_html=True)
        return
    fig = go.Figure(go.Scatter(x=df["time"], y=df["value"], mode="lines", line=dict(color=color, width=2),
                               fill="tozeroy", fillcolor=rgba(color, 0.10), hovertemplate=f"%{{y:.2f}}{suffix}<extra></extra>"))
    if baseline is not None:
        fig.add_hline(y=baseline, line=dict(color=COLORS["muted"], dash="dot", width=1),
                      annotation_text="baseline", annotation_font_color=COLORS["muted"])
    st.plotly_chart(style(fig, height, title), use_container_width=True, config={"displayModeBar": False})


# --- sidebar -----------------------------------------------------------------------------
PAGES = ["Overview", "Anomalies & RCA", "Forecast", "Incidents", "Logs", "Chaos Lab", "Alerts"]
with st.sidebar:
    st.markdown("### ◉ AIOps Platform")
    page = st.radio("Navigate", PAGES, label_visibility="collapsed", key="page")
    st.divider()
    auto = st.toggle("Auto-refresh", value=True)
    interval = st.select_slider("Every", options=[5, 10, 15, 30, 60], value=10, format_func=lambda s: f"{s}s",
                                disabled=not auto)
    window = st.select_slider("Time window", options=[5, 15, 30, 60], value=15, format_func=lambda m: f"{m} min")
    st.divider()
    st.markdown(f'<div class="muted">Prometheus · Loki · scikit-learn · statsmodels<br>'
                f'<a href="{GRAFANA_URL}" target="_blank">Open Grafana ↗</a></div>', unsafe_allow_html=True)

RUN_EVERY = timedelta(seconds=interval) if auto else None


def header(title: str, subtitle: str) -> None:
    st.markdown(f"## {title}")
    st.markdown(f'<div class="muted" style="margin-top:-10px;margin-bottom:14px">{subtitle}</div>',
                unsafe_allow_html=True)


# --- pages -------------------------------------------------------------------------------
@st.fragment(run_every=RUN_EVERY)
def overview_page():
    ov = api(ML_URL, "/api/overview")
    if not ov:
        st.error("ML engine is unreachable. Is the `ml-model` container running?")
        return
    health, latest, baseline = ov["health"], ov.get("latest", {}), ov.get("baseline", {})
    status = health["status"]
    updated = ts_local(ov["updated_at"]) if ov.get("updated_at") else "—"
    st.markdown(f"{pill(status.upper(), STATUS_COLORS[status])} &nbsp; "
                f'<span class="muted">Model: {ov["model"]} · last analysis {updated}</span>', unsafe_allow_html=True)
    st.write("")

    c = st.columns(6)
    c[0].metric("Health score", f"{health['score']:.0f}/100",
                f"-{sum(health['penalties'].values()):.0f} pts" if health["penalties"] else "no penalties",
                delta_color="inverse" if health["penalties"] else "off")
    c[1].metric("Requests / s", f"{latest.get('rps', 0):.1f}")
    c[2].metric("Error ratio", f"{latest.get('error_ratio', 0):.1%}")
    c[3].metric("p95 latency", f"{latest.get('p95_latency', 0) * 1000:.0f} ms")
    c[4].metric("CPU · Memory", f"{latest.get('cpu', 0):.0f}% · {latest.get('memory', 0):.0f}%")
    c[5].metric("Open incidents", ov["open_incidents"])

    left, right = st.columns([2, 1])
    with right:
        st.markdown("#### AI insights")
        for ins in ov["insights"]:
            color = {"critical": SEV_COLORS["critical"], "warning": SEV_COLORS["medium"]}.get(ins["level"], "#22C55E")
            st.markdown(f'<div class="card" style="border-left:3px solid {color}">{ins["text"]}</div>',
                        unsafe_allow_html=True)
        if health["penalties"]:
            st.markdown("#### Score breakdown")
            for k, v in sorted(health["penalties"].items(), key=lambda kv: -kv[1]):
                st.progress(min(v / 35, 1.0), text=f"{k.capitalize()}: −{v:.0f}")
    with left:
        r1 = st.columns(2)
        with r1[0]:
            line_chart(prom_range('sum(rate(http_requests_total{endpoint=~"/api/.*"}[1m]))', window),
                       "Throughput (req/s)", COLORS["rps"], baseline=baseline.get("rps"))
        with r1[1]:
            line_chart(prom_range('(sum(rate(http_requests_total{endpoint=~"/api/.*",status=~"5..|429"}[1m])) '
                                  'or vector(0)) / clamp_min(sum(rate(http_requests_total{endpoint=~"/api/.*"}[1m])), 0.001) * 100',
                                  window), "Error ratio (%)", COLORS["errors"], "%")
        r2 = st.columns(2)
        with r2[0]:
            line_chart(prom_range('histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket'
                                  '{endpoint=~"/api/.*"}[1m]))) * 1000', window),
                       "p95 latency (ms)", COLORS["latency"], " ms")
        with r2[1]:
            line_chart(prom_range("app_queue_size", window), "Queue depth", COLORS["queue"])
        r3 = st.columns(2)
        with r3[0]:
            line_chart(prom_range("system_cpu_percent", window), "CPU (%)", COLORS["cpu"], "%",
                       baseline=baseline.get("cpu"))
        with r3[1]:
            line_chart(prom_range("system_memory_percent", window), "Memory (%)", COLORS["memory"], "%",
                       baseline=baseline.get("memory"))

    with st.expander("Per-container resources (cAdvisor)"):
        name = st.selectbox("Container", ["backend", "ml-model", "frontend", "prometheus", "loki", "grafana"])
        cc = st.columns(2)
        with cc[0]:
            line_chart(prom_range(f'sum(rate(container_cpu_usage_seconds_total{{name="{name}"}}[1m])) * 100', window),
                       f"{name} CPU (% of one core)", COLORS["cpu"], "%")
        with cc[1]:
            line_chart(prom_range(f'sum(container_memory_working_set_bytes{{name="{name}"}}) / 1048576', window),
                       f"{name} memory (MiB)", COLORS["memory"], " MiB")
        st.caption("cAdvisor container metrics need a Linux Docker host; on Docker Desktop for Mac they can be empty.")


@st.fragment(run_every=RUN_EVERY)
def anomalies_page():
    ov = api(ML_URL, "/api/overview") or {}
    data = api(ML_URL, "/api/anomalies", minutes=window) or {"anomalies": []}
    anomalies = data["anomalies"]

    left, right = st.columns([3, 2])
    with left:
        st.markdown("#### Anomaly timeline")
        cpu = prom_range("system_cpu_percent", window)
        fig = go.Figure()
        if not cpu.empty:
            fig.add_trace(go.Scatter(x=cpu["time"], y=cpu["value"], name="CPU %", line=dict(color=COLORS["cpu"], width=2)))
        err = prom_range('(sum(rate(http_requests_total{endpoint=~"/api/.*",status=~"5..|429"}[1m])) or vector(0)) '
                         '/ clamp_min(sum(rate(http_requests_total{endpoint=~"/api/.*"}[1m])), 0.001) * 100', window)
        if not err.empty:
            fig.add_trace(go.Scatter(x=err["time"], y=err["value"], name="Error %", line=dict(color=COLORS["errors"], width=2)))
        if anomalies:
            a = pd.DataFrame(anomalies)
            fig.add_trace(go.Scatter(
                x=to_local(a["timestamp"]), y=[max(5, v.get("cpu", 0)) for v in a["values"]], mode="markers",
                name="Anomaly", marker=dict(size=[8 + s * 10 for s in a["score"]],
                                            color=[SEV_COLORS[s] for s in a["severity"]], line=dict(width=0)),
                text=[", ".join(sig) for sig in a["signals"]], hovertemplate="%{text}<extra>anomaly</extra>"))
        fig = style(fig, 330)
        fig.update_layout(showlegend=True, legend=dict(orientation="h", y=1.08, x=0))
        st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})

        st.markdown("#### Signal deviation from baseline")
        z = ov.get("z", {})
        if z:
            labels = {"cpu": "CPU", "memory": "Memory", "rps": "Requests", "error_ratio": "Errors",
                      "p95_latency": "p95 latency", "queue": "Queue"}
            items = sorted(z.items(), key=lambda kv: kv[1])
            fig = go.Figure(go.Bar(
                x=[v for _, v in items], y=[labels.get(k, k) for k, _ in items], orientation="h",
                marker_color=[SEV_COLORS["critical"] if abs(v) >= 3.5 else COLORS["primary"] for _, v in items],
                hovertemplate="z = %{x:.1f}<extra></extra>"))
            fig.add_vline(x=3.5, line=dict(color=SEV_COLORS["critical"], dash="dot", width=1))
            st.plotly_chart(style(fig, 230), use_container_width=True, config={"displayModeBar": False})
            st.caption("Robust z-score of the latest sample against the median/MAD of the last 30 minutes "
                       "(excluding the most recent 3). Red bars cross the 3.5σ anomaly threshold.")

    with right:
        st.markdown("#### Root-cause analysis")
        causes = ov.get("root_causes", [])
        if not causes:
            st.markdown('<div class="card"><h4>No active anomaly</h4><div class="muted">'
                        'Inject a fault from the Chaos Lab to see the engine correlate metrics and logs.</div></div>',
                        unsafe_allow_html=True)
        for i, c in enumerate(causes):
            color = SEV_COLORS["critical"] if i == 0 else SEV_COLORS["medium"]
            ev = "".join(f'<div class="ev">• {e}</div>' for e in c["evidence"])
            st.markdown(f'<div class="card" style="border-left:3px solid {color}">'
                        f'<h4>{"Most likely: " if i == 0 else ""}{c["title"]}</h4>'
                        f'<div class="muted">Confidence {c["confidence"]:.0%}</div>{ev}'
                        f'<div class="ev" style="margin-top:6px"><b>Action:</b> {c["action"]}</div></div>',
                        unsafe_allow_html=True)
            st.progress(c["confidence"])
        errs = ov.get("log_errors") or (api(ML_URL, "/api/logs", minutes=3, limit=1) or {}).get("error_types", {})
        if errs:
            st.markdown("#### Errors in logs (last 3 min)")
            e = pd.Series(errs).sort_values()
            fig = go.Figure(go.Bar(x=e.values, y=e.index, orientation="h", marker_color=COLORS["errors"]))
            st.plotly_chart(style(fig, 40 + 28 * len(e)), use_container_width=True, config={"displayModeBar": False})

    st.markdown("#### Detected anomalies")
    if anomalies:
        rows = [{"Time": ts_local(a["timestamp"]), "Severity": a["severity"], "Score": a["score"],
                 "Signals": ", ".join(f"{k} ({v:+.1f}σ)" for k, v in a["signals"].items()),
                 "CPU %": a["values"].get("cpu"), "Error %": a["values"].get("error_ratio", 0) * 100,
                 "p95 ms": a["values"].get("p95_latency", 0) * 1000} for a in reversed(anomalies)]
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True, height=260, column_config={
            "Score": st.column_config.ProgressColumn(min_value=0, max_value=1, format="%.2f"),
            "Error %": st.column_config.NumberColumn(format="%.1f"),
            "p95 ms": st.column_config.NumberColumn(format="%.0f")})
    else:
        st.success(f"No anomalies in the last {window} minutes.")


@st.fragment(run_every=RUN_EVERY)
def forecast_page():
    c = st.columns([1, 1, 1, 3])
    metric = c[0].selectbox("Metric", ["memory", "cpu"], format_func=str.upper)
    horizon = c[1].selectbox("Horizon", [15, 30, 60], index=1, format_func=lambda m: f"{m} min")
    threshold = c[2].number_input("Alert threshold %", 50, 100, 90, step=5)
    fc = api(ML_URL, "/api/forecast", timeout=10, metric=metric, horizon_min=horizon, threshold=threshold)
    if not fc or not fc.get("points"):
        st.info("Collecting history: the forecast needs about 10 minutes of data.")
        return
    hist = pd.DataFrame(fc["history"])
    pts = pd.DataFrame(fc["points"])
    hist["time"], pts["time"] = to_local(hist["timestamp"]), to_local(pts["timestamp"])
    color = COLORS[metric]
    fig = go.Figure([
        go.Scatter(x=hist["time"], y=hist["value"], name="Observed", line=dict(color=color, width=2)),
        go.Scatter(x=pts["time"], y=pts["upper"], line=dict(width=0), hoverinfo="skip", showlegend=False),
        go.Scatter(x=pts["time"], y=pts["lower"], fill="tonexty", fillcolor=rgba(color, 0.13), line=dict(width=0),
                   name="80% interval", hoverinfo="skip"),
        go.Scatter(x=pts["time"], y=pts["value"], name="Forecast", line=dict(color=color, width=2, dash="dash")),
    ])
    fig.add_hline(y=threshold, line=dict(color=SEV_COLORS["critical"], dash="dot", width=1),
                  annotation_text=f"threshold {threshold}%", annotation_font_color=SEV_COLORS["critical"])
    fig = style(fig, 420)
    fig.update_layout(showlegend=True, legend=dict(orientation="h", y=1.06, x=0))
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})

    k = st.columns(4)
    k[0].metric("Now", f"{hist['value'].iloc[-1]:.1f}%")
    k[1].metric(f"In {horizon} min", f"{pts['value'].iloc[-1]:.1f}%",
                f"{pts['value'].iloc[-1] - hist['value'].iloc[-1]:+.1f} pts", delta_color="inverse")
    if fc.get("breach_at"):
        mins = (fc["breach_at"] - time.time()) / 60
        k[2].metric("Threshold breach", f"~{max(mins, 0):.0f} min", ts_local(fc["breach_at"], "%H:%M"),
                    delta_color="off")
    else:
        k[2].metric("Threshold breach", "Not expected", f"within {horizon} min", delta_color="off")
    k[3].metric("Model", fc["model"].replace("_", " "), f"RMSE {fc.get('rmse', 0):.2f}", delta_color="off")
    st.caption("Holt-Winters exponential smoothing with a damped additive trend; additive seasonality "
               "(5-minute load cycle) is used once two full cycles of history exist.")


@st.fragment(run_every=RUN_EVERY)
def incidents_page():
    data = (api(ML_URL, "/api/incidents", limit=200) or {}).get("incidents", [])
    open_ = [i for i in data if i["status"] == "open"]
    k = st.columns(4)
    k[0].metric("Open", len(open_))
    k[1].metric("Critical (all time)", sum(i["severity"] == "critical" for i in data))
    resolved = [i for i in data if i["status"] == "resolved"]
    mttr = sum(i["duration_s"] for i in resolved) / len(resolved) / 60 if resolved else 0
    k[2].metric("MTTR", f"{mttr:.1f} min" if resolved else "—")
    k[3].metric("Total recorded", len(data))

    if open_:
        st.markdown("#### Open incidents")
    for inc in open_:
        color = SEV_COLORS[inc["severity"]]
        ev = "".join(f'<div class="ev">• {e}</div>' for e in inc["evidence"])
        cols = st.columns([6, 1])
        cols[0].markdown(
            f'<div class="card" style="border-left:3px solid {color}">{pill(inc["severity"].upper(), color)} '
            f'<span class="muted">#{inc["id"]} · opened {ts_local(inc["opened_at"])} · '
            f'{inc["duration_s"] / 60:.1f} min · confidence {inc["confidence"]:.0%}</span>'
            f'<h4 style="margin-top:6px">{inc["title"]}</h4>{ev}'
            f'<div class="ev" style="margin-top:6px"><b>Action:</b> {inc["action"]}</div></div>',
            unsafe_allow_html=True)
        if cols[1].button("Resolve", key=f"res{inc['id']}", use_container_width=True):
            api(ML_URL, f"/api/incidents/{inc['id']}/resolve", method="post")
            st.rerun(scope="fragment")

    st.markdown("#### History")
    if data:
        df = pd.DataFrame([{
            "ID": i["id"], "Opened": ts_local(i["opened_at"], "%d %b %H:%M:%S"), "Severity": i["severity"],
            "Root cause": i["title"], "Confidence": i["confidence"], "Duration (min)": round(i["duration_s"] / 60, 1),
            "Status": i["status"]} for i in data])
        st.dataframe(df, use_container_width=True, hide_index=True, height=360, column_config={
            "Confidence": st.column_config.ProgressColumn(min_value=0, max_value=1, format="%.2f")})
        st.download_button("Export CSV", df.to_csv(index=False).encode(), "incidents.csv", "text/csv")
    else:
        st.success("No incidents recorded yet.")


@st.fragment(run_every=RUN_EVERY)
def logs_page():
    c = st.columns([2, 2, 1])
    levels = c[0].multiselect("Levels", ["critical", "error", "warning", "info"], default=["error", "warning"])
    search = c[1].text_input("Search", placeholder="e.g. db_connection or /api/orders")
    limit = c[2].selectbox("Rows", [100, 200, 500], index=1)
    data = api(ML_URL, "/api/logs", levels=",".join(levels), limit=limit, minutes=window)
    if not data:
        st.error("Could not reach Loki through the ML engine.")
        return
    counts = data["levels"]
    k = st.columns(4)
    for col, lvl in zip(k, ["critical", "error", "warning", "info"]):
        col.metric(f"{lvl} ({window}m)", f"{counts.get(lvl, 0):,}")
    logs = pd.DataFrame(data["logs"])
    if logs.empty:
        st.info("No log lines match.")
        return
    if search:
        mask = logs.apply(lambda r: search.lower() in " ".join(str(v) for v in r.values).lower(), axis=1)
        logs = logs[mask]
    logs["Time"] = to_local(logs["timestamp"]).dt.strftime("%H:%M:%S")
    view = logs[["Time", "level", "category", "message", "endpoint", "error_type"]].rename(
        columns=str.capitalize).rename(columns={"Error_type": "Error type"})

    def tint(row):
        color = {"critical": "#EF444433", "error": "#EF44441F", "warning": "#EAB3081A"}.get(row["Level"], "")
        return [f"background-color: {color}" if color else ""] * len(row)

    st.dataframe(view.style.apply(tint, axis=1), use_container_width=True, hide_index=True, height=520)


def chaos_page():
    st.markdown('<div class="muted">Inject a fault, then watch the Overview and Anomalies pages: the engine '
                'should detect it within ~30 s, open an incident with a root cause, and auto-resolve it about '
                '2 minutes after you clear the fault.</div>', unsafe_allow_html=True)
    st.write("")
    status = api(BACKEND_URL, "/chaos")
    if not status:
        st.error("Backend is unreachable.")
        return
    cols = st.columns(4)
    for i, f in enumerate(status["faults"]):
        with cols[i % 4]:
            with st.container(border=True):
                st.markdown(f"**{f['id'].replace('-', ' ').title()}** "
                            + (pill("ACTIVE", SEV_COLORS["critical"]) if f["active"] else ""), unsafe_allow_html=True)
                st.caption(f["description"])
                new = st.toggle("Inject", value=f["active"], key=f"fault-{f['id']}")
                if new != f["active"]:
                    api(BACKEND_URL, f"/chaos/{f['id']}", method="post", active=str(new).lower())
                    st.rerun()
    st.write("")
    a, b = st.columns([1, 4])
    if a.button("Clear all faults", type="primary", use_container_width=True):
        api(BACKEND_URL, "/chaos/reset", method="post")
        for f in status["faults"]:
            st.session_state.pop(f"fault-{f['id']}", None)
        st.rerun()
    b.markdown(f'<div class="muted" style="padding-top:8px">Current synthetic load: '
               f'{status["request_rate"]:.1f} req/s</div>', unsafe_allow_html=True)


def alerts_page():
    s = api(ML_URL, "/api/alerts")
    if not s:
        st.error("ML engine is unreachable.")
        return
    c = st.columns(3)
    with c[0], st.container(border=True):
        st.markdown("**Email**")
        st.markdown(pill("ENABLED", "#22C55E") if s["email"]["enabled"] else pill("NOT CONFIGURED", COLORS["muted"]),
                    unsafe_allow_html=True)
        st.caption(f"To: {s['email']['to'] or '—'} via {s['email']['host']}")
    with c[1], st.container(border=True):
        st.markdown("**Webhook (Slack-compatible)**")
        st.markdown(pill("ENABLED", "#22C55E") if s["webhook"]["enabled"] else pill("NOT CONFIGURED", COLORS["muted"]),
                    unsafe_allow_html=True)
        st.caption("Posts `{\"text\": ...}` to ALERT_WEBHOOK_URL")
    with c[2], st.container(border=True):
        st.markdown("**Policy**")
        st.markdown(pill(f"≥ {s['min_severity'].upper()}", SEV_COLORS.get(s["min_severity"], COLORS["muted"])),
                    unsafe_allow_html=True)
        st.caption("Alert on new incidents and escalations at or above this severity, and on resolution.")
    st.info("Alerts are sent by the ML engine, so they fire even when no one has the dashboard open. "
            "Configure them in `.env` (see `.env.example`) and restart: `docker compose up -d ml-model`.")
    if st.button("Send test alert"):
        s = api(ML_URL, "/api/alerts/test", method="post", timeout=20) or s
    st.markdown("#### Recent notifications")
    if s["recent"]:
        st.dataframe(pd.DataFrame([{"Time": ts_local(r["time"]), "Channel": r["channel"], "Subject": r["subject"],
                                    "Delivered": "✓" if r["ok"] else "✗", "Error": r["error"] or ""}
                                   for r in s["recent"]]), use_container_width=True, hide_index=True)
    else:
        st.caption("Nothing sent yet.")


SUBTITLES = {
    "Overview": "Live golden signals, health score and AI insights",
    "Anomalies & RCA": "Multivariate anomaly detection and ranked root-cause hypotheses",
    "Forecast": "Capacity forecasting with prediction intervals",
    "Incidents": "Automatically opened, deduplicated and resolved incidents",
    "Logs": "Structured logs from Loki",
    "Chaos Lab": "Inject failures into the backend to exercise the pipeline",
    "Alerts": "Notification channels and delivery history",
}
header(page, SUBTITLES[page])
{"Overview": overview_page, "Anomalies & RCA": anomalies_page, "Forecast": forecast_page,
 "Incidents": incidents_page, "Logs": logs_page, "Chaos Lab": chaos_page, "Alerts": alerts_page}[page]()
