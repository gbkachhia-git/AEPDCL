"""Fast conversion of physics result blocks into CSV text for PostgreSQL COPY into telemetry_history.

* One COPY per asset type with ONLY that type's columns (others stay NULL) -> much less text to build and parse.
* Rows are emitted ASSET-MAJOR (all timestamps of asset 1, then asset 2 …) so inserts into the (asset_id, ts) primary key are sequential.
"""
from __future__ import annotations

import numpy as np

from ..envelopes import type_ids
from ..models import BOOL_COLS, VALUE_COLS

NULL = "\\N"
_DEC = {"v_pu": 4, "pf": 4, "v_ll_kv": 4, "v_hv_kv": 4, "freq_hz": 4, "v_min_pu": 4, "v_end_kv": 4, "tap_pos": 0, "soc_pct": 3}
TYPES_ALL = ["substation", "power_transformer", "feeder", "distribution_transformer", "solar_pv", "bess", "smart_meter"]


def copy_sql(cols: list[str]) -> str:
    return f"COPY telemetry_history ({', '.join(cols)}) FROM STDIN WITH (FORMAT csv, NULL '\\N')"


def _fmt_col(name: str, arr: np.ndarray) -> list[str]:
    """(T,N) array -> asset-major list of strings; NaN/inf -> NULL."""
    a = np.asarray(arr, dtype=float).T.ravel()
    r = np.round(a, _DEC.get(name, 3))
    out = list(map(repr, r.tolist()))
    bad = ~np.isfinite(r)
    if bad.any():
        out = [NULL if b else s for s, b in zip(out, bad.tolist())]
    return out


def block_csv(ids: list[str], atype: str, blk: dict[str, np.ndarray], ts_str: np.ndarray,
              keep: np.ndarray | None = None) -> tuple[str, int, list[str]]:
    """(csv text, row count, column names) for one asset type, asset-major. `keep` = optional (T,N) boolean mask of rows to write."""
    if not blk:
        return "", 0, []
    T, N = len(ts_str), len(ids)
    if T == 0 or N == 0:
        return "", 0, []
    n = T * N
    names = ["asset_id", "ts", "asset_type", "quality"]
    cols: list[list[str]] = [np.repeat(np.array(ids, dtype=object), T).tolist(), np.tile(ts_str, N).tolist(), [atype] * n, ["good"] * n]
    for c in VALUE_COLS:
        if c in blk:
            names.append(c)
            cols.append(_fmt_col(c, blk[c][:T]))
    for c in BOOL_COLS:
        if c == "comm_ok":
            names.append(c)
            cols.append(["t"] * n)
        elif c in blk:
            names.append(c)
            cols.append(np.where(np.asarray(blk[c][:T]).T.ravel(), "t", "f").tolist())
    lines = [",".join(r) for r in zip(*cols)]
    if keep is not None:
        k = np.asarray(keep)[:T].T.ravel().tolist()
        lines = [ln for ln, kk in zip(lines, k) if kk]
    return (("\n".join(lines) + "\n") if lines else ""), len(lines), names


def copy_blocks(g, res, ts_str_ht: np.ndarray, ts_str_meter: np.ndarray | None, types: list[str] | None = None,
                keep: dict[str, np.ndarray] | None = None) -> list[tuple[str, str, int]]:
    """List of (copy_sql, csv_text, rows) — one per asset type present in `res`."""
    ids = type_ids(g)
    out = []
    for atype in (types or TYPES_ALL):
        blk = res.blocks.get(atype)
        if not blk:
            continue
        ts = ts_str_meter if atype == "smart_meter" else ts_str_ht
        if ts is None or len(ts) == 0:
            continue
        txt, k, names = block_csv(ids[atype], atype, blk, ts, (keep or {}).get(atype))
        if k:
            out.append((copy_sql(names), txt, k))
    return out


def copy_into(raw_conn, blocks: list[tuple[str, str, int]]) -> int:
    """Execute the COPYs on a raw psycopg connection (caller commits)."""
    total = 0
    with raw_conn.cursor() as cur:
        for sql, txt, k in blocks:
            with cur.copy(sql) as cp:
                cp.write(txt)
            total += k
    return total
