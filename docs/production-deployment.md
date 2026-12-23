# Production deployment and operations

This repository is deployable as an application, but a production rollout still requires operator-provided secrets, model artifacts, network controls, and backup infrastructure. The defaults below are intentionally fail-closed where missing configuration would create unsafe behavior.

## Build the production-default image

```bash
docker build -t saas-ai-risk-platform:latest .
```

The default `BUILD_DEMO_ARTIFACTS=false` does not seed demo users, create sample tenant records, or train synthetic models during the image build. Do not set `BUILD_DEMO_ARTIFACTS=true` for production images; that option is only for local/demo builds.

The API runs as UID `10001`. The Compose file bind-mounts `./data` and `./models`; make those directories writable by the container user before startup:

```bash
sudo chown -R 10001:10001 ./data ./models
```

Provision trusted model artifacts before enabling prediction traffic. The shared model artifacts live under `models/trained/`; tenant-specific artifacts live under `models/trained/tenants/<tenant_id>/`. A tenant without a trained model intentionally receives HTTP 503 rather than silently using another tenant's model. The authenticated tenant administrator can use `POST /models/train` after that tenant has sufficient labeled data.

## Required production configuration

Set these values through a secret manager or an untracked `.env` file:

- `APP_ENV=production`
- `JWT_SECRET_KEY`: at least 32 characters; generate with `python -c 'import secrets; print(secrets.token_urlsafe(48))'`.
- `PRODUCT_QR_SIGNING_KEY`: a separate random value of at least 32 characters.
- `POSTGRES_PASSWORD`: strong unique PostgreSQL password.
- `GRAFANA_ADMIN_PASSWORD`: strong unique Grafana password.
- `DATABASE_URL`: PostgreSQL connection URL.
- `RATE_LIMIT_BACKEND=redis` and `REDIS_URL` when running more than one API instance.
- `CORS_ORIGINS`: comma-separated exact HTTPS browser origins; wildcard is rejected in production.
- `PUBLIC_VERIFICATION_BASE_URL`: public HTTPS origin used in signed product QR links.
- `SEED_DEMO_DATA=false`.

Never commit secrets, database dumps, generated API keys, or production model artifacts to source control. Rotate JWT and QR signing secrets deliberately: rotation invalidates existing JWT sessions and requires reissuing signed product labels if old signatures are no longer accepted.

## Network and proxy controls

- Put the API behind a TLS-terminating reverse proxy or load balancer.
- Set `FORWARDED_ALLOW_IPS` to the exact proxy IPs/CIDRs. Never use `*` for forwarded-header trust.
- Keep PostgreSQL, Redis, Kafka, Zookeeper, Prometheus, and MLflow on private container/network interfaces. Do not publish internal service ports to the public internet.
- Restrict `GET /metrics` to the monitoring network; it is an operational endpoint, not a public API.
- Keep the default loopback host binding unless a controlled reverse proxy requires another binding.

## Health, monitoring, and recovery

- Compare a trusted training baseline with a recent production feature snapshot using `python scripts/check_feature_drift.py --reference baseline.parquet --current recent.parquet`. The script reports population stability index (PSI) by model feature and exits with status 2 when any feature reaches the high-drift band (PSI >= 0.25). Treat this as a screening signal: confirm data quality and model performance with labeled outcomes before retraining.
- Run the comparison from a scheduled job after exporting a privacy-reviewed, schema-compatible feature snapshot. Keep the baseline immutable and versioned with the model; retain current snapshots only according to the organization's data-retention policy. Alert on exit status 2 and investigate upstream data changes before retraining. Do not automatically retrain or deploy a model solely because PSI is high.
- The repository now runs CodeQL security-extended analysis on pull requests, pushes to `main`, and weekly. Dependabot checks Python dependencies and GitHub Actions weekly and opens update pull requests. Review and test updates before merging; these scanners do not replace runtime monitoring or a manual security review.
- Use `GET /health/live` for process liveness and `GET /health/ready` for database readiness.
- Scrape `GET /metrics` from the private Prometheus network. Tenant identifiers are intentionally excluded from metric labels to keep cardinality bounded.
- MLflow tracking data is stored under `/app/data/mlflow.db` for the API and `/mlruns/mlflow.db` for the MLflow service in Compose; retain the mounted data directories.
- Configure the scheduled S3 backup workflows only after the AWS role, region, bucket, repository variables, and permissions have been provisioned. Run a restore drill and verify the restored application before relying on a backup.
- Keep a tested off-host backup and document recovery ownership, retention, and restore approval procedures.

## Release gate

Before a production rollout, require passing Python compatibility tests, PostgreSQL integration/restore tests, the container smoke test, a tenant-isolation review, and an operator-reviewed restore drill. A green CI run does not replace threat modeling, infrastructure review, or validation against real production data.
