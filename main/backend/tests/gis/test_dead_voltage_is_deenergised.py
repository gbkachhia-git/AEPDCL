"""Regression (found by the E2E feeder-outage demo): during an outage the simulator reports feeders/DTs as V≈0, I≈0 WITHOUT a
`supply_ok` flag (that field exists only on meters). GIS (feature class/outages layer) and the SLD overlay used `supply_ok` alone,
so the outage was invisible on the map. A FRESH reading below 0.2 pu on a load-side asset must mean 'de-energised'
(same criterion as the ALERTS feeder-outage rule and the dashboard); a STALE reading is a comms problem; DER are exempt."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.modules.assets.geo import status_class
from app.modules.gis import status as gs

pytestmark = pytest.mark.usefixtures("client")  # classify_loading/voltage read thresholds from the settings table (seeded test DB)

NOW = datetime(2026, 11, 12, 6, 0, tzinfo=timezone.utc)


def _row(asset_type, v_pu, *, supply_ok=None, loading=0.0, comm_ok=True, age_s=3):
    return SimpleNamespace(asset_type=asset_type, v_pu=v_pu, supply_ok=supply_ok, loading_pct=loading, comm_ok=comm_ok, stale=False,
                           ts=NOW - timedelta(seconds=age_s), last_seen_at=NOW - timedelta(seconds=age_s), p_kw=0.0)


def test_geo_status_class_dead_dt_and_feeder_without_supply_flag():
    for t in ("distribution_transformer", "feeder", "power_transformer", "substation"):
        assert status_class(_row(t, 0.0), False, "in_service", None) == "de_energised", t
    assert status_class(_row("distribution_transformer", 0.98, loading=60), False, "in_service", None) == "normal"


def test_geo_status_class_stale_is_comms_not_outage_and_der_exempt():
    assert status_class(_row("feeder", 0.0), True, "in_service", None) == "no_comms"
    assert status_class(_row("solar_pv", 0.0), False, "in_service", None) != "de_energised"


def test_gis_derive_marks_dead_dt_de_energised_and_overlay_metric():
    snap = gs.derive("distribution_transformer", "in_service", None, False, _row("distribution_transformer", 0.0), NOW, 120.0)
    assert snap.de_energised is True and snap.cls == "de_energised"
    assert gs.metric_view(snap, "outage")[0] == "de_energised"


def test_gis_derive_stale_dead_reading_is_not_an_outage():
    r = _row("feeder", 0.0, age_s=900)
    snap = gs.derive("feeder", "in_service", None, False, r, NOW, 120.0)
    assert snap.de_energised is False and snap.cls == "no_comms"


def test_gis_derive_healthy_asset_unchanged():
    snap = gs.derive("feeder", "in_service", None, False, _row("feeder", 1.0, loading=55), NOW, 120.0)
    assert snap.de_energised is False and snap.cls == "normal"
