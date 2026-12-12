"""Helper functions shared by the SLD tests (plain module: importable as tests.sld.sldutil)."""
from __future__ import annotations

import copy
from datetime import datetime, timezone

API = "/api/v1"


def get_doc(client, auth, did, version=None, who="engineer"):
    r = client.get(f"{API}/sld/{did}", params={"version": version} if version else None, headers=auth[who])
    assert r.status_code == 200, r.text
    return r.json()["version"]["doc"]


def new_dt_nodes(doc, dt_id="DT-9001", feeder="FDR-SS01-01", x=900, y=700):
    """Return a copy of `doc` with a new distribution transformer wired to `feeder` (valid by the grid rules)."""
    d = copy.deepcopy(doc)
    d["nodes"].append({"id": dt_id, "type": "distribution_transformer", "position": {"x": x, "y": y}, "width": 60, "height": 80, "rotation": 0,
                       "data": {"label": f"New {dt_id}", "asset_id": dt_id, "hv_kv": 11, "lv_kv": 0.433, "rating": 315, "rating_unit": "kVA", "status": "in_service"}})
    d["edges"].append({"id": f"e-{feeder}-{dt_id}", "source": feeder, "sourceHandle": "out", "target": dt_id, "targetHandle": "hv", "type": "smoothstep",
                       "data": {"connection_type": "feeds", "voltage_kv": 11}})
    # a transformer needs an LV connection: add the aggregated consumers load (same pattern the generator uses)
    d["nodes"].append({"id": f"LOAD:{dt_id}", "type": "load", "position": {"x": x, "y": y + 140}, "width": 70, "height": 50, "rotation": 0,
                       "data": {"label": "Consumers", "virtual": True, "voltage_kv": 0.433}})
    d["edges"].append({"id": f"e-{dt_id}-LOAD", "source": dt_id, "sourceHandle": "lv", "target": f"LOAD:{dt_id}", "targetHandle": "conn", "type": "smoothstep",
                       "data": {"connection_type": "lt", "voltage_kv": 0.433}})
    return d


def save_version(client, auth, did, doc, comment="edit", who="engineer"):
    r = client.post(f"{API}/sld/{did}/versions", json={"doc": doc, "comment": comment}, headers=auth[who])
    assert r.status_code == 201, r.text
    return r.json()


def now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
