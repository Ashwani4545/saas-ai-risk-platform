# SaaS AI Risk Platform

> A production-grade, multi-tenant ML risk prediction platform featuring A/B model testing, a real-time feature store, vector similarity search, Kafka event streaming, and full observability — all deployable with a single `docker-compose up`.

---

## Table of Contents

- [Overview](#overview)
- [Architecture](#architecture)
- [Features](#features)
- [Tech Stack](#tech-stack)
- [Project Structure](#project-structure)
- [Getting Started](#getting-started)
  - [Prerequisites](#prerequisites)
  - [Local Development](#local-development)
  - [Docker Compose (Full Stack)](#docker-compose-full-stack)
- [API Reference](#api-reference)
  - [Health & Metrics](#health--metrics)
  - [Authentication](#authentication-endpoints)
  - [Predictions](#prediction-endpoints)
  - [Features](#feature-endpoints)
  - [Similar Customers](#similar-customers-endpoint)
  - [A/B Testing](#ab-testing-endpoints)
  - [Model Management](#model-management-endpoints)
- [Authentication Guide](#authentication-guide)
- [ML Models & A/B Testing](#ml-models--ab-testing)
- [Feature Store](#feature-store)
- [Vector Store & Similarity Search](#vector-store--similarity-search)
- [Event Streaming with Kafka](#event-streaming-with-kafka)
- [Monitoring & Observability](#monitoring--observability)
- [MLflow Experiment Tracking](#mlflow-experiment-tracking)
- [Streamlit Dashboard](#streamlit-dashboard)
- [Configuration](#configuration)
- [Running Tests](#running-tests)
- [Demo Credentials](#demo-credentials)
- [Production Considerations](#production-considerations)

---

## Overview

The **SaaS AI Risk Platform** is an end-to-end machine learning system built to predict customer risk in a multi-tenant SaaS environment. It is designed to handle real-world concerns: tenant isolation, rate limiting, model versioning, experiment tracking, and operational observability — while remaining easy to run locally or deploy as a container stack.

At its core, every prediction request:
1. Authenticates the caller (JWT, API key, or tenant header)
2. Routes through a deterministic A/B testing engine to select a model variant
3. Retrieves customer features from a feature store (Parquet-backed, Feast-compatible)
4. Scores the customer using a trained scikit-learn model (Random Forest or Gradient Boosting)
5. Persists the embedding in a FAISS vector index for later similarity queries
6. Publishes the event to Kafka for downstream consumers
7. Tracks the run in MLflow
8. Emits Prometheus metrics scraped by Grafana

---

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                        Client / Dashboard                        │
│              (Streamlit UI  ·  REST API consumers)               │
└──────────────────────────────┬──────────────────────────────────┘
                               │ HTTPS / REST
┌──────────────────────────────▼──────────────────────────────────┐
│                     FastAPI Application                          │
│  ┌─────────────┐  ┌──────────────┐  ┌──────────────────────┐   │
│  │  Auth Layer │  │ Multi-Tenant │  │    Rate Limiter       │   │
│  │ JWT/API Key │  │  Middleware  │  │  (per tenant+IP)      │   │
│  └──────┬──────┘  └──────┬───────┘  └──────────┬───────────┘   │
│         └────────────────┴──────────────────────┘               │
│                          │                                       │
│  ┌───────────────────────▼────────────────────────────────────┐ │
│  │                  Prediction Pipeline                        │ │
│  │  A/B Engine → Feature Store → Risk Model → Vector Store    │ │
│  └───────────────────────┬────────────────────────────────────┘ │
└──────────────────────────┼──────────────────────────────────────┘
                           │
        ┌──────────────────┼───────────────────┐
        │                  │                   │
┌───────▼──────┐  ┌────────▼───────┐  ┌───────▼──────┐
│    Kafka     │  │    MLflow      │  │  Prometheus  │
│  (streaming) │  │  (tracking)    │  │  (metrics)   │
└──────────────┘  └────────────────┘  └──────┬───────┘
                                             │
                                      ┌──────▼───────┐
                                      │   Grafana    │
                                      │ (dashboards) │
                                      └──────────────┘
```

---

## Features

### Machine Learning
- **Two A/B model variants** — `model_A` (Random Forest, 100 estimators) and `model_B` (Gradient Boosting, 100 estimators) trained side-by-side
- **Deterministic A/B routing** — a user always gets the same model based on their `user_id`, ensuring consistent user experience during experiments
- **Risk scoring** — outputs a continuous probability score (0–1) and a binary risk class (`low` / `high`)
- **On-demand model training** via a protected admin API endpoint
- **Batch predictions** — score multiple customers in a single request

### Data Infrastructure
- **Feature store** — Parquet-backed feature retrieval with Feast-compatible definitions; falls back to seeded synthetic features for unknown customers
- **FAISS vector store** — L2-indexed embeddings for fast nearest-neighbour similarity search across customers; persisted to disk
- **Kafka event streaming** — publishes prediction events and A/B outcomes to dedicated topics with producer retry and graceful degradation when Kafka is unavailable

### Security & Multi-tenancy
- **Two authentication methods**: JWT bearer tokens and API keys (`X-API-Key` header); tenant identity is always derived from the authenticated principal
- **Role-based access control** — `admin` role required for model training and API key generation; `user` role for predictions
- **Per-tenant rate limiting** — in-memory sliding window limiter (1 000 req/min for authenticated API key/JWT requests)
- **Full tenant isolation** — every response is scoped to the calling tenant

### Observability
- **Prometheus metrics** — request counts, latencies, prediction counts, risk score distributions, A/B assignment and outcome counters, feature cache hit/miss rates
- **Grafana dashboards** — pre-wired to scrape Prometheus; the admin password is supplied through `GRAFANA_ADMIN_PASSWORD`
- **MLflow experiment tracking** — logs parameters, metrics, and model artifacts per run; queryable via the MLflow UI
- **Structured logging** — Loguru-based logging throughout all services

### Developer Experience
- **Streamlit dashboard** — a five-tab interactive UI covering risk prediction, A/B testing, similar customer search, feature inspection, and live metrics
- **Docker Compose** — single command brings up the full stack (API, Streamlit, Kafka, Zookeeper, Prometheus, Grafana, MLflow)
- **Comprehensive test suite** — pytest tests for the API, models, auth, A/B engine, feature store, and vector store
- **Auto-initialisation** — the Dockerfile generates sample data and pre-trains both models at build time

---

## Tech Stack

| Layer | Technology |
|---|---|
| API Framework | FastAPI + Uvicorn |
| Data Validation | Pydantic v2 |
| ML Models | scikit-learn (RandomForest, GradientBoosting) |
| Feature Store | Feast + Apache Parquet (PyArrow) |
| Vector Store | FAISS (faiss-cpu) |
| Experiment Tracking | MLflow |
| Event Streaming | Apache Kafka + Zookeeper (Confluent images) |
| Monitoring | Prometheus + Grafana |
| Authentication | PyJWT |
| Logging | Loguru |
| Dashboard | Streamlit |
| Testing | pytest + pytest-asyncio + httpx |
| Containerisation | Docker + Docker Compose |
| Runtime | Python 3.10 |

---

## Project Structure

```
saas-ai-risk-platform/
│
├── api/
│   ├── __init__.py
│   └── main.py                  # FastAPI app — all routes, startup, CORS
│
├── models/
│   ├── __init__.py
│   ├── risk_model.py            # RiskModel class, A/B variants, train/save/load
│   └── trained/                 # Persisted .pkl model files (generated at runtime)
│
├── feature_store/
│   ├── __init__.py
│   ├── feature_service.py       # FeatureStoreService — Parquet lookup + fallback
│   └── feast_repo/              # Feast feature view definitions
│
├── vector_store/
│   ├── __init__.py
│   └── faiss_store.py           # VectorStore — FAISS L2 index + disk persistence
│
├── ab_testing/
│   ├── __init__.py
│   └── ab_engine.py             # Deterministic model selection + CSV logging
│
├── auth/
│   ├── __init__.py
│   └── security.py              # JWT, API key, rate limiter, RBAC dependencies
│
├── multi_tenant/
│   ├── __init__.py
│   └── tenant_middleware.py     # Tenant extraction helpers
│
├── messaging/
│   ├── __init__.py
│   └── kafka_service.py         # KafkaEventProducer, KafkaEventConsumer
│
├── monitoring/
│   ├── __init__.py
│   └── metrics.py               # Prometheus counters, histograms, gauges
│
├── mlflow_tracking/
│   ├── __init__.py
│   └── tracker.py               # MLflowTracker — runs, params, metrics, models
│
├── streamlit_app/
│   ├── __init__.py
│   └── app.py                   # Five-tab Streamlit dashboard
│
├── tests/
│   ├── __init__.py
│   ├── conftest.py
│   ├── test_api.py
│   ├── test_auth.py
│   ├── test_ab_testing.py
│   ├── test_feature_store.py
│   ├── test_models.py
│   └── test_vector_store.py
│
├── data/
│   ├── customer_features.parquet  # Pre-generated customer features
│   ├── ab_results.csv             # Running A/B log
│   └── generate_features.py       # Script to regenerate sample data
│
├── Dockerfile
├── docker-compose.yml
├── prometheus.yml                 # Prometheus scrape config
└── requirements.txt
```

---

## Getting Started

### Prerequisites

- **Python 3.10+**
- **pip** (or a virtual environment manager)
- **Docker & Docker Compose** (for the full stack)
- `jq` (optional, for parsing JSON in shell examples)

### Local Development

**1. Clone the repository**

```bash
git clone https://github.com/Ashwani4545/saas-ai-risk-platform.git
cd saas-ai-risk-platform
```

**2. Create and activate a virtual environment (recommended)**

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
```

**3. Install dependencies**

```bash
pip install -r requirements.txt
```

**4. Generate sample customer data**

```bash
python data/generate_features.py
```

**5. Train both A/B model variants**

```bash
python -c "from models.risk_model import train_and_save_models; train_and_save_models()"
```

This saves `model_A.pkl` and `model_B.pkl` under `models/trained/`.

**6. Start the API server**

```bash
uvicorn api.main:app --reload --host 0.0.0.0 --port 8000
```

The interactive API docs are available at [http://localhost:8000/docs](http://localhost:8000/docs).

**7. Start the Streamlit dashboard** (in a separate terminal)

```bash
streamlit run streamlit_app/app.py
```

Dashboard available at [http://localhost:8501](http://localhost:8501).

---

### Docker Compose (Full Stack)

Bring up every service — API, Streamlit, Kafka, Prometheus, Grafana, and MLflow — with a single command.

> **Deployment scope:** this Compose file is intended for local development and integration testing. It runs the frontend with the Vite development server, a single Kafka broker, and MLflow with a local SQLite backend. Loopback port binding and strong passwords do not make this a hardened production topology. For production, use a separately designed deployment with a production frontend build, TLS/reverse-proxy controls, durable managed persistence, monitored backups, and appropriately scaled Kafka/MLflow services.

Create an untracked `.env` file first. The following generates separate random values and restricts the file to your user account:

```bash
umask 077
cat > .env <<EOF
POSTGRES_PASSWORD=$(openssl rand -hex 32)
GRAFANA_ADMIN_PASSWORD=$(openssl rand -hex 32)
EOF
```

Keep `.env` private and never commit it. Compose refuses to start if either required value is missing.

```bash
docker-compose up -d
```

| Service | URL | Notes |
|---|---|---|
| FastAPI | http://localhost:8000 | REST API + `/docs` |
| Streamlit | http://localhost:8501 | Interactive dashboard |
| Kafka | localhost:9092 | Broker (internal: `kafka:29092`) |
| Prometheus | http://localhost:9090 | Metrics scraping |
| Grafana | http://localhost:3000 | Dashboards (username `admin`; password from `GRAFANA_ADMIN_PASSWORD`) |
| MLflow | http://localhost:5000 | Experiment tracking |

To view logs for a specific service:

```bash
docker-compose logs -f api
```

To stop everything:

```bash
docker-compose down
```

---

## API Reference

The full interactive documentation (Swagger UI) is served at `GET /docs` and the ReDoc version at `GET /redoc`.

### Health & Metrics

#### `GET /health`

Returns the current health status and version of the API.

```bash
curl http://localhost:8000/health
```

```json
{ "status": "ok", "version": "1.0.0" }
```

#### `GET /metrics`

Returns Prometheus-formatted metrics for scraping.

```bash
curl http://localhost:8000/metrics
```

---

### Authentication Endpoints

#### `POST /auth/login`

Exchange username and password for a JWT access token (valid for 30 minutes).

```bash
curl -X POST http://localhost:8000/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username": "admin", "password": "admin123"}'
```

```json
{ "access_token": "<jwt>", "token_type": "bearer" }
```

#### `POST /auth/api-key`

Generate a new API key scoped to the caller's tenant. Requires the `admin` role.

```bash
curl -X POST http://localhost:8000/auth/api-key \
  -H "Authorization: Bearer <jwt>"
```

```json
{ "api_key": "rsk_<random>" }
```

---

### Prediction Endpoints

#### `POST /predict`

Score a single customer. The A/B engine deterministically assigns a model version based on `user_id`. Optionally supply custom feature values; otherwise features are pulled from the feature store.

**Request body:**

| Field | Type | Required | Description |
|---|---|---|---|
| `user_id` | integer | Yes | Customer identifier |
| `features` | object | No | Override feature values (see feature keys below) |

**Supported feature keys:** `recency`, `frequency`, `monetary`, `account_age_days`, `num_transactions`, `avg_transaction_amount`, `num_disputes`, `credit_score`

```bash
curl -X POST http://localhost:8000/predict \
  -H "Content-Type: application/json" \
  -H "X-API-Key: demo-api-key-tenant1" \
  -d '{
    "user_id": 42,
    "features": {
      "recency": 5.0,
      "frequency": 10.0,
      "monetary": 5000.0,
      "credit_score": 750.0,
      "account_age_days": 365,
      "num_transactions": 50,
      "avg_transaction_amount": 100.0,
      "num_disputes": 0
    }
  }'
```

**Response:**

```json
{
  "tenant": "tenant_1",
  "data": {
    "model_version": "model_A",
    "risk_score": 0.2341,
    "risk_class": 0,
    "risk_label": "low",
    "latency_ms": 12.5
  }
}
```

#### `POST /predict/batch`

Score multiple customers at once. Accepts a JSON array of integer user IDs.

```bash
curl -X POST http://localhost:8000/predict/batch \
  -H "Content-Type: application/json" \
  -H "X-API-Key: demo-api-key-tenant1" \
  -d '[1, 2, 3, 4, 5]'
```

```json
{
  "predictions": [
    { "tenant": "tenant_1", "data": { "model_version": "model_B", "risk_score": 0.67, ... } },
    ...
  ]
}
```

---

### Feature Endpoints

#### `GET /features/{customer_id}`

Retrieve the stored feature vector for a given customer.

```bash
curl http://localhost:8000/features/42 \
  -H "X-API-Key: demo-api-key-tenant1"
```

```json
{
  "customer_id": 42,
  "features": {
    "recency": 7.3,
    "frequency": 5.0,
    "monetary": 1234.56,
    "account_age_days": 180,
    "num_transactions": 22,
    "avg_transaction_amount": 56.1,
    "num_disputes": 0,
    "credit_score": 710.0
  }
}
```

---

### Similar Customers Endpoint

#### `POST /similar-customers`

Use FAISS vector similarity to find customers with profiles most similar to a given customer. The query customer's embedding must first exist in the vector store (populated automatically on prediction).

```bash
curl -X POST http://localhost:8000/similar-customers \
  -H "Content-Type: application/json" \
  -H "X-API-Key: demo-api-key-tenant1" \
  -d '{"customer_id": 42, "k": 5}'
```

```json
{
  "customer_id": 42,
  "similar_customers": [
    { "customer_id": 17, "distance": 0.312, "similarity_score": 0.762 },
    { "customer_id": 88, "distance": 0.418, "similarity_score": 0.705 },
    ...
  ]
}
```

---

### A/B Testing Endpoints

#### `POST /ab/outcome`

Record a business outcome (conversion, bounce, click, purchase, etc.) against a specific model version. This data feeds into A/B statistical analysis and is published to Kafka.

```bash
curl -X POST http://localhost:8000/ab/outcome \
  -H "Content-Type: application/json" \
  -H "X-API-Key: demo-api-key-tenant1" \
  -d '{"user_id": 42, "model_version": "model_A", "outcome": "conversion"}'
```

```json
{ "status": "recorded" }
```

#### `GET /ab/stats`

Retrieve aggregated A/B test statistics — total assignments and conversion rates per model variant. Requires JWT authentication.

```bash
TOKEN=$(curl -s -X POST http://localhost:8000/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"admin123"}' | jq -r .access_token)

curl http://localhost:8000/ab/stats \
  -H "Authorization: Bearer $TOKEN"
```

```json
{
  "model_A": { "total": 512, "conversions": 87, "conversion_rate": 0.170 },
  "model_B": { "total": 488, "conversions": 94, "conversion_rate": 0.193 }
}
```

---

### Model Management Endpoints

#### `POST /models/train`

Tenant administrators can train models using only their own tenant's feature rows. The tenant ID is derived from the authenticated principal; clients cannot select another tenant. Model artifacts and metrics are written to `models/trained/tenants/{tenant_id}/`, separate from trusted global offline artifacts.

If a tenant has no training rows, the endpoint returns **400** and does not fall back to global training data. Trusted operators may still run the global offline workflow with `python -m models.risk_model`.

---

## Authentication Guide

The platform supports two authentication methods. Both establish identity before tenant-scoped operations; a client-supplied tenant header is never an identity source:

### 1. JWT Bearer Token (recommended for users)

```bash
# Step 1 — obtain a token
TOKEN=$(curl -s -X POST http://localhost:8000/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"admin123"}' | jq -r .access_token)

# Step 2 — use the token
curl -X POST http://localhost:8000/predict \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"user_id": 1}'
```

Tokens expire after **30 minutes**. Rate limit: **1 000 requests / minute**.

### 2. API Key (recommended for services)

Two demo keys are pre-populated for local development:

| Key | Tenant | Permissions |
|---|---|---|
| `demo-api-key-tenant1` | tenant_1 | read, predict |
| `demo-api-key-tenant2` | tenant_2 | read, predict, admin |

New API keys are stored as SHA-256 lookup digests rather than recoverable plaintext.
Because generated keys contain 256 bits of randomness, a fast one-way digest is
appropriate for lookup. Existing plaintext keys are migrated to digests the first
time they are successfully used; clients continue using the original key value.

```bash
curl -X POST http://localhost:8000/predict \
  -H "X-API-Key: demo-api-key-tenant1" \
  -H "Content-Type: application/json" \
  -d '{"user_id": 1}'
```

Rate limit: **1 000 requests / minute**.

API-key anomaly detection can also run automatically through the GitHub Actions
workflow `.github/workflows/scheduled-api-key-anomaly-monitor.yml` every five minutes.
To enable it, set the `ENABLE_API_KEY_ANOMALY_MONITORING` repository variable to
`true` and add a PostgreSQL connection URL as the `ANOMALY_DATABASE_URL` secret
in the `production` environment. Optionally configure `SLACK_WEBHOOK_URL` in that
environment to receive a notification when a scan creates new alerts. The workflow
uses read-only repository permissions and never prints the database URL.
It scans all tenant IDs from the shared database and evaluates each tenant separately.

API-key anomaly monitoring is available to tenant admins:

- `POST /auth/api-keys/anomalies/evaluate` evaluates recent minute buckets and persists new alerts.
- `GET /auth/api-keys/anomalies` lists open alerts (`status` can filter acknowledged/resolved alerts).
- `PATCH /auth/api-keys/anomalies/{alert_id}?status=acknowledged` or `status=resolved` updates an alert.

The initial rules flag a request spike (at least 20 requests in five minutes and at least
three times the preceding baseline) or a blocked-request burst (at least five blocked
requests and a blocked fraction of 50% or more). Alerts are deduplicated for one hour,
stored per tenant, and written to the tamper-evident security audit trail. These are
heuristics for investigation, not proof of credential compromise.

Admins can update an active managed key's scopes and/or quota with
`PATCH /auth/api-keys/{fingerprint}`. For example:

```json
{ "permissions": ["read", "predict"], "rate_limit_per_minute": 500 }
```

Only `read`, `predict`, `write`, and `admin` scopes are accepted. Every
change is recorded in the tenant's security audit log. Updates are tenant-scoped
and cannot modify revoked or expired keys.

## ML Models & A/B Testing

### Models

| Variant | Algorithm | Estimators | Max Depth |
|---|---|---|---|
| `model_A` | Random Forest Classifier | 100 | 10 |
| `model_B` | Gradient Boosting Classifier | 100 | 5 |

Both models are trained on the same eight customer features:

| Feature | Description |
|---|---|
| `recency` | Days since last transaction |
| `frequency` | Number of interactions in period |
| `monetary` | Total spend in period ($) |
| `account_age_days` | Days since account creation |
| `num_transactions` | Lifetime transaction count |
| `avg_transaction_amount` | Mean transaction value ($) |
| `num_disputes` | Number of disputes raised |
| `credit_score` | Credit bureau score (300–850) |

Models are serialised with `pickle` to `models/trained/{version}.pkl` and loaded lazily into an in-process cache on first use.

### A/B Routing

The A/B engine uses a deterministic hash of the `user_id` to assign a model variant. This guarantees that the same customer always experiences the same model during a running experiment, preventing switching effects.

```python
# ab_testing/ab_engine.py
def choose_model(user_id: int) -> str:
    random.seed(user_id)
    return "model_A" if random.random() < 0.5 else "model_B"
```

Outcomes are appended to `data/ab_results.csv` and can be queried via `GET /ab/stats`.

---

## Feature Store

The `FeatureStoreService` reads customer features from a Parquet file (`data/customer_features.parquet`) at startup and caches the DataFrame in memory.

**Lookup behaviour:**
- If the `customer_id` is found in the Parquet file, its row is returned as a dict.
- If the customer is unknown, a seeded synthetic feature vector is generated (reproducible — same `customer_id` always yields the same fallback features).

The `feast_repo/` directory contains Feast feature view definitions for teams wishing to integrate a production-grade online feature store (e.g., Redis-backed Feast).

---

## Vector Store & Similarity Search

The platform maintains a **FAISS `IndexFlatL2`** (8-dimensional, one dimension per feature) that stores a floating-point embedding for every customer who has received a prediction.

**Key operations:**

| Operation | Method |
|---|---|
| Add embedding | `VectorStore.add_customer_embedding(customer_id, embedding)` |
| Find neighbours | `VectorStore.search_similar_customers(query, k, exclude_id)` |
| Retrieve embedding | `VectorStore.get_customer_embedding(customer_id)` |

The index and ID maps are persisted to `data/faiss_index/` on disk and reloaded on startup, so embeddings survive process restarts.

The similarity score returned to callers is `1 / (1 + L2_distance)`, giving a value between 0 and 1 where 1 means identical.

---

## Event Streaming with Kafka

All prediction and A/B outcome events are published to Kafka topics via `KafkaEventProducer`.

| Topic | Trigger | Key fields |
|---|---|---|
| `risk-predictions` | Every `POST /predict` | tenant_id, customer_id, model_version, risk_score, risk_class |
| `ab-testing-results` | Every `POST /ab/outcome` | user_id, model_version, outcome |

The producer connects lazily on first use. If Kafka is unreachable (e.g. during local development without Docker), the producer falls back to logging the event locally — the API call still succeeds.

A `KafkaEventConsumer` class is provided for building downstream consumers (e.g., a fraud alert service or a data pipeline).

**Docker Compose configuration:**

| Service | Port | Notes |
|---|---|---|
| Zookeeper | 2181 | Required by Kafka |
| Kafka | 9092 (external) / 29092 (internal) | Confluent 7.4.0 |

---

## Monitoring & Observability

### Prometheus Metrics

All metrics are exposed at `GET /metrics` in the standard Prometheus text format. Prometheus is configured to scrape the API every 15 seconds via `prometheus.yml`.

| Metric | Type | Labels | Description |
|---|---|---|---|
| `risk_platform_requests_total` | Counter | method, endpoint, status | Total HTTP requests |
| `risk_platform_request_latency_seconds` | Histogram | method, endpoint | End-to-end latency |
| `risk_platform_predictions_total` | Counter | model_version, risk_class | Predictions made |
| `risk_platform_prediction_latency_seconds` | Histogram | model_version | Model inference time |
| `risk_platform_risk_score` | Histogram | model_version | Risk score distribution |
| `risk_platform_ab_test_assignments_total` | Counter | model_version | A/B assignments |
| `risk_platform_ab_test_outcomes_total` | Counter | model_version, outcome | A/B recorded outcomes |
| `risk_platform_feature_fetch_latency_seconds` | Histogram | source | Feature retrieval time |
| `risk_platform_feature_cache_hits_total` | Counter | cache_type | Cache hits |
| `risk_platform_feature_cache_misses_total` | Counter | cache_type | Cache misses |

### Grafana

Grafana is pre-configured to connect to Prometheus. Access it at [http://localhost:3000](http://localhost:3000).

Sign in with username `admin` and the password stored in your untracked `.env` as `GRAFANA_ADMIN_PASSWORD`. There is no shared default password.

---

## MLflow Experiment Tracking

All prediction and A/B runs are logged to MLflow under the `risk_prediction` experiment.

**Logged data per run:**

| Data | Examples |
|---|---|
| Parameters | `model_version`, `tenant_id`, `user_id` |
| Metrics | `risk_score`, `risk_class`, feature values |
| Tags | `outcome` (for A/B runs) |
| Artifacts | Serialised scikit-learn models (when training) |

Access the MLflow UI at [http://localhost:5000](http://localhost:5000) when running Docker Compose.

By default, MLflow uses a local SQLite backend (`mlflow.db`). Set `MLFLOW_TRACKING_URI` to a remote tracking server for production use.

---

## Streamlit Dashboard

The dashboard at [http://localhost:8501](http://localhost:8501) provides five tabs:

| Tab | Capability |
|---|---|
| **Risk Prediction** | Single prediction with optional feature sliders; batch prediction for comma-separated user IDs |
| **A/B Testing** | Record outcomes against model versions; view aggregated conversion statistics |
| **Similar Customers** | Run a vector similarity search and view nearest-neighbour results in a table |
| **Features** | Inspect stored feature values for any customer ID with a bar chart visualisation |
| **Metrics** | View live Prometheus metric values and raw metric text |

Authentication can be switched between API Key, JWT Token (with in-dashboard login), and header-only modes from the sidebar. The sidebar also shows a live API health indicator.

---

## Product QR Verification

Product QR codes contain a standard browser-openable URL in the form `/verify/{tenant_id}/{serial}?sig={signature}`. The signature is an HMAC-SHA256 over the tenant ID and serial. The public, read-only verification page rejects missing or modified signatures before checking the product registry. This proves the URL was issued by this platform and has not been altered; it does not prove that the physical item or QR label has not been cloned. Use the authenticated `POST /scan` endpoint for scan-risk analysis.

The authenticated `POST /scan` endpoint also applies a deterministic location-anomaly rule: if consecutive scans imply travel faster than 900 km/h, the response flags `location_anomaly_detected`, sets `risk_override_applied`, and raises the risk assessment to at least 0.95. This is a review signal, not definitive proof of counterfeiting; unusual legitimate logistics can also require investigation.


For tenant-scoped reporting, call `GET /products/scan-analytics` with authentication. The endpoint accepts `window_hours` (1–720, default 24) and `limit` (1–100, default 20), and returns total scans, unique products, products scanned at least twice, approximate unique locations (GPS coordinates rounded to four decimal places), and the most frequently scanned products. Every query is filtered by the authenticated tenant; callers cannot select another tenant through a request parameter.

```bash
curl "http://localhost:8000/products/scan-analytics?window_hours=24&limit=20" \
  -H "X-API-Key: demo-api-key-tenant1"
```

Set `PUBLIC_VERIFICATION_BASE_URL` to the externally reachable HTTPS origin before generating production QR codes (for example, `https://verify.example.com`). Production startup rejects a non-HTTPS value. The development default is `http://localhost:8000`.

Set a dedicated `PRODUCT_QR_SIGNING_KEY` in production. Generate one with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Production requires at least 32 characters. Do not reuse `JWT_SECRET_KEY`. Keep this key stable: changing it invalidates already printed QR codes unless a key-rotation strategy is implemented. The development fallback is not suitable for deployment.

---

## Configuration

All configuration is via environment variables:

| Variable | Default | Description |
|---|---|---|
| `JWT_SECRET_KEY` | Random per-process value in development; required in production | Secret used to sign JWT tokens. Set a stable, cryptographically random value in production so tokens remain valid across restarts and replicas. |
| `POSTGRES_PASSWORD` | Required by Docker Compose | Password for the Compose PostgreSQL service; supply a strong unique value in the untracked `.env` file. |
| `GRAFANA_ADMIN_PASSWORD` | Required by Docker Compose | Grafana admin password; supply a strong unique value in the untracked `.env` file. |
| `DATABASE_URL` | Unset (SQLite at `data/app.db`) | Optional PostgreSQL connection URL; set for shared, multi-instance persistence |
| `POSTGRES_POOL_MIN_SIZE` | `1` | Minimum number of idle PostgreSQL connections per application process |
| `POSTGRES_POOL_MAX_SIZE` | `10` | Maximum number of PostgreSQL connections per application process |
| `POSTGRES_POOL_TIMEOUT_SECONDS` | `5` | Maximum wait for a pooled connection
| `MLFLOW_TRACKING_URI` | `sqlite:///mlflow.db` | MLflow backend store URI |
| `KAFKA_BOOTSTRAP_SERVERS` | `localhost:9092` | Kafka broker address(es) |
| `API_BASE_URL` | `http://localhost:8000` | Used by the Streamlit app to reach the API |
| `PUBLIC_VERIFICATION_BASE_URL` | `http://localhost:8000` | Public origin embedded in product QR codes; set to your HTTPS verification domain in production |
| `PRODUCT_QR_SIGNING_KEY` | Development-only fallback | Dedicated HMAC key for product QR signatures; required (32+ characters) in production |
| `PRODUCT_ALERT_DEDUP_WINDOW_MINUTES` | `30` | Window for coalescing repeated active alerts (0 disables; max 1440) |

In Docker Compose, the API uses the included PostgreSQL 16 service by default. Set `POSTGRES_PASSWORD` in `.env` to a strong value before exposing the stack; the Compose fallback is for local development only. Production startup now rejects `SEED_DEMO_DATA=true`; demo accounts and known demo API keys can never be seeded when `APP_ENV=production`. Keep `SEED_DEMO_DATA=false` for production deployments.

For a direct local run, leave `DATABASE_URL` unset to keep using SQLite. PostgreSQL mode uses a process-wide psycopg connection pool; defaults are 1–10 connections per process with a 5-second acquisition timeout. Tune `POSTGRES_POOL_MIN_SIZE`, `POSTGRES_POOL_MAX_SIZE`, and `POSTGRES_POOL_TIMEOUT_SECONDS` for the deployment. Size the maximum across all API and worker replicas so their combined pool limits stay below the database's connection budget. SQLite mode is unchanged.

To use PostgreSQL outside Compose, set:

```bash
export DATABASE_URL="postgresql://risk_platform:YOUR_PASSWORD@localhost:5432/risk_platform"
export SEED_DEMO_DATA=false
```

### Migrating an existing SQLite database

Stop API and worker processes before migrating. Create an empty PostgreSQL database, install requirements, and run:

```bash
export DATABASE_URL="postgresql://risk_platform:YOUR_PASSWORD@localhost:5432/risk_platform"
export SEED_DEMO_DATA=false
python scripts/migrate_sqlite_to_postgres.py --sqlite-path data/app.db
```

The migration creates/upgrades the destination schema, refuses to import into non-empty destination tables, copies application tables in dependency order in one PostgreSQL transaction, and resets generated ID sequences. It opens the SQLite source read-only and does not modify or delete it. Back up both databases first and verify row counts before switching production traffic.

In Docker Compose these are set in the `environment` blocks of each service definition.

---

## Database Migrations

The application tracks schema changes in the `schema_migrations` table. Startup applies only unapplied migrations in ascending version order. Migration 1 is an idempotent baseline that creates the current schema and upgrades legacy SQLite/PostgreSQL columns, so existing installations are adopted without dropping application data. PostgreSQL startup migration execution is serialized with a transaction-scoped advisory lock; SQLite uses an immediate write transaction.

For future schema changes, add a new numbered migration to `MIGRATIONS` in `core/migrations.py` and cover both fresh-database creation and upgrades from the prior schema in tests. Do not add new ad-hoc schema alterations to application startup. Back up production databases before deploying schema changes.

## Running Tests

```bash
# Run the full test suite
pytest tests/ -v

# Run a specific test module
pytest tests/test_api.py -v
pytest tests/test_auth.py -v
pytest tests/test_models.py -v

# Run with coverage report
pytest tests/ --cov=. --cov-report=html
# Open htmlcov/index.html to browse coverage
```

**Test modules:**

| Module | Coverage |
|---|---|
| `test_api.py` | Health, predict, batch predict, metrics, auth, features, similar customers |
| `test_auth.py` | Login success/failure, JWT validation, API key validation |
| `test_ab_testing.py` | Deterministic routing, distribution across users |
| `test_feature_store.py` | Feature lookup, fallback generation |
| `test_models.py` | Model training, inference, save/load |
| `test_vector_store.py` | Embedding storage and similarity search |

---

## Demo Credentials

| Type | Value | Tenant | Roles |
|---|---|---|---|
| Username / Password | `admin` / `admin123` | admin | admin, user |
| Username / Password | `user1` / `user123` | tenant_1 | user |
| API Key | `demo-api-key-tenant1` | tenant_1 | read, predict |
| API Key | `demo-api-key-tenant2` | tenant_2 | read, predict, admin |

---

## Production Considerations

### Fail-closed application configuration

The application defaults to `APP_ENV=development` when the variable is absent. Docker Compose loads the untracked `.env` file into the API container, so explicitly set `APP_ENV=production` there for a production application deployment. Without it, production-only validation (including required JWT and QR signing secrets and strict HTTPS CORS validation) is not activated.

Generate a production configuration file using real hostnames and store it in a secret manager where possible. This example creates random secrets locally; replace the example origins with the exact HTTPS origins used by your deployment:

```bash
umask 077
cat > .env <<EOF
APP_ENV=production
SEED_DEMO_DATA=false
JWT_SECRET_KEY=$(openssl rand -hex 32)
PRODUCT_QR_SIGNING_KEY=$(openssl rand -hex 48)
PUBLIC_VERIFICATION_BASE_URL=https://verify.example.com
CORS_ORIGINS=https://app.example.com,https://admin.example.com
CORS_ALLOW_CREDENTIALS=false
POSTGRES_PASSWORD=$(openssl rand -hex 32)
GRAFANA_ADMIN_PASSWORD=$(openssl rand -hex 32)
EOF
```

Keep the file untracked and readable only by the deployment account. Do not paste generated values into logs, tickets, or source control. The JWT and QR signing keys serve different purposes and must remain separate and stable across replicas/restarts. Losing or rotating either key can invalidate existing tokens or QR signatures respectively. Configure `FORWARDED_ALLOW_IPS` only with the exact trusted reverse-proxy source addresses if a proxy is used; never use `*`.

Before starting a production application instance, confirm that the effective container environment contains `APP_ENV=production`, that every required secret is present, and that the configured public URL and CORS origins are correct. A successful Compose startup is not evidence that the overall deployment is production-hardened.

### Production architecture and operational controls

- **Deployment topology** — the repository's Compose stack is for local integration, not a hardened production deployment. It includes a Vite development server, one Kafka broker, and an MLflow SQLite backend. Replace these with a production frontend build and appropriately managed/scaled services before production use.
- **Shared production persistence** — use PostgreSQL for shared application state and configure Redis for distributed rate limiting across API replicas. Size database connection pools across all API and worker replicas.
- **Password hash upgrades** — new passwords use PBKDF2-HMAC-SHA256; retain the legacy SHA-256 verification path only until all older accounts have logged in and upgraded.
- **Kafka replication** — use a multi-broker deployment and set `KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR` to a value supported by the broker count (typically 3).
- **FAISS index rebuilds** — the current implementation appends vectors but never removes stale entries. Implement a periodic index rebuild for updated customers.
- **MLflow remote tracking** — point `MLFLOW_TRACKING_URI` at a hosted MLflow server with a proper RDBMS backend and durable artifact storage.
- **Secrets management** — prefer a secrets manager (AWS Secrets Manager, Vault, or your platform's equivalent) rather than long-lived plaintext environment files.
- **CORS policy** — production rejects wildcard origins and requires explicit HTTPS origins. Keep the allowlist limited to the actual browser application origins.
- **TLS termination** — place an HTTPS-terminating reverse proxy or load balancer in front of externally reachable services, with firewall rules that prevent direct public access to internal infrastructure.
- **Backups and recovery** — schedule encrypted off-host PostgreSQL backups, monitor backup age/failures, and periodically restore into an isolated database. The CI restore drill and archive validation do not prove that a production environment can meet its recovery objectives.

- **Trusted reverse proxies** — Uvicorn uses `FORWARDED_ALLOW_IPS` to decide which immediate peer addresses may supply `X-Forwarded-For` and related proxy headers. The Docker Compose default is `127.0.0.1`, which does not trust arbitrary containers or internet clients. If the API is reached through a reverse proxy, set `FORWARDED_ALLOW_IPS` in the untracked `.env` to the proxy's exact source IP address(es) or narrowly scoped CIDR(s), separated by commas. Trust only the proxy that connects directly to Uvicorn; ensure it overwrites incoming forwarded headers rather than passing client-supplied values through. Never set this to `*` or a broad client-facing network. If the proxy's source address is dynamic, assign it a stable address or use a narrowly scoped private subnet dedicated to that proxy.




### Scheduled PostgreSQL backups to encrypted S3 (opt-in)

The repository includes an opt-in GitHub Actions workflow at `.github/workflows/scheduled-postgres-backup.yml`. It runs daily at 02:30 UTC or manually through **Actions → Scheduled PostgreSQL backup → Run workflow**. It creates a PostgreSQL custom-format dump with the repository backup script, validates the archive, generates its SHA-256 sidecar, then publishes both files with the S3 publisher and verifies the uploaded object metadata and sizes.

The workflow is deliberately disabled until `ENABLE_SCHEDULED_S3_BACKUPS` is set to the exact string `true` and the required AWS role, region, and bucket variables are present. The production deployment job is skipped (without creating a deployment) when any of those non-secret settings are missing. The `BACKUP_DATABASE_URL` environment secret is validated inside the protected job; if it is absent, the run fails closed with a configuration error. Configure every setting below before opting in:

| Setting | Type | Purpose |
|---|---|---|
| `ENABLE_SCHEDULED_S3_BACKUPS=true` | Repository variable | Explicit opt-in gate; otherwise the job is skipped |
| `AWS_BACKUP_ROLE_ARN` | Repository variable | IAM role trusted for this repository's GitHub OIDC identity |
| `AWS_REGION` | Repository variable | AWS region used by the credentials action |
| `S3_BUCKET` | Repository variable | Existing private destination bucket |
| `S3_PREFIX` | Optional repository variable | Object key prefix; defaults to `saas-ai-risk-platform` |
| `S3_SSE` | Optional repository variable | `AES256` by default; use `aws:kms` for a KMS-encrypted bucket |
| `S3_KMS_KEY_ID` | Optional repository variable | KMS key ID/ARN when `S3_SSE=aws:kms` |
| `BACKUP_DATABASE_URL` | Environment secret | Connection URL for the database to back up |

Create a GitHub Environment named `production-backup` and place `BACKUP_DATABASE_URL` there. Add required reviewers or deployment protection rules if appropriate. The workflow uses GitHub's OIDC token and `aws-actions/configure-aws-credentials`; do not add static AWS access keys. Configure the IAM role trust policy to restrict the OIDC subject to this repository and the `production-backup` environment, and grant only the required S3 object upload/read-metadata permissions for the chosen bucket/prefix (plus KMS permissions only when using SSE-KMS). The bucket should block public access, enforce TLS, enable versioning, and have an operator-reviewed lifecycle/retention policy.

The GitHub-hosted runner must be able to reach the database endpoint. For a private database, use a suitably secured self-hosted runner inside the private network or another approved network path; do not expose PostgreSQL publicly just for this workflow. The workflow serializes runs, uses a PostgreSQL 16 client container, keeps the local archive only for the duration of the job, and fails if configuration, dump validation, checksum validation, upload, or remote verification fails. GitHub Actions failure notifications depend on repository/user notification settings. S3 retention is not deleted by the workflow: configure and test bucket lifecycle separately, and periodically perform an isolated restore drill.

### Persistent Product Fraud Alerts

Suspicious product scans now create durable alert records in the configured database (SQLite locally or PostgreSQL when `DATABASE_URL` is set). Unregistered or cross-tenant serials create **critical** alerts; registered scans create alerts when the risk class is high or the risk score is at least 0.80. Impossible-travel alerts are marked critical. Alert records include the tenant, serial, signal type, risk score, evidence details, status, and timestamps.

- `GET /products/alerts?status=open&limit=50` lists alerts for the authenticated tenant. Supported statuses: `open`, `acknowledged`, `resolved`.
- `PATCH /products/alerts/{alert_id}` accepts `{"status":"acknowledged"}` or `{"status":"resolved"}`.
- Alert listing and updates derive tenant scope from the authenticated principal. An alert belonging to another tenant returns 404.
- Alerts are generated as review signals, not proof that a physical product is counterfeit. Operators should investigate the underlying evidence before taking action.

Example:

```bash
curl "http://localhost:8000/products/alerts?status=open&limit=50" \
  -H "X-API-Key: demo-api-key-tenant1"

curl -X PATCH http://localhost:8000/products/alerts/123 \
  -H "X-API-Key: demo-api-key-tenant1" \
  -H "Content-Type: application/json" \
  -d '{"status":"acknowledged"}'
```


### Alert deduplication

Repeated alerts for the same tenant, product serial, and alert type are coalesced while an alert remains open or acknowledged and is seen again within the configured window. The existing alert's occurrence count increases, its last-seen timestamp advances, and its severity/risk score can only increase. Resolved alerts are not reopened or reused; a later event creates a new alert.

Configure `PRODUCT_ALERT_DEDUP_WINDOW_MINUTES` from 0 to 1440 (default: 30). Set it to `0` to disable deduplication. The deduplication query is tenant-scoped and keyed by serial plus alert type.


### Tenant alert notification outbox

The platform stores notification events in a durable database outbox when a fraud alert is created. Each tenant can configure notifications using:

- `GET /products/notification-settings` — read the authenticated tenant's settings.
- `PATCH /products/notification-settings` — update `enabled` and `min_severity` (`high` or `critical`).
- `GET /products/notifications?status=pending&limit=50` — inspect queued events (`pending`, `processing`, `sent`, or `failed`).
- `GET /products/notifications/{notification_id}/attempts` — inspect tenant-scoped delivery attempt history.

The default is enabled with a `high` severity threshold. Tenant scope is always taken from authentication. Repeated scans that deduplicate into an existing alert refresh its pending outbox payload rather than creating a separate queue item. This release provides durable queueing and inspection only; it does not send email or webhooks. A delivery worker/provider, retry policy, and SSRF-safe webhook configuration must be added before external delivery is enabled.


### Email delivery worker and retries

The durable outbox can be processed by a separate worker. Configure SMTP at the deployment level (never in tenant-controlled webhook/host fields): `SMTP_HOST`, `SMTP_PORT` (default `587`), `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL`, `SMTP_USE_TLS` (default `true`), and optional `SMTP_TIMEOUT_SECONDS` (default `10`). Tenants set only their destination address through `PATCH /products/notification-settings` using `email_recipient`; the address is visible only to that tenant.

Run the worker in a separate process with `python -m notifications.worker`. Delivery completion and retry updates are guarded by the notification's tenant ID and current lease attempt, so stale or mismatched workers cannot finalize another tenant's event. It claims due events, sends email, records each delivery attempt in a tenant-scoped history endpoint, retries failures with exponential backoff (1, 2, 4, 8 minutes, then terminal failure on attempt 5), and reclaims work left in `processing` after a five-minute lease. The worker is safe to run separately from API processes. Delivery is at-least-once: a process crash after SMTP accepts a message but before the database records success can cause a duplicate on retry. Events without a tenant recipient or without SMTP configuration are retried and eventually marked failed. Never commit SMTP credentials to the repository.


### Docker Compose deployment safety

Compose binds host-published web ports to loopback by default so the API, frontend,
Streamlit, Prometheus, Grafana, and MLflow are not exposed to the public network
simply by starting the stack. Set `BIND_ADDRESS=0.0.0.0` only when public or
reverse-proxy access is intentionally required, and place the stack behind a
TLS-terminating reverse proxy and firewall.

Before starting the stack, set strong, unique `POSTGRES_PASSWORD` and
`GRAFANA_ADMIN_PASSWORD` values in the untracked `.env` file. Compose now
fails instead of silently using known development passwords. Do not commit
`.env` or share its contents.

### Configurable API-key quotas and shared Redis rate limiting

Each API key's persisted `rate_limit` is now enforced as its own requests-per-minute quota. API keys are isolated by tenant and a non-secret fingerprint derived from the stored one-way digest; the raw key is never used as a Redis key. JWT callers retain a 300 requests/minute per-tenant-and-client-IP limit.

- Local single-process development: `RATE_LIMIT_BACKEND=memory` (default).
- Multi-instance/Docker deployment: `RATE_LIMIT_BACKEND=redis` and `REDIS_URL=redis://redis:6379/0`.
- Docker Compose starts a persistent Redis 7 service and configures the API to use it.
- Redis uses an atomic `INCR` + `EXPIRE` operation with aligned 60-second windows, so multiple API workers share the same counter. This is a fixed-window algorithm; a boundary can permit a short burst across adjacent windows.
- If Redis is selected but unavailable, requests fail with HTTP 503 rather than silently using per-process counters. HTTP 429 responses include `Retry-After: 60`.

Set an API key's quota when creating it via the existing `rate_limit` argument; rotation preserves that quota. The default for newly generated keys is 1,000 requests/minute.


### API-key usage analytics

Administrators can inspect per-key traffic without exposing API-key secrets:

```bash
curl "http://localhost:8000/auth/api-keys/usage?window_hours=24" \\
  -H "Authorization: Bearer $ADMIN_TOKEN"
```

The response is scoped to the authenticated administrator's tenant and reports a non-secret key fingerprint, active/revoked status, configured requests-per-minute quota, total/allowed/blocked requests in the selected window, current-minute usage and remaining quota, plus hourly buckets. Usage is aggregated into minute-level database records; raw API keys and request payloads are never stored. Only requests that pass through the API-key rate-limit dependency are counted. JWT-authenticated traffic is not included. The default window is 24 hours (maximum 720 hours); up to 100 keys are returned.

Operational note: SQLite remains suitable for local single-instance development. PostgreSQL mode stores usage buckets and the rest of the transactional state in a shared database for multi-instance deployments.


### Tenant security audit trail

Successful logins and API-key lifecycle changes (create, quota update, revoke, rotate) are recorded in the persistent `security_audit_events` table. Events include the tenant, actor, action, non-secret key fingerprint where relevant, limited metadata, and timestamp. Raw API keys, passwords, bearer tokens, and request bodies are never written to the audit trail.

Administrators can read only their own tenant's events:

```bash
curl "http://localhost:8000/auth/audit-events?limit=50&offset=0" \\
  -H "Authorization: Bearer $ADMIN_TOKEN"
```

The endpoint returns newest events first, with a maximum page size of 200. Audit rows are tenant-filtered in the database query.

Each event is linked to the preceding event for the same tenant with a SHA-256 hash. The database migration backfills existing events, and database triggers reject updates and deletes. Verify the retained chain with:

```bash
curl "http://localhost:8000/auth/audit-events/integrity" \\
  -H "Authorization: Bearer $ADMIN_TOKEN"
```

A valid result confirms the stored event contents and links match the chain currently in the database; it is not proof against a privileged database operator who can alter schema/triggers or replace the entire database. Retain audit data indefinitely by default. Do not apply routine row-level TTL deletion: export encrypted, access-controlled backups to durable off-host storage and define an approved archival/legal retention schedule before any controlled purge. Keep backup integrity checks and restore drills separate from this in-database chain check.


### Signed off-database audit checkpoints

The in-database hash chain detects changes to retained rows, but a privileged database operator could replace the database and its chain. Create a signed checkpoint and store it outside the database host to provide an independent recovery point:

```bash
export AUDIT_CHECKPOINT_HMAC_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
python scripts/audit_checkpoint.py create --output ./audit-checkpoints/latest.json
# Copy the checkpoint to a separate, access-controlled immutable/versioned store.
python scripts/audit_checkpoint.py verify --input ./audit-checkpoints/latest.json
python scripts/audit_checkpoint.py compare --input ./audit-checkpoints/latest.json
```

Keep `AUDIT_CHECKPOINT_HMAC_KEY` in a secret manager separate from the database and checkpoint storage. Back it up securely and define a rotation procedure; losing it prevents signature verification. The `compare` command confirms each checkpointed tenant chain remains an exact prefix of the current database, while allowing later appended events. New tenants created after the checkpoint are allowed. This is an operator-run checkpoint tool, not an automatic cloud upload or immutable-storage integration: schedule it and copy outputs off-host using your deployment platform. Do not store the signing key in the checkpoint file or repository.

### API key management and quota controls (admin only)

Administrators can create keys with a custom requests-per-minute quota, inspect
metadata for keys belonging to their tenant, update an active key's quota,
revoke a key, or rotate it. Quotas are enforced by the same rate limiter used by
API requests. Allowed quota range: **1–100,000 requests/minute**.

```bash
# Create a key with a custom quota and permissions
curl -X POST http://localhost:8000/auth/api-keys \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"permissions":["read","predict"],"rate_limit_per_minute":250}'

# List metadata for this tenant; secrets and stored digests are never returned
curl http://localhost:8000/auth/api-keys \
  -H "Authorization: Bearer $ADMIN_TOKEN"

# Update an active key's quota using its 16-character fingerprint
curl -X PATCH http://localhost:8000/auth/api-keys/<fingerprint> \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"rate_limit_per_minute":500}'

# Revoke or rotate a key
curl -X DELETE http://localhost:8000/auth/api-keys/<fingerprint> \
  -H "Authorization: Bearer $ADMIN_TOKEN"
curl -X POST http://localhost:8000/auth/api-keys/<fingerprint>/rotate \
  -H "Authorization: Bearer $ADMIN_TOKEN"
```

New key secrets and rotation replacements are returned only once. Management
operations derive tenant identity from the authenticated administrator, not
from request data. Revoked keys remain visible as revoked metadata but cannot
authenticate. Updating a quota changes the persisted limit used on subsequent
rate-limit checks.


### API key permission scopes

API keys are checked against endpoint permissions as well as their rate limit.
Supported scopes are:

- `read`: retrieve tenant-owned analytics, alerts, history, features and notification status.
- `predict`: run predictions, similarity search, risk explanations and policy Q&A.
- `write`: register products, submit scans and outcomes, and update alert or notification settings.
- `admin`: administrative access, including key management and model training; this scope also satisfies read, predict and write checks.

New managed keys default to the least-privilege `read,predict` scopes. Add `write` only when the integration needs to modify tenant data. JWT users continue to use their assigned roles: the built-in `user` role receives read-only access, while the existing administrator role bypasses individual scope checks. A request missing the required scope receives HTTP 403; unauthorized requests are rejected before consuming the API-key rate-limit quota.


## PostgreSQL Backup and Restore

Use the scripts in `scripts/` with PostgreSQL client tools (`pg_dump`, `pg_restore`, and `sha256sum`). They operate only on PostgreSQL configured through `DATABASE_URL`; they do not back up SQLite databases.

### Create a backup

```bash
export DATABASE_URL='postgresql://USER:PASSWORD@HOST:5432/DATABASE'
export BACKUP_DIR='./backups'
bash scripts/backup_postgres.sh
```

The script writes a PostgreSQL custom-format archive and adjacent SHA-256 file. It uses restrictive file permissions, writes temporary files first, validates the archive with `pg_restore --list`, and only then publishes the completed backup.

### Publish a backup or audit checkpoint to S3

The optional publisher uploads an artifact and its adjacent `.sha256` sidecar, then checks the remote object's SHA-256 metadata and byte length with `head-object`. It does not delete local files or apply retention/deletion policies.

```bash
# Use an AWS role/SSO session or short-lived credentials; avoid long-lived
# access keys in .env or source control.
export ARTIFACT_FILE='./backups/risk-platform-YYYYMMDDTHHMMSSZ.dump'
export S3_BUCKET='your-private-backup-bucket'
export S3_PREFIX='saas-ai-risk-platform/postgres'
export S3_SSE='aws:kms'  # AES256 is also supported
export S3_KMS_KEY_ID='alias/your-backup-key'  # optional; only with aws:kms
bash scripts/publish_artifact_s3.sh
```

To publish an audit checkpoint, create it and its checksum first:

```bash
export AUDIT_CHECKPOINT_HMAC_KEY='(load from your secret manager)'
python scripts/audit_checkpoint.py create --output ./audit-checkpoints/latest.json
sha256sum ./audit-checkpoints/latest.json > ./audit-checkpoints/latest.json.sha256
export ARTIFACT_FILE='./audit-checkpoints/latest.json'
export S3_PREFIX='saas-ai-risk-platform/audit-checkpoints'
bash scripts/publish_artifact_s3.sh
```

The checkpoint HMAC key must remain separate from both the database and S3 credentials/storage. Configure the bucket independently: block public access, require TLS and server-side encryption in its bucket policy, enable versioning, grant only the required upload/read permissions, and define a tested lifecycle/retention policy. Consider S3 Object Lock when immutable retention is required; configure its retention mode and period deliberately. The publisher does not configure bucket policy, versioning, Object Lock, lifecycle rules, schedules, or alerts. Schedule it from a secured host/job and monitor backup age and failures. For restore, retrieve both files, verify the checksum, and use the existing isolated restore procedure.

### Automate daily S3 backups with GitHub Actions (OIDC)

The optional workflow `.github/workflows/scheduled-postgres-backup.yml` runs daily at 02:30 UTC and can also be started manually from the Actions tab. It is disabled by default and runs only when the `ENABLE_SCHEDULED_S3_BACKUPS` Actions environment variable is set to `true`. It creates a custom-format PostgreSQL archive, validates it with `pg_restore --list`, creates a SHA-256 sidecar, and uploads both files through the checksum-verifying S3 publisher. Runs are serialized so two backups cannot overlap. The workflow does not restore databases or delete old objects.

Before enabling it, configure a GitHub Actions environment named `production-backup` (preferably with required reviewers) and add the following environment configuration:

| Type | Name | Purpose |
|---|---|---|
| Secret | `BACKUP_DATABASE_URL` | PostgreSQL connection string for a dedicated, read-only/backup-capable database role |
| Variable | `ENABLE_SCHEDULED_S3_BACKUPS` | Set to `true` to enable scheduled/manual production backups; leave unset or `false` to keep the workflow safely disabled |\n| Variable | `AWS_BACKUP_ROLE_ARN` | IAM role ARN that GitHub Actions may assume through OIDC |
| Variable | `AWS_REGION` | AWS region containing the bucket |
| Variable | `S3_BUCKET` | Private destination bucket name |
| Variable (optional) | `S3_PREFIX` | Object prefix; defaults to `saas-ai-risk-platform/postgres` |
| Variable (optional) | `S3_SSE` | `AES256` by default, or `aws:kms` |
| Variable (optional) | `S3_KMS_KEY_ID` | KMS key ID/ARN/alias when using `aws:kms` |
| Secret (optional) | `SLACK_WEBHOOK_URL` | Slack incoming webhook for failure alerts |

Configure the AWS IAM OIDC provider for `token.actions.githubusercontent.com` and restrict the role trust policy to this repository and the `production-backup` environment subject (`repo:Ashwani4545/saas-ai-risk-platform:environment:production-backup`). Grant only the S3 permissions needed to upload objects and read their metadata in the target prefix, plus the required KMS permissions if using a customer-managed key. Do not create long-lived AWS access-key secrets. Ensure the database endpoint is reachable from the GitHub-hosted runner; use a suitably secured self-hosted runner if the database is private-network-only.

The workflow is deliberately disabled until `ENABLE_SCHEDULED_S3_BACKUPS=true` and the environment secret, remaining variables, IAM OIDC trust, bucket policy, and database network access are configured. The bucket owner must separately enable versioning, block public access, enforce TLS/encryption, and define/test lifecycle retention (and Object Lock if required). GitHub Actions logs and run history provide failure visibility even when Slack is not configured. Review the workflow and environment protection settings before enabling scheduled production backups.

### Monitor S3 backup freshness

The opt-in workflow `.github/workflows/monitor-s3-postgres-backup.yml` checks every six hours that the newest PostgreSQL archive and its checksum sidecar are present, non-empty, and within the configured age limit. It validates S3 object metadata without downloading backup data. Configure `MAX_BACKUP_AGE_HOURS` (default 30) and optionally `SLACK_WEBHOOK_URL` in the `production-backup` environment. The AWS role needs prefix-scoped `s3:ListBucket` and object metadata read access (`s3:GetObject`) for the archive and sidecar. A failed check creates a failed Actions run; Slack alerts are sent when the optional webhook is configured. See [S3 backup freshness monitoring](docs/s3-backup-freshness-monitoring.md) for setup and permissions.

### Audit S3 backup retention and immutability

The optional weekly workflow `.github/workflows/audit-s3-backup-retention.yml` performs a read-only audit of bucket versioning, S3 Object Lock, and lifecycle expiration rules. It requires bucket versioning to be enabled, reports Object Lock/default retention, and flags lifecycle expiration actions for review. Set the `production-backup` environment variable `REQUIRE_S3_OBJECT_LOCK=true` when immutable retention is required; the audit then fails unless Object Lock and a default retention rule are configured. Its IAM role needs only `s3:GetBucketVersioning`, `s3:GetBucketObjectLockConfiguration`, and `s3:GetLifecycleConfiguration`. The audit never changes bucket configuration or objects. See [S3 backup retention audit](docs/s3-backup-retention-audit.md). Do not enable Object Lock or modify lifecycle rules without an approved retention and recovery policy.

### Restore a backup (destructive)

Restore replaces matching database objects in the target database. First restore into an isolated, empty recovery database and verify the application before considering production recovery.

```bash
export DATABASE_URL='postgresql://USER:PASSWORD@RECOVERY_HOST:5432/RECOVERY_DATABASE'
export BACKUP_FILE='./backups/risk-platform-YYYYMMDDTHHMMSSZ.dump'
export RESTORE_CONFIRM='YES_I_UNDERSTAND_THIS_REPLACES_DATABASE_OBJECTS'
bash scripts/restore_postgres.sh
```

When an adjacent `.sha256` file exists, the restore script verifies it before running. It also validates archive readability before modifying the target. The restore uses `--clean --if-exists`; choose the target carefully. A missing checksum triggers a warning, not an integrity guarantee.

### Operational requirements

- Do not commit backups, database URLs, passwords, or credentials to Git.
- Use a dedicated least-privilege backup role where practical and secure credentials with `.pgpass` or your secret manager.
- Copy completed archives and checksums to independent, access-controlled storage; a local backup is not disaster recovery.
- Schedule backups externally (cron, Kubernetes CronJob, or your managed platform) and monitor failures and backup age.
- Periodically restore into a disposable PostgreSQL instance and run application, migration, and tenant-isolation checks. Creating an archive alone does not prove recoverability.
- These scripts do not configure encryption, cloud upload, retention deletion, or a backup schedule; provide those controls in the deployment environment.


### Local service binding

The Compose stack binds published service ports to `127.0.0.1` by default, including Kafka and ZooKeeper. Set `BIND_ADDRESS` only when you intentionally need another interface; expose internal infrastructure ports only behind an authenticated, network-restricted deployment boundary.

### Browser CORS policy

Set `CORS_ORIGINS` to a comma-separated list of exact browser origins, including scheme and port (for example, `https://app.example.com,https://admin.example.com`). Local development defaults to `*`; production requires explicit HTTPS origins. `CORS_ALLOW_CREDENTIALS` defaults to `false`; enable it only when cookies or other credentialed cross-origin requests are required. Wildcard origins cannot be combined with credentialed CORS. Allowed methods are GET, POST, PUT, PATCH, DELETE, and OPTIONS; allowed headers are Authorization, Content-Type, and X-API-Key.


### Production operations

See [Production Deployment and Operations](docs/production-deployment.md) for secure image builds, required secrets, model artifact provisioning, network controls, monitoring, and backup/restore release gates.

### Security maintenance

Pull requests and pushes to `main` run CodeQL security-extended analysis; a weekly CodeQL scan and weekly Dependabot updates cover Python dependencies and GitHub Actions. Review scanner findings and dependency-update pull requests before release.
