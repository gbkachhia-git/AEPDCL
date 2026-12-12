"""CSV import: column mapping, preview, per-row validation, quarantine of bad rows.

Entities: assets | consumers | connections | telemetry.   Mapping = {target_field: "csv column"} or
{target_field: {"column": "kw", "transform": "scale", "params": {"factor": 1000}}} (transforms from `mapping.py`)."""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, timezone
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core import audit
from app.core.principal import Principal
from app.modules.assets.bulk import bulk_upsert
from app.modules.assets.schemas import AssetCreate, ConnectionIn, ConsumerIn
from app.modules.ingestion.pipeline import pipeline
from app.modules.integration import mapping as mp
from app.modules.integration.models import IntegrationDeadLetter, IntegrationMessage, IntegrationRun
from app.modules.telemetry import repository as repo

MAX_ROWS = 200_000
ENTITIES = {
    "assets": dict(fields=["asset_id", "asset_type", "name", "org_unit", "substation_id", "feeder_id", "parent_asset_id", "voltage_kv", "rated_kva",
                           "rated_a", "rated_kw", "phases", "lat", "lon", "status", "source_system", "external_id", "commissioned_on", "switch_state"],
                   required=["asset_id", "asset_type", "name"],
                   float=["voltage_kv", "rated_kva", "rated_a", "rated_kw", "lat", "lon"], int=["phases"]),
    "consumers": dict(fields=["consumer_id", "name", "category", "tariff", "connected_load_kw", "dt_id", "feeder_id", "substation_id", "meter_id", "lat", "lon", "status"],
                      required=["consumer_id"], float=["connected_load_kw", "lat", "lon"], int=[]),
    "connections": dict(fields=["from_asset_id", "to_asset_id", "connection_type", "normally_open", "state", "conductor_type", "length_km",
                                "r_ohm_per_km", "x_ohm_per_km", "c_nf_per_km", "rated_a"],
                        required=["from_asset_id", "to_asset_id"], float=["length_km", "r_ohm_per_km", "x_ohm_per_km", "c_nf_per_km", "rated_a"], int=[]),
    "telemetry": dict(fields=["asset_id", "ts", "asset_type", "quality", *repo.VALUE_COLUMNS], required=["asset_id", "ts"],
                      float=list(repo.FLOAT_VALUE_COLUMNS), int=list(repo.INT_VALUE_COLUMNS)),
}
_norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())  # noqa: E731
ALIASES = {"id": "asset_id", "assetid": "asset_id", "type": "asset_type", "assettype": "asset_type", "lat": "lat", "latitude": "lat", "lon": "lon",
           "lng": "lon", "longitude": "lon", "kv": "voltage_kv", "voltage": "voltage_kv", "kva": "rated_kva", "timestamp": "ts", "time": "ts",
           "datetime": "ts", "kw": "p_kw", "kvar": "q_kvar", "feeder": "feeder_id", "substation": "substation_id", "dt": "dt_id", "meter": "meter_id",
           "consumer": "consumer_id", "load": "connected_load_kw", "from": "from_asset_id", "to": "to_asset_id", "type_": "connection_type"}


def parse(raw: bytes | str) -> tuple[list[str], list[dict[str, str]]]:
    text = raw.decode("utf-8-sig", errors="replace") if isinstance(raw, bytes) else raw
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rdr = csv.DictReader(io.StringIO(text), dialect=dialect)
    cols = [c.strip() for c in (rdr.fieldnames or [])]
    rows = []
    for i, r in enumerate(rdr):
        if i >= MAX_ROWS:
            break
        rows.append({(k or "").strip(): (v.strip() if isinstance(v, str) else v) for k, v in r.items()})
    return cols, rows


def suggest_mapping(entity: str, columns: list[str]) -> dict[str, str]:
    fields = ENTITIES[entity]["fields"]
    by_norm = {_norm(f): f for f in fields}
    out: dict[str, str] = {}
    for c in columns:
        n = _norm(c)
        tgt = by_norm.get(n) or ALIASES.get(n)
        if tgt in fields and tgt not in out:
            out[tgt] = c
    return out


def _coerce(entity: str, rec: dict[str, Any]) -> dict[str, Any]:
    spec = ENTITIES[entity]
    out: dict[str, Any] = {}
    for k, v in rec.items():
        if v is None or (isinstance(v, str) and v.strip() == ""):
            continue
        if k in spec["float"]:
            out[k] = float(str(v).replace(",", ""))
        elif k in spec["int"]:
            out[k] = int(float(v))
        elif k == "normally_open":
            out[k] = str(v).strip().lower() in ("1", "true", "yes", "y")
        elif k in repo.BOOL_VALUE_COLUMNS:
            out[k] = str(v).strip().lower() in ("1", "true", "yes", "y")
        else:
            out[k] = v
    return out


