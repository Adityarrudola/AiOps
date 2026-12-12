"""Pure analytics: anomaly detection, root-cause ranking, forecasting and health scoring.

Nothing in this module does I/O, so it can be unit-tested with synthetic data.
"""
from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

# Signals the engine reasons about, with the smallest deviation that is still meaningful
# (keeps the robust z-score from exploding when a metric is flat, e.g. a 0 error rate).
SIGNALS: Dict[str, dict] = {
    "cpu": dict(label="CPU usage", unit="%", mad_floor=2.0, hard_limit=90.0),
    "memory": dict(label="Memory usage", unit="%", mad_floor=1.0, hard_limit=90.0),
    "rps": dict(label="Request rate", unit="req/s", mad_floor=0.4, hard_limit=None),
    "error_ratio": dict(label="Error ratio", unit="", mad_floor=0.01, hard_limit=0.15),
    "p95_latency": dict(label="p95 latency", unit="s", mad_floor=0.02, hard_limit=1.0),
    "queue": dict(label="Queue depth", unit="", mad_floor=2.0, hard_limit=None),
}
Z_THRESHOLD = 3.5        # deviation needed for a signal to count as abnormal
BASELINE_EXCLUDE_S = 180  # the most recent window is scored, not learned from
MIN_BASELINE_POINTS = 20


@dataclass
class AnomalyPoint:
    timestamp: float
    score: float                      # 0..1, higher = more anomalous
    signals: Dict[str, float]         # signal -> robust z-score (only abnormal ones)
    values: Dict[str, float]


@dataclass
class DetectionResult:
    points: List[AnomalyPoint] = field(default_factory=list)
    latest_z: Dict[str, float] = field(default_factory=dict)
    baseline: Dict[str, float] = field(default_factory=dict)
    model: str = "none"
    z_frame: Optional[pd.DataFrame] = None


def build_frame(series: Dict[str, Sequence[Tuple[float, float]]], step: float = 15.0) -> pd.DataFrame:
    """Align raw Prometheus (timestamp, value) series onto a common time grid."""
    cols = {}
    for name, points in series.items():
        if not points:
            continue
        s = pd.Series({round(float(t) / step) * step: float(v) for t, v in points})
        cols[name] = s[~s.index.duplicated()]
    if not cols:
        return pd.DataFrame()
    df = pd.DataFrame(cols).sort_index()
    df = df.replace([np.inf, -np.inf], np.nan).ffill().bfill()
    return df.dropna(how="all")


def _robust_stats(baseline: pd.DataFrame) -> Tuple[pd.Series, pd.Series]:
    median = baseline.median()
    mad = (baseline - median).abs().median() * 1.4826
    floors = pd.Series({c: SIGNALS.get(c, {}).get("mad_floor", 1e-6) for c in baseline.columns})
    return median, np.maximum(mad, floors)


def detect_anomalies(df: pd.DataFrame, contamination: float = 0.03) -> DetectionResult:
    """Score every row against a baseline learned from older data.

    A point is anomalous when the multivariate IsolationForest flags it *and* at least one
    signal deviates by Z_THRESHOLD robust standard deviations, or when a hard limit is
    breached. Requiring both keeps the forest's false positives from becoming alerts while
    the z-scores say *which* signals are responsible.
    """
    result = DetectionResult()
    if df.empty or len(df) < 8:
        return result

    cutoff = df.index.max() - BASELINE_EXCLUDE_S
    baseline = df[df.index <= cutoff]
    if len(baseline) < MIN_BASELINE_POINTS:
        baseline = df  # cold start: learn from everything we have
    median, scale = _robust_stats(baseline)
    z = (df - median) / scale
    result.baseline = {k: float(v) for k, v in median.items()}
    result.latest_z = {k: float(v) for k, v in z.iloc[-1].items()}
    result.z_frame = z

    forest_flags = pd.Series(False, index=df.index)
    forest_scores = pd.Series(0.0, index=df.index)
    if len(baseline) >= MIN_BASELINE_POINTS:
        forest = IsolationForest(n_estimators=150, contamination=contamination, random_state=42)
        forest.fit(((baseline - median) / scale).values)
        raw = forest.decision_function(z.values)       # < 0 means outlier
        forest_flags = pd.Series(raw < 0, index=df.index)
        forest_scores = pd.Series(np.clip(-raw * 4, 0, 1), index=df.index)
        result.model = "isolation_forest+robust_z"
    else:
        result.model = "robust_z"

    for ts, row in df.iterrows():
        zrow = z.loc[ts]
        abnormal = {}
        for sig in df.columns:
            # Only upward moves are harmful, except request rate where a collapse matters too.
            dev = zrow[sig] if sig != "rps" else abs(zrow[sig])
            limit = SIGNALS.get(sig, {}).get("hard_limit")
            if dev >= Z_THRESHOLD or (limit is not None and row[sig] >= limit):
                abnormal[sig] = round(float(zrow[sig]), 2)
        if not abnormal:
            continue
        hard = any(SIGNALS.get(s, {}).get("hard_limit") is not None and row[s] >= SIGNALS[s]["hard_limit"]
                   for s in abnormal)
        strong = max(abs(v) for v in abnormal.values()) >= Z_THRESHOLD * 1.5
        if forest_flags[ts] or hard or strong or result.model == "robust_z":
            score = max(float(forest_scores[ts]), min(max(abs(v) for v in abnormal.values()) / 10, 1.0))
            result.points.append(AnomalyPoint(
                timestamp=float(ts), score=round(score, 3), signals=abnormal,
                values={k: round(float(v), 4) for k, v in row.items()},
            ))
    return result


