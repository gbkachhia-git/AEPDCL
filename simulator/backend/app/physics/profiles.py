"""Time-dependent normalised load profiles per consumer category (peak ≈ 1.0).

All functions are vectorised over numpy arrays. Local time defaults to IST (UTC+5:30, no DST).
"""
from __future__ import annotations

import numpy as np

IST_OFFSET_S = 19800

CATEGORIES = ["residential", "commercial", "industrial", "agricultural"]
CAT_INDEX = {c: i for i, c in enumerate(CATEGORIES)}

# coincidence (load-factor at category peak), nominal pf, non-linear (harmonic) share, ZIP exponents
CAT_PARAMS = {
    "residential": dict(cf=0.55, pf=0.97, nonlin=0.15, alpha_p=1.6, alpha_q=2.0),
    "commercial": dict(cf=0.65, pf=0.96, nonlin=0.30, alpha_p=1.2, alpha_q=2.0),
    "industrial": dict(cf=0.75, pf=0.94, nonlin=0.40, alpha_p=0.3, alpha_q=1.5),
    "agricultural": dict(cf=0.70, pf=0.90, nonlin=0.05, alpha_p=0.1, alpha_q=1.0),
}
SHIFTS = ["continuous", "two_shift", "day_shift"]
AGRI_GROUPS = ["day_supply", "night_supply", "split_supply"]


def local_time_fields(epoch_s, tz_offset_s: int = IST_OFFSET_S):
    """epoch seconds (UTC) -> (local hour float, weekday Mon=0, day-of-year, local day number)."""
    e = np.asarray(epoch_s, dtype=np.float64)
    loc = e + tz_offset_s
    days = np.floor(loc / 86400.0)
    h = (loc - days * 86400.0) / 3600.0
    dow = ((days + 3) % 7).astype(np.int64)  # 1970-01-01 was Thursday (Mon=0 -> Thu=3)
    d64 = days.astype(np.int64).astype("datetime64[D]")
    ystart = d64.astype("datetime64[Y]").astype("datetime64[D]")
    doy = (d64 - ystart).astype(np.int64) + 1
    return h, dow, doy, days.astype(np.int64)


def season_index(doy):
    """+1 around end of May (hot, AC load), -1 around end of Nov/Dec (cool)."""
    return np.cos(2.0 * np.pi * (np.asarray(doy, dtype=np.float64) - 150.0) / 365.0)


def _g(h, mu, sigma):
    return np.exp(-0.5 * ((h - mu) / sigma) ** 2)


def _gw(h, mu, sigma):
    """Gaussian with 24 h wrap-around."""
    return np.maximum.reduce([_g(h, mu, sigma), _g(h + 24.0, mu, sigma), _g(h - 24.0, mu, sigma)])


def _sig(x):
    return 1.0 / (1.0 + np.exp(-x))


def residential(h, weekend, s):
    h = np.asarray(h, dtype=np.float64)
    morning = 0.30 * _gw(h, np.where(weekend, 8.6, 7.4), 1.3)
    evening = 0.62 * _gw(h, 20.3, 2.0)
    midday = np.where(weekend, 0.20, 0.10) * _gw(h, 13.5, 2.8)
    base = 0.30 + 0.10 * np.clip(s, 0, 1)  # night AC load in summer
    v = base + morning + evening + midday
    v = v * (1.0 + 0.16 * s)
    return v / 1.10


def commercial(h, weekend, s):
    h = np.asarray(h, dtype=np.float64)
    day = _sig((h - 8.7) / 0.55) * (1.0 - _sig((h - 20.6) / 0.75))
    lunch = 0.06 * _gw(h, 13.5, 0.7)
    v = 0.26 + 0.74 * day - lunch
    v = np.where(weekend, 0.26 + 0.60 * day, v)
    return v * (1.0 + 0.20 * s) / 1.08


def industrial(h, weekend, s, shift_idx):
    h = np.asarray(h, dtype=np.float64)
    cont = 0.90 - 0.12 * _gw(h, 6.0, 0.45) - 0.10 * _gw(h, 14.0, 0.45) - 0.10 * _gw(h, 22.0, 0.45)
    two = 0.36 + 0.60 * _sig((h - 5.8) / 0.35) * (1.0 - _sig((h - 22.0) / 0.35))
    day = 0.30 + 0.72 * _sig((h - 8.0) / 0.35) * (1.0 - _sig((h - 17.6) / 0.35))
    v = np.where(shift_idx == 0, cont, np.where(shift_idx == 1, two, day))
    wk = np.where(shift_idx == 0, 0.90, np.where(shift_idx == 1, 0.80, 0.60))
    v = np.where(weekend, v * wk, v)
    return v * (1.0 + 0.06 * s)


def agri_season(doy):
    """Irrigation intensity by season: rabi (Nov-Feb) high, summer medium, monsoon (Jul-Sep) low."""
    d = np.asarray(doy, dtype=np.float64)
    monsoon = np.exp(-0.5 * ((d - 215.0) / 35.0) ** 2)
    return np.clip(1.0 - 0.65 * monsoon, 0.3, 1.0)


def agricultural(h, weekend, doy, group_idx):
    h = np.asarray(h, dtype=np.float64)

    def window(a, b):
        return _sig((h - a) / 0.25) * (1.0 - _sig((h - b) / 0.25))

    w0 = window(5.5, 12.5)
    w1 = np.maximum(window(19.0, 24.0), window(-1.0, 3.5))  # night window wraps past midnight
    w2 = np.maximum(window(5.5, 9.5), window(19.5, 23.5))
    v = np.where(group_idx == 0, w0, np.where(group_idx == 1, w1, w2))
    return (0.05 + 0.95 * v) * agri_season(doy)


def category_profile(cat: str, h, weekend, s, doy, shift_idx=None, group_idx=None):
    if cat == "residential":
        return residential(h, weekend, s)
    if cat == "commercial":
        return commercial(h, weekend, s)
    if cat == "industrial":
        return industrial(h, weekend, s, 0 if shift_idx is None else shift_idx)
    if cat == "agricultural":
        return agricultural(h, weekend, doy, 0 if group_idx is None else group_idx)
    raise ValueError(cat)


def system_shape(h, weekend, s, doy):
    """Smooth expected aggregate demand shape (used for frequency/ generation-demand imbalance)."""
    return (0.55 * residential(h, weekend, s) + 0.2 * commercial(h, weekend, s)
            + 0.15 * industrial(h, weekend, s, 0) + 0.10 * agricultural(h, weekend, doy, 2))
