"""AIOps ML engine: continuously analyses metrics + logs, manages incidents, serves the dashboard API."""
import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException, Query
from prometheus_client import Counter, Gauge, make_asgi_app

from app import alerts, analytics, sources, store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("ml-engine")

ANALYSIS_INTERVAL_S = int(os.getenv("ANALYSIS_INTERVAL_S", "15"))
WINDOW_MIN = int(os.getenv("ANALYSIS_WINDOW_MIN", "30"))
ACTIVE_WINDOW_S = 60  # anomalies newer than this keep an incident open

HEALTH = Gauge("aiops_health_score", "Current AIOps health score (0-100)")
ANOMALY_SCORE = Gauge("aiops_anomaly_score", "Anomaly score of the latest sample (0-1)")
INCIDENTS_OPENED = Counter("aiops_incidents_opened_total", "Incidents opened", ["cause", "severity"])
OPEN_INCIDENTS = Gauge("aiops_open_incidents", "Currently open incidents")
ANALYSIS_DURATION = Gauge("aiops_analysis_duration_seconds", "Duration of the last analysis cycle")

# Latest analysis snapshot, served by the API without recomputing per request.
snapshot: dict = {"updated_at": None, "latest": {}, "anomalies": [], "root_causes": [],
                  "health": analytics.health_score({}, []), "model": "none", "baseline": {}, "z": {}}


def analyse_once() -> None:
    started = time.time()
    df = analytics.build_frame(sources.fetch_signals(WINDOW_MIN))
    if df.empty:
        snapshot.update(updated_at=time.time(), latest={}, anomalies=[], root_causes=[])
        return

    result = analytics.detect_anomalies(df)
    log_errors = sources.loki_error_types(minutes=3)
    trends = {"memory": analytics.slope_per_second(df["memory"])} if "memory" in df else {}

    now = df.index.max()
    active = [p for p in result.points if p.timestamp >= now - ACTIVE_WINDOW_S]
    active_signals: dict = {}
    for p in active:
        for sig, z in p.signals.items():
            if abs(z) > abs(active_signals.get(sig, 0)):
                active_signals[sig] = z
    causes = analytics.rank_root_causes(active_signals, log_errors, trends) if active else []

    if active and causes:
        latest_point = active[-1]
        severity = analytics.severity_for(latest_point.values, active_signals)
        cause = causes[0]
        incident = store.upsert(cause, severity, active_signals, max(p.score for p in active),
                                analytics.SEVERITY_RANK)
        if incident["opened_at"] >= started - 1:
            INCIDENTS_OPENED.labels(cause=cause["id"], severity=severity).inc()
            log.warning("Incident #%s opened: %s (%s)", incident["id"], cause["title"], severity)
        min_rank = analytics.SEVERITY_RANK.get(alerts.ALERT_MIN_SEVERITY, 2)
        sev_rank = analytics.SEVERITY_RANK[incident["severity"]]
        already = analytics.SEVERITY_RANK.get(incident["alerted_severity"] or "", -1)
        if sev_rank >= min_rank and sev_rank > already:
            alerts.notify(incident, "opened" if already < 0 else "escalated")
            store.mark_alerted(incident["id"], incident["severity"])

    for inc in store.resolve_stale():
        log.info("Incident #%s auto-resolved after %ss", inc["id"], inc["duration_s"])
        if inc["alerted_severity"]:
            alerts.notify(inc, "resolved")

    open_incidents = store.list_incidents("open")
    latest = {k: float(v) for k, v in df.iloc[-1].items()}
    health = analytics.health_score(latest, open_incidents)

    HEALTH.set(health["score"])
    ANOMALY_SCORE.set(active[-1].score if active else 0)
    OPEN_INCIDENTS.set(len(open_incidents))
    ANALYSIS_DURATION.set(time.time() - started)
    z_frame = result.z_frame if result.z_frame is not None else df * 0
    signals = {"timestamps": [float(t) for t in df.index],
               "series": {c: {"values": [round(float(v), 4) for v in df[c]],
                              "z": [round(float(v), 2) for v in z_frame[c]]} for c in df.columns}}
    snapshot.update(
        updated_at=time.time(), latest=latest, signals=signals, health=health, model=result.model,
        baseline=result.baseline, z=result.latest_z, root_causes=causes, log_errors=log_errors,
        anomalies=[dict(timestamp=p.timestamp, score=p.score, signals=p.signals, values=p.values,
                        severity=analytics.severity_for(p.values, p.signals)) for p in result.points],
    )


