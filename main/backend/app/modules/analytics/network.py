"""Read-only network index used by all analytics: hierarchy, nameplate data, feeder section chains, org-unit mapping.

Built from the platform tables (`assets`, `asset_connections`, `org_units`) — the data the Integration Hub synchronised from
GIS / Asset-Mgmt / AMI. Org-unit scoping of the calling user is applied, so a zone-scoped engineer only ever sees their zone.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import scope_unit_ids
from app.core.principal import Principal
from app.models.assets import Asset, AssetConnection, OrgUnit

_TYPES = ("substation", "power_transformer", "feeder", "distribution_transformer", "smart_meter", "solar_pv", "bess", "wind", "other_der")


@dataclass
class Section:
    """Conductor section that feeds `dt_id` (series impedance of the line segment upstream of that DT)."""
    dt_id: str
    r_ohm: float
    x_ohm: float
    length_km: float
    conductor: Optional[str]
    from_asset: str
    estimated: bool = False        # True when r/length had to be taken from the feeder's nameplate attributes


@dataclass
class Net:
    scope_key: str
    assets: dict = field(default_factory=dict)          # asset_id -> row dict (all types above)
    substations: list = field(default_factory=list)     # asset_ids
    ptrs: dict = field(default_factory=dict)            # substation_id -> [ptr ids]
    feeders: dict = field(default_factory=dict)         # substation_id -> [feeder ids]
    dts: dict = field(default_factory=dict)             # feeder_id -> [dt ids] ordered along the feeder
    meters: dict = field(default_factory=dict)          # dt_id -> [meter ids]
    sections: dict = field(default_factory=dict)        # dt_id -> Section
    der: list = field(default_factory=list)             # solar/bess/wind asset ids
    org: dict = field(default_factory=dict)             # unit_id -> {name, level, parent}
    warnings: list = field(default_factory=list)

    def row(self, asset_id: str) -> dict:
        return self.assets[asset_id]

    def attrs(self, asset_id: str) -> dict:
        return self.assets[asset_id].get("attrs") or {}

    def name(self, asset_id: str) -> str:
        r = self.assets.get(asset_id)
        return (r or {}).get("name") or asset_id

    def region(self, substation_id: str, level: str = "zone") -> tuple[Optional[str], Optional[str]]:
        """(unit_id, display name) of the substation's region / zone / circle / division."""
        uid = self.attrs(substation_id).get(level)
        if uid is None:
            return None, None
        return uid, (self.org.get(uid) or {}).get("name") or uid

    def feeders_of(self, substation_id: str) -> list:
        return self.feeders.get(substation_id, [])

    def all_feeders(self) -> list:
        return [f for s in self.substations for f in self.feeders.get(s, [])]

    def all_dts(self) -> list:
        return [d for f in self.all_feeders() for d in self.dts.get(f, [])]

    def all_meters(self) -> list:
        return [m for d in self.all_dts() for m in self.meters.get(d, [])]

    def children_dt_count(self, feeder_id: str) -> int:
        return len(self.dts.get(feeder_id, []))


def _row(a: Asset) -> dict:
    return {"asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.name, "substation_id": a.substation_id, "feeder_id": a.feeder_id,
            "parent_asset_id": a.parent_asset_id, "voltage_kv": a.voltage_kv, "rated_kva": a.rated_kva, "rated_a": a.rated_a, "rated_kw": a.rated_kw,
            "lat": a.lat, "lon": a.lon, "status": a.status, "attrs": a.attrs or {}, "org_unit_id": a.org_unit_id, "health_score": a.health_score,
            "commissioned_on": a.commissioned_on}