def severity_for(values: Dict[str, float], signals: Dict[str, float]) -> str:
    if (values.get("error_ratio", 0) >= 0.30 or values.get("cpu", 0) >= 95
            or values.get("memory", 0) >= 95 or values.get("p95_latency", 0) >= 2.0):
        return "critical"
    if any(abs(v) >= 6 for v in signals.values()) or values.get("error_ratio", 0) >= 0.15 \
            or values.get("cpu", 0) >= 90 or values.get("memory", 0) >= 90:
        return "high"
    return "medium"


SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}

# Root-cause hypotheses: metric evidence (signal must be abnormal) and log evidence
# (error_type seen in recent logs), each with a weight. Confidence is the weighted share
# of evidence present, so a hypothesis backed by both metrics and logs ranks highest.
HYPOTHESES = [
    dict(id="db", title="Database connectivity failure",
         metrics={"error_ratio": 2}, logs={"db_connection_fail": 4},
         action="Check database health and connection pool; fail over or restart the DB."),
    dict(id="cpu", title="CPU saturation",
         metrics={"cpu": 3, "p95_latency": 1, "queue": 1}, logs={"timeout": 1},
         action="Scale out the service or find the hot code path; check for runaway jobs."),
    dict(id="memory", title="Memory leak",
         metrics={"memory": 3, "p95_latency": 1}, logs={"out_of_memory": 2}, trend="memory",
         action="Capture a heap profile and restart the pod before it is OOM-killed."),
    dict(id="dependency", title="Slow downstream dependency",
         metrics={"p95_latency": 2}, logs={"upstream_timeout": 3}, absent="cpu",
         action="Inspect the payment/search dependency; add timeouts and a circuit breaker."),
    dict(id="traffic", title="Traffic surge",
         metrics={"rps": 3, "queue": 1}, logs={"rate_limited": 2},
         action="Scale horizontally; confirm the surge is legitimate (not a bot or retry storm)."),
    dict(id="network", title="Network instability / packet loss",
         metrics={"error_ratio": 1}, logs={"network_drop": 4},
         action="Check node network, DNS and service mesh; look for a bad node or link."),
    dict(id="disk", title="Disk / I/O pressure",
         metrics={"p95_latency": 1}, logs={"io_error": 4},
         action="Free disk space or expand the volume; check for log or temp-file growth."),
    dict(id="deadlock", title="Thread contention / deadlock",
         metrics={"p95_latency": 3, "queue": 1}, logs={"timeout": 1}, absent="cpu",
         action="Take a thread dump; look for lock ordering problems or a blocked pool."),
]


