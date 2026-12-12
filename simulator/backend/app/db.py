"""Database engine / session helpers. Plain PostgreSQL works; Timescale/PostGIS are optional accelerators."""
from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from .config import get_settings
from .models import Base

log = logging.getLogger("sim.db")

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    global _engine, _SessionLocal
    if _engine is None:
        url = get_settings().database_url
        _engine = create_engine(url, pool_size=10, max_overflow=20, pool_pre_ping=True, future=True)
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False, autoflush=False)
    return _engine


def reset_engine() -> None:
    """Dispose engine (used by tests that switch DATABASE URL)."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None


def SessionFactory() -> sessionmaker[Session]:
    get_engine()
    assert _SessionLocal is not None
    return _SessionLocal


@contextmanager
def session_scope() -> Iterator[Session]:
    s = SessionFactory()()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def get_db() -> Iterator[Session]:
    """FastAPI dependency."""
    s = SessionFactory()()
    try:
        yield s
    finally:
        s.close()


def ensure_database_exists(url: str | None = None) -> None:
    """Create the target database when missing (needed for fresh dev machines / test DBs)."""
    import psycopg

    u = make_url(url or get_settings().database_url)
    dbname = u.database
    admin = u.set(database="postgres")
    conninfo = f"host={admin.host} port={admin.port or 5432} user={admin.username} dbname=postgres"
    if admin.password:
        conninfo += f" password={admin.password}"
    with psycopg.connect(conninfo, autocommit=True) as c:
        exists = c.execute("SELECT 1 FROM pg_database WHERE datname=%s", (dbname,)).fetchone()
        if not exists:
            c.execute(f'CREATE DATABASE "{dbname}"')
            log.info("created database %s", dbname)


def drop_database(url: str) -> None:
    import psycopg

    u = make_url(url)
    admin = u.set(database="postgres")
    conninfo = f"host={admin.host} port={admin.port or 5432} user={admin.username} dbname=postgres"
    if admin.password:
        conninfo += f" password={admin.password}"
    with psycopg.connect(conninfo, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{u.database}" WITH (FORCE)')


def init_db() -> dict[str, bool]:
    """Create schema (idempotent). Alembic-managed deployments run `alembic upgrade head` first."""
    ensure_database_exists()
    eng = get_engine()
    ext = {"timescaledb": False, "postgis": False}
    with eng.connect() as c:
        for name in ("timescaledb", "postgis"):
            try:
                c.execute(text(f'CREATE EXTENSION IF NOT EXISTS "{name}"'))
                c.commit()
                ext[name] = True
            except Exception:
                c.rollback()
    Base.metadata.create_all(eng)
    from .models import VALUE_COLS
    with eng.begin() as c:   # additive schema evolution: columns introduced after a database was created
        for col in VALUE_COLS:
            c.execute(text(f"ALTER TABLE telemetry_history ADD COLUMN IF NOT EXISTS {col} double precision"))
    if not ext["timescaledb"]:
        # a history worker that was killed hard may have left the bulk-load without its key/index: repair (cheap no-op normally)
        with eng.begin() as c:
            have = {r[0] for r in c.execute(text("SELECT indexname FROM pg_indexes WHERE tablename='telemetry_history'"))}
            if "telemetry_history_pkey" not in have:
                log.warning("telemetry_history primary key missing (interrupted history job?) — rebuilding")
                c.execute(text("ALTER TABLE telemetry_history ADD CONSTRAINT telemetry_history_pkey PRIMARY KEY (asset_id, ts)"))
            c.execute(text("CREATE INDEX IF NOT EXISTS ix_telemetry_history_type_ts ON telemetry_history (asset_type, ts)"))
    if ext["timescaledb"]:
        try:
            with eng.begin() as c:
                c.execute(text("SELECT create_hypertable('telemetry_history','ts', if_not_exists => TRUE, migrate_data => TRUE)"))
        except Exception as e:  # pragma: no cover - only when Timescale present
            log.warning("create_hypertable failed: %s", e)
    log.info("db ready (extensions: %s)", ext)
    return ext
