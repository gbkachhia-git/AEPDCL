import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

import pytest  # noqa: E402

from app.engines.limits import (  # noqa: E402
    Limits, classify_frequency, classify_loading, classify_pf, classify_temperature, classify_voltage, colour_for,
    loading_colour, voltage_colour, voltage_direction, worst,
)


@pytest.mark.parametrize("v,exp", [
    (1.00, "normal"), (0.95, "normal"), (1.05, "normal"), (0.949, "warning"), (0.90, "warning"), (1.051, "warning"),
    (1.10, "warning"), (0.899, "critical"), (1.101, "critical"), (None, "unknown"), (float("nan"), "unknown"),
])
def test_voltage_bands_default(v, exp):
    assert classify_voltage(v) == exp


@pytest.mark.parametrize("x,exp", [
    (0, "normal"), (79.99, "normal"), (80, "warning"), (89.99, "warning"), (90, "high"), (100, "high"),
    (100.01, "critical"), (150, "critical"), (None, "unknown"),
])
def test_loading_bands_default(x, exp):
    assert classify_loading(x) == exp


def test_thresholds_are_configurable_and_from_settings():
    lim = Limits.from_settings({
        "threshold.voltage.normal_low": 0.97, "threshold.voltage.normal_high": 1.03,
        "threshold.loading.normal_max": 70, "threshold.loading.warning_max": 85, "threshold.loading.high_max": 95,
    })
    assert classify_voltage(0.96, lim) == "warning"
    assert classify_voltage(0.96) == "normal"  # defaults untouched
    assert classify_loading(75, lim) == "warning"
    assert classify_loading(96, lim) == "critical"
    assert classify_loading(75) == "normal"


def test_other_classifiers_and_direction_and_colours():
    assert classify_frequency(50.0) == "normal"
    assert classify_frequency(49.4) == "warning"
    assert classify_frequency(48.9) == "critical"
    assert classify_frequency(51.2) == "critical"
    assert classify_pf(0.95) == "normal" and classify_pf(0.85) == "warning" and classify_pf(0.7) == "critical"
    assert classify_temperature(70) == "normal" and classify_temperature(88) == "warning" and classify_temperature(96) == "critical"
    assert voltage_direction(0.93) == "low" and voltage_direction(1.07) == "high" and voltage_direction(1.0) == "ok"
    assert worst("normal", "high", "warning") == "high"
    assert worst("critical", "no_comm") == "no_comm"
    assert loading_colour(50) == "#2e9e5b" and loading_colour(95) == "#f08a24" and loading_colour(110) == "#d64545"
    assert voltage_colour(0.92) == "#e6c229"
    assert colour_for("no_comm") == "#8b95a1" and colour_for("de_energized") == "#4b5563"
