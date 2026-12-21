# Multi-stage, non-root Python 3.12 container for eTaxFlow.
# Portable across Google Cloud Run (scale-to-zero), VPS/Coolify, Fly.io, and Render.

FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

COPY requirements.txt .
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install -r requirements.txt


FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    PORT=8000

RUN groupadd --system etaxflow \
    && useradd --system --gid etaxflow --home-dir /app etaxflow

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=etaxflow:etaxflow . .

# Pre-collect WhiteNoise static assets into the image (non-secret build-time defaults).
RUN DEBUG=false \
    SECRET_KEY=build-time-collectstatic-placeholder-only \
    DATABASE_URL=sqlite:///:memory: \
    ALLOWED_HOSTS=localhost \
    python manage.py collectstatic --noinput

USER etaxflow

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.getenv(\"PORT\", \"8000\")}/healthz', timeout=3)"

CMD ["gunicorn", "etaxflow.wsgi:application"]