async def analysis_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(analyse_once)
        except Exception:
            log.exception("Analysis cycle failed")
        await asyncio.sleep(ANALYSIS_INTERVAL_S)


@asynccontextmanager
async def lifespan(_: FastAPI):
    store.init()
    task = asyncio.create_task(analysis_loop())
    yield
    task.cancel()


app = FastAPI(title="AIOps ML Engine", lifespan=lifespan)
app.mount("/metrics", make_asgi_app())


@app.get("/health")
def health():
    return {"status": "ok", "last_analysis": snapshot["updated_at"]}


@app.get("/api/overview")
def overview():
    open_incidents = store.list_incidents("open")
    return {
        "updated_at": snapshot["updated_at"],
        "health": snapshot["health"],
        "latest": snapshot["latest"],
        "baseline": snapshot["baseline"],
        "z": snapshot["z"],
        "model": snapshot["model"],
        "open_incidents": len(open_incidents),
        "root_causes": snapshot["root_causes"],
        "insights": build_insights(open_incidents),
    }


def build_insights(open_incidents) -> list:
    out = []
    for cause in snapshot["root_causes"]:
        out.append({"level": "critical" if cause["confidence"] >= 0.6 else "warning",
                    "text": f"Likely root cause: {cause['title']} ({cause['confidence']:.0%} confidence)"})
    mem_trend = snapshot.get("z", {})
    latest = snapshot["latest"]
    if latest.get("memory", 0) > 75 and mem_trend.get("memory", 0) > 2:
        out.append({"level": "warning", "text": f"Memory at {latest['memory']:.0f}% and above its baseline; "
                                                "see the forecast for time to exhaustion."})
    if not out and not open_incidents:
        out.append({"level": "ok", "text": "All signals are within their learned baselines."})
    return out


@app.get("/api/signals")
def signals():
    """All analysed signals over the analysis window, with each point's robust z-score."""
    return snapshot.get("signals") or {"timestamps": [], "series": {}}


@app.get("/api/anomalies")
def anomalies(minutes: int = Query(15, ge=1, le=60)):
    cutoff = time.time() - minutes * 60
    return {"model": snapshot["model"], "anomalies": [a for a in snapshot["anomalies"] if a["timestamp"] >= cutoff]}


@app.get("/api/forecast")
def forecast(metric: str = Query("cpu", pattern="^(cpu|memory)$"),
             horizon_min: int = Query(30, ge=5, le=120), threshold: float = Query(90, ge=1, le=100)):
    history = sources.prom_range(sources.QUERIES[metric], minutes=60, step=15)
    if not history:
        return {"metric": metric, "model": "insufficient_data", "history": [], "points": []}
    import pandas as pd
    s = pd.Series({t: v for t, v in history})
    result = analytics.forecast(s, horizon_s=horizon_min * 60)
    breach = analytics.time_to_threshold(result["points"], threshold)
    return {"metric": metric, **result, "threshold": threshold,
            "breach_at": breach, "history": [{"timestamp": t, "value": v} for t, v in history]}


@app.get("/api/incidents")
def incidents(status: Optional[str] = Query(None, pattern="^(open|resolved)$"), limit: int = Query(100, le=500)):
    rows = store.list_incidents(status, limit)
    return {"incidents": rows}


@app.post("/api/incidents/{incident_id}/resolve")
def resolve_incident(incident_id: int):
    inc = store.resolve(incident_id)
    if not inc:
        raise HTTPException(404, "Incident not found")
    return inc


@app.get("/api/logs")
def logs(levels: str = "", limit: int = Query(200, le=1000), minutes: int = Query(15, le=120)):
    wanted = [l for l in levels.split(",") if l]
    return {
        "levels": sources.loki_level_counts(minutes),
        "error_types": sources.loki_error_types(minutes),
        "logs": sources.loki_recent(wanted, limit, minutes),
    }


@app.get("/api/alerts")
def alert_status():
    return alerts.status()


@app.post("/api/alerts/test")
def alert_test():
    fake = {"id": 0, "title": "Test alert from AIOps platform", "severity": "medium", "opened_at": time.time(),
            "confidence": 1.0, "evidence": ["This is a test notification."], "action": "No action needed."}
    alerts.notify(fake, "test")
    return alerts.status()
