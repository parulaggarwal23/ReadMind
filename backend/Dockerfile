FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# CPU-only torch keeps the image ~2 GB smaller than the default CUDA build
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# DEV-10: bake the embedding + reranker models into the image so new pods start warm.
# Build with --build-arg PRELOAD_MODELS=false for a smaller image (models download on first use).
ARG PRELOAD_MODELS=true
ENV HF_HOME=/opt/hf-cache
RUN if [ "$PRELOAD_MODELS" = "true" ]; then python -c "\
from sentence_transformers import SentenceTransformer, CrossEncoder; \
SentenceTransformer('BAAI/bge-small-en-v1.5'); CrossEncoder('BAAI/bge-reranker-base')"; fi

COPY . .
# DEV-11: record which commit this image was built from (shown by /api/version and the UI)
ARG GIT_SHA=dev
ARG APP_VERSION=dev
ARG BUILD_TIME=""
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 GIT_SHA=$GIT_SHA APP_VERSION=$APP_VERSION BUILD_TIME=$BUILD_TIME
RUN useradd --create-home --shell /bin/bash appuser && chown -R appuser:appuser /app /opt/hf-cache
USER appuser
EXPOSE 8000
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
