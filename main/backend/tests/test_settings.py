"""Configurable thresholds: defaults, validation, ordering rules, secret masking, audit, classification helpers."""
from __future__ import annotations

import pytest

API = "/api/v1"


def test_thresholds_defaults_match_spec(client, auth):
    t = client.get(f"{API}/settings/thresholds", headers=auth["viewer"]).json()
    assert t["voltage"] == {"normal_low": 0.95, "normal_high": 1.05, "warning_low": 0.90, "warning_high": 1.10}
    assert t["loading"] == {"normal_max": 80, "warning_max": 90, "high_max": 100}
    assert t["frequency"]["low"] == 49.5 and t["power_factor"]["min"] == 0.9
    assert t["colors"]["critical"] == "#d64545" and t["colors"]["no_comms"] == "#8b95a1"


def test_threshold_endpoint_requires_auth(client):
    assert client.get(f"{API}/settings/thresholds").status_code == 401


def test_update_valid_setting_is_effective_immediately_and_audited(client, auth):
    r = client.put(f"{API}/settings", headers=auth["sysadmin"], json={"values": {"threshold.loading.normal_max": 75, "threshold.loading.warning_max": 88}})
    assert r.status_code == 200, r.text
    t = client.get(f"{API}/settings/thresholds", headers=auth["viewer"]).json()
    assert t["loading"]["normal_max"] == 75 and t["loading"]["warning_max"] == 88
    from app.core import settings_service as ss
    assert ss.classify_loading(76) == "warning" and ss.classify_loading(74) == "normal" and ss.classify_loading(95) == "high" and ss.classify_loading(101) == "critical"
    rows = client.get(f"{API}/admin/audit", headers=auth["sysadmin"], params={"action": "settings.update"}).json()["items"]
    assert rows[0]["before"]["threshold.loading.normal_max"] == 80 and rows[0]["after"]["threshold.loading.normal_max"] == 75
    # restore defaults
    assert client.put(f"{API}/settings", headers=auth["sysadmin"], json={"values": {"threshold.loading.normal_max": 80, "threshold.loading.warning_max": 90}}).status_code == 200


@pytest.mark.parametrize("values,code", [
    ({"threshold.voltage.normal_low": 1.2}, "invalid_setting_order"),        # normal_low must stay below normal_high
    ({"threshold.loading.warning_max": 70}, "invalid_setting_order"),         # warning_max must exceed normal_max
    ({"threshold.frequency.low": 52}, "invalid_setting_order"),
    ({"threshold.pf.min": 5}, "invalid_setting"),                              # above max constraint
    ({"loadflow.default_algorithm": "magic"}, "invalid_setting"),             # not in options
    ({"loadflow.max_iter": 2.5}, "invalid_setting"),                           # integer required
    ({"dashboard.refresh_s": "fast"}, "invalid_setting"),
    ({"no.such.key": 1}, "unknown_setting"),
])
def test_invalid_updates_are_rejected_atomically(client, auth, values, code):
    before = client.get(f"{API}/settings", headers=auth["sysadmin"]).json()["items"]
    r = client.put(f"{API}/settings", headers=auth["sysadmin"], json={"values": values})
    assert r.status_code in (404, 422) and r.json()["error"]["code"] == code
    assert client.get(f"{API}/settings", headers=auth["sysadmin"]).json()["items"] == before  # nothing changed


def test_secrets_are_masked_for_non_admins_and_not_written_to_audit(client, auth):
    items = {i["key"]: i for i in client.get(f"{API}/settings", headers=auth["operator"]).json()["items"]}
    assert items["integration.sim.api_key"]["value"] == "********"
    admin_items = {i["key"]: i for i in client.get(f"{API}/settings", headers=auth["sysadmin"]).json()["items"]}
    assert admin_items["integration.sim.api_key"]["value"] not in ("********", "")
    r = client.put(f"{API}/settings/ai.api_key", headers=auth["sysadmin"], json={"value": "sk-test-123"})
    assert r.status_code == 200
    rows = client.get(f"{API}/admin/audit", headers=auth["sysadmin"], params={"action": "settings.update"}).json()["items"]
    assert "sk-test-123" not in str(rows)
    client.put(f"{API}/settings/ai.api_key", headers=auth["sysadmin"], json={"value": ""})


def test_settings_filter_by_category_and_all_spec_keys_present(client, auth):
    keys = {i["key"] for i in client.get(f"{API}/settings", headers=auth["sysadmin"]).json()["items"]}
    for k in ("threshold.voltage.normal_low", "threshold.loading.high_max", "threshold.frequency.critical_high", "telemetry.stale_after_s",
              "ingest.store_interval_s.ht", "ingest.ws_throttle_hz", "alerts.escalate_after_min", "loadflow.tolerance_mva",
              "ai.provider", "integration.sim.base_url", "dashboard.refresh_s"):
        assert k in keys
    cat = client.get(f"{API}/settings", headers=auth["sysadmin"], params={"category": "threshold"}).json()["items"]
    assert cat and all(i["category"] == "threshold" for i in cat)


def test_voltage_and_health_classification_uses_settings():
    from app.core import settings_service as ss

    assert [ss.classify_voltage(v) for v in (1.0, 0.94, 0.89, 1.06, 1.11, None)] == ["normal", "warning", "critical", "warning", "critical", "unknown"]
    assert [ss.classify_health(s) for s in (90, 70, 50, 10, None)] == ["good", "fair", "poor", "critical", "unknown"]
