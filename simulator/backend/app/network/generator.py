"""Deterministic (seeded) synthetic DISCOM network generator.

All locations are SYNTHETIC points around the configured centre (default Pune; not real operational assets).
Organisation hierarchy (MSEDCL style): DISCOM > Region > Zone > Circle > Division > Sub-division > Substation; unit names come from
network/naming.py (editable JSON file), unit IDs are structural (R1, Z1, Z1-C1, Z1-C1-D1, Z1-C1-D1-S1, SS01 ...) and never depend on the names.
Equipment is sized from simulated base-case peak demand so loading at peak lies in 45–92 % (docs/04 §8).
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
from sqlalchemy import delete, insert
from sqlalchemy.orm import Session

from .. import models as m
from ..physics import profiles as pf
from .catalog import (
    CATEGORY_LOAD_KW, CATEGORY_NAME, CONDUCTORS, DT_SIZES_KVA, PTR_SIZES_KVA, TARIFFS,
    default_network_config, default_sim_config, dt_electrical, ptr_electrical, split_counts,
)
from .naming import load_names
from .ties import haversine_km, plan_ties, tie_rows  # noqa: F401  (haversine_km re-exported)

SQRT3 = math.sqrt(3.0)


def km_to_latlon(lat0: float, lon0: float, dx_km: float, dy_km: float) -> tuple[float, float]:
    return lat0 + dy_km / 110.574, lon0 + dx_km / (111.320 * math.cos(math.radians(lat0)))


def _pick_size(peak: float, sizes: list[float], rng, lo=0.45, hi=0.92):
    feas = [s for s in sizes if lo <= peak / s <= hi]
    if feas:
        return (feas[0] if rng.random() < 0.6 else feas[int(rng.integers(len(feas)))]), None
    # nearest size, rescale demand into band
    nearest = min(sizes, key=lambda s: abs(peak / s - 0.68))
    target = float(rng.uniform(0.50, 0.85)) * nearest
    return nearest, target / peak


def build_network(cfg: dict | None = None) -> dict[str, Any]:
    cfg = {**default_network_config(), **(cfg or {})}
    rng = np.random.default_rng(int(cfg["seed"]))
    lat0, lon0, rad = float(cfg["centre_lat"]), float(cfg["centre_lon"]), float(cfg["radius_km"])
    n_sub, n_zone, n_circ = int(cfg["substations"]), int(cfg["zones"]), int(cfg["circles"])
    n_reg = int(cfg.get("regions", 1))
    if n_reg < 1 or n_reg > n_zone:
        raise ValueError(f"regions must be between 1 and zones ({n_zone}), got {n_reg}")
    names = load_names()
    n_div, n_subdiv = int(cfg["divisions"]), int(cfg["subdivisions_per_division"])
    n_ptr = int(cfg["power_transformers_per_substation"])
    n_fdr, n_dt, n_met = int(cfg["feeders"]), int(cfg["distribution_transformers"]), int(cfg["meters"])
    mix = cfg["category_mix"]

    assets: list[dict] = []
    conns: list[dict] = []
    switches: list[dict] = []
    consumers: list[dict] = []
    org: list[dict] = []

    # ------------------------------------------------------------------ org hierarchy
    org.append(dict(unit_id="DISCOM-01", name=names.discom, level="discom", parent_id=None))
    zones_per_region = split_counts(n_zone, n_reg)
    circles_per_zone = split_counts(n_circ, n_zone)
    divs_per_circle = split_counts(n_div, n_circ)
    circle_idx = 0
    zone_circles: dict[int, list[str]] = {}
    zone_region: dict[int, str] = {}
    circle_divs: dict[str, list[str]] = {}
    div_subdivs: dict[str, list[str]] = {}
    div_counter = 0
    subdiv_counter = 0
    z = 0
    for r in range(n_reg):
        rid = f"R{r + 1}"
        org.append(dict(unit_id=rid, name=names.name("region", r), level="region", parent_id="DISCOM-01"))
        for _ in range(zones_per_region[r]):
            zid = f"Z{z + 1}"
            zone_region[z] = rid
            org.append(dict(unit_id=zid, name=names.name("zone", z), level="zone", parent_id=rid))
            zone_circles[z] = []
            for c in range(circles_per_zone[z]):
                cid = f"{zid}-C{c + 1}"
                org.append(dict(unit_id=cid, name=names.name("circle", circle_idx), level="circle", parent_id=zid))
                zone_circles[z].append(cid)
                circle_divs[cid] = []
                for d in range(divs_per_circle[circle_idx]):
                    did = f"{cid}-D{d + 1}"
                    org.append(dict(unit_id=did, name=names.name("division", div_counter), level="division", parent_id=cid))
                    div_counter += 1
                    circle_divs[cid].append(did)
                    div_subdivs[did] = []
                    for s_ in range(n_subdiv):
                        sid_ = f"{did}-S{s_ + 1}"
                        org.append(dict(unit_id=sid_, name=names.name("subdivision", subdiv_counter), level="subdivision", parent_id=did))
                        subdiv_counter += 1
                        div_subdivs[did].append(sid_)
                circle_idx += 1
            z += 1

    # ------------------------------------------------------------------ substation placement (farthest-point)
    n_cand = 600
    r = rad * np.sqrt(rng.random(n_cand))
    th = rng.random(n_cand) * 2 * np.pi
    cand = np.stack([r * np.cos(th), r * np.sin(th)], axis=1)  # km offsets (x east, y north)
    chosen = [int(np.argmin(np.hypot(cand[:, 0], cand[:, 1])))]
    dmin = np.hypot(cand[:, 0] - cand[chosen[0], 0], cand[:, 1] - cand[chosen[0], 1])
    for _ in range(n_sub - 1):
        nxt = int(np.argmax(dmin))
        chosen.append(nxt)
        dmin = np.minimum(dmin, np.hypot(cand[:, 0] - cand[nxt, 0], cand[:, 1] - cand[nxt, 1]))
    sub_xy = cand[chosen]
    order = np.argsort(sub_xy[:, 0])  # west -> east gives SS01.. ordering
    sub_xy = sub_xy[order]
    sub_zone_counts = split_counts(n_sub, n_zone)
    sub_info: list[dict] = []
    start = 0
    for z in range(n_zone):
        zs = list(range(start, start + sub_zone_counts[z]))
        start += sub_zone_counts[z]
        zs_sorted = sorted(zs, key=lambda i: sub_xy[i, 1])  # by latitude into circles
        cc = split_counts(len(zs_sorted), len(zone_circles[z]))
        pos = 0
        for ci, cnt in enumerate(cc):
            cid = zone_circles[z][ci]
            for k in range(cnt):
                si = zs_sorted[pos + k]
                dids = circle_divs[cid]
                did = dids[k % len(dids)] if dids else cid
                subs = div_subdivs.get(did) or [did]
                sub_info.append(dict(idx=si, zone=z, circle=cid, division=did, subdiv=subs[(k // max(1, len(dids))) % len(subs)]))
            pos += cnt
    sub_info.sort(key=lambda d: d["idx"])

    fdr_per_sub = split_counts(n_fdr, n_sub)
    feeders_meta: list[dict] = []  # filled below
    dts_meta: list[dict] = []
    fcount = 0
    dtcount = 0
    dts_per_fdr = split_counts(n_dt, n_fdr)
    sub_ids: list[str] = []

    for si in range(n_sub):
        sid = f"SS{si + 1:02d}"
        sub_ids.append(sid)
        info = sub_info[si]
        x, y = sub_xy[si]
        slat, slon = km_to_latlon(lat0, lon0, float(x), float(y))
        unit = info["subdiv"]
        name = f"{sid} {names.name('substation', si)} 33/11 kV S/S (synthetic)"
        assets.append(dict(asset_id=sid, asset_type="substation", name=name, org_unit_id=unit, substation_id=sid, feeder_id=None,
                           parent_id=None, voltage_kv=33.0, rated_kva=None, rated_a=None, lat=slat, lon=slon,
                           geojson={"type": "Point", "coordinates": [slon, slat]}, status="in_service",
                           attrs=dict(synthetic=True, region=zone_region[info["zone"]], zone=f"Z{info['zone'] + 1}", circle=info["circle"], division=info["division"],
                                      subdivision=unit,
                                      dist_from_centre_km=round(float(math.hypot(x, y)), 2))))
        grid = f"GRID-{sid}"
        bus33 = f"BUS-{sid}-33"
        assets.append(dict(asset_id=grid, asset_type="grid_source", name=f"{sid} 33 kV grid incomer", org_unit_id=unit, substation_id=sid,
                           feeder_id=None, parent_id=None, voltage_kv=33.0, rated_kva=None, rated_a=None, lat=slat + 0.0004, lon=slon,
                           geojson={"type": "Point", "coordinates": [slon, slat + 0.0004]}, status="in_service",
                           attrs=dict(synthetic=True, s_sc_mva=float(rng.uniform(450, 700)))))
        assets.append(dict(asset_id=bus33, asset_type="busbar", name=f"{sid} 33 kV bus", org_unit_id=unit, substation_id=sid, feeder_id=None,
                           parent_id=grid, voltage_kv=33.0, rated_kva=None, rated_a=None, lat=slat + 0.0003, lon=slon + 0.0002,
                           geojson={"type": "Point", "coordinates": [slon + 0.0002, slat + 0.0003]}, status="in_service", attrs=dict(synthetic=True)))
        conns.append(dict(from_id=grid, to_id=bus33, conn_type="feeds"))
        sections = [chr(ord("A") + k) for k in range(n_ptr)]
        for k, sec in enumerate(sections):
            bus = f"BUS-{sid}-{sec}"
            ptr = f"PTR-{sid}-{k + 1}"
            blat, blon = slat - 0.0003 * (k + 1), slon + 0.0004 * (k + 1)
            assets.append(dict(asset_id=bus, asset_type="busbar", name=f"{sid} 11 kV bus section {sec}", org_unit_id=unit, substation_id=sid,
                               feeder_id=None, parent_id=ptr, voltage_kv=11.0, rated_kva=None, rated_a=None, lat=blat, lon=blon,
                               geojson={"type": "Point", "coordinates": [blon, blat]}, status="in_service", attrs=dict(synthetic=True, section=sec)))
            assets.append(dict(asset_id=ptr, asset_type="power_transformer", name=f"{sid} PTR-{k + 1} 33/11 kV", org_unit_id=unit,
                               substation_id=sid, feeder_id=None, parent_id=bus33, voltage_kv=33.0, rated_kva=None, rated_a=None,
                               lat=slat - 0.0002 * (k + 1), lon=slon - 0.0003 * (k + 1),
                               geojson={"type": "Point", "coordinates": [slon - 0.0003 * (k + 1), slat - 0.0002 * (k + 1)]},
                               status="in_service", attrs=dict(synthetic=True, section_bus=bus, section=sec, hv_kv=33.0, lv_kv=11.0)))
            conns.append(dict(from_id=bus33, to_id=ptr, conn_type="feeds"))
            conns.append(dict(from_id=ptr, to_id=bus, conn_type="feeds"))

        # feeders of this substation
        nf = fdr_per_sub[si]
        sec_counts = split_counts(nf, n_ptr)
        sec_of_feeder = [k for k, c in enumerate(sec_counts) for _ in range(c)]
        rot = float(rng.uniform(0, 2 * math.pi))
        for k in range(nf):
            fcount += 1
            fid = f"FDR-{sid}-{k + 1:02d}"
            ptr_k = sec_of_feeder[k]
            theta = rot + 2 * math.pi * k / nf + float(rng.normal(0, 0.12))
            dist_c = math.hypot(x, y) / rad
            w = np.array([mix["residential"] * (1.4 - 0.8 * dist_c), mix["commercial"] * (1.5 - 1.0 * dist_c),
                          mix["industrial"] * (0.8 + 0.4 * dist_c), mix["agricultural"] * (0.35 + 1.1 * dist_c)], dtype=float)
            w = np.clip(w, 0.01, None)
            w /= w.sum()
            dom = pf.CATEGORIES[int(rng.choice(4, p=w))]
            spacing = {"residential": (0.5, 1.3), "commercial": (0.4, 1.0), "industrial": (1.0, 2.3), "agricultural": (1.5, 3.4)}[dom]
            head_len = float(rng.uniform(0.4, 1.2))
            nd = dts_per_fdr[fcount - 1]
            px, py = float(x), float(y)
            heading = theta
            route = [[slon, slat]]
            dt_rows = []
            for j in range(nd):
                seg = head_len if j == 0 else float(rng.uniform(*spacing))
                heading += float(rng.normal(0, 0.22))
                px += seg * math.cos(heading)
                py += seg * math.sin(heading)
                dlat, dlon = km_to_latlon(lat0, lon0, px, py)
                dtcount += 1
                dt_rows.append(dict(asset_id=f"DT-{dtcount:04d}", lat=dlat, lon=dlon, seg_len=seg, pos=j + 1))
                route.append([dlon, dlat])
            feeders_meta.append(dict(fid=fid, sid=sid, k=k + 1, ptr_idx=ptr_k, ptr=f"PTR-{sid}-{ptr_k + 1}", bus=f"BUS-{sid}-{sections[ptr_k]}",
                                     dom=dom, head_len=head_len, route=route, dts=dt_rows, unit=unit, slat=slat, slon=slon,
                                     cb=f"CB-{sid}-{k + 1:02d}", iso=f"ISO-{sid}-{k + 1:02d}", zone=f"Z{info['zone'] + 1}",
                                     region=zone_region[info["zone"]]))

    # ------------------------------------------------------------------ consumers per DT
    all_dts = [(f, d) for f in feeders_meta for d in f["dts"]]
    met_per_dt = split_counts(n_met, len(all_dts))
    rows_c: list[dict] = []
    cnum = 0
    for (f, d), cnt in zip(all_dts, met_per_dt):
        d["consumers"] = []
        for _ in range(max(1, cnt)):
            cnum += 1
            cat = f["dom"] if rng.random() < 0.7 else pf.CATEGORIES[int(rng.choice(4, p=np.array([mix[c] for c in pf.CATEGORIES]) / sum(mix.values())))]
            lo, hi = CATEGORY_LOAD_KW[cat]
            kw = float(np.clip(rng.lognormal(math.log((lo + hi) / 2), 0.35), lo, hi))
            prm = pf.CAT_PARAMS[cat]
            c = dict(cid=f"CON-{cnum:06d}", mid=f"MTR-{cnum:06d}", cat=cat, kw=kw, dt=d["asset_id"], feeder=f["fid"], sid=f["sid"],
                     pf_nom=float(np.clip(rng.normal(prm["pf"], 0.025), 0.72, 0.99)),
                     offset_min=float(rng.uniform(-45, 45)),
                     shift=int(rng.integers(3)) if cat == "industrial" else 0,
                     agri_group=int(rng.integers(3)) if cat == "agricultural" else 0,
                     lt_z=float(rng.uniform(0.006, 0.028)),
                     tamper=(float(rng.uniform(0.45, 0.80)) if rng.random() < 0.05 else 1.0),
                     billing_eff=(float(rng.uniform(0.80, 0.93)) if rng.random() < 0.08 else float(rng.uniform(0.97, 1.0))),
                     lat=d["lat"] + float(rng.normal(0, 0.0007)), lon=d["lon"] + float(rng.normal(0, 0.0007)))
            d["consumers"].append(c)
            rows_c.append(c)

    # ------------------------------------------------------------------ sizing from simulated base-case peaks
    hh = np.arange(0.0, 24.0, 0.25)
    s_ref = np.zeros_like(hh)
    doy_ref = np.full_like(hh, 60.0, dtype=float)
    wk = np.zeros_like(hh, dtype=bool)

    def curve(c: dict) -> np.ndarray:
        h = hh + c["offset_min"] / 60.0
        p = pf.category_profile(c["cat"], h, wk, s_ref, doy_ref, shift_idx=np.full_like(h, c["shift"], dtype=int),
                                group_idx=np.full_like(h, c["agri_group"], dtype=int))
        return pf.CAT_PARAMS[c["cat"]]["cf"] * c["kw"] * p / c["pf_nom"]  # kVA

    for f, d in all_dts:
        d["curve"] = sum(curve(c) for c in d["consumers"])
        d["scale"] = 1.0
    for f in feeders_meta:
        f["curve"] = sum(d["curve"] * d["scale"] for d in f["dts"]) * 1.03
        pk = float(f["curve"].max())
        if pk < 1900.0:  # feeder minimum so that smallest conductor loads >= 45 %
            fac = 1900.0 * float(rng.uniform(1.0, 1.25)) / pk
            for d in f["dts"]:
                d["scale"] *= fac
    sections: dict[tuple[str, int], list[dict]] = {}
    for f in feeders_meta:
        sections.setdefault((f["sid"], f["ptr_idx"]), []).append(f)
    for (sid, k), fl in sections.items():
        sec_curve = sum(sum(d["curve"] * d["scale"] for d in f["dts"]) * 1.03 for f in fl) * 1.01
        pk = float(sec_curve.max())
        if pk < 2500.0:
            fac = 2500.0 * float(rng.uniform(1.0, 1.3)) / pk
            for f in fl:
                for d in f["dts"]:
                    d["scale"] *= fac
    # DT sizing
    for f, d in all_dts:
        peak = float((d["curve"] * d["scale"]).max()) * 1.005
        size, resc = _pick_size(peak, DT_SIZES_KVA, rng)
        if resc:
            d["scale"] *= resc
        d["size"] = size
    # feeder conductor / PT sizing
    for f in feeders_meta:
        f["curve"] = sum(d["curve"] * d["scale"] for d in f["dts"]) * 1.03
        ipk = float(f["curve"].max()) / (SQRT3 * 11.0)
        cond = next((c for c in CONDUCTORS if ipk / c[3] <= 0.92), CONDUCTORS[-1])
        if f["dom"] == "residential" and f["head_len"] < 0.6 and cond[0].startswith("ACSR") and rng.random() < 0.3:
            cond = CONDUCTORS[-1] if ipk / CONDUCTORS[-1][3] >= 0.45 else cond  # some urban feeders are UG
        f["cond"], f["ipk"] = cond, ipk
    ptr_size: dict[tuple[str, int], float] = {}
    for (sid, k), fl in sections.items():
        sec_curve = sum(f["curve"] for f in fl) * 1.01
        size, _ = _pick_size(float(sec_curve.max()), PTR_SIZES_KVA, rng)
        ptr_size[(sid, k)] = size
    sec_peak = {key: float((sum(f["curve"] for f in fl) * 1.01).max()) for key, fl in sections.items()}

    # ------------------------------------------------------------------ emit PTR sizing
    for a in assets:
        if a["asset_type"] == "power_transformer":
            sid = a["substation_id"]
            k = int(a["asset_id"].rsplit("-", 1)[1]) - 1
            size = ptr_size.get((sid, k), PTR_SIZES_KVA[0])
            a["rated_kva"] = float(size)
            a["rated_a"] = round(size / (SQRT3 * 11.0), 1)
            a["attrs"].update(ptr_electrical(size))
            a["attrs"]["rating_mva"] = size / 1000.0
            a["attrs"]["base_peak_kva"] = round(sec_peak.get((sid, k), 0.0), 1)

    # ------------------------------------------------------------------ emit feeders, switches, DTs, meters
    tie_feeders: list[dict] = []
    for f in feeders_meta:
        fid, sid = f["fid"], f["sid"]
        cond = f["cond"]
        unit = f["unit"]
        lenkm = f["head_len"] + sum(d["seg_len"] for d in f["dts"][1:])
        assets.append(dict(asset_id=f["cb"], asset_type="circuit_breaker", name=f"{fid} head breaker", org_unit_id=unit, substation_id=sid,
                           feeder_id=fid, parent_id=f["bus"], voltage_kv=11.0, rated_kva=None, rated_a=630.0,
                           lat=f["slat"] + 0.0001, lon=f["slon"] + 0.0001,
                           geojson={"type": "Point", "coordinates": [f["slon"] + 0.0001, f["slat"] + 0.0001]}, status="in_service",
                           attrs=dict(synthetic=True, kind="VCB", rated_breaking_ka=25.0)))
        assets.append(dict(asset_id=f["iso"], asset_type="isolator", name=f"{fid} line isolator", org_unit_id=unit, substation_id=sid,
                           feeder_id=fid, parent_id=f["cb"], voltage_kv=11.0, rated_kva=None, rated_a=630.0,
                           lat=f["slat"] + 0.0002, lon=f["slon"] + 0.0001,
                           geojson={"type": "Point", "coordinates": [f["slon"] + 0.0001, f["slat"] + 0.0002]}, status="in_service",
                           attrs=dict(synthetic=True, no_load_only=True)))
        assets.append(dict(asset_id=fid, asset_type="feeder", name=f"{fid} 11 kV feeder", org_unit_id=unit, substation_id=sid, feeder_id=fid,
                           parent_id=f["iso"], voltage_kv=11.0, rated_kva=round(cond[3] * SQRT3 * 11.0, 1), rated_a=cond[3],
                           lat=f["slat"], lon=f["slon"], geojson={"type": "LineString", "coordinates": f["route"]}, status="in_service",
                           attrs=dict(synthetic=True, conductor=cond[0], r_ohm_per_km=cond[1], x_ohm_per_km=cond[2], length_km=round(lenkm, 2),
                                      dominant_category=f["dom"], ptr_id=f["ptr"], section_bus=f["bus"], cb_id=f["cb"], iso_id=f["iso"],
                                      head_length_km=round(f["head_len"], 3), n_dts=len(f["dts"]), base_peak_a=round(f["ipk"], 1),
                                      region=f["region"], zone=f["zone"])))
        conns.append(dict(from_id=f["bus"], to_id=f["cb"], conn_type="feeds"))
        conns.append(dict(from_id=f["cb"], to_id=f["iso"], conn_type="feeds"))
        conns.append(dict(from_id=f["iso"], to_id=fid, conn_type="feeds"))
        switches.append(dict(asset_id=f["cb"], state="closed", normally_open=False, no_load_only=False))
        switches.append(dict(asset_id=f["iso"], state="closed", normally_open=False, no_load_only=True))
        prev = fid
        for j, d in enumerate(f["dts"]):
            did = d["asset_id"]
            size = d["size"]
            el = dt_electrical(size)
            mix_c = {}
            for c in d["consumers"]:
                mix_c[c["cat"]] = mix_c.get(c["cat"], 0) + c["kw"] * d["scale"]
            tot = sum(mix_c.values()) or 1.0
            share = {k: round(v / tot, 3) for k, v in mix_c.items()}
            nonlin = sum(share.get(k, 0) * pf.CAT_PARAMS[k]["nonlin"] for k in share)
            alpha_p = sum(share.get(k, 0) * pf.CAT_PARAMS[k]["alpha_p"] for k in share)
            alpha_q = sum(share.get(k, 0) * pf.CAT_PARAMS[k]["alpha_q"] for k in share)
            assets.append(dict(asset_id=did, asset_type="distribution_transformer",
                               name=f"{did} {int(size)} kVA {f['dom']} DT ({fid})", org_unit_id=unit, substation_id=sid, feeder_id=fid,
                               parent_id=prev, voltage_kv=11.0, rated_kva=float(size), rated_a=round(size / (SQRT3 * 0.415), 1),
                               lat=d["lat"], lon=d["lon"], geojson={"type": "Point", "coordinates": [d["lon"], d["lat"]]}, status="in_service",
                               attrs=dict(synthetic=True, size_kva=float(size), ratio="11/0.42", pos_in_feeder=d["pos"], category_share=share,
                                          nonlinear_share=round(nonlin, 3), alpha_p=round(alpha_p, 3), alpha_q=round(alpha_q, 3),
                                          base_peak_kva=round(float((d["curve"] * d["scale"]).max()), 1), seg_length_km=round(d["seg_len"], 3),
                                          n_consumers=len(d["consumers"]), **el)))
            seg_cond = cond
            if j == 0:
                conns.append(dict(from_id=fid, to_id=did, conn_type="feeds", length_km=round(d["seg_len"], 3), conductor=seg_cond[0],
                                  r_ohm_per_km=seg_cond[1], x_ohm_per_km=seg_cond[2], rated_a=seg_cond[3]))
            else:
                swid = f"SW-{fid}-{j:02d}"
                prev_dt = f["dts"][j - 1]
                slat2, slon2 = (prev_dt["lat"] + d["lat"]) / 2, (prev_dt["lon"] + d["lon"]) / 2
                assets.append(dict(asset_id=swid, asset_type="switch", name=f"{fid} sectionalising switch {j}", org_unit_id=unit, substation_id=sid,
                                   feeder_id=fid, parent_id=prev_dt["asset_id"], voltage_kv=11.0, rated_kva=None, rated_a=400.0, lat=slat2, lon=slon2,
                                   geojson={"type": "Point", "coordinates": [slon2, slat2]}, status="in_service",
                                   attrs=dict(synthetic=True, kind="load_break_switch", role="sectionaliser", from_dt=prev_dt["asset_id"], to_dt=did)))
                conns.append(dict(from_id=prev_dt["asset_id"], to_id=did, conn_type="switch", via_switch_id=swid, length_km=round(d["seg_len"], 3),
                                  conductor=seg_cond[0], r_ohm_per_km=seg_cond[1], x_ohm_per_km=seg_cond[2], rated_a=seg_cond[3]))
                switches.append(dict(asset_id=swid, state="closed", normally_open=False, no_load_only=False))
            prev = did
            for c in d["consumers"]:
                c["kw"] = round(c["kw"] * d["scale"], 2)
                conns.append(dict(from_id=did, to_id=c["mid"], conn_type="lt"))
                assets.append(dict(asset_id=c["mid"], asset_type="smart_meter", name=f"Meter {c['mid']}", org_unit_id=unit, substation_id=sid,
                                   feeder_id=fid, parent_id=did, voltage_kv=0.415, rated_kva=None, rated_a=None, lat=c["lat"], lon=c["lon"],
                                   geojson={"type": "Point", "coordinates": [c["lon"], c["lat"]]}, status="in_service",
                                   attrs=dict(synthetic=True, category=c["cat"], connected_kw=c["kw"], consumer_id=c["cid"], phases=3,
                                              lt_z_pu=round(c["lt_z"], 4), pf_nom=round(c["pf_nom"], 3), offset_min=round(c["offset_min"], 1),
                                              shift=c["shift"], agri_group=c["agri_group"], tamper_factor=round(c["tamper"], 3), dt_id=did)))
                assets.append(dict(asset_id=c["cid"], asset_type="consumer", name=f"{CATEGORY_NAME[c['cat']]} {c['cid'][-4:]}", org_unit_id=unit,
                                   substation_id=sid, feeder_id=fid, parent_id=c["mid"], voltage_kv=0.415, rated_kva=None, rated_a=None,
                                   lat=c["lat"], lon=c["lon"], geojson={"type": "Point", "coordinates": [c["lon"], c["lat"]]}, status="in_service",
                                   attrs=dict(synthetic=True, category=c["cat"], tariff=TARIFFS[c["cat"]], connected_kw=c["kw"], meter_id=c["mid"])))
                consumers.append(dict(consumer_id=c["cid"], name=f"{CATEGORY_NAME[c['cat']]} {c['cid'][-4:]}", category=c["cat"], tariff=TARIFFS[c["cat"]],
                                      connected_load_kw=c["kw"], dt_id=did, feeder_id=fid, substation_id=sid, meter_id=c["mid"], lat=c["lat"], lon=c["lon"],
                                      status="active", billing_eff=round(c["billing_eff"], 4), attrs=dict(synthetic=True)))
        if f["dts"]:
            tie_feeders.append(dict(fid=fid, sid=sid, ptr=f["ptr"], dts=[(d["asset_id"], d["lat"], d["lon"]) for d in f["dts"]], cond=cond))

    # ------------------------------------------------------------------ tie switches (capped length, 3-pass planner — see network/ties.py)
    n_ties = int(round(float(cfg["tie_fraction"]) * len(tie_feeders)))
    for tie_no, t in enumerate(plan_ties(tie_feeders, n_ties, float(cfg.get("tie_max_km", 5.0))), start=1):
        t_asset, t_conn, t_sw = tie_rows(t, tie_no)
        assets.append(t_asset)
        conns.append(t_conn)
        switches.append(t_sw)
    # ------------------------------------------------------------------ DER: solar, BESS, capacitor banks
    n_sol, n_bess = int(cfg["solar"]), int(cfg["bess"])
    cand_dts = [(f, d) for f, d in all_dts if f["dom"] in ("residential", "commercial") or rng.random() < 0.3]
    idx = rng.permutation(len(cand_dts))[:n_sol]
    for n, ci in enumerate(idx):
        f, d = cand_dts[int(ci)]
        kind = "rooftop" if rng.random() < 0.6 else "ground"
        rated = round(float(rng.uniform(0.3, 0.8)) * d["size"] * (0.85 if kind == "rooftop" else 1.1), 1)
        sol = f"SOL-{n + 1:02d}"
        assets.append(dict(asset_id=sol, asset_type="solar_pv", name=f"{sol} {kind} solar {rated:.0f} kWp", org_unit_id=f["unit"], substation_id=f["sid"],
                           feeder_id=f["fid"], parent_id=d["asset_id"], voltage_kv=0.415 if kind == "rooftop" else 11.0, rated_kva=rated, rated_a=None,
                           lat=d["lat"] + 0.0003, lon=d["lon"] + 0.0003, geojson={"type": "Point", "coordinates": [d["lon"] + 0.0003, d["lat"] + 0.0003]},
                           status="in_service", attrs=dict(synthetic=True, rated_kw=rated, kind=kind, dt_id=d["asset_id"], gamma_per_c=-0.0040,
                                                          inverter_eff=0.975, derate=float(rng.uniform(0.92, 0.98)))))
        conns.append(dict(from_id=sol, to_id=d["asset_id"], conn_type="der"))
    sub_load = {sid: sum(sec_peak.get((sid, k), 0.0) for k in range(n_ptr)) for sid in sub_ids}
    bess_subs = sorted(sub_ids, key=lambda s: -sub_load[s])[:n_bess]
    for n, sid in enumerate(bess_subs):
        sub = next(a for a in assets if a["asset_id"] == sid)
        bus = f"BUS-{sid}-A"
        rated = float(rng.choice([1000.0, 1500.0, 2000.0]))
        b = f"BESS-{n + 1:02d}"
        assets.append(dict(asset_id=b, asset_type="bess", name=f"{b} {rated / 1000:.1f} MW battery at {sid}", org_unit_id=sub["org_unit_id"], substation_id=sid,
                           feeder_id=None, parent_id=bus, voltage_kv=11.0, rated_kva=rated, rated_a=None, lat=sub["lat"] - 0.0006, lon=sub["lon"] + 0.0006,
                           geojson={"type": "Point", "coordinates": [sub["lon"] + 0.0006, sub["lat"] - 0.0006]}, status="in_service",
                           attrs=dict(synthetic=True, rated_kw=rated, capacity_kwh=rated * 2.0, eff_round_trip=0.9, soc_init=0.55, section_bus=bus)))
        conns.append(dict(from_id=b, to_id=bus, conn_type="der"))
    cap_subs = [sid for i, sid in enumerate(sub_ids) if (i % 2 == 0)][: max(0, int(round(float(cfg["capacitor_bank_substation_fraction"]) * n_sub)))]
    for n, sid in enumerate(cap_subs):
        sub = next(a for a in assets if a["asset_id"] == sid)
        bus = f"BUS-{sid}-A"
        kvar = float(rng.choice([1200.0, 1800.0]))
        cap = f"CAP-{sid}-1"
        assets.append(dict(asset_id=cap, asset_type="capacitor_bank", name=f"{sid} 11 kV capacitor bank {kvar:.0f} kVAr", org_unit_id=sub["org_unit_id"],
                           substation_id=sid, feeder_id=None, parent_id=bus, voltage_kv=11.0, rated_kva=kvar, rated_a=None, lat=sub["lat"] - 0.0005,
                           lon=sub["lon"] - 0.0006, geojson={"type": "Point", "coordinates": [sub["lon"] - 0.0006, sub["lat"] - 0.0005]},
                           status="in_service", attrs=dict(synthetic=True, kvar=kvar, section_bus=bus)))
        conns.append(dict(from_id=cap, to_id=bus, conn_type="der"))
        switches.append(dict(asset_id=cap, state="closed", normally_open=False, no_load_only=False))

    # substation rated capacity = sum of PTRs
    for a in assets:
        if a["asset_type"] == "substation":
            a["rated_kva"] = float(sum(x["rated_kva"] for x in assets if x["asset_type"] == "power_transformer" and x["substation_id"] == a["asset_id"]))

    counts: dict[str, int] = {}
    for a in assets:
        counts[a["asset_type"]] = counts.get(a["asset_type"], 0) + 1
    return dict(org=org, assets=assets, connections=conns, switches=switches, consumers=consumers, counts=counts, config=cfg)


def persist_network(session: Session, bundle: dict[str, Any]) -> dict[str, int]:
    """Replace the network tables with the generated bundle (destructive for master data)."""
    for tbl in (m.Connection, m.SwitchState, m.Consumer, m.Asset, m.OrgUnit):
        session.execute(delete(tbl))
    session.execute(insert(m.OrgUnit), bundle["org"])
    session.execute(insert(m.Asset), bundle["assets"])
    session.execute(insert(m.Connection), [{**{"length_km": None, "conductor": None, "r_ohm_per_km": None, "x_ohm_per_km": None, "rated_a": None,
                                              "via_switch_id": None, "normally_open": False, "attrs": {}}, **c} for c in bundle["connections"]])
    session.execute(insert(m.SwitchState), bundle["switches"])
    session.execute(insert(m.Consumer), bundle["consumers"])
    cfg_row = session.get(m.SimConfig, "network_config")
    if cfg_row:
        cfg_row.value = bundle["config"]
    else:
        session.add(m.SimConfig(key="network_config", value=bundle["config"]))
    if not session.get(m.SimConfig, "sim_config"):
        session.add(m.SimConfig(key="sim_config", value=default_sim_config()))
    session.commit()
    return bundle["counts"]
