# AIOps Observability Platform

An end-to-end AIOps platform that **collects metrics and logs, detects anomalies with machine learning, ranks likely root causes, forecasts capacity, manages incidents and sends alerts**. It includes a chaos lab for injecting failures and watching the pipeline respond.

Everything runs locally with one command.

![Sentinel overview: CPU saturation incident in progress](docs/screenshots/overview.png)

![Python](https://img.shields.io/badge/python-3.11-blue) ![Prometheus](https://img.shields.io/badge/Prometheus-v3-orange) ![Loki](https://img.shields.io/badge/Loki-3.3-yellow) ![Grafana](https://img.shields.io/badge/Grafana-11-F46800) ![scikit-learn](https://img.shields.io/badge/scikit--learn-IsolationForest-F7931E) ![statsmodels](https://img.shields.io/badge/statsmodels-Holt--Winters-8CAAE6)

---

## Contents
- [Features](#features)
- [Architecture](#architecture)
- [How the AI works](#how-the-ai-works)
- [Quick start](#quick-start)
- [Demo walkthrough](#demo-walkthrough)
- [Services and ports](#services-and-ports)
- [Configuration](#configuration)
- [API reference](#api-reference)
- [Project structure](#project-structure)
- [Development](#development)
- [Limitations](#limitations)

## Features

| Area | What it does |
|---|---|
| **Telemetry** | The backend exports Prometheus metrics (request rate, errors, latency histograms, CPU, memory, queue depth) and ships structured JSON logs to Loki. cAdvisor adds per-container resource metrics. |
| **Anomaly detection** | A multivariate **IsolationForest** learns normal behaviour from the last 30 minutes. **Robust z-scores** (median/MAD) show which signals are abnormal. |
| **Root-cause analysis** | Ranks 8 failure hypotheses (database, CPU, memory leak, slow dependency, traffic surge, network, disk, deadlock) by combining metric anomalies with error types parsed from logs. Each hypothesis has a confidence score, its evidence and a suggested fix. |
| **Forecasting** | A **Holt-Winters** model (damped trend plus 5-minute seasonality) forecasts CPU and memory with an 80% prediction interval and estimates when a threshold will be crossed. |
| **Incident management** | Incidents open automatically, are grouped by root cause, escalate in severity, and resolve automatically once the signals have been normal for 2 minutes. They're stored in SQLite, and the dashboard shows MTTR. |
| **Alerting** | Email (SMTP) and Slack-compatible webhook alerts are sent by the ML engine when an incident opens, escalates or resolves, even when no one has the dashboard open. Prometheus rules act as a fixed-threshold safety net. |
| **Chaos lab** | Eight faults you can inject: CPU spike, memory leak, DB outage, traffic burst, slow API, disk pressure, thread deadlock and packet loss. |
| **Dashboards** | **Sentinel**, a single-page web console (vanilla JS + ECharts, served by nginx) with Overview, Anomalies & RCA, Forecast, Incidents, Logs, Chaos Lab and Alerts tabs, plus a ready-made Grafana dashboard. |

## Architecture

```mermaid
flowchart LR
    subgraph App["Application"]
        BE["Backend (FastAPI)<br/>synthetic traffic +<br/>chaos injection"]
    end

    subgraph Telemetry["Telemetry"]
        PROM[("Prometheus<br/>metrics TSDB")]
        LOKI[("Loki<br/>log store")]
        CAD["cAdvisor<br/>container metrics"]
    end

    subgraph AI["AIOps engine"]
        ML["ML engine (FastAPI)<br/>IsolationForest · RCA<br/>Holt-Winters · incidents"]
        DB[("SQLite<br/>incidents")]
    end

    subgraph UI["Visualisation & alerting"]
        ST["Sentinel web console<br/>(SPA via nginx)"]
        GF["Grafana"]
        AL["Email / Webhook"]
    end

    BE -- "/metrics (scrape 5s)" --> PROM
    CAD -- "scrape 15s" --> PROM
    BE -- "push JSON logs" --> LOKI
    PROM -- "PromQL" --> ML
    LOKI -- "LogQL" --> ML
    ML --> DB
    ML -- "/metrics" --> PROM
    ML -- "notify" --> AL
    ST -- "/ml → REST" --> ML
    ST -- "/backend → chaos toggles" --> BE
    ST -- "/prom → PromQL (read-only)" --> PROM
    GF --> PROM
    GF --> LOKI
```

### Detection-to-alert flow

```mermaid
sequenceDiagram
    autonumber
    participant U as Operator
    participant BE as Backend
    participant P as Prometheus
    participant L as Loki
    participant ML as ML engine
    participant N as Email / Webhook

    U->>BE: Inject fault (e.g. db-outage)
    BE-->>P: Error ratio and latency rise
    BE-->>L: db_connection_fail log lines
    loop every 15 s
        ML->>P: Fetch 30 min of 6 signals
        ML->>L: Count recent error types
        ML->>ML: IsolationForest + robust z-scores
        ML->>ML: Rank root-cause hypotheses
    end
    ML->>ML: Open incident "Database connectivity failure"
    ML->>N: Alert (severity ≥ ALERT_MIN_SEVERITY)
    U->>BE: Clear fault
    ML->>ML: 2 min without anomalies, auto-resolve
    ML->>N: Resolved notification
```

## How the AI works

```mermaid
flowchart TD
    A["6 signals from Prometheus<br/>CPU · memory · req/s · error ratio · p95 latency · queue"] --> B["Align to 15 s grid"]
    B --> C["Baseline = data older than 3 min<br/>(median, MAD per signal)"]
    C --> D["Robust z-score per signal"]
    C --> E["IsolationForest trained on baseline"]
    D --> F{"Anomalous?<br/>forest outlier AND |z| ≥ 3.5<br/>or |z| ≥ 5.25 or hard limit"}
    E --> F
    F -- yes --> G["Abnormal signals + z-scores"]
    H["Loki: error_type counts, last 3 min"] --> I
    J["Memory slope (linear fit, 5 min)"] --> I
    G --> I["Score 8 root-cause hypotheses<br/>weighted metric + log evidence"]
    I --> K["Severity: medium / high / critical"]
    K --> M["Open or update incident<br/>(one per root cause)"]
    M --> N["Alert if severity ≥ threshold<br/>and not already sent at this level"]
```

- **Why a baseline window?** The forest and the z-scores learn from data older than the last 3 minutes. A fault that has just started is then scored against normal behaviour instead of being absorbed into the "normal" it is compared with.
- **Why both IsolationForest and z-scores?** The forest catches unusual *combinations* of signals, and the z-scores *explain* which signals are responsible. Requiring both for moderate deviations keeps false positives down, while very large deviations and hard limits (CPU ≥ 90%, error ratio ≥ 15%, p95 ≥ 1 s) always count.
- **Root-cause confidence** is the weighted share of each hypothesis's expected evidence that is actually present. For example, *Database connectivity failure* expects an abnormal error ratio (weight 2) and `db_connection_fail` logs (weight 4).
- **Health score** starts at 100 and loses points for CPU, memory, errors, latency and open incidents. The penalty breakdown is shown in the UI, so you can see what caused the score.

## Quick start

Prerequisites: Docker with Compose v2 (Docker Desktop is fine) and about 2 GB of RAM.

```bash
git clone https://github.com/Adityarrudola/AiOps.git
cd AiOps
cp .env.example .env        # optional: alert settings
docker compose up -d --build
```

All seven containers start under one Compose project:

![Docker Desktop showing the aiops stack running](docs/screenshots/docker.png)

Open **http://localhost:8501**. The ML engine needs about **8 minutes** of history before the IsolationForest has a full baseline. Until then it uses z-scores only.

Stop with `docker compose down`, or `docker compose down -v` to also delete stored metrics, logs and incidents.

## Dashboard

| Anomalies & root-cause analysis | Incidents |
|---|---|
| ![Anomalies](docs/screenshots/anomalies.png) | ![Incidents](docs/screenshots/incidents.png) |
| **Forecast** | **Chaos lab** |
| ![Forecast](docs/screenshots/forecast.png) | ![Chaos lab](docs/screenshots/chaos.png) |

### Grafana

A provisioned **AIOps Overview** dashboard (http://localhost:3000) shows the same data alongside per-endpoint throughput, errors by type, latency percentiles and a timeline of injected chaos faults.

![Grafana AIOps Overview dashboard](docs/screenshots/grafana.png)

The console is a dependency-free single-page app. nginx serves it and proxies `/ml`, `/backend` and read-only `/prom` to the services, so the browser never needs direct access to container ports. Tabs use hash routing (`#overview`, `#incidents`, …) and keep refreshing in place.

## Demo walkthrough

1. **Overview:** check that the health score is about 100, the signal heatmap is pale, and the traffic chart shows the 5-minute load cycle.
2. **Chaos Lab:** switch on **DB outage**.
3. Within about 30 seconds the error ratio spikes, the health score drops, and **Anomalies & RCA** shows *Database connectivity failure* as the most likely cause, with evidence from both metrics and logs.
4. **Incidents:** a critical incident is open, and an alert is sent if one is configured.
5. Turn the fault off. About 2 minutes later the incident resolves and MTTR updates.
6. Try **Memory Leak** and open **Forecast → MEMORY** to see the trend and the estimated threshold breach.
7. **Logs:** filter for `db_connection_fail`. **Grafana** (http://localhost:3000) shows the same data in the *AIOps Overview* dashboard.

## Services and ports

| Service | URL | Purpose |
|---|---|---|
| Sentinel console | http://localhost:8501 | Main UI (SPA) |
| Grafana | http://localhost:3000 | Dashboards (anonymous viewer; admin/`GRAFANA_ADMIN_PASSWORD`) |
| ML engine API | http://localhost:8200/docs | OpenAPI docs |
| Backend API | http://localhost:8000/docs | Chaos endpoints and metrics |
| Prometheus | http://localhost:9090 | Metrics and alert rules |
| Loki | http://localhost:3100 | Log API |
| cAdvisor | http://localhost:8080 | Container metrics |

## Configuration

Settings come from `.env` (see [`.env.example`](.env.example)).

| Variable | Default | Description |
|---|---|---|
| `SMTP_HOST` / `SMTP_PORT` | `smtp.gmail.com` / `465` | SMTP server (465 = SSL, otherwise STARTTLS) |
| `SMTP_USER` / `SMTP_PASSWORD` | – | SMTP credentials. For Gmail, use an [App Password](https://myaccount.google.com/apppasswords) |
| `ALERT_EMAIL_TO` | – | Alert recipient |
| `ALERT_WEBHOOK_URL` | – | Slack-compatible incoming webhook |
| `ALERT_MIN_SEVERITY` | `high` | `medium`, `high` or `critical` |
| `GRAFANA_ADMIN_PASSWORD` | `admin` | Grafana admin password |

These ML engine settings can be changed by environment variable: `ANALYSIS_INTERVAL_S` (15), `ANALYSIS_WINDOW_MIN` (30), `INCIDENT_RESOLVE_AFTER_S` (120).

## API reference

**ML engine** (`:8200`)

| Method | Path | Description |
|---|---|---|
| GET | `/api/overview` | Health score, latest signals, baselines, z-scores, root causes, insights |
| GET | `/api/anomalies?minutes=15` | Anomalous samples with score, severity and contributing signals |
| GET | `/api/forecast?metric=memory&horizon_min=30&threshold=90` | Holt-Winters forecast, 80% interval, breach time |
| GET | `/api/incidents?status=open` | Incident list |
| POST | `/api/incidents/{id}/resolve` | Resolve an incident manually |
| GET | `/api/logs?levels=error,warning&limit=200` | Recent logs, level counts and error-type counts |
| GET | `/api/alerts` · POST `/api/alerts/test` | Alert channel status and a test notification |
| GET | `/metrics` | `aiops_health_score`, `aiops_open_incidents`, `aiops_incidents_opened_total`, … |

**Backend** (`:8000`)

| Method | Path | Description |
|---|---|---|
| GET | `/chaos` | Fault states and current request rate |
| POST | `/chaos/{fault}?active=true` | Toggle a fault: `cpu-spike`, `memory-leak`, `db-outage`, `traffic-burst`, `slow-api`, `disk-pressure`, `thread-deadlock`, `packet-loss` |
| POST | `/chaos/reset` | Clear all faults |
| GET | `/metrics` | Prometheus metrics |

## Project structure

```
.
├── apps/
│   ├── backend/            FastAPI service: synthetic traffic, chaos faults, metrics, Loki log shipping
│   │   └── app/{main,logger}.py
│   ├── ml-model/           AIOps engine
│   │   ├── app/analytics.py   detection, RCA, forecasting, health score (pure functions)
│   │   ├── app/sources.py     Prometheus / Loki clients
│   │   ├── app/store.py       SQLite incident lifecycle
│   │   ├── app/alerts.py      email + webhook notifications
│   │   ├── app/main.py        API + background analysis loop
│   │   └── tests/             unit tests for analytics
│   └── frontend/           Sentinel SPA (index.html, app.js, styles.css) + nginx reverse proxy
├── config/
│   ├── prometheus/         scrape config + alert rules
│   ├── loki/               Loki 3 config (TSDB, 72 h retention)
│   └── grafana/            provisioned datasources + AIOps dashboard
├── docker-compose.yaml
└── .env.example
```

## Development

Run the analytics unit tests:

```bash
cd apps/ml-model
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q
```

Rebuild a single service after a change: `docker compose up -d --build ml-model`. The frontend has no build step: edit `apps/frontend/*.{html,js,css}` and run `docker compose up -d --build frontend`.

## Limitations

- The backend creates synthetic traffic, and chaos faults simulate their symptoms (CPU and memory pressure are overlaid on the real readings rather than consuming real resources), so demos are repeatable and safe.
- Models are retrained every cycle on a 30-minute window. That fits a single-service demo; a production system would keep a longer baseline and per-service models.
- cAdvisor container metrics need a Linux Docker host. On Docker Desktop for Mac some of them may be empty.
- Grafana uses anonymous read access and SQLite stores the incidents. Neither is hardened for production.
