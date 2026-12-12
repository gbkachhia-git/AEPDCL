# DISCOM Grid Simulator — API image  (NOTE: written on a machine without Docker; statically reviewed, not built here)
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /srv/sim
RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY app ./app
COPY alembic.ini* ./
COPY alembic ./alembic
EXPOSE 8001
HEALTHCHECK --interval=15s --timeout=5s --start-period=120s --retries=10 CMD curl -fsS http://localhost:8001/health || exit 1
# alembic creates the DB (if missing) + schema; first start then seeds the default network + history (hence the generous start period)
CMD ["sh", "-c", "alembic upgrade head && python -m app.cli serve --host 0.0.0.0 --port 8001"]
