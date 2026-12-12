"""Thin clients for Prometheus and Loki."""
import json
import logging
import os
import time
from typing import Dict, List, Tuple

import requests

PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://prometheus:9090").rstrip("/")
LOKI_URL = os.getenv("LOKI_URL", "http://loki:3100").rstrip("/")
LOG_SELECTOR = os.getenv("LOG_SELECTOR", '{service="backend"}')

log = logging.getLogger("ml-engine.sources")
_session = requests.Session()

API = 'endpoint=~"/api/.*"'
QUERIES = {
    "cpu": "max(system_cpu_percent)",
    "memory": "max(system_memory_percent)",
    "rps": f"sum(rate(http_requests_total{{{API}}}[1m]))",
    "error_ratio": (f'(sum(rate(http_requests_total{{{API},status=~"5..|429"}}[1m])) or vector(0))'
                    f" / clamp_min(sum(rate(http_requests_total{{{API}}}[1m])), 0.001)"),
    "p95_latency": f"histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket{{{API}}}[1m])))",
    "queue": "max(app_queue_size)",
}


def prom_range(query: str, minutes: int, step: int = 15) -> List[Tuple[float, float]]:
    end = time.time()
    try:
        r = _session.get(f"{PROMETHEUS_URL}/api/v1/query_range", timeout=5, params={
            "query": query, "start": end - minutes * 60, "end": end, "step": step})
        r.raise_for_status()
        result = r.json()["data"]["result"]
        if not result:
            return []
        return [(float(t), float(v)) for t, v in result[0]["values"] if v not in ("NaN", "+Inf", "-Inf")]
    except (requests.RequestException, KeyError, ValueError) as exc:
        log.warning("Prometheus query failed (%s): %s", query[:60], exc)
        return []


def fetch_signals(minutes: int = 30, step: int = 15) -> Dict[str, List[Tuple[float, float]]]:
    return {name: prom_range(q, minutes, step) for name, q in QUERIES.items()}


def loki_error_types(minutes: int = 3) -> Dict[str, int]:
    """Count recent error/warning log lines per error_type (parsed from the JSON body)."""
    q = (f'sum by (error_type) (count_over_time({LOG_SELECTOR[:-1]}, level=~"error|critical|warning"}}'
         f' | json | error_type != "" [{minutes}m]))')
    try:
        r = _session.get(f"{LOKI_URL}/loki/api/v1/query", params={"query": q}, timeout=5)
        r.raise_for_status()
        return {row["metric"].get("error_type", "unknown"): int(float(row["value"][1]))
                for row in r.json()["data"]["result"]}
    except (requests.RequestException, KeyError, ValueError) as exc:
        log.warning("Loki error-type query failed: %s", exc)
        return {}


def loki_level_counts(minutes: int = 15) -> Dict[str, int]:
    q = f"sum by (level) (count_over_time({LOG_SELECTOR}[{minutes}m]))"
    try:
        r = _session.get(f"{LOKI_URL}/loki/api/v1/query", params={"query": q}, timeout=5)
        r.raise_for_status()
        return {row["metric"].get("level", "unknown"): int(float(row["value"][1]))
                for row in r.json()["data"]["result"]}
    except (requests.RequestException, KeyError, ValueError) as exc:
        log.warning("Loki level query failed: %s", exc)
        return {}


def loki_recent(levels: List[str], limit: int = 200, minutes: int = 15) -> List[dict]:
    selector = LOG_SELECTOR[:-1] + (f', level=~"{"|".join(levels)}"' if levels else "") + "}"
    try:
        r = _session.get(f"{LOKI_URL}/loki/api/v1/query_range", timeout=5, params={
            "query": selector, "limit": limit, "direction": "backward",
            "start": int((time.time() - minutes * 60) * 1e9)})
        r.raise_for_status()
        out = []
        for stream in r.json()["data"]["result"]:
            labels = stream["stream"]
            for ts, line in stream["values"]:
                try:
                    body = json.loads(line)
                except ValueError:
                    body = {"message": line}
                out.append({
                    "timestamp": int(ts) / 1e9,
                    "level": labels.get("level", body.get("level", "info")),
                    "category": labels.get("category", body.get("category", "")),
                    "message": body.get("message", ""),
                    "endpoint": body.get("endpoint"),
                    "error_type": body.get("error_type"),
                })
        out.sort(key=lambda x: x["timestamp"], reverse=True)
        return out[:limit]
    except (requests.RequestException, KeyError, ValueError) as exc:
        log.warning("Loki log query failed: %s", exc)
        return []
