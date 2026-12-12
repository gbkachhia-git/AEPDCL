"""Live rule engine: evaluates every persisted telemetry batch against `alert_rules`.

* Rules are data (table `alert_rules`); levels reference `app_settings` keys unless an explicit value override is stored.
* Per (rule, asset) state machine: `for_samples`/`for_seconds` persistence before raising, `clear_samples` consecutive
  healthy samples inside a hysteresis margin before clearing.
* Samples with quality `bad`/`suspect` and samples older than `alerts.max_row_age_s` (relative to the newest sample seen)
  are ignored, so injected sensor spikes and history back-fill never raise alerts.
* The database is the source of truth: on (re)load the engine rebuilds its in-memory state from active alerts.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit
from app.core import settings_service as ss
from app.core.db import session_scope
from app.models.assets import Asset
from app.models.base import utcnow
from app.models.telemetry import TelemetryLatest
from app.modules.alerts import catalog as cat
from app.modules.alerts import service as svc
from app.modules.alerts.models import Alert, AlertRule

log = logging.getLogger("discom.alerts.rules")

OPS = {"gt": lambda v, t: v > t, "ge": lambda v, t: v >= t, "lt": lambda v, t: v < t, "le": lambda v, t: v <= t, "abs_lt": lambda v, t: abs(v) < t}
UPPER_OPS = {"gt", "ge"}  # a "safe" value is BELOW the threshold for these, above it otherwise
TYPE_ORDER = {"substation": 0, "feeder": 1, "power_transformer": 2, "distribution_transformer": 3}
EVIDENCE_FIELDS = ("v_pu", "v_ll_kv", "i_avg_a", "loading_pct", "p_kw", "q_kvar", "s_kva", "pf", "temp_c", "freq_hz", "i_unbalance_pct", "supply_ok")


def resolve_levels(levels: list[dict] | None) -> list[dict]:
    """Levels with concrete numeric values (explicit `value` wins, else live `app_settings[setting]`), worst-first."""
    out = []
    for lv in levels or []:
        val = lv.get("value")
        if val is None and lv.get("setting"):
            val = ss.get_setting(lv["setting"])
        if val is None:
            continue
        out.append({"severity": lv["severity"], "op": lv["op"], "value": float(val), **({"setting": lv["setting"]} if lv.get("setting") and lv.get("value") is None else {})})
    out.sort(key=lambda x: -cat.rank(x["severity"]))
    return out


def metric_value(row: dict, metric: str | None) -> float | None:
    if not metric:
        return None
    v = row.get(metric)
    if v is None and metric == "i_unbalance_pct":
        cur = [row.get(k) for k in ("i_r", "i_y", "i_b")]
        if all(c is not None for c in cur):
            mean = sum(cur) / 3.0
            v = (max(abs(c - mean) for c in cur) / mean * 100.0) if mean > 1e-6 else 0.0
    return None if v is None else float(v)


@dataclass
class RuleSpec:
    code: str
    category: str
    kind: str
    metric: str | None
    unit: str | None
    applies_to: frozenset[str]
    levels: list[dict]
    guards: dict
    for_samples: int
    for_seconds: int
    clear_samples: int
    clear_margin: float
    params: dict

    def applicable(self, value: float | None, row: dict) -> bool:
        g = self.guards or {}
        if value is None:
            return False
        if "value_min" in g and value < g["value_min"]:
            return False
        if "value_max" in g and value > g["value_max"]:
            return False
        if "min_abs_p_kw" in g:
            p = row.get("p_kw")
            if p is None or abs(p) < g["min_abs_p_kw"]:
                return False
        return True

    def classify(self, value: float, margin: float = 0.0) -> tuple[str | None, float | None]:
        """Worst matching level. `margin` shifts every threshold toward the safe side (used for the clear test)."""
        for lv in self.levels:
            t = lv["value"]
            adj = t - margin if lv["op"] in UPPER_OPS else t + margin
            if OPS[lv["op"]](value, adj):
                return lv["severity"], t
        return None, None


@dataclass
class Decision:
    kind: str  # viol | ok | na
    severity: str | None = None
    category: str | None = None
    value: float | None = None
    threshold: float | None = None
    clear_ok: bool = True
    extra: str | None = None
    evidence: dict = field(default_factory=dict)


@dataclass
class _St:
    viol: int = 0
    first_ts: datetime | None = None
    clear: int = 0
    alert_id: int | None = None
    category: str | None = None
    severity: str | None = None
    last_write_ts: datetime | None = None


def spec_from_row(r: AlertRule) -> RuleSpec:
    return RuleSpec(code=r.code, category=r.category, kind=r.kind, metric=r.metric, unit=r.unit, applies_to=frozenset(r.applies_to or []),
                    levels=resolve_levels(r.levels), guards=r.guards or {}, for_samples=max(1, r.for_samples or 1), for_seconds=max(0, r.for_seconds or 0),
                    clear_samples=max(1, r.clear_samples or 1), clear_margin=float(r.clear_margin or 0.0), params=r.params or {})


class RuleEngine:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.by_type: dict[str, list[RuleSpec]] = {}
        self.specs: dict[str, RuleSpec] = {}
        self.state: dict[tuple[str, str], _St] = {}
        self.active_keys: set[str] = set()  # "<asset>|<category>" with a live alert (drives consequential-alert suppression)
        self.loaded_at = 0.0
        self.watermark: datetime | None = None
        self.stats = {"batches": 0, "rows": 0, "skipped_quality": 0, "skipped_old": 0, "raised": 0, "cleared": 0, "errors": 0, "last_batch_at": None, "last_batch_ms": None}
        self._reload_every = 30.0

    # ---------------------------------------------------------------- configuration
    def reload(self, db: Session) -> int:
        rules = db.scalars(select(AlertRule).where(AlertRule.enabled.is_(True), AlertRule.kind.in_(("threshold", "supply")))).all()
        specs = [spec_from_row(r) for r in rules]
        by_type: dict[str, list[RuleSpec]] = {}
        for s in specs:
            for t in s.applies_to:
                by_type.setdefault(t, []).append(s)
        with self.lock:
            self.specs = {s.code: s for s in specs}
            self.by_type = by_type
            codes = set(self.specs)
            live = db.scalars(select(Alert).where(Alert.condition_active.is_(True), Alert.state.in_(svc.LIVE), Alert.rule_code.in_(codes))).all()
            old = self.state
            self.state = {}
            self.active_keys = set()
            for a in live:
                st = old.get((a.rule_code, a.asset_id)) or _St()
                st.alert_id, st.category, st.severity = a.id, a.category, a.severity
                self.state[(a.rule_code, a.asset_id)] = st
                self.active_keys.add(a.dedupe_key)
            for k, st in old.items():  # keep in-flight persistence counters of rules that still exist
                if k not in self.state and k[0] in codes and (st.viol or st.clear):
                    self.state[k] = st
            self.loaded_at = datetime.now().timestamp()
        return len(specs)

    def _maybe_reload(self, db: Session) -> None:
        if datetime.now().timestamp() - self.loaded_at > self._reload_every:
            self.reload(db)

    # ---------------------------------------------------------------- evaluation
    def _decide(self, spec: RuleSpec, row: dict, ctx: svc.AssetCtx | None) -> Decision:
        if spec.kind == "supply":
            return self._decide_supply(spec, row, ctx)
        v = metric_value(row, spec.metric)
        if not spec.applicable(v, row):
            return Decision("na", clear_ok=True)
        sev, thr = spec.classify(v)
        ev = {}
        if sev:
            if spec.code == "REVERSE_FLOW":
                ev = self._reverse_flow_evidence(spec, row, ctx, v)
            elif spec.code == "LOAD_OVER" and ctx is not None and ctx.rated_kva:
                ev = {"rated_kva": ctx.rated_kva}
            return Decision("viol", sev, spec.category, v, thr, False, evidence=ev)
        clear_ok = spec.classify(v, spec.clear_margin)[0] is None
        return Decision("ok", value=v, clear_ok=clear_ok)

    def _decide_supply(self, spec: RuleSpec, row: dict, ctx: svc.AssetCtx | None) -> Decision:
        p = spec.params
        dead_v, restore_v = float(p.get("dead_v_pu", 0.2)), float(p.get("restore_v_pu", 0.8))
        v, so = row.get("v_pu"), row.get("supply_ok")
        dead = (so is False) or (v is not None and v < dead_v)
        alive = (so is not False) and v is not None and v >= restore_v
        if not dead:
            return Decision("ok", value=v, clear_ok=alive or (v is None and so is True))
        category, sev = spec.category, (spec.levels[0]["severity"] if spec.levels else "high")
        extra = None
        if row.get("asset_type") == "distribution_transformer" and ctx is not None:
            if ctx.feeder_id and f"{ctx.feeder_id}|feeder_outage" in self.active_keys:
                return Decision("ok", value=v, clear_ok=False)  # consequence of the feeder outage → carried by that alert / outage record
            hv, hv_nom = row.get("v_hv_kv"), ctx.voltage_kv
            if hv is not None and hv_nom and hv >= float(p.get("hv_alive_fraction", 0.8)) * hv_nom:
                category, sev = "transformer_failure", str(p.get("failure_severity", "critical"))
                extra = "Primary (HV) voltage is present while the secondary is dead — transformer/LT-side failure suspected."
            else:
                extra = "No supply on the transformer (HV side also dead or unknown)."
        return Decision("viol", sev, category, v, dead_v, False, extra=extra, evidence={"supply_ok": so, "v_hv_kv": row.get("v_hv_kv")})

    def _reverse_flow_evidence(self, spec: RuleSpec, row: dict, ctx: svc.AssetCtx | None, v: float) -> dict:
        rate = float(spec.params.get("export_rate_per_kwh", 0))
        fid = ctx.feeder_id if ctx and ctx.feeder_id else (ctx.asset_id if ctx else None)
        ders = []
        if fid:
            for a in svc.ASSETS.snapshot():  # already loaded for this batch
                if a.asset_type in ("solar_pv", "wind", "bess", "other_der") and a.feeder_id == fid:
                    ders.append({"asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.name})
        return {"reverse_power_kw": round(-v, 2), "der_assets": ders[:20],
                "financial_impact_estimate": {"energy_kwh_per_hour": round(-v, 2), "value_per_hour": round(-v * rate, 2), "currency": spec.params.get("currency", ""),
                                              "assumption": f"export_rate_per_kwh={rate} (rule parameter; estimate, not a billed figure)", "data_class": "calculated"}}

    def _evidence(self, spec: RuleSpec, row: dict, dec: Decision, st: _St) -> dict:
        ts = row["ts"]
        ev = {"ts": ts.isoformat() if isinstance(ts, datetime) else str(ts), "first_ts": st.first_ts.isoformat() if st.first_ts else None, "samples": st.viol,
              "metric": spec.metric, "value": dec.value, "limit": dec.threshold, "levels": spec.levels, "rule": spec.code,
              "values": {k: row[k] for k in EVIDENCE_FIELDS if row.get(k) is not None}, "quality": row.get("quality"), "origin": row.get("origin")}
        ev.update(dec.evidence)
        return ev

    # ---------------------------------------------------------------- batch processing
    def process_rows(self, rows: list[dict], db: Session | None = None, now: datetime | None = None) -> dict[str, int]:
        """Evaluate telemetry rows (dicts with asset_id, asset_type, ts + value columns). Returns per-call counters."""
        if not rows or not bool(ss.get_setting("alerts.engine.enabled", True)):
            return {"raised": 0, "cleared": 0}
        if db is not None:
            return self._process(db, rows, now)
        with session_scope() as s:
            return self._process(s, rows, now)

    def _process(self, db: Session, rows: list[dict], now: datetime | None) -> dict[str, int]:
        t0 = datetime.now()
        now = now or utcnow()
        max_age = float(ss.get_setting("alerts.max_row_age_s", 900) or 900)
        min_interval = float(ss.get_setting("alerts.update_min_interval_s", 30) or 0)
        em = svc.Emitter()
        raised = cleared = 0
        with self.lock:
            self._maybe_reload(db)
            newest = max((r["ts"] for r in rows if isinstance(r.get("ts"), datetime)), default=None)
            if newest is not None and (self.watermark is None or newest > self.watermark):
                self.watermark = newest
            ordered = sorted(rows, key=lambda r: TYPE_ORDER.get(r.get("asset_type"), 9))
            for row in ordered:
                specs = self.by_type.get(row.get("asset_type"))
                if not specs:
                    continue
                self.stats["rows"] += 1
                if row.get("quality") in ("bad", "suspect"):
                    self.stats["skipped_quality"] += 1
                    continue
                ts = row.get("ts")
                if not isinstance(ts, datetime):
                    continue
                if self.watermark is not None and (self.watermark - ts).total_seconds() > max_age:
                    self.stats["skipped_old"] += 1
                    continue
                aid = row["asset_id"]
                ctx = svc.ASSETS.get(db, aid)
                for spec in specs:
                    try:
                        r, c = self._step(db, em, spec, row, ctx, ts, now, min_interval)
                        raised, cleared = raised + r, cleared + c
                    except Exception:  # noqa: BLE001 — one bad rule/asset must not stop the batch
                        self.stats["errors"] += 1
                        log.exception("rule %s failed for %s", spec.code, aid)
            db.commit()
        em.flush()
        self.stats["batches"] += 1
        self.stats["raised"] += raised
        self.stats["cleared"] += cleared
        self.stats["last_batch_at"] = now.isoformat()
        self.stats["last_batch_ms"] = round((datetime.now() - t0).total_seconds() * 1000, 1)
        return {"raised": raised, "cleared": cleared}

    def _step(self, db: Session, em: svc.Emitter, spec: RuleSpec, row: dict, ctx, ts: datetime, now: datetime, min_interval: float) -> tuple[int, int]:
        aid = row["asset_id"]
        key = (spec.code, aid)
        st = self.state.setdefault(key, _St())
        dec = self._decide(spec, row, ctx)
        if dec.kind == "viol":
            st.clear = 0
            st.viol += 1
            if st.viol == 1:
                st.first_ts = ts
            persisted = st.viol >= spec.for_samples and (spec.for_seconds <= 0 or (ts - (st.first_ts or ts)).total_seconds() >= spec.for_seconds)
            if not persisted:
                return 0, 0
            category = dec.category or spec.category
            if st.alert_id is not None and st.category != category:  # e.g. supply_loss -> transformer_failure on the same DT: retire the old alert
                old = db.get(Alert, st.alert_id)
                if old is not None:
                    svc.clear_alert(db, em, old, now=now, reason=f"reclassified as {category}")
                self.active_keys.discard(f"{aid}|{st.category}")
                st.alert_id = None
            if st.alert_id is not None and st.severity == dec.severity and st.last_write_ts is not None and (ts - st.last_write_ts).total_seconds() < min_interval:
                return 0, 0
            a, action = svc.raise_alert(db, em, category=category, severity=dec.severity or "medium", asset_id=aid, source="rule", data_class="measured", rule_code=spec.code,
                                        metric=spec.metric, value=dec.value, threshold=dec.threshold, unit=spec.unit, evidence=self._evidence(spec, row, dec, st), extra=dec.extra,
                                        now=now, ctx=ctx)
            st.alert_id, st.category, st.severity, st.last_write_ts = a.id, category, a.severity, ts
            self.active_keys.add(f"{aid}|{category}")
            return (1 if action == "created" else 0), 0
        # ok / not applicable
        st.viol, st.first_ts = 0, None
        if st.alert_id is None:
            return 0, 0
        if dec.clear_ok:
            st.clear += 1
            if st.clear >= spec.clear_samples:
                a = db.get(Alert, st.alert_id)
                if a is not None:
                    svc.clear_alert(db, em, a, now=now, reason=f"{spec.metric or spec.code} back inside limits")
                self.active_keys.discard(f"{aid}|{st.category}")
                st.alert_id, st.clear, st.category, st.severity = None, 0, None, None
                return 0, 1
        else:
            st.clear = 0
        return 0, 0


ENGINE = RuleEngine()


# ====================================================================== communication-failure (stale telemetry)
def evaluate_comm_failure(db: Session, now: datetime | None = None) -> dict[str, int]:
    """Silent-asset detection from `telemetry_latest.last_seen_at` (platform receive time).

    If ≥ `system_fraction` of the monitored assets are silent at once, ONE feed-level alert is raised instead of per-asset
    alerts (a broker/simulator/network outage must not flood the console with hundreds of alerts)."""
    now = now or utcnow()
    spec_row = db.scalar(select(AlertRule).where(AlertRule.code == "COMM_FAIL", AlertRule.enabled.is_(True)))
    if spec_row is None or not bool(ss.get_setting("alerts.engine.enabled", True)):
        return {"raised": 0, "cleared": 0}
    p = spec_row.params or {}
    stale_after = float(ss.get_setting("telemetry.stale_after_s", 120) or 120)
    types = set(spec_row.applies_to or [])
    rows = db.execute(select(TelemetryLatest.asset_id, TelemetryLatest.asset_type, TelemetryLatest.last_seen_at)).all()
    monitored = [r for r in rows if r.asset_type in types]
    stale = {r.asset_id: r for r in monitored if (now - svc.as_utc(r.last_seen_at)).total_seconds() > stale_after}
    em = svc.Emitter()
    raised = cleared = 0
    sev_by_type = p.get("severity", {})
    system_alert_id = "SYSTEM:TELEMETRY"
    systemic = len(monitored) >= int(p.get("min_assets", 5)) and len(stale) / max(1, len(monitored)) >= float(p.get("system_fraction", 0.6))

    # meters aggregated per DT
    meter_groups: dict[str, list[str]] = {}
    meter_total: dict[str, int] = {}
    meter_ids = [r for r in rows if r.asset_type == "smart_meter"]
    if meter_ids:
        for r in meter_ids:
            c = svc.ASSETS.get(db, r.asset_id)
            parent = c.parent_asset_id if c else None
            if parent:
                meter_total[parent] = meter_total.get(parent, 0) + 1
                if (now - svc.as_utc(r.last_seen_at)).total_seconds() > stale_after:
                    meter_groups.setdefault(parent, []).append(r.asset_id)

    wanted: dict[str, tuple[str, dict]] = {}  # asset_id -> (severity, evidence)
    if systemic:
        a, action = svc.raise_alert(db, em, category="communication_failure", severity="high", asset_id=system_alert_id, source="rule", rule_code="COMM_FAIL",
                                    title="Telemetry feed interrupted", message=f"{len(stale)} of {len(monitored)} monitored assets have not reported for more than {int(stale_after)} s — "
                                    "the telemetry feed (simulator/SCADA link, broker or ingestion) is likely down. Per-asset communication alerts are suppressed.",
                                    evidence={"stale_assets": len(stale), "monitored_assets": len(monitored), "stale_after_s": stale_after, "systemic": True,
                                              "sample": sorted(stale)[:20]}, now=now, ctx=None)
        raised += 1 if action == "created" else 0
        wanted[system_alert_id] = ("high", {})
    else:
        for aid, r in stale.items():
            sev = sev_by_type.get(r.asset_type, "medium")
            age = (now - svc.as_utc(r.last_seen_at)).total_seconds()
            ctx = svc.ASSETS.get(db, aid)
            a, action = svc.raise_alert(db, em, category="communication_failure", severity=sev, asset_id=aid, source="rule", rule_code="COMM_FAIL", metric="age_s", value=round(age, 1),
                                        threshold=stale_after, unit="s", evidence={"last_seen_at": svc.iso(svc.as_utc(r.last_seen_at)), "age_s": round(age, 1), "stale_after_s": stale_after},
                                        extra="Displayed values for this asset are stale.", now=now, ctx=ctx)
            raised += 1 if action == "created" else 0
            wanted[aid] = (sev, {})
        for dt, ms in meter_groups.items():
            tot = meter_total.get(dt, 0)
            if dt in wanted or len(ms) < 2 or len(ms) / max(1, tot) < float(p.get("meter_dt_fraction", 0.5)):
                continue
            ctx = svc.ASSETS.get(db, dt)
            a, action = svc.raise_alert(db, em, category="communication_failure", severity="low", asset_id=dt, source="rule", rule_code="COMM_FAIL", metric="meters_silent", value=len(ms),
                                        threshold=tot, unit="meters", title=f"AMI communication loss at {ctx.name if ctx else dt}",
                                        evidence={"silent_meters": len(ms), "total_meters": tot, "sample": ms[:20], "kind": "ami_meters"}, now=now, ctx=ctx)
            raised += 1 if action == "created" else 0
            wanted[dt] = ("low", {})
    # clear alerts whose assets reported again
    live = db.scalars(select(Alert).where(Alert.category == "communication_failure", Alert.rule_code == "COMM_FAIL", Alert.condition_active.is_(True), Alert.state.in_(svc.LIVE))).all()
    for a in live:
        if a.asset_id not in wanted:
            svc.clear_alert(db, em, a, now=now, reason="telemetry resumed")
            cleared += 1
    db.commit()
    em.flush()
    return {"raised": raised, "cleared": cleared, "stale": len(stale), "monitored": len(monitored), "systemic": int(systemic)}


# ====================================================================== seeding
def seed_defaults(db: Session) -> dict[str, int]:
    """Insert missing built-in rules and module settings (never overwrites administrator edits)."""
    from app.models.security import AppSetting

    n_rules = n_set = 0
    have = set(db.scalars(select(AlertRule.code)))
    for d in cat.DEFAULT_RULES:
        if d["code"] in have:
            continue
        snap = {k: d.get(k) for k in ("levels", "guards", "for_samples", "for_seconds", "clear_samples", "clear_margin", "params", "applies_to", "enabled")}
        db.add(AlertRule(code=d["code"], name=d["name"], category=d["category"], kind=d["kind"], description=d.get("description"), enabled=d.get("enabled", True),
                         applies_to=d.get("applies_to"), metric=d.get("metric"), unit=d.get("unit"), levels=d.get("levels") or [], guards=d.get("guards"),
                         for_samples=d.get("for_samples", 1), for_seconds=d.get("for_seconds", 0), clear_samples=d.get("clear_samples", 2),
                         clear_margin=d.get("clear_margin", 0.0), params=d.get("params"), is_builtin=True, defaults=snap))
        n_rules += 1
    have_s = set(db.scalars(select(AppSetting.key)))
    for s in cat.ALERT_SETTINGS:
        if s["key"] in have_s:
            continue
        db.add(AppSetting(key=s["key"], value=s["value"], category="alerts", description=s["description"], value_type=s["value_type"], constraints=s["constraints"], is_secret=False))
        n_set += 1
    db.flush()
    return {"rules": n_rules, "settings": n_set}