def rank_root_causes(signals: Dict[str, float], log_errors: Dict[str, int],
                     trends: Optional[Dict[str, float]] = None, top: int = 3) -> List[dict]:
    """Rank root-cause hypotheses for the current set of abnormal signals and log errors."""
    trends = trends or {}
    total_logs = sum(log_errors.values()) or 1
    ranked = []
    for h in HYPOTHESES:
        weight = sum(h["metrics"].values()) + sum(h["logs"].values())
        got, evidence = 0.0, []
        for sig, w in h["metrics"].items():
            if sig in signals:
                # Weak deviations count partially; a 2x-threshold deviation counts fully.
                got += w * min(1.0, abs(signals[sig]) / (2 * Z_THRESHOLD))
                evidence.append(f"{SIGNALS[sig]['label']} abnormal (z={signals[sig]:+.1f})")
        for err, w in h["logs"].items():
            n = log_errors.get(err, 0)
            if n:
                share = n / total_logs
                got += w * min(1.0, 0.4 + share)
                evidence.append(f"{n} '{err}' errors in logs ({share:.0%} of errors)")
        if h.get("trend") and trends.get(h["trend"], 0) > 0.05:
            got += 1
            weight += 1
            evidence.append(f"{SIGNALS[h['trend']]['label']} rising steadily (+{trends[h['trend']] * 60:.1f}/min)")
        if h.get("absent") and h["absent"] in signals:
            got *= 0.5  # e.g. "dependency" is less likely when CPU explains the latency
        confidence = got / weight
        if confidence >= 0.3 and evidence:
            ranked.append(dict(id=h["id"], title=h["title"], confidence=round(confidence, 2),
                               evidence=evidence, action=h["action"]))
    ranked.sort(key=lambda r: r["confidence"], reverse=True)
    return ranked[:top]


def slope_per_second(series: pd.Series, window_s: float = 300) -> float:
    recent = series[series.index >= series.index.max() - window_s]
    if len(recent) < 5:
        return 0.0
    x = np.asarray(recent.index, dtype=float)
    return float(np.polyfit(x - x[0], recent.values.astype(float), 1)[0])


def forecast(series: pd.Series, horizon_s: int, step_s: int = 30, season_s: int = 300,
             bounds: Tuple[float, float] = (0.0, 100.0), min_points: int = 20) -> dict:
    """Holt-Winters forecast with an 80% prediction band.

    Uses additive seasonality when at least two full seasons of history exist (the demo
    load follows a 5-minute cycle), otherwise a damped-trend model.
    """
    from statsmodels.tsa.holtwinters import ExponentialSmoothing

    s = series.copy()
    s.index = pd.to_datetime(np.asarray(s.index, dtype=float), unit="s")
    s = s.resample(f"{step_s}s").mean().interpolate().dropna()
    if len(s) < min_points:  # too little history gives wild trend extrapolation
        return {"model": "insufficient_data", "points": []}

    period = max(2, season_s // step_s)
    seasonal = len(s) >= 2 * period + 2
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        model = ExponentialSmoothing(
            s.values, trend="add", damped_trend=True,
            seasonal="add" if seasonal else None,
            seasonal_periods=period if seasonal else None,
            initialization_method="estimated",
        ).fit()
    steps = max(1, horizon_s // step_s)
    pred = model.forecast(steps)
    sigma = float(np.std(model.resid)) if len(model.resid) else 0.0
    last = s.index[-1].timestamp()
    lo, hi = bounds
    points = []
    for i, p in enumerate(pred, start=1):
        band = 1.28 * sigma * np.sqrt(i)  # 80% interval widening with horizon
        points.append(dict(
            timestamp=last + i * step_s,
            value=float(np.clip(p, lo, hi)),
            lower=float(np.clip(p - band, lo, hi)),
            upper=float(np.clip(p + band, lo, hi)),
        ))
    return {"model": "holt_winters_seasonal" if seasonal else "holt_damped_trend",
            "rmse": round(sigma, 3), "points": points}


def time_to_threshold(points: List[dict], threshold: float) -> Optional[float]:
    for p in points:
        if p["value"] >= threshold:
            return p["timestamp"]
    return None


def health_score(latest: Dict[str, float], open_incidents: Sequence[dict]) -> dict:
    """0-100 score from weighted penalties; each component is reported so the score is explainable."""
    cpu = latest.get("cpu", 0.0)
    mem = latest.get("memory", 0.0)
    err = latest.get("error_ratio", 0.0)
    p95 = latest.get("p95_latency", 0.0)
    components = {
        "cpu": min(25.0, max(0.0, cpu - 70) * 0.85),
        "memory": min(20.0, max(0.0, mem - 75) * 0.8),
        "errors": min(35.0, max(0.0, err - 0.03) * 150),
        "latency": min(25.0, max(0.0, p95 - 0.25) * 20),
        "incidents": min(20.0, sum(8 if i["severity"] == "critical" else 5 if i["severity"] == "high" else 2
                                   for i in open_incidents)),
    }
    score = max(0.0, 100.0 - sum(components.values()))
    status = "healthy" if score >= 85 else "degraded" if score >= 60 else "critical"
    return {"score": round(score, 1), "status": status,
            "penalties": {k: round(v, 1) for k, v in components.items() if v > 0}}
