"""Backend service: generates realistic synthetic traffic and exposes chaos-injection controls."""
import asyncio
import logging
import math
import random
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from prometheus_client import make_asgi_app

from app.logger import CHAOS_ACTIVE, logger, observability_logger

ENDPOINTS = ["/api/orders", "/api/users", "/api/payments", "/api/search", "/api/inventory"]
BASE_LATENCY_MS = {"/api/orders": 40, "/api/users": 15, "/api/payments": 80, "/api/search": 60, "/api/inventory": 25}
BASE_ERROR_RATE = 0.02

# Each fault: latency multiplier, extra error probability, and the errors it produces
# as (error_type, http_status, log category, affected endpoints or None for all).
FAULTS = {
    "cpu-spike": dict(latency=3.0, errors=0.10, kinds=[("timeout", 504, "performance", None)],
                      desc="Saturates CPU; requests queue and time out"),
    "memory-leak": dict(latency=1.8, errors=0.05, kinds=[("out_of_memory", 500, "system", None)],
                        desc="Memory grows steadily until the process degrades"),
    "db-outage": dict(latency=1.5, errors=0.60, kinds=[("db_connection_fail", 503, "db", ["/api/orders", "/api/inventory", "/api/payments"])],
                      desc="Database refuses connections"),
    "traffic-burst": dict(latency=2.0, errors=0.10, kinds=[("rate_limited", 429, "api", None), ("timeout", 504, "performance", None)],
                          desc="5x request volume hits the service"),
    "slow-api": dict(latency=8.0, errors=0.05, kinds=[("upstream_timeout", 504, "dependency", ["/api/payments", "/api/search"])],
                     desc="A downstream dependency becomes slow"),
    "disk-pressure": dict(latency=2.5, errors=0.05, kinds=[("io_error", 500, "system", None)],
                          desc="Disk is nearly full; writes stall"),
    "thread-deadlock": dict(latency=15.0, errors=0.40, kinds=[("timeout", 504, "performance", None)],
                            desc="Worker threads block on each other"),
    "packet-loss": dict(latency=1.3, errors=0.25, kinds=[("network_drop", 502, "network", None)],
                        desc="Intermittent network packet loss"),
}

state = {fault: False for fault in FAULTS}
traffic = {"base_rate": 3.0}


def set_fault(fault: str, active: bool) -> None:
    state[fault] = active
    CHAOS_ACTIVE.labels(fault=fault).set(1 if active else 0)
    scanner = observability_logger.metrics_scanner
    if fault == "cpu-spike":
        scanner.force_cpu_spike = active
    elif fault == "memory-leak":
        scanner.force_memory_leak = active
    observability_logger.log_event(
        logging.WARNING if active else logging.INFO,
        f"Chaos fault '{fault}' {'injected' if active else 'cleared'}",
        category="chaos",
    )


async def seasonal_load() -> None:
    """Sine-wave load with a 5-minute period, so dashboards show a visible daily-style cycle."""
    start = time.time()
    while True:
        phase = ((time.time() - start) / 300) * 2 * math.pi
        traffic["base_rate"] = 3.0 + 2.0 * math.sin(phase)
        observability_logger.set_gauge("active_users", int(current_rate() * 12))
        await asyncio.sleep(5)


def current_rate() -> float:
    return traffic["base_rate"] * (5.0 if state["traffic-burst"] else 1.0)


def simulate_request() -> None:
    endpoint = random.choice(ENDPOINTS)
    active = [FAULTS[f] for f, on in state.items() if on]

    latency_factor, error_prob, candidates = 1.0, BASE_ERROR_RATE, []
    for fault in active:
        latency_factor *= fault["latency"]
        error_prob += fault["errors"]
        candidates += [k for k in fault["kinds"] if k[3] is None or endpoint in k[3]]

    latency = BASE_LATENCY_MS[endpoint] * latency_factor * random.lognormvariate(0, 0.35)
    observability_logger.set_gauge("queue_size", int(current_rate() * latency_factor * random.uniform(0.5, 1.5)))

    if random.random() < min(error_prob, 0.95):
        error_type, status, category, _ = random.choice(
            candidates or [("internal_error", 500, "api", None), ("not_found", 404, "api", None)]
        )
        observability_logger.log_event(
            logging.ERROR if status >= 500 else logging.WARNING, f"{error_type.replace('_', ' ').capitalize()} on {endpoint}",
            category=category, error_type=error_type, endpoint=endpoint,
        )
        observability_logger.log_request(endpoint, "GET", status, latency, error_type=error_type)
    else:
        if latency > 1000:
            observability_logger.log_event(
                logging.WARNING, f"Slow response on {endpoint}: {latency:.0f}ms",
                category="performance", endpoint=endpoint,
            )
        observability_logger.log_request(endpoint, "GET", 200, latency)


async def traffic_generator() -> None:
    await asyncio.sleep(3)
    logger.info("Synthetic traffic generator started", extra={"category": "system"})
    while True:
        try:
            simulate_request()
        except Exception:
            logger.exception("Traffic generator iteration failed", extra={"category": "system"})
        await asyncio.sleep(random.expovariate(current_rate()))


@asynccontextmanager
async def lifespan(_: FastAPI):
    observability_logger.start_scanning()
    for fault in FAULTS:
        CHAOS_ACTIVE.labels(fault=fault).set(0)
    tasks = [asyncio.create_task(seasonal_load()), asyncio.create_task(traffic_generator())]
    logger.info("Backend started", extra={"category": "system"})
    yield
    for task in tasks:
        task.cancel()
    observability_logger.stop_scanning()


app = FastAPI(title="AIOps Demo Backend", lifespan=lifespan)
app.mount("/metrics", make_asgi_app())


@app.middleware("http")
async def instrument(request: Request, call_next):
    path = request.url.path
    if path.startswith("/metrics") or path == "/health":
        return await call_next(request)
    start = time.perf_counter()
    response = await call_next(request)
    observability_logger.log_request(
        path, request.method, response.status_code, (time.perf_counter() - start) * 1000,
        request_id=request.headers.get("x-request-id", uuid.uuid4().hex[:12]),
    )
    return response


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/chaos")
def chaos_status():
    return {
        "faults": [{"id": f, "active": state[f], "description": FAULTS[f]["desc"]} for f in FAULTS],
        "request_rate": round(current_rate(), 2),
    }


@app.post("/chaos/reset")
def chaos_reset():
    for fault in FAULTS:
        if state[fault]:
            set_fault(fault, False)
    return chaos_status()


@app.post("/chaos/{fault}")
def chaos_toggle(fault: str, active: bool = True):
    if fault not in FAULTS:
        raise HTTPException(404, f"Unknown fault '{fault}'. Options: {', '.join(FAULTS)}")
    set_fault(fault, active)
    return {"fault": fault, "active": active}
