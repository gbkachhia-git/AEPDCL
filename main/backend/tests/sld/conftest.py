"""SLD test fixtures (real Postgres via the shared session fixtures in tests/conftest.py).

Run with a private test DB so streams do not collide:   TEST_DB_NAME=discom_main_sld_test pytest tests/sld
"""
from __future__ import annotations

import os

# The Integration Hub (another stream) auto-starts connectors/sync from the live simulator at app startup; tests need an
# isolated DB with only factory data, so switch the runtime off BEFORE the app is imported by the `client` fixture.
os.environ["INTEG_AUTOSTART"] = "false"
os.environ["INTEG_AUTOSYNC"] = "false"
os.environ["INTEG_BACKFILL"] = "false"
os.environ["ALERTS_WORKERS"] = "false"   # alert/escalation worker threads hold table locks and slow TRUNCATE-based teardown

import pytest  # noqa: E402

from tests.factories import load_sample_network
from tests.sld.sldutil import API  # noqa: E402


@pytest.fixture()
def sld_clean(client):
    from sqlalchemy import text

    from app.core.db import get_engine

    def wipe():
        with get_engine().begin() as c:
            c.execute(text("TRUNCATE sld_ops, sld_drafts, sld_approvals, sld_versions, sld_diagrams RESTART IDENTITY CASCADE"))

    wipe()
    yield
    wipe()


@pytest.fixture()
def net(client, auth, clean_network, sld_clean):
    return load_sample_network(client, auth["sysadmin"])


@pytest.fixture()
def gen(client, auth, net):
    """A generated substation SLD (SS01) -> response json."""
    r = client.post(f"{API}/sld/generate", json={"scope": {"type": "substation", "id": "SS01"}}, headers=auth["engineer"])
    assert r.status_code == 201, r.text
    return r.json()
