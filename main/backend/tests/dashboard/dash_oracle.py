"""Independent oracles shared by the dashboard tests (pure pandas/numpy — they never call service code)."""
from __future__ import annotations

import pandas as pd

TH = dict(v_nl=0.95, v_nh=1.05, v_wl=0.90, v_wh=1.10, l_norm=80.0, l_warn=90.0, l_high=100.0)
KPI = lambda d, k: d["kpis"][k]  # noqa: E731


def live_df(net) -> pd.DataFrame:
    """Expected latest state of every reporting asset (what was written to telemetry_latest) + the fixture's staleness definition."""
    df = pd.DataFrame(net.latest_rows)
    df["stale"] = df.asset_id.eq("MTR-005")
    meta = pd.DataFrame([{"asset_id": a, "org": org, "feeder": fdr, "sub": sub, "rated": kva} for a, t, n, org, sub, fdr, p, kv, kva, ar in net.adef])
    return df.merge(meta, on="asset_id", how="left")


def window(net) -> tuple[str, str, pd.Timestamp, pd.Timestamp]:
    """Hour-aligned custom window [from, to] inside the data (both coincide with samples of every series)."""
    h = net.hours
    f, t = h[1], h[-1]
    return f.isoformat().replace("+00:00", "Z"), t.isoformat().replace("+00:00", "Z"), pd.Timestamp(f), pd.Timestamp(t)


def reg_at(df: pd.DataFrame, t: pd.Timestamp, col: str = "reg") -> float:
    return float(df.loc[df.ts == t.to_pydatetime(), col].iloc[0])


def vee_energy(df: pd.DataFrame, f: pd.Timestamp, t: pd.Timestamp, hours_per_step: float) -> tuple[float, int, int]:
    """Oracle of the documented rule: per interval take the register increment if plausible else the trapezoid integral of power."""
    d = df[(df.ts >= f.to_pydatetime()) & (df.ts <= t.to_pydatetime())].reset_index(drop=True)
    tot, n, est = 0.0, 0, 0
    for i in range(1, len(d)):
        de = d.reg[i] - d.reg[i - 1]
        dp = (d.p[i] + d.p[i - 1]) / 2 * hours_per_step
        ok = de >= 0 and (abs(dp) < 1 or 0.6 * abs(dp) <= de <= 1.6 * abs(dp))
        tot += de if ok else dp
        n += 1
        est += 0 if ok else 1
    return tot, n, est
