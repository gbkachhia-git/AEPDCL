"""Ground-truth helpers shared by the COPILOT tests (derived from the dashboard fixture arrays, never from the service under test)."""
from __future__ import annotations

TRANSFORMERS = ("distribution_transformer", "power_transformer")


def truth(net) -> dict[str, dict]:
    """Fixture ground truth per transformer: loading %, v_pu, supply_ok (latest reading after the engineered overrides)."""
    out = {}
    for aid, df in net.S.items():
        typ = next(t for a_, t, *_ in net.adef if a_ == aid)
        if typ not in TRANSFORMERS:
            continue
        ov = net.over.get(aid, {})
        last = df.iloc[-1]
        out[aid] = {"type": typ, "loading": ov.get("loading_pct", float(last.loading) if "loading" in df else None), "v_pu": ov.get("v_pu", float(last.v)),
                    "supply_ok": ov.get("supply_ok", True)}
    return out


def expected_above(net, thr: float) -> list[str]:
    t = truth(net)
    return sorted([a for a, x in t.items() if x["loading"] is not None and x["loading"] > thr and x["supply_ok"] is not False and x["v_pu"] >= 0.2], key=lambda a: -t[a]["loading"])


def zone_of(net, aid: str) -> str:
    org = next(o for a_, t, n, o, *_ in net.adef if a_ == aid)
    return "Zone 1" if org == "Z1S" else "Zone 2"


def card(msg: dict, ctype: str, nth: int = 0):
    cs = [c for c in msg["cards"] if c["type"] == ctype]
    return cs[nth] if len(cs) > nth else None


def table_ids(msg: dict, key: str) -> list:
    t = card(msg, "table")
    return [r[key] for r in t["rows"]] if t else []
