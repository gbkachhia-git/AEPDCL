"""First-start seeding and (re)generation of the synthetic network."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import numpy as np
from sqlalchemy import func, select, text

from . import models as m
from .config import get_settings
from .db import get_engine, init_db, session_scope
from .history.generator import generate_history
from .network.generator import build_network, persist_network
from .network.taps import calibrate_taps
from .security import seed_security

log = logging.getLogger("sim.seed")


def seed_misc(seed: int = 5) -> None:
    """ERP work orders / asset-management maintenance records referencing the generated assets (synthetic)."""
    rng = np.random.default_rng(seed)
    now = datetime.now(timezone.utc)
    with session_scope() as s:
        s.execute(text("DELETE FROM erp_work_orders"))
        s.execute(text("DELETE FROM assetmgmt_maintenance"))
        dts = [a.asset_id for a in s.execute(select(m.Asset).where(m.Asset.asset_type == "distribution_transformer")).scalars()]
        ptrs = [a.asset_id for a in s.execute(select(m.Asset).where(m.Asset.asset_type == "power_transformer")).scalars()]
        fdrs = [a.asset_id for a in s.execute(select(m.Asset).where(m.Asset.asset_type == "feeder")).scalars()]
        if not dts:
            return
        kinds = [("oil_sampling", "DT oil sampling & BDV test", 4500), ("thermography", "Infra-red thermography of terminations", 2500),
                 ("insulator_replacement", "Replace cracked pin insulators", 18000), ("tree_trimming", "Tree trimming along 11 kV corridor", 12000),
                 ("meter_replacement", "Replace faulty smart meters", 9000), ("transformer_overhaul", "Transformer overhaul / re-filtering", 85000),
                 ("breaker_service", "Breaker contact service & timing test", 22000), ("lt_cable_repair", "LT cable repair", 14000)]
        n = 0
        for i in range(48):
            k = kinds[int(rng.integers(len(kinds)))]
            asset = str(rng.choice(fdrs if k[0] in ("tree_trimming", "insulator_replacement") else (ptrs if k[0] == "breaker_service" else dts)))
            created = now - timedelta(days=float(rng.uniform(1, 85)))
            status = str(rng.choice(["open", "in_progress", "closed"], p=[0.3, 0.2, 0.5]))
            s.add(m.WorkOrder(wo_id=f"WO-{now.year}-{i + 1:05d}", asset_id=asset, kind=k[0], description=k[1], status=status,
                              priority=str(rng.choice(["low", "medium", "high"], p=[0.3, 0.5, 0.2])), created_at=created,
                              closed_at=(created + timedelta(days=float(rng.uniform(1, 12)))) if status == "closed" else None, est_cost=float(k[2] * rng.uniform(0.8, 1.3))))
            n += 1
        for a in ptrs + list(rng.choice(dts, size=min(len(dts), 60), replace=False)):
            for _ in range(int(rng.integers(1, 4))):
                k = ["oil_test", "thermography", "inspection", "tap_changer_service", "protection_test"][int(rng.integers(5))]
                s.add(m.MaintenanceRecord(asset_id=str(a), ts=now - timedelta(days=float(rng.uniform(5, 700))), kind=k, description=f"{k.replace('_', ' ')} completed (synthetic record)",
                                          status="done", performed_by=f"Crew-{int(rng.integers(1, 9))}"))


def regenerate_network(rt, cfg: dict | None = None, history_days: int | None = None) -> dict:
    """Destructive: replaces master data, clears history/events/alarms/outages, reloads the runtime."""
    rt.stop()
    with rt.lock:
        eng = get_engine()
        with eng.begin() as c:
            for tbl in ("telemetry_history", "alarms", "events", "outages", "ami_events", "scenarios", "switching_log", "runtime_state", "history_jobs"):
                c.execute(text(f"DELETE FROM {tbl}"))
        bundle = build_network(cfg or {})
        with session_scope() as s:
            counts = persist_network(s, bundle)
        seed_misc(int(bundle["config"].get("seed", 5)))
        with session_scope() as s_:
            calibrate_taps(s_)
        rt.loaded = False
        rt.load()
        out = {"counts": counts, "config": bundle["config"]}
        days = get_settings().seed_history_days if history_days is None else history_days
        if days and days > 0:
            out["history"] = generate_history(days=days)
            rt.load()
        return out


def ensure_seeded(rt) -> None:
    """Idempotent start-up: schema, users/API key, default network and history, then load the runtime."""
    s = get_settings()
    init_db()
    with session_scope() as db:
        seed_security(db)
        n_assets = db.execute(select(func.count()).select_from(m.Asset)).scalar_one()
    if n_assets == 0 and s.seed_on_start:
        log.info("seeding default network…")
        bundle = build_network({"seed": s.sim_seed})
        with session_scope() as db:
            persist_network(db, bundle)
        seed_misc(s.sim_seed)
        with session_scope() as db:
            calibrate_taps(db)
        n_assets = 1
    if n_assets > 0:
        with session_scope() as db:
            n_hist = db.execute(text("SELECT count(*) FROM telemetry_history")).scalar_one()
        if n_hist == 0 and s.seed_history_days > 0 and s.seed_on_start:
            log.info("generating %s days of history…", s.seed_history_days)
            info = generate_history(days=s.seed_history_days)
            log.info("history: %s", info)
        rt.load()
