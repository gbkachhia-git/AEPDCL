"""Tie-switch planning (normally-open links between neighbouring feeders used for restoration).

Why this exists: the first generator paired feeder END-points greedily and, once the nearest pairs were used up, linked the left-overs regardless of
distance (SW-TIE-025 was 37.7 km long → R = 20 Ω → physically absurd back-feeding voltages). Ties are now:
  * capped at `cap_km` of conductor (default 5 km; length = 1.2 × straight-line distance),
  * planned in three passes so that (almost) every feeder has a realistic alternate source:
      1. end-to-end pairs (legacy behaviour: same pairs / same IDs as before as long as they are within the cap),
      2. mid-feeder pairs: the closest DT pair between still-unpaired feeders,
      3. isolated feeders: tie to the nearest DT of ANY other feeder on a different supply section (a feeder may then take part in two ties).
  * never between feeders of the same substation section (they would share the same source).
The planner is a pure function; `retie_network()` applies it to an existing database in place (history/events are untouched).
"""
from __future__ import annotations

import math
import re

import numpy as np
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .. import models as m
from .catalog import default_network_config


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(a))


def _hav_matrix(lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    p = np.radians(lat)
    dphi = p[:, None] - p[None, :]
    dl = np.radians(lon)[:, None] - np.radians(lon)[None, :]
    a = np.sin(dphi / 2) ** 2 + np.cos(p)[:, None] * np.cos(p)[None, :] * np.sin(dl / 2) ** 2
    return 2 * 6371.0 * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def plan_ties(feeders: list[dict], max_ties: int, cap_km: float, used_feeders: set[str] | None = None) -> list[dict]:
    """feeders: [{fid, sid, ptr, dts:[(asset_id, lat, lon), ...] (ordered along the feeder), cond:(name, r, x, ampacity)}].

    Returns planned ties (without IDs): {fa, fb, sid_a, dt_a, dt_b, lat_a, lon_a, lat_b, lon_b, dist_km, length_km, cls, cond}.
    """
    used = set(used_feeders or ())
    out: list[dict] = []
    # flat DT table
    ids, lat, lon, fidx, is_end = [], [], [], [], []
    for fi, f in enumerate(feeders):
        for k, (did, la, lo) in enumerate(f["dts"]):
            ids.append(did); lat.append(la); lon.append(lo); fidx.append(fi); is_end.append(k == len(f["dts"]) - 1)
    if not ids or max_ties <= 0:
        return out
    lat, lon, fidx, is_end = np.array(lat), np.array(lon), np.array(fidx), np.array(is_end)
    sec = np.array([(feeders[i]["sid"], feeders[i]["ptr"]) for i in fidx], dtype=object)
    sec_key = np.array([f"{s}|{p}" for s, p in sec])
    D = _hav_matrix(lat, lon)
    ok = (fidx[:, None] != fidx[None, :]) & (sec_key[:, None] != sec_key[None, :]) & (D * 1.2 <= cap_km)
    iu = np.triu_indices(len(ids), 1)
    sel = ok[iu]
    cand = sorted(zip(D[iu][sel].tolist(), fidx[iu[0][sel]].tolist(), fidx[iu[1][sel]].tolist(), iu[0][sel].tolist(), iu[1][sel].tolist()))

    def add(i: int, j: int, dist: float, cls: str) -> None:
        fa, fb = feeders[int(fidx[i])], feeders[int(fidx[j])]
        cond = fa["cond"] if fa["cond"][3] >= fb["cond"][3] else fb["cond"]       # build the tie with the stronger conductor
        out.append(dict(fa=fa["fid"], fb=fb["fid"], sid_a=fa["sid"], dt_a=ids[i], dt_b=ids[j], lat_a=float(lat[i]), lon_a=float(lon[i]), lat_b=float(lat[j]),
                        lon_b=float(lon[j]), dist_km=float(dist), length_km=round(max(0.25, dist * 1.2), 3), cls=cls, cond=cond))

    # 1) end-to-end (legacy order => legacy IDs for the pairs that are within the cap)
    for dist, fi, fj, i, j in cand:
        if len(out) >= max_ties:
            return out
        if not (is_end[i] and is_end[j]) or feeders[fi]["fid"] in used or feeders[fj]["fid"] in used:
            continue
        used.update((feeders[fi]["fid"], feeders[fj]["fid"]))
        add(i, j, dist, "end_to_end")
    # 2) closest DT pair between still-unpaired feeders
    for dist, fi, fj, i, j in cand:
        if len(out) >= max_ties:
            return out
        if feeders[fi]["fid"] in used or feeders[fj]["fid"] in used:
            continue
        used.update((feeders[fi]["fid"], feeders[fj]["fid"]))
        add(i, j, dist, "mid_feeder")
    # 3) isolated feeders: nearest DT of any other feeder (different section), shortest first
    best: dict[int, tuple] = {}
    for dist, fi, fj, i, j in cand:
        for f_this, i_this, i_oth in ((fi, i, j), (fj, j, i)):
            if f_this not in best:
                best[f_this] = (dist, i_this, i_oth)
    for f_this, (dist, i, j) in sorted(best.items(), key=lambda kv: kv[1][0]):
        if len(out) >= max_ties:
            break
        fid = feeders[f_this]["fid"]
        if fid in used:
            continue
        used.add(fid)
        used.add(feeders[int(fidx[j])]["fid"])
        add(i, j, dist, "isolated_feeder")
    return out


def tie_rows(t: dict, no: int) -> tuple[dict, dict, dict]:
    """(asset, connection, switch_state) rows for one planned tie."""
    swid = f"SW-TIE-{no:03d}"
    mlat, mlon = (t["lat_a"] + t["lat_b"]) / 2, (t["lon_a"] + t["lon_b"]) / 2
    cond, L = t["cond"], t["length_km"]
    asset = dict(asset_id=swid, asset_type="switch", name=f"Tie switch {no} ({t['fa']} <-> {t['fb']})", org_unit_id=None, substation_id=t["sid_a"], feeder_id=t["fa"],
                 parent_id=t["dt_a"], voltage_kv=11.0, rated_kva=None, rated_a=300.0, lat=mlat, lon=mlon, geojson={"type": "Point", "coordinates": [mlon, mlat]},
                 status="in_service", attrs=dict(synthetic=True, kind="load_break_switch", role="tie", normally_open=True, from_dt=t["dt_a"], to_dt=t["dt_b"],
                                                 feeder_a=t["fa"], feeder_b=t["fb"], length_km=L, tie_class=t["cls"], conductor=cond[0]))
    conn = dict(from_id=t["dt_a"], to_id=t["dt_b"], conn_type="tie", via_switch_id=swid, normally_open=True, length_km=L, conductor=cond[0],
                r_ohm_per_km=cond[1], x_ohm_per_km=cond[2], rated_a=cond[3])
    sw = dict(asset_id=swid, state="open", normally_open=True, no_load_only=False)
    return asset, conn, sw


def retie_network(db: Session, cap_km: float | None = None) -> dict:
    """Re-plan the tie switches of an EXISTING network in place.

    Ties longer than the cap are removed; short ties keep their IDs/endpoints; the freed feeders are re-paired by the planner using NEW IDs
    (numbering continues after the highest existing SW-TIE number so no ID is ever re-used for a different physical line). History,
    telemetry and everything else are untouched. The caller must reload the runtime afterwards.
    """
    nrow = db.get(m.SimConfig, "network_config")
    cfg = {**default_network_config(), **(nrow.value if nrow else {})}
    cap = float(cap_km if cap_km is not None else cfg.get("tie_max_km", 5.0))
    fdr_rows = db.execute(select(m.Asset).where(m.Asset.asset_type == "feeder").order_by(m.Asset.asset_id)).scalars().all()
    dts: dict[str, list] = {}
    for a in db.execute(select(m.Asset).where(m.Asset.asset_type == "distribution_transformer").order_by(m.Asset.asset_id)).scalars():
        dts.setdefault(a.feeder_id, []).append((a.asset_id, a.lat, a.lon))
    feeders = [dict(fid=f.asset_id, sid=f.substation_id, ptr=f.attrs["ptr_id"], dts=dts.get(f.asset_id, []),
                    cond=(f.attrs["conductor"], f.attrs["r_ohm_per_km"], f.attrs["x_ohm_per_km"], f.rated_a)) for f in fdr_rows]
    ties = db.execute(select(m.Connection).where(m.Connection.conn_type == "tie")).scalars().all()
    nums = [int(re.search(r"(\d+)$", c.via_switch_id).group(1)) for c in ties if c.via_switch_id]
    asset_by_id = {a.asset_id: a for a in db.execute(select(m.Asset).where(m.Asset.asset_id.in_([c.via_switch_id for c in ties]))).scalars()} if ties else {}
    keep = [c for c in ties if (c.length_km or 0) <= cap]
    drop = [c for c in ties if (c.length_km or 0) > cap]
    used = set()
    for c in keep:
        at = asset_by_id[c.via_switch_id].attrs
        used.update((at["feeder_a"], at["feeder_b"]))
    drop_ids = [c.via_switch_id for c in drop]
    if drop_ids:
        db.execute(delete(m.Connection).where(m.Connection.via_switch_id.in_(drop_ids), m.Connection.conn_type == "tie"))
        db.execute(delete(m.SwitchState).where(m.SwitchState.asset_id.in_(drop_ids)))
        db.execute(delete(m.Asset).where(m.Asset.asset_id.in_(drop_ids)))
    target_total = int(round(float(cfg["tie_fraction"]) * len([f for f in feeders if f["dts"]])))
    plan = plan_ties(feeders, max(0, target_total - len(keep)), cap, used)
    no = (max(nums) if nums else 0)
    added = []
    for t in plan:
        no += 1
        asset, conn, sw = tie_rows(t, no)
        db.add(m.Asset(**asset))
        db.add(m.Connection(**conn))
        db.add(m.SwitchState(**sw))
        added.append(dict(asset_id=asset["asset_id"], feeder_a=t["fa"], feeder_b=t["fb"], length_km=t["length_km"], tie_class=t["cls"]))
    db.commit()
    return {"cap_km": cap, "kept": [c.via_switch_id for c in keep], "removed": [dict(asset_id=c.via_switch_id, length_km=c.length_km) for c in drop], "added": added}