_GEO_LEVELS = ("region", "zone", "circle", "division")
_cache: dict[str, tuple[float, Net]] = {}
_lock = threading.Lock()
TTL_S = 30.0


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def load_net(db: Session, user: Optional[Principal] = None, *, use_cache: bool = True) -> Net:
    """Build (or reuse for 30 s) the network index for `user`'s scope."""
    scope = scope_unit_ids(db, user) if user is not None else None
    key = "all" if scope is None else "u:" + ",".join(map(str, sorted(scope)))
    now = time.time()
    if use_cache:
        with _lock:
            hit = _cache.get(key)
            if hit and now - hit[0] < TTL_S:
                return hit[1]
    net = Net(scope_key=key)
    q = select(Asset).where(Asset.deleted_at.is_(None), Asset.asset_type.in_(_TYPES))
    if scope is not None:
        q = q.where(Asset.org_unit_id.in_(scope))
    for a in db.scalars(q):
        net.assets[a.asset_id] = _row(a)
    for aid, r in net.assets.items():
        t = r["asset_type"]
        if t == "substation":
            net.substations.append(aid)
        elif t == "power_transformer" and r["substation_id"]:
            net.ptrs.setdefault(r["substation_id"], []).append(aid)
        elif t == "feeder" and r["substation_id"]:
            net.feeders.setdefault(r["substation_id"], []).append(aid)
        elif t == "distribution_transformer" and r["feeder_id"]:
            net.dts.setdefault(r["feeder_id"], []).append(aid)
        elif t == "smart_meter" and r["parent_asset_id"]:
            net.meters.setdefault(r["parent_asset_id"], []).append(aid)
        elif t in ("solar_pv", "bess", "wind", "other_der"):
            net.der.append(aid)
    net.substations.sort()
    for d in (net.ptrs, net.feeders, net.meters):
        for v in d.values():
            v.sort()
    # order DTs along the feeder (position stored by the GIS sync; fall back to id order)
    for fid, lst in net.dts.items():
        lst.sort(key=lambda d: (net.assets[d]["attrs"].get("pos_in_feeder") or 10 ** 6, d))
    # conductor sections: the 'feeds' edge that ends at each DT carries length and per-km impedance
    dt_ids = [d for lst in net.dts.values() for d in lst]
    if dt_ids:
        for e in db.scalars(select(AssetConnection).where(AssetConnection.to_asset_id.in_(dt_ids), AssetConnection.connection_type == "feeds",
                                                          AssetConnection.length_km.is_not(None))):
            if e.r_ohm_per_km is None:
                continue
            net.sections[e.to_asset_id] = Section(e.to_asset_id, float(e.r_ohm_per_km) * float(e.length_km), float(e.x_ohm_per_km or 0.0) * float(e.length_km),
                                                  float(e.length_km), e.conductor_type, e.from_asset_id)
    # DTs without an edge: use the DT/feeder nameplate attributes (seg_length_km, r_ohm_per_km) and flag it
    est = 0
    for fid, lst in net.dts.items():
        fa = net.attrs(fid)
        for d in lst:
            if d in net.sections:
                continue
            da = net.attrs(d)
            L, r = da.get("seg_length_km"), fa.get("r_ohm_per_km")
            if L is not None and r is not None:
                net.sections[d] = Section(d, float(r) * float(L), float(fa.get("x_ohm_per_km") or 0.0) * float(L), float(L), fa.get("conductor"), fid, estimated=True)
                est += 1
    if est:
        net.warnings.append(f"{est} line sections had no conductor edge in the registry; impedance taken from feeder/DT nameplate attributes.")
    units = list(db.scalars(select(OrgUnit)))
    by_pk = {u.id: u for u in units}
    for u in units:
        net.org[u.unit_id] = {"name": u.name, "level": u.level, "parent": by_pk[u.parent_id].unit_id if u.parent_id in by_pk else None}
    _fill_org_levels(net, by_pk)
    with _lock:
        _cache[key] = (now, net)
    return net


def _fill_org_levels(net: Net, by_pk: dict) -> None:
    """Substations/feeders carry `attrs.{region,zone,circle,division}` from the GIS sync; fill any missing level from the org tree
    (asset.org_unit_id → ancestors) so scopes keep working for data synced before the Region level existed or entered by hand."""
    for r in net.assets.values():
        if r["asset_type"] not in ("substation", "feeder"):
            continue
        at = r.get("attrs") or {}
        if all(at.get(lv) for lv in _GEO_LEVELS):
            continue
        ou = r.get("org_unit_id") or (net.assets.get(r.get("substation_id") or "", {}) or {}).get("org_unit_id")
        chain: dict[str, str] = {}
        cur, guard = by_pk.get(ou), 0
        while cur is not None and guard < 12:
            chain.setdefault(cur.level, cur.unit_id)
            cur, guard = by_pk.get(cur.parent_id), guard + 1
        add = {lv: chain[lv] for lv in _GEO_LEVELS if not at.get(lv) and lv in chain}
        if add:
            r["attrs"] = {**at, **add}


# ---------------------------------------------------------------------------------------------------- scope helpers
def scope_assets(net: Net, scope: Optional[str]) -> dict:
    """Resolve a scope string to the substations/feeders it covers.

    scope: None|'network' · 'region:R1' / 'zone:Z1' / 'circle:…' / 'division:…' · 'substation:SS01' · 'feeder:FDR-…'  (bare asset ids accepted)."""
    if not scope or scope == "network":
        return {"kind": "network", "id": "NETWORK", "name": "Network", "substations": list(net.substations)}
    kind, _, val = scope.partition(":")
    if not val:
        val = kind
        r = net.assets.get(val)
        kind = (r or {}).get("asset_type", "unknown")
        kind = {"substation": "substation", "feeder": "feeder"}.get(kind, kind)
    if kind in _GEO_LEVELS:
        subs = [s for s in net.substations if net.attrs(s).get(kind) == val]
        return {"kind": kind, "id": val, "name": (net.org.get(val) or {}).get("name") or val, "substations": subs}
    if kind == "substation" and val in net.assets and net.assets[val]["asset_type"] == "substation":
        return {"kind": "substation", "id": val, "name": net.name(val), "substations": [val]}
    if kind == "feeder" and val in net.assets and net.assets[val]["asset_type"] == "feeder":
        return {"kind": "feeder", "id": val, "name": net.name(val), "substations": [net.assets[val]["substation_id"]], "feeder": val}
    return {"kind": "unknown", "id": val, "name": val, "substations": []}
