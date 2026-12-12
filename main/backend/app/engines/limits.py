"""
Configurable operating limits and classification (voltage, loading, frequency, power factor, temperature).

Defaults follow docs/05_MAIN_API_CONVENTIONS.md section 5 (DB `app_settings` keys ``threshold.*``).
Every classifier takes an optional ``Limits`` so callers can pass the live, admin-edited thresholds.

Levels (ordered):  normal < warning < high < critical     ("high" only exists for loading)
Special statuses:  no_comm (grey), de_energized (dark grey), unknown
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Mapping, Optional

LEVELS = ("normal", "warning", "high", "critical")
_RANK = {"unknown": -1, "normal": 0, "warning": 1, "high": 2, "critical": 3, "no_comm": 4, "de_energized": 5}

COLOURS: Dict[str, str] = {
    "normal": "#2e9e5b",       # green
    "warning": "#e6c229",      # yellow
    "high": "#f08a24",         # orange
    "critical": "#d64545",     # red / overloaded
    "no_comm": "#8b95a1",      # grey
    "de_energized": "#4b5563",  # dark grey (dashed in UIs)
    "unknown": "#8b95a1",
}


@dataclass
class Limits:
    # voltage [pu]
    voltage_normal_low: float = 0.95
    voltage_normal_high: float = 1.05
    voltage_warning_low: float = 0.90
    voltage_warning_high: float = 1.10
    # loading [%]
    loading_normal_max: float = 80.0
    loading_warning_max: float = 90.0
    loading_high_max: float = 100.0
    # frequency [Hz]
    frequency_low: float = 49.5
    frequency_high: float = 50.5
    frequency_critical_low: float = 49.0
    frequency_critical_high: float = 51.0
    # power factor
    pf_min: float = 0.90
    pf_critical: float = 0.80
    # temperature [deg C]
    temp_warn_c: float = 85.0
    temp_critical_c: float = 95.0
    # communications
    stale_after_s: float = 120.0
    colours: Dict[str, str] = field(default_factory=lambda: dict(COLOURS))

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_settings(cls, settings: Mapping[str, Any]) -> "Limits":
        """Build from a flat ``app_settings`` mapping, e.g. ``{"threshold.voltage.normal_low": 0.95, ...}``."""
        m = {
            "threshold.voltage.normal_low": "voltage_normal_low",
            "threshold.voltage.normal_high": "voltage_normal_high",
            "threshold.voltage.warning_low": "voltage_warning_low",
            "threshold.voltage.warning_high": "voltage_warning_high",
            "threshold.loading.normal_max": "loading_normal_max",
            "threshold.loading.warning_max": "loading_warning_max",
            "threshold.loading.high_max": "loading_high_max",
            "threshold.frequency.low": "frequency_low",
            "threshold.frequency.high": "frequency_high",
            "threshold.frequency.critical_low": "frequency_critical_low",
            "threshold.frequency.critical_high": "frequency_critical_high",
            "threshold.pf.min": "pf_min",
            "threshold.temp.dt_warn_c": "temp_warn_c",
            "threshold.temp.dt_critical_c": "temp_critical_c",
            "telemetry.stale_after_s": "stale_after_s",
        }
        kw: Dict[str, Any] = {}
        for k, attr in m.items():
            if k in settings and settings[k] is not None:
                v = settings[k]
                if isinstance(v, Mapping) and "value" in v:  # tolerate {"value": x}
                    v = v["value"]
                kw[attr] = float(v)
        return cls(**kw)


DEFAULT_LIMITS = Limits()


def _isnum(x: Optional[float]) -> bool:
    return x is not None and not (isinstance(x, float) and math.isnan(x))


def classify_voltage(vm_pu: Optional[float], limits: Optional[Limits] = None) -> str:
    """normal: [nl, nh] · warning: [wl, nl) or (nh, wh] · critical: outside [wl, wh]."""
    lim = limits or DEFAULT_LIMITS
    if not _isnum(vm_pu):
        return "unknown"
    v = float(vm_pu)
    if lim.voltage_normal_low <= v <= lim.voltage_normal_high:
        return "normal"
    if lim.voltage_warning_low <= v <= lim.voltage_warning_high:
        return "warning"
    return "critical"


def voltage_direction(vm_pu: Optional[float], limits: Optional[Limits] = None) -> str:
    """'low' | 'high' | 'ok' relative to the normal band (for under/over-voltage alert typing)."""
    lim = limits or DEFAULT_LIMITS
    if not _isnum(vm_pu):
        return "ok"
    if vm_pu < lim.voltage_normal_low:
        return "low"
    if vm_pu > lim.voltage_normal_high:
        return "high"
    return "ok"


def classify_loading(loading_pct: Optional[float], limits: Optional[Limits] = None) -> str:
    """<80 normal · 80-90 warning · 90-100 high (orange) · >100 critical (overloaded)."""
    lim = limits or DEFAULT_LIMITS
    if not _isnum(loading_pct):
        return "unknown"
    x = float(loading_pct)
    if x < lim.loading_normal_max:
        return "normal"
    if x < lim.loading_warning_max:
        return "warning"
    if x <= lim.loading_high_max:
        return "high"
    return "critical"


def classify_frequency(freq_hz: Optional[float], limits: Optional[Limits] = None) -> str:
    lim = limits or DEFAULT_LIMITS
    if not _isnum(freq_hz):
        return "unknown"
    f = float(freq_hz)
    if f < lim.frequency_critical_low or f > lim.frequency_critical_high:
        return "critical"
    if f < lim.frequency_low or f > lim.frequency_high:
        return "warning"
    return "normal"


def classify_pf(pf: Optional[float], limits: Optional[Limits] = None) -> str:
    lim = limits or DEFAULT_LIMITS
    if not _isnum(pf):
        return "unknown"
    p = abs(float(pf))
    if p < lim.pf_critical:
        return "critical"
    if p < lim.pf_min:
        return "warning"
    return "normal"


def classify_temperature(temp_c: Optional[float], limits: Optional[Limits] = None) -> str:
    lim = limits or DEFAULT_LIMITS
    if not _isnum(temp_c):
        return "unknown"
    t = float(temp_c)
    if t >= lim.temp_critical_c:
        return "critical"
    if t >= lim.temp_warn_c:
        return "warning"
    return "normal"


def worst(*levels: str) -> str:
    """Return the most severe of several levels (no_comm / de_energized dominate)."""
    return max(levels, key=lambda l: _RANK.get(l, -1)) if levels else "unknown"


def colour_for(level: str, limits: Optional[Limits] = None) -> str:
    lim = limits or DEFAULT_LIMITS
    return lim.colours.get(level, lim.colours["unknown"])


def loading_colour(loading_pct: Optional[float], limits: Optional[Limits] = None) -> str:
    return colour_for(classify_loading(loading_pct, limits), limits)


def voltage_colour(vm_pu: Optional[float], limits: Optional[Limits] = None) -> str:
    return colour_for(classify_voltage(vm_pu, limits), limits)