def map_row(entity: str, raw: dict[str, str], mapping: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    rec: dict[str, Any] = {}
    errors: list[str] = []
    for target, spec in mapping.items():
        if isinstance(spec, str):
            if spec in raw:
                rec[target] = raw[spec]
        elif isinstance(spec, dict) and spec.get("column") in raw:
            rule = mp.MappingRule(spec["column"], target, spec.get("transform", "none"), spec.get("params") or {})
            err = mp.validate_rule(rule.transform, rule.params)
            if err:
                errors.append(f"{target}: {err}")
                continue
            out, errs = mp.apply_rules([rule], {spec["column"]: raw[spec["column"]]})
            errors += errs
            if target in out:
                rec[target] = out[target]
    try:
        rec = _coerce(entity, rec)
    except (ValueError, TypeError) as e:
        errors.append(f"bad number: {e}")
    return rec, errors


def validate_record(entity: str, rec: dict[str, Any]) -> list[str]:
    spec = ENTITIES[entity]
    errs = [f"missing required field '{f}'" for f in spec["required"] if not rec.get(f)]
    if errs:
        return errs
    try:
        if entity == "assets":
            AssetCreate(**rec)
        elif entity == "consumers":
            ConsumerIn(**rec)
        elif entity == "connections":
            ConnectionIn(**rec)
        elif entity == "telemetry":
            repo.parse_ts(rec["ts"])
    except ValidationError as e:
        errs += [f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in e.errors()[:4]]
    except (ValueError, TypeError) as e:
        errs.append(str(e))
    return errs


def preview(entity: str, raw: bytes | str, mapping: dict[str, Any] | None, limit: int = 15, validate_rows: int = 500) -> dict[str, Any]:
    if entity not in ENTITIES:
        raise ValueError(f"entity must be one of {sorted(ENTITIES)}")
    cols, rows = parse(raw)
    suggested = suggest_mapping(entity, cols)
    mapping = mapping or suggested
    sample, valid, bad = [], 0, []
    for i, r in enumerate(rows[:validate_rows]):
        rec, e1 = map_row(entity, r, mapping)
        errs = e1 + validate_record(entity, rec)
        if i < limit:
            sample.append({"line": i + 2, "mapped": rec, "errors": errs})
        if errs:
            if len(bad) < 25:
                bad.append({"line": i + 2, "errors": errs, "row": r})
        else:
            valid += 1
    checked = min(len(rows), validate_rows)
    return {"entity": entity, "columns": cols, "total_rows": len(rows), "suggested_mapping": suggested, "mapping": mapping,
            "target_fields": ENTITIES[entity]["fields"], "required_fields": ENTITIES[entity]["required"], "sample": sample,
            "validation": {"checked": checked, "valid": valid, "invalid": checked - valid, "errors": bad},
            "missing_required": [f for f in ENTITIES[entity]["required"] if f not in mapping]}


def run_import(db: Session, actor: Principal, entity: str, raw: bytes | str, mapping: dict[str, Any] | None, filename: str | None = None,
               dry_run: bool = False, connector_key: str = "csv-import") -> dict[str, Any]:
    if entity not in ENTITIES:
        raise ValueError(f"entity must be one of {sorted(ENTITIES)}")
    cols, rows = parse(raw)
    mapping = mapping or suggest_mapping(entity, cols)
    miss = [f for f in ENTITIES[entity]["required"] if f not in mapping]
    if miss:
        raise ValueError(f"mapping is missing required field(s): {', '.join(miss)}")
    run = IntegrationRun(connector_key=connector_key, kind="csv_import", triggered_by=actor.username, status="running")
    db.add(run)
    db.flush()
    good: list[dict[str, Any]] = []
    quarantined = 0
    for i, r in enumerate(rows):
        rec, e1 = map_row(entity, r, mapping)
        errs = e1 + validate_record(entity, rec)
        if errs:
            quarantined += 1
            if not dry_run:
                db.add(IntegrationDeadLetter(connector_key=connector_key, system="csv", entity=f"csv:{entity}", reason="; ".join(errs)[:2000],
                                             payload={"line": i + 2, "file": filename, "row": r}))
        else:
            good.append(rec)
    result: dict[str, Any] = {"entity": entity, "file": filename, "rows": len(rows), "valid": len(good), "quarantined": quarantined, "dry_run": dry_run}
    if not dry_run and good:
        if entity == "telemetry":
            msgs = []
            for rec in good:
                values = {k: v for k, v in rec.items() if k in repo.VALUE_COLUMNS}
                msgs.append(("telemetry", {"msg_id": f"csv:{rec['asset_id']}:{rec['ts']}", "seq": 0, "ts": rec["ts"], "asset_id": rec["asset_id"],
                                           "asset_type": rec.get("asset_type"), "quality": rec.get("quality") or "good", "historical": True,
                                           "source": "CSV", "values": values}, connector_key, "csv"))
            db.commit()
            res = pipeline.process(msgs, store_all=True, apply_mapping=False)
            result["stored_rows"] = res["rows"]
        else:
            payload: dict[str, Any] = {"source_system": "CSV"}
            payload[entity] = good
            bres = bulk_upsert(db, actor, payload)
            result["bulk"] = {k: {kk: (vv if kk != "errors" else vv[:10]) for kk, vv in v.items()} for k, v in bres.items() if isinstance(v, dict) and k == entity}
            result["quarantined"] += len(bres[entity]["errors"])
    run.finished_at = datetime.now(timezone.utc)
    run.status = "ok" if not quarantined else "partial"
    run.records_read, run.records_ok, run.records_failed = len(rows), len(good), quarantined
    run.detail = result
    db.add(IntegrationMessage(direction="inbound", system="CSV", connector_key=connector_key, protocol="csv", endpoint=filename or "upload", kind=f"csv:{entity}",
                              title=f"CSV import: {len(good)} valid / {quarantined} quarantined", status="received" if good else "rejected",
                              request_body={"entity": entity, "file": filename, "mapping": mapping, "rows": len(rows)}, response_body=result,
                              created_by=actor.username, attempts=1))
    audit.record(db, actor, "integration.csv_import", "integration", entity, detail={k: v for k, v in result.items() if k != "bulk"})
    db.commit()
    return result
