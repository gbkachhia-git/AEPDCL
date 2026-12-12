"""GIS tests: use a dedicated test database (streams run tests concurrently) and keep background workers off."""
from __future__ import annotations

import os

os.environ.setdefault("TEST_DB_NAME", "discom_main_test_gis")
# switches read by the other streams' startup hooks (INTEG: INTEG_AUTOSTART, ALERTS/outages: ALERTS_WORKERS)
for _k in ("INTEG_AUTOSTART", "ALERTS_WORKERS", "AGENTS_AUTOSTART",
           # more modules' background workers (added after this file was written): they query the test DB while fixtures TRUNCATE it
           # => intermittent `DeadlockDetected` in `clean_network` teardown (found by the E2E run)
           "ANALYTICS_AUTOSTART", "DASHBOARD_INSIGHTS_BG", "REPORTS_WORKERS", "INTEG_AUTOSYNC", "INTEG_BACKFILL"):
    os.environ.setdefault(_k, "false")
