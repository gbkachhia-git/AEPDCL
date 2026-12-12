"""Planning helpers: Equivalent Load (RFP What-If: 'fictitious load balancing energy losses against load growth and discount rate')."""
from __future__ import annotations

import math
from typing import Any, Dict, List

from ..network_model import NetworkModel
from .modifications import WhatIfOutcome, apply_modifications


def equivalent_load_factor(growth_rate: float, discount_rate: float, years: int) -> float:
    """
    Multiplier k such that a CONSTANT load k*L0 has the same present value of I^2R losses over ``years`` as a load
    growing at ``growth_rate`` per year, discounted at ``discount_rate``  (losses ~ load^2):

        k^2 * sum_{t=1..N} v^t  =  sum_{t=1..N} (1+g)^(2(t-1)) v^t ,   v = 1/(1+d)
    """
    if years < 1:
        raise ValueError("years must be >= 1")
    if discount_rate <= -1.0:
        raise ValueError("discount_rate must be > -100 %")
    v = 1.0 / (1.0 + discount_rate)
    num = sum(((1.0 + growth_rate) ** (2 * (t - 1))) * (v ** t) for t in range(1, years + 1))
    den = sum(v ** t for t in range(1, years + 1))
    return math.sqrt(num / den)


def apply_equivalent_load(model: NetworkModel, growth_rate: float, discount_rate: float, years: int) -> Dict[str, Any]:
    """Return the scenario model with every load scaled to its equivalent load, plus the factor used."""
    k = equivalent_load_factor(growth_rate, discount_rate, years)
    out: WhatIfOutcome = apply_modifications(model, [{"op": "scale_load", "target": "all", "factor": k}])
    return {"factor": k, "model": out.model, "diff": out.diff,
            "assumptions": {"growth_rate": growth_rate, "discount_rate": discount_rate, "years": years}}


def load_growth_trajectory(growth_rate: float, years: int) -> List[float]:
    """Load multipliers for years 0..years at compound growth (used to chain what-if load flows year by year)."""
    return [(1.0 + growth_rate) ** y for y in range(years + 1)]
