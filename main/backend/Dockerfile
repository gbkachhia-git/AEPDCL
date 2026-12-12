# Main platform backend (FastAPI). NOTE: authored on a machine without Docker — validated statically only.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /srv

# system libs: libgomp for numpy/scipy (pandapower), fonts for PDF charts
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 fonts-dejavu-core curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements*.txt ./
RUN pip install -r requirements.txt

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=40s --retries=5 \
  CMD curl -fsS http://127.0.0.1:8000/health || exit 1

# Schema is managed by Alembic (baseline 0001): migrate first, then serve. docker-compose sets AUTO_CREATE_SCHEMA=false;
# for plain `docker run` without compose set it yourself (the dev default `true` would also create tables, harmlessly
# idempotent with the migration). `python -m alembic` puts the working dir on sys.path so env.py can import `app`.
CMD ["sh", "-c", "python -m alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers"]
