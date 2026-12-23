FROM python:3.10-slim

WORKDIR /app

# Demo data/model generation is opt-in. Production images must not contain
# seeded demo users, synthetic tenant records, or build-time database state.
ARG BUILD_DEMO_ARTIFACTS=false

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    passwd \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN mkdir -p data models/trained

# Only enable this for an explicitly requested local/demo image build.
RUN if [ "$BUILD_DEMO_ARTIFACTS" = "true" ]; then \
      python -c "from data.generate_features import save_features; save_features()" && \
      python -c "from models.risk_model import train_and_save_models; train_and_save_models()" && \
      APP_ENV=development python -c "from core import db; db.init_db()" && \
      APP_ENV=development python -c "from product_auth.data_generator import generate_and_persist_scan_data; generate_and_persist_scan_data()" && \
      python -c "from product_auth.fraud_model import train_and_save_fraud_model; train_and_save_fraud_model()"; \
    fi

# The runtime user can write only to application data/model directories.
RUN useradd --create-home --uid 10001 app \
    && chown -R app:app /app/data /app/models \
    && chmod -R u+rwX /app/data /app/models
USER app

EXPOSE 8000
EXPOSE 8501

CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
