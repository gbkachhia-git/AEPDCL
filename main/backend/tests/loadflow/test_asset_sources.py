"""Per-asset source-wise supply (`GET /loadflow/asset-sources`) — which source supplies how much of each asset (X2.2a)."""
from __future__ import annotations

import pytest

from app.modules.loadflow.asset_sources import asset_sources_view, feeder_head_branch
from tests.loadflow.conftest import DT_LOAD_KW

pytestmark = pytest.mark.db


def get(client, H, asset_id, user="engineer", **params):
    return client.get("/api/v1/loadflow/asset-sources", headers=H[user], params={"asset_id": asset_id, **params})


def test_dt_feeder_ptr_breaker_and_meter_report_their_source(net, lf_client, H):
    dt = get(lf_client, H, "DT-0001").json()
    assert dt["basis"] == "load" and dt["data_class"] == "calculated" and dt["p_mw"] == pytest.approx(DT_LOAD_KW["DT-0001"] / 1000.0, rel=0.05)
    assert len(dt["sources"]) == 1 and dt["sources"][0]["share_pct"] == pytest.approx(100.0, abs=0.01) and dt["sources"][0]["kind"] == "grid"
    # a feeder carries the sum of its DTs (+ losses); a breaker on it carries the same flow
    fdr = get(lf_client, H, "FDR-SS01-01").json()
    assert fdr["basis"] == "flow" and fdr["p_mw"] >= (DT_LOAD_KW["DT-0001"] + DT_LOAD_KW["DT-0002"]) / 1000.0
    assert fdr["sources"][0]["share_pct"] == pytest.approx(100.0, abs=0.01)
    cb = get(lf_client, H, "CB-SS01-01").json()
    assert cb["basis"] == "flow" and cb["p_mw"] == pytest.approx(fdr["p_mw"], rel=0.02)
    ptr = get(lf_client, H, "PTR-SS01-1").json()
    assert ptr["basis"] == "flow" and ptr["p_mw"] >= sum(DT_LOAD_KW.values()) / 1000.0
    # a smart meter is supplied through its DT: same shares, `via` names the transformer
    mtr = get(lf_client, H, "MTR-000001").json()
    assert mtr["basis"] == "load" and mtr["via"] == "DT-0001" and mtr["sources"][0]["share_pct"] == pytest.approx(100.0, abs=0.01)
    # the grid incomer is a source: it serves the load and carries the losses
    src = next(a for a in ("GS-01", "GRID-SS01") if get(lf_client, H, a).status_code == 200)
    g = get(lf_client, H, src).json()
    assert g["basis"] == "source" and g["source_summary"]["served_load_mw"] == pytest.approx(sum(DT_LOAD_KW.values()) / 1000.0, rel=0.02)


def test_open_tie_lists_each_side_and_the_feeder_lists_its_alternates(net, lf_client, H):
    tie = get(lf_client, H, "SW-TIE-001").json()
    assert tie["basis"] == "open_point" and tie["p_mw"] == 0.0 and "alternate feeding" in tie["note"]
    assert len(tie["ends"]) == 2 and all(e["sources"] for e in tie["ends"])
    fdr = get(lf_client, H, "FDR-SS01-01").json()
    assert isinstance(fdr.get("alternates"), list)


def test_unknown_asset_and_viewer_rbac(net, lf_client, H):
    assert get(lf_client, H, "NOPE-1").status_code == 404
    assert get(lf_client, H, "DT-0001", user="viewer").status_code == 403


def _result(src_shares):
    """Two sources (grid + solar) feeding a radial chain: bus A -> branch L1 -> bus B (load LD)."""
    return {
        "source_contribution": [{"source": "GRID", "kind": "grid", "asset_id": "GRID", "p_mw": 1.0, "share_pct": 75.0, "served_load_mw": 0.7, "loss_mw": 0.05},
                                {"source": "SOL", "kind": "solar", "asset_id": "SOL", "p_mw": 0.33, "share_pct": 25.0, "served_load_mw": 0.3, "loss_mw": 0.0}],
        "load_attribution": [{"load": "LOAD-DT-9", "asset_id": "DT-9", "bus": "B", "p_mw": 1.0, "sources": src_shares}],
        "branch_attribution": [{"branch": "L1", "kind": "line", "asset_id": "FDR-9", "from_bus": "A", "to_bus": "FDR-9.HEAD", "p_mw": 1.05,
                                "sources": [{"source": "GRID", "p_mw": 0.75, "share_pct": 71.4}, {"source": "SOL", "p_mw": 0.3, "share_pct": 28.6}]}],
        "bus_source_shares": {"A": [{"source": "GRID", "share_pct": 100.0}]},
        "line_results": [{"line": "L1", "feeder_id": "FDR-9", "open_ends": []}],
    }


def test_view_splits_a_mixed_supply_and_handles_missing_assets():
    r = _result([{"source": "GRID", "p_mw": 0.7, "share_pct": 70.0}, {"source": "SOL", "p_mw": 0.3, "share_pct": 30.0}])
    v = asset_sources_view(r, asset_id="DT-9", asset_type="distribution_transformer")
    assert [(s["source"], s["kind"], round(s["share_pct"])) for s in v["sources"]] == [("GRID", "grid", 70), ("SOL", "solar", 30)]
    f = asset_sources_view(r, asset_id="FDR-9", asset_type="feeder")
    assert f["basis"] == "flow" and f["p_mw"] == 1.05 and feeder_head_branch(r, "FDR-9")["branch"] == "L1"
    assert abs(sum(s["share_pct"] for s in f["sources"]) - 100.0) < 0.1
    sol = asset_sources_view(r, asset_id="SOL", asset_type="solar_pv")
    assert sol["basis"] == "source" and sol["source_summary"]["served_load_mw"] == 0.3
    gone = asset_sources_view(r, asset_id="DT-404", asset_type="distribution_transformer")
    assert gone["basis"] == "none" and gone["sources"] == [] and "de-energised" in gone["note"]
