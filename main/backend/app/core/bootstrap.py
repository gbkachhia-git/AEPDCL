"""Startup bootstrap: schema, guarded extensions, audit immutability trigger, seeds. Idempotent + advisory-locked."""
from __future__ import annotations

import logging

from sqlalchemy import select, text

from app.core import settings_service
from app.core.config import get_settings
from app.core.db import SessionLocal, get_engine
from app.core.modules import import_models
from app.core.permissions import ALL_PERMISSIONS, ROLE_DESCRIPTIONS, ROLE_PERMISSIONS, SEED_USERS
from app.core.security import hash_password
from app.models import Base
from app.models.security import Permission, Role, User

log = logging.getLogger("app.bootstrap")
LOCK_ID = 727_001
FEATURES: dict[str, bool] = {"postgis": False, "timescaledb": False}

AUDIT_TRIGGER_SQL = [
    """CREATE OR REPLACE FUNCTION audit_log_immutable() RETURNS trigger AS $$
       BEGIN RAISE EXCEPTION 'audit_log is append-only (% blocked)', TG_OP; END; $$ LANGUAGE plpgsql""",
    "DROP TRIGGER IF EXISTS trg_audit_log_immutable ON audit_log",
    """CREATE TRIGGER trg_audit_log_immutable BEFORE UPDATE OR DELETE ON audit_log
       FOR EACH ROW EXECUTE FUNCTION audit_log_immutable()""",
]

POSTGIS_SQL = [
    "ALTER TABLE assets ADD COLUMN IF NOT EXISTS geom geometry(Geometry,4326)",
    "CREATE INDEX IF NOT EXISTS ix_assets_geom ON assets USING GIST (geom)",
    """CREATE OR REPLACE FUNCTION assets_geom_sync() RETURNS trigger AS $$
       BEGIN
         IF NEW.geojson IS NOT NULL AND jsonb_typeof(NEW.geojson::jsonb) = 'object' THEN
           NEW.geom := ST_SetSRID(ST_GeomFromGeoJSON(NEW.geojson::text), 4326);
         ELSIF NEW.lat IS NOT NULL AND NEW.lon IS NOT NULL THEN
           NEW.geom := ST_SetSRID(ST_MakePoint(NEW.lon, NEW.lat), 4326);
         END IF;
         RETURN NEW;
       END; $$ LANGUAGE plpgsql""",
    "DROP TRIGGER IF EXISTS trg_assets_geom ON assets",
    """CREATE TRIGGER trg_assets_geom BEFORE INSERT OR UPDATE OF lat, lon, geojson ON assets
       FOR EACH ROW EXECUTE FUNCTION assets_geom_sync()""",
]


def _try_ddl(conn, sql: str) -> bool:
    try:
        conn.execute(text(sql))
        return True
    except Exception as e:  # extension not installed etc. — optional accelerators only
        log.info("optional DDL skipped (%s): %s", sql[:48], str(e).splitlines()[0])
        return False


def ensure_schema() -> None:
    engine = get_engine()
    import_models()
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": LOCK_ID})
        try:
            FEATURES["postgis"] = _try_ddl(conn, "CREATE EXTENSION IF NOT EXISTS postgis")
            FEATURES["timescaledb"] = _try_ddl(conn, "CREATE EXTENSION IF NOT EXISTS timescaledb")
            Base.metadata.create_all(engine)
            for stmt in AUDIT_TRIGGER_SQL:
                conn.execute(text(stmt))
            if FEATURES["postgis"]:
                for stmt in POSTGIS_SQL:
                    _try_ddl(conn, stmt)
            if FEATURES["timescaledb"]:
                _try_ddl(conn, "SELECT create_hypertable('telemetry','ts', if_not_exists => TRUE, migrate_data => TRUE)")
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_ID})
    log.info("schema ready (features=%s)", FEATURES)


def seed(default_password: str | None = None) -> dict:
    """Seed permissions, roles, settings (idempotent) and demo users (only when `users` is empty)."""
    default_password = default_password or get_settings().seed_default_password
    db = SessionLocal()
    stats = {"permissions": 0, "roles": 0, "users": 0, "settings": 0}
    try:
        db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": LOCK_ID + 1})
        perms = {p.name: p for p in db.scalars(select(Permission))}
        new_perm_names: set[str] = set()
        for name, desc in ALL_PERMISSIONS:
            if name not in perms:
                perms[name] = Permission(name=name, description=desc)
                db.add(perms[name])
                new_perm_names.add(name)
                stats["permissions"] += 1
        db.flush()
        roles = {r.name: r for r in db.scalars(select(Role))}
        for rname, plist in ROLE_PERMISSIONS.items():
            role = roles.get(rname)
            if role is None:
                role = Role(name=rname, description=ROLE_DESCRIPTIONS.get(rname), is_system=True)
                role.permissions = [perms[p] for p in plist]
                db.add(role)
                roles[rname] = role
                stats["roles"] += 1
            else:  # existing (possibly admin-edited) role: only grant permissions introduced by this release
                have = {p.name for p in role.permissions}
                for p in plist:
                    if p in new_perm_names and p not in have:
                        role.permissions.append(perms[p])
        db.flush()
        if db.scalar(select(User.id).limit(1)) is None:
            pw = hash_password(default_password)
            for uname, (rname, full) in SEED_USERS.items():
                u = User(username=uname, full_name=full, email=f"{uname}@discom.example", password_hash=pw, is_active=True)
                u.roles = [roles[rname]]
                db.add(u)
                stats["users"] += 1
        stats["settings"] = settings_service.seed_defaults(db)
        db.commit()
    finally:
        db.close()
    if any(stats.values()):
        log.info("seeded %s", stats)
    return stats


def run_bootstrap() -> None:
    s = get_settings()
    if s.auto_create_schema:
        ensure_schema()
    if s.seed_on_start:
        seed()
