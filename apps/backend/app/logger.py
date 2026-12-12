"""Structured logging, Loki shipping and Prometheus metrics for the backend."""
import json
import logging
import os
import queue
import random
import threading
import time
import uuid
from typing import Optional

import psutil
import requests
from prometheus_client import Counter, Gauge, Histogram

SERVICE_NAME = os.getenv("SERVICE_NAME", "backend")
ENVIRONMENT = os.getenv("ENVIRONMENT", "development")
LOKI_URL = os.getenv("LOKI_URL", "http://loki:3100").rstrip("/")

# --- Prometheus metrics -----------------------------------------------------
REQUEST_COUNT = Counter(
    "http_requests_total", "Total HTTP requests", ["method", "endpoint", "status", "error_type"]
)
REQUEST_LATENCY = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency",
    ["method", "endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
APP_QUEUE_SIZE = Gauge("app_queue_size", "Current request queue size")
APP_ACTIVE_USERS = Gauge("app_active_users", "Current simulated active users")
APP_THREAD_COUNT = Gauge("app_thread_count", "Active application threads")
CHAOS_ACTIVE = Gauge("chaos_fault_active", "1 if a chaos fault is injected", ["fault"])

SYSTEM_CPU = Gauge("system_cpu_percent", "System CPU usage percent")
SYSTEM_MEMORY = Gauge("system_memory_percent", "System memory usage percent")
NETWORK_IO_BYTES_SENT = Counter("network_io_bytes_sent_total", "Network bytes sent")
NETWORK_IO_BYTES_RECV = Counter("network_io_bytes_recv_total", "Network bytes received")
DISK_IO_READ_BYTES = Counter("disk_io_read_bytes_total", "Disk read bytes")
DISK_IO_WRITE_BYTES = Counter("disk_io_write_bytes_total", "Disk write bytes")

LOG_SHIP_FAILURES = Counter("log_ship_failures_total", "Log batches that failed to reach Loki")
LOG_LINES_SHIPPED = Counter("log_lines_shipped_total", "Log lines delivered to Loki")


class JSONFormatter(logging.Formatter):
    """Renders each record as one JSON object (the Loki line body)."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "timestamp": record.created,
            "level": record.levelname.lower(),
            "message": record.getMessage(),
            "service": SERVICE_NAME,
            "category": getattr(record, "category", "system"),
            "endpoint": getattr(record, "endpoint", None),
            "method": getattr(record, "method", None),
            "status": getattr(record, "status", None),
            "latency_ms": getattr(record, "latency", None),
            "request_id": getattr(record, "request_id", None),
            "error_type": getattr(record, "error_type", None),
        }
        if record.exc_info:
            entry["stack_trace"] = self.formatException(record.exc_info)
        return json.dumps({k: v for k, v in entry.items() if v is not None}, default=str)


class LokiPushHandler(logging.Handler):
    """Queues records and ships them to Loki in batches from a background thread."""

    def __init__(self, url: str, batch_size: int = 200, flush_interval: float = 1.0):
        super().__init__()
        self.url = f"{url}/loki/api/v1/push"
        self.batch_size = batch_size
        self.flush_interval = flush_interval
        self.queue: "queue.Queue[tuple]" = queue.Queue(maxsize=10_000)
        self._stop = threading.Event()
        self._session = requests.Session()
        threading.Thread(target=self._worker, daemon=True, name="loki-shipper").start()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
            item = (record.created, record.levelname.lower(), getattr(record, "category", "system"), line)
            self.queue.put_nowait(item)
        except queue.Full:
            LOG_SHIP_FAILURES.inc()
        except Exception:
            self.handleError(record)

    def _worker(self) -> None:
        while not self._stop.is_set():
            batch, deadline = [], time.time() + self.flush_interval
            while len(batch) < self.batch_size and time.time() < deadline:
                try:
                    batch.append(self.queue.get(timeout=0.1))
                except queue.Empty:
                    continue
            if batch:
                self._send(batch)

    def _send(self, batch) -> None:
        streams: dict = {}
        for ts, level, category, line in batch:
            key = (level, category)
            stream = streams.setdefault(key, {
                "stream": {"service": SERVICE_NAME, "env": ENVIRONMENT, "level": level, "category": category},
                "values": [],
            })
            stream["values"].append([str(int(ts * 1e9)), line])
        try:
            resp = self._session.post(self.url, json={"streams": list(streams.values())}, timeout=3)
            resp.raise_for_status()
            LOG_LINES_SHIPPED.inc(len(batch))
        except requests.RequestException:
            # Loki may still be starting; count the loss rather than spamming stderr.
            LOG_SHIP_FAILURES.inc()

    def close(self) -> None:
        self._stop.set()
        super().close()


class MetricsScanner:
    """Samples host metrics into Prometheus gauges. Chaos flags overlay synthetic pressure."""

    def __init__(self, interval: float = 5.0):
        self.interval = interval
        self.force_cpu_spike = False
        self.force_memory_leak = False
        self._leak_level = 0.0
        self._stop = threading.Event()
        self._net = psutil.net_io_counters()
        self._disk = psutil.disk_io_counters()

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True, name="metrics-scanner").start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        psutil.cpu_percent(interval=None)  # prime the counter
        while not self._stop.wait(self.interval):
            try:
                self._sample()
            except Exception:
                logging.getLogger(SERVICE_NAME).exception(
                    "Metrics scan failed", extra={"category": "system", "error_type": "metrics_scan"}
                )

    def _sample(self) -> None:
        cpu = psutil.cpu_percent(interval=None)
        mem = psutil.virtual_memory().percent

        if self.force_cpu_spike:
            cpu = max(cpu, random.uniform(88.0, 99.0))
        # A leak ramps up gradually instead of jumping, so forecasting has a trend to find.
        if self.force_memory_leak:
            self._leak_level = min(self._leak_level + random.uniform(1.0, 2.5), 45.0)
        else:
            self._leak_level = max(self._leak_level - 5.0, 0.0)
        mem = min(mem + self._leak_level, 99.0)

        SYSTEM_CPU.set(cpu)
        SYSTEM_MEMORY.set(mem)
        APP_THREAD_COUNT.set(threading.active_count())

        net, disk = psutil.net_io_counters(), psutil.disk_io_counters()
        if net and self._net:
            NETWORK_IO_BYTES_SENT.inc(max(net.bytes_sent - self._net.bytes_sent, 0))
            NETWORK_IO_BYTES_RECV.inc(max(net.bytes_recv - self._net.bytes_recv, 0))
            self._net = net
        if disk and self._disk:
            DISK_IO_READ_BYTES.inc(max(disk.read_bytes - self._disk.read_bytes, 0))
            DISK_IO_WRITE_BYTES.inc(max(disk.write_bytes - self._disk.write_bytes, 0))
            self._disk = disk


class ObservabilityLogger:
    def __init__(self):
        self.logger = logging.getLogger(SERVICE_NAME)
        self.logger.setLevel(logging.INFO)
        self.logger.propagate = False
        formatter = JSONFormatter()
        for handler in (logging.StreamHandler(), LokiPushHandler(LOKI_URL)):
            handler.setFormatter(formatter)
            self.logger.addHandler(handler)
        self.metrics_scanner = MetricsScanner()

    def start_scanning(self) -> None:
        self.metrics_scanner.start()

    def stop_scanning(self) -> None:
        self.metrics_scanner.stop()

    def log_request(self, endpoint: str, method: str, status: int, latency_ms: float,
                    request_id: Optional[str] = None, error_type: str = "none") -> None:
        REQUEST_COUNT.labels(method=method, endpoint=endpoint, status=str(status), error_type=error_type).inc()
        REQUEST_LATENCY.labels(method=method, endpoint=endpoint).observe(latency_ms / 1000)
        level = logging.ERROR if status >= 500 else logging.WARNING if status >= 400 else logging.INFO
        self.logger.log(level, f"{method} {endpoint} -> {status} in {latency_ms:.0f}ms", extra={
            "category": "api", "endpoint": endpoint, "method": method, "status": status,
            "latency": round(latency_ms, 2), "request_id": request_id or uuid.uuid4().hex[:12],
            "error_type": None if error_type == "none" else error_type,
        })

    def log_event(self, level: int, message: str, category: str = "system", **extra) -> None:
        self.logger.log(level, message, extra={"category": category, **extra})

    def set_gauge(self, name: str, value: float) -> None:
        {"queue_size": APP_QUEUE_SIZE, "active_users": APP_ACTIVE_USERS}[name].set(value)


observability_logger = ObservabilityLogger()
logger = observability_logger.logger
