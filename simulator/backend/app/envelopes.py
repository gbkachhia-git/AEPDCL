"""Message envelope construction (docs/04 §2–§4)."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import numpy as np

SOURCE = {"substation": "SIM-SCADA", "power_transformer": "SIM-SCADA", "feeder": "SIM-SCADA", "distribution_transformer": "SIM-SCADA",
          "smart_meter": "SIM-AMI", "solar_pv": "SIM-DER", "bess": "SIM-DER"}
TOPIC_KIND = {"substation": "substation", "power_transformer": "transformer", "distribution_transformer": "transformer", "feeder": "feeder",
              "smart_meter": "meter", "solar_pv": "solar", "bess": "bess"}
TYPE_ORDER = ["substation", "power_transformer", "feeder", "distribution_transformer", "solar_pv", "bess", "smart_meter"]
ROUND = {"v_pu": 4, "pf": 4, "v_ll_kv": 4, "v_hv_kv": 4, "freq_hz": 4, "v_min_pu": 4, "v_end_kv": 4, "soc_pct": 3, "tap_pos": 0,
         "energy_kwh": 3, "energy_kvarh": 3, "energy_export_kwh": 3, "energy_charged_kwh": 3, "energy_input_kwh": 3}
BOOL_KEYS = {"supply_ok", "comm_ok"}


def iso_sec(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_ms(epoch: float) -> str:
    d = datetime.fromtimestamp(epoch, tz=timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def type_ids(g) -> dict[str, list[str]]:
    return {"substation": g.sub_ids, "power_transformer": g.ptr_ids, "feeder": g.fdr_ids, "distribution_transformer": g.dt_ids,
            "solar_pv": g.sol_ids, "bess": g.bess_ids, "smart_meter": g.met_ids}


def build_envelopes(g, res, i: int, mi: int | None, seq0: int, emitted_epoch: float, ts_epoch: float, skip: set[str] | None = None,
                    types: list[str] | None = None) -> tuple[list[dict], int]:
    """Envelopes for time index `i` of `res` (HT types); meters use meter-row `mi` (None => skip meters)."""
    skip = skip or set()
    ids = type_ids(g)
    out: list[dict] = []
    seq = seq0
    ts = iso_sec(ts_epoch)
    em = iso_ms(emitted_epoch)
    for atype in (types or TYPE_ORDER):
        blk = res.blocks.get(atype)
        if not blk:
            continue
        row = mi if atype == "smart_meter" else i
        if row is None:
            continue
        keys = [k for k in blk if not k.startswith("_")]
        cols = {k: blk[k][row].tolist() for k in keys}
        for j, aid in enumerate(ids[atype]):
            if aid in skip:
                continue
            vals: dict = {}
            for k in keys:
                v = cols[k][j]
                if k in BOOL_KEYS or k == "supply_ok":
                    vals[k] = bool(v)
                elif v is None or v != v:
                    continue
                else:
                    vals[k] = round(float(v), ROUND.get(k, 3 if abs(v) < 1e6 else 1)) if k != "tap_pos" else int(v)
            vals["comm_ok"] = True
            if atype == "feeder":
                p = vals.get("p_kw", 0.0)
                vals["loss_pct"] = round(vals.get("loss_kw", 0.0) / p * 100.0, 3) if p and p > 100 else 0.0
            elif atype == "solar_pv":
                vals["status"] = "producing" if vals.get("p_kw", 0) > 0.5 else "idle"
            elif atype == "bess":
                p = vals.get("p_kw", 0.0)
                vals["mode"] = "discharging" if p > 1 else ("charging" if p < -1 else "idle")
            seq += 1
            out.append({"msg_id": str(uuid.uuid4()), "seq": seq, "ts": ts, "emitted_at": em, "source": SOURCE[atype], "asset_id": aid,
                        "asset_type": atype, "quality": "good", "retained": False, "values": vals})
        if atype == "substation":
            v33 = blk.get("_v33_kv")
            vs = blk.get("_vsec_kv")
            if v33 is not None and vs is not None:
                for e in out[-len(ids["substation"]):]:
                    j = ids["substation"].index(e["asset_id"])
                    sid = e["asset_id"]
                    bv = {f"BUS-{sid}-33": round(float(v33[i][j]), 4)}
                    for p, pid in enumerate(g.ptr_ids):
                        if g.ptr_sub[p] == j:
                            bv[g.ptr_section_bus[p]] = round(float(vs[i][p]), 4)
                    e["values"]["bus_voltages_kv"] = bv
    return out, seq


def topic(suffix: str) -> str:
    """Topic under the configured prefix (default 'discom' per docs/04 §4; SIM_MQTT_PREFIX only exists to isolate test runs)."""
    from .config import get_settings
    return f"{get_settings().mqtt_prefix}/{suffix}"


def topic_for(env: dict) -> str:
    return topic(f"{TOPIC_KIND[env['asset_type']]}/{env['asset_id']}/telemetry")
