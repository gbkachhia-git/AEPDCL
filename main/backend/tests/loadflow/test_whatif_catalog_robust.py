"""Regression (found by the E2E empty-database sweep): GET /whatif/catalog answered HTTP 500 (`ValueError: unknown substation 'None'`)
when called with its default scope and no scope id — and therefore also on an empty database before the first master sync.
It must answer a clean 4xx with an actionable message, never 500."""
from __future__ import annotations


def test_catalog_default_scope_without_id_is_422_not_500(lf_client, H):
    r = lf_client.get("/api/v1/whatif/catalog", headers=H["engineer"])
    assert r.status_code == 422, r.text
    err = r.json()["error"]
    assert err["code"] == "scope_id_required" and "scope_id" in err["message"]


def test_catalog_unknown_scope_id_is_422_not_500(lf_client, H):
    for scope in ("substation", "feeder"):
        r = lf_client.get(f"/api/v1/whatif/catalog?scope={scope}&scope_id=DOES-NOT-EXIST", headers=H["engineer"])
        assert r.status_code == 422, (scope, r.status_code, r.text[:200])
        assert r.json()["error"]["code"] in ("whatif_error", "forbidden", "not_found")


def test_catalog_network_scope_never_500(lf_client, H):
    r = lf_client.get("/api/v1/whatif/catalog?scope=network", headers=H["engineer"])
    assert r.status_code in (200, 422), r.status_code
