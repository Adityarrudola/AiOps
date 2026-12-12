import numpy as np
import pandas as pd

from app import analytics


def make_frame(n=120, step=15, spike_at=None, spike=None, seed=0):
    rng = np.random.default_rng(seed)
    t = np.arange(n) * step + 1_700_000_000
    df = pd.DataFrame({
        "cpu": 30 + rng.normal(0, 2, n),
        "memory": 55 + rng.normal(0, 0.5, n),
        "rps": 3 + rng.normal(0, 0.2, n),
        "error_ratio": np.clip(0.02 + rng.normal(0, 0.004, n), 0, 1),
        "p95_latency": 0.12 + rng.normal(0, 0.01, n),
        "queue": 5 + rng.normal(0, 1, n),
    }, index=t.astype(float))
    if spike_at is not None:
        for col, val in spike.items():
            df.iloc[spike_at:, df.columns.get_loc(col)] = val
    return df


def test_build_frame_aligns_series():
    df = analytics.build_frame({"cpu": [(0, 1), (15, 2)], "memory": [(0, 3), (16, 4)]})
    assert list(df.columns) == ["cpu", "memory"]
    assert len(df) == 2


def test_normal_data_has_few_anomalies():
    res = analytics.detect_anomalies(make_frame())
    assert res.model == "isolation_forest+robust_z"
    assert len(res.points) <= 3


def test_cpu_spike_is_detected_and_explained():
    res = analytics.detect_anomalies(make_frame(spike_at=115, spike={"cpu": 96.0, "p95_latency": 0.9}))
    recent = [p for p in res.points if p.timestamp >= 1_700_000_000 + 115 * 15]
    assert len(recent) == 5
    assert all("cpu" in p.signals for p in recent)
    assert analytics.severity_for(recent[-1].values, recent[-1].signals) == "critical"


def test_root_cause_prefers_log_evidence():
    signals = {"error_ratio": 12.0}
    ranked = analytics.rank_root_causes(signals, {"db_connection_fail": 40, "timeout": 2})
    assert ranked[0]["id"] == "db"
    assert ranked[0]["confidence"] > 0.6


def test_root_cause_cpu():
    ranked = analytics.rank_root_causes({"cpu": 20.0, "p95_latency": 8.0, "queue": 5.0}, {"timeout": 10})
    assert ranked[0]["id"] == "cpu"


def test_memory_leak_trend_detected():
    s = pd.Series(np.linspace(50, 80, 40), index=np.arange(40) * 15.0)
    assert analytics.slope_per_second(s) > 0.05
    ranked = analytics.rank_root_causes({"memory": 6.0}, {}, {"memory": 0.08})
    assert ranked[0]["id"] == "memory"


def test_forecast_follows_trend_and_breach():
    idx = np.arange(240) * 15.0 + 1_700_000_000
    s = pd.Series(50 + idx * 0 + np.arange(240) * 0.1, index=idx)
    fc = analytics.forecast(s, horizon_s=1800)
    assert fc["points"] and fc["points"][-1]["value"] > s.iloc[-1]
    assert all(p["lower"] <= p["value"] <= p["upper"] for p in fc["points"])
    assert analytics.time_to_threshold(fc["points"], 75) is not None


def test_health_score_penalises():
    good = analytics.health_score({"cpu": 30, "memory": 50, "error_ratio": 0.01, "p95_latency": 0.1}, [])
    bad = analytics.health_score({"cpu": 97, "memory": 92, "error_ratio": 0.4, "p95_latency": 2.0},
                                 [{"severity": "critical"}])
    assert good["score"] == 100 and good["status"] == "healthy"
    assert bad["score"] < 40 and bad["status"] == "critical"
