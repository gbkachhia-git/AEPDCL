"""Energy registers must be continuous: across history chunks, the history→live boundary, stop/restart gaps and after POST /history/generate.
Regression for the jump found by DASH (a restart/start left time un-integrated: register advanced ~98 kWh where ∫p dt = 378 kWh)."""
from __future__ import annotations

import time

from sqlalchemy import text

from app.db import get_engine
from tests.conftest import tick, val

SCAN = """
WITH d AS (SELECT asset_id, asset_type, ts, p_kw, lag(p_kw) OVER w AS pp, energy_kwh,
           (extract(epoch FROM ts)::bigint % 900 = 0) AND (extract(epoch FROM lag(ts) OVER w)::bigint % 900 = 0) AS al,
           energy_kwh - lag(energy_kwh) OVER w AS de, extract(epoch FROM ts - lag(ts) OVER w) / 3600.0 AS dh
           FROM telemetry_history WHERE asset_type = ANY(:ty) WINDOW w AS (PARTITION BY asset_id ORDER BY ts))
SELECT asset_type, count(*) FILTER (WHERE de IS NOT NULL) n,
       count(*) FILTER (WHERE de < -1e-6) negative,
       -- grid-aligned 15-min interval (history + catch-up rows): Δregister == P·Δt exactly (the register integrates the very value that is published)
       count(*) FILTER (WHERE de IS NOT NULL AND al AND abs(dh - 0.25) < 0.0005 AND abs(de - greatest(p_kw, 0) * dh) > :tol * greatest(p_kw, 1) * dh + 0.5) mismatch,
       -- every other interval (live-persisted rows carry the tick timestamp; first row after a stop/restart; data gaps): Δregister must lie between the bracketing powers × Δt (±6 %)
       count(*) FILTER (WHERE de IS NOT NULL AND NOT (al AND abs(dh - 0.25) < 0.0005) AND dh < 0.3
                        AND (de > 1.06 * greatest(p_kw, pp, 0) * dh + 1 OR de < 0.94 * least(p_kw, pp, 0 + 1e12) * dh - 1)) bracket,
       count(*) FILTER (WHERE de IS NOT NULL AND dh >= 0.3 AND de > greatest(p_kw, pp, 0) * dh * 1.6 + 5) implausible_gap,
       max(abs(de - greatest(p_kw, 0) * dh)) FILTER (WHERE al AND abs(dh - 0.25) < 0.0005) worst
FROM d GROUP BY 1 ORDER BY 1"""


def scan(types, tol=0.005):
    with get_engine().connect() as c:
        return {r[0]: dict(n=r[1], negative=r[2], mismatch=r[3], bracket=r[4], implausible_gap=r[5], worst=r[6]) for r in c.execute(text(SCAN), {"ty": types, "tol": tol})}


def fresh_history(rt, days=1):
    from app.history.generator import generate_history
    rt.stop()
    generate_history(days=days)
    rt.load()


def assert_continuous(res, stage=''):
    for atype in ("feeder", "distribution_transformer", "substation"):
        r = res[atype]
        assert r["n"] > 500, (atype, r)
        assert r["negative"] == 0, f"{atype}: registers decreased {r}"
        assert r["mismatch"] == 0, f"[{stage}] {atype}: register delta != P·dt on a grid-aligned interval {r}"
        assert r["bracket"] == 0, f"{atype}: delta over a non-uniform interval outside the bracketing powers {r}"
        assert r["implausible_gap"] == 0, f"{atype}: implausibly large delta across a data gap {r}"


def test_registers_continuous_history_to_live_and_after_regeneration(rt):
    fresh_history(rt)                                   # == the state right after POST /history/generate
    assert_continuous(scan(["feeder", "distribution_transformer", "substation"]), "after-history")
    with get_engine().connect() as c:
        last_hist = dict(c.execute(text("SELECT asset_id, energy_kwh FROM telemetry_history WHERE asset_type='feeder' AND ts=(SELECT max(ts) FROM telemetry_history)")).all())
        t_last = c.execute(text("SELECT max(ts) FROM telemetry_history")).scalar()
    # the saved/live register starts exactly where history ended
    for f, e in list(last_hist.items())[:10]:
        assert rt.pstate.reg["f_kwh"][rt.grid.fdr_idx[f]] >= e - 1e-6 and rt.pstate.reg["f_kwh"][rt.grid.fdr_idx[f]] <= e + 0.01 * e

    rt.start()                                          # integrates the (≤15 min) gap up to "now", storing aligned rows
    tick(rt, 3)
    assert_continuous(scan(["feeder", "distribution_transformer", "substation"], tol=0.15), "after-live-start")  # live ticks integrate a varying p (small DTs vary most): 15 % (the defect was a ~74 % shortfall)
    # boundary: live register − last stored value ≈ ∫p dt over the elapsed time
    with get_engine().connect() as c:
        row = c.execute(text("SELECT energy_kwh, p_kw, ts FROM telemetry_history WHERE asset_id='FDR-SS01-02' ORDER BY ts DESC LIMIT 1")).one()
    live = rt.latest["FDR-SS01-02"]["values"]["energy_kwh"]
    dh = (rt.sim_time - row[2].timestamp()) / 3600.0
    assert live >= row[0] - 1e-6
    assert abs((live - row[0]) - max(row[1], 0) * dh) <= 0.25 * max(row[1], 1) * dh + 2.0, (live - row[0], row[1], dh)
    rt.stop()

    # a stop/restart gap (47 min of un-simulated time) is integrated, not skipped
    before = rt.pstate.reg["f_kwh"][rt.grid.fdr_idx["FDR-SS01-02"]]
    p_before = rt.latest["FDR-SS01-02"]["values"]["p_kw"]
    gap = 47 * 60 + 13
    rt.catch_up(rt.sim_time + gap)
    gained = rt.pstate.reg["f_kwh"][rt.grid.fdr_idx["FDR-SS01-02"]] - before
    assert 0.3 * p_before * gap / 3600 < gained < 3.0 * p_before * gap / 3600, (gained, p_before)
    # the first row after a stop covers a non-uniform interval: checked by the 'bracket' rule (Δregister between the bracketing powers × Δt)
    assert_continuous(scan(["feeder", "distribution_transformer", "substation"], tol=0.15), "after-stop-gap")
    fresh_history(rt)                                   # leave a clean state (the catch-up above ran ahead of wall time)


def test_meter_registers_monotonic_and_consistent(rt):
    fresh_history(rt)
    rt.start()
    tick(rt, 2, meters=True)
    with get_engine().connect() as c:
        r = c.execute(text("""WITH d AS (SELECT asset_id, max(p_kw) OVER (PARTITION BY asset_id) AS pmax, energy_kwh - lag(energy_kwh) OVER w AS de, extract(epoch FROM ts - lag(ts) OVER w)/3600.0 AS dh
                              FROM telemetry_history WHERE asset_type='smart_meter' WINDOW w AS (PARTITION BY asset_id ORDER BY ts))
                              SELECT count(*) FILTER (WHERE de IS NOT NULL), count(*) FILTER (WHERE de < -1e-6),
                                     count(*) FILTER (WHERE de IS NOT NULL AND dh <= 1.01 AND de > pmax*dh*1.3 + 1) FROM d""")).one()
    assert r[0] > 20000 and r[1] == 0, r
    assert r[2] == 0, "no hourly meter delta above the meter's own peak demand (×1.3)"
    assert val(rt, "MTR-000001", "energy_kwh") > 0
