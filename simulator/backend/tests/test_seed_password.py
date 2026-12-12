"""Regression: the simulator portal's seeded users must not be stuck with the public default password on a server.
SIM_SEED_PASSWORD overrides it (generate-env.sh creates a random one); without it the documented local-demo default stays."""
from __future__ import annotations

from app import models as m
from app.security import seed_security, verify_password


class _Result:
    def scalar_one_or_none(self):
        return None            # "no such user / api key yet" -> seed everything


class _FakeDb:
    def __init__(self):
        self.added = []

    def execute(self, *_a, **_k):
        return _Result()

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        pass


def _users(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("SIM_SEED_PASSWORD", raising=False)
    else:
        monkeypatch.setenv("SIM_SEED_PASSWORD", value)
    db = _FakeDb()
    seed_security(db)
    return [o for o in db.added if isinstance(o, m.User)]


def test_seed_password_from_environment(monkeypatch):
    users = _users(monkeypatch, "Unique-Server-Pass-42")
    assert {u.username for u in users} == {"simadmin", "simoperator", "simviewer"}
    assert all(verify_password("Unique-Server-Pass-42", u.password_hash) for u in users)
    assert not any(verify_password("Sim@12345", u.password_hash) for u in users), "the public default must not work when an override is set"


def test_default_password_unchanged_for_local_demo(monkeypatch):
    users = _users(monkeypatch, None)
    assert all(verify_password("Sim@12345", u.password_hash) for u in users)


def test_empty_override_falls_back_to_default(monkeypatch):
    users = _users(monkeypatch, "")
    assert all(verify_password("Sim@12345", u.password_hash) for u in users)
