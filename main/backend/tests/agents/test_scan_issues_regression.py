"""Regression: GridMonitoringAgent.scan_issues crashed with KeyError('voltage:<feeder>') when a Critical/High *voltage* alert
arrived for an asset whose feeder had no telemetry-derived voltage issue (found by the final e2e run, demo D6, after the
simulator's voltages were retuned so that only alert-derived voltage issues existed). Pure unit test: fake tool context, no DB."""
from __future__ import annotations

from types import SimpleNamespace

from app.modules.agents.agents import GridMonitoringAgent


class FakeCtx:
    def __init__(self, alerts=None, voltage=None):
        self._out = {
            "telemetry.overloaded": {"items": []},
            "telemetry.voltage_violations": {"items": voltage or []},
            "alerts.list": {"items": alerts or []},
            "outages.active": {"items": []},
        }

    def call(self, agent_key, tool, required=True, **args):
        return SimpleNamespace(output=self._out[tool])


def _alert(i, asset="DT-0001", feeder="FDR-SS04-01", cat="undervoltage"):
    return {"id": i, "asset_id": asset, "asset_type": "distribution_transformer", "severity": "high", "category": cat,
            "title": f"{cat} at {asset}", "feeder_id": feeder, "value": 0.93, "threshold": 0.95}


def test_voltage_alert_without_telemetry_issue_does_not_crash():
    res = GridMonitoringAgent(FakeCtx(alerts=[_alert(1)])).scan_issues()
    issues = {i["issue_id"]: i for i in res["issues"]}
    assert "voltage:DT-0001" in issues
    assert issues["voltage:DT-0001"]["alert_ids"] == [1]
    assert res["counts"] == {"voltage": 1}


def test_voltage_alert_attaches_to_existing_feeder_issue():
    v = [{"asset_id": "DT-0002", "feeder_id": "FDR-SS04-01", "v_pu": 0.91, "class": "critical", "direction": "under"}]
    res = GridMonitoringAgent(FakeCtx(alerts=[_alert(7, asset="DT-0009")], voltage=v)).scan_issues()
    issues = {i["issue_id"]: i for i in res["issues"]}
    assert issues["voltage:FDR-SS04-01"]["alert_ids"] == [7]          # grouped under the feeder issue, no extra issue
    assert len(issues) == 1


def test_two_voltage_alerts_same_feeder_do_not_crash():
    res = GridMonitoringAgent(FakeCtx(alerts=[_alert(1, "DT-0001"), _alert(2, "DT-0002")])).scan_issues()
    ids = {i["issue_id"]: i["alert_ids"] for i in res["issues"]}
    assert ids == {"voltage:DT-0001": [1], "voltage:DT-0002": [2]}
