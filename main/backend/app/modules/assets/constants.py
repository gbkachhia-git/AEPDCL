"""Asset taxonomy and the data-driven connectivity rule matrix."""
from __future__ import annotations

ASSET_TYPES = (
    "substation", "grid_source", "power_transformer", "busbar", "circuit_breaker", "isolator", "feeder",
    "distribution_transformer", "switch", "smart_meter", "consumer", "capacitor_bank", "solar_pv", "wind",
    "bess", "other_der", "lt_feeder",
)
STATUSES = ("in_service", "out_of_service", "standby", "proposed", "existing")
CONNECTION_TYPES = ("feeds", "switch", "tie", "busbar", "lt", "der")
# MSEDCL-style organisation: DISCOM -> Region -> Zone -> Circle -> Division -> Sub-division (-> Substation = asset).
# `org_units.level` is a plain string column (no CHECK/enum) so adding a level needs no schema migration.
ORG_LEVELS = ("discom", "region", "zone", "circle", "division", "subdivision")
ORG_LEVEL_LABELS = {"discom": "DISCOM", "region": "Region", "zone": "Zone", "circle": "Circle", "division": "Division",
                    "subdivision": "Sub-division"}
ORG_LEVEL_RANK = {lv: i for i, lv in enumerate(ORG_LEVELS)}

SWITCH_TYPES = frozenset({"circuit_breaker", "isolator", "switch"})
DER_TYPES = frozenset({"solar_pv", "wind", "bess", "other_der"})
LT_TYPES = frozenset({"smart_meter", "lt_feeder", "consumer"})
TRANSFORMER_TYPES = frozenset({"power_transformer", "distribution_transformer"})
# roots that count as an energised source when walking upstream
SOURCE_TYPES = frozenset({"grid_source", "substation", "busbar", "power_transformer"})
# containment ordering inside a parent (tree display)
TYPE_RANK = {t: i for i, t in enumerate((
    "grid_source", "power_transformer", "busbar", "circuit_breaker", "isolator", "capacitor_bank", "feeder",
    "switch", "distribution_transformer", "lt_feeder", "smart_meter", "consumer", "solar_pv", "wind", "bess",
    "other_der", "substation",
))}

# Rule matrix: (allowed from-types, allowed to-types, allowed connection types)
_RULES: list[tuple[set[str], set[str], set[str]]] = [
    ({"grid_source"}, {"busbar", "power_transformer", "circuit_breaker", "isolator"}, {"feeds"}),
    ({"busbar"}, {"power_transformer", "circuit_breaker", "isolator", "feeder", "capacitor_bank", "switch", "busbar"}, {"feeds", "busbar"}),
    ({"power_transformer"}, {"busbar", "circuit_breaker", "isolator", "feeder"}, {"feeds"}),
    ({"circuit_breaker", "isolator"}, {"feeder", "busbar", "power_transformer", "isolator", "circuit_breaker", "capacitor_bank"}, {"feeds", "switch"}),
    ({"feeder"}, {"distribution_transformer", "switch", "circuit_breaker", "isolator", "solar_pv", "wind", "bess",
                  "other_der", "capacitor_bank", "smart_meter"}, {"feeds", "switch", "der"}),
    ({"switch"}, {"feeder", "distribution_transformer", "switch", "solar_pv", "wind", "bess", "other_der",
                  "smart_meter", "circuit_breaker", "isolator"}, {"feeds", "switch", "tie", "der"}),
    ({"distribution_transformer"}, {"smart_meter", "consumer", "lt_feeder", "solar_pv", "wind", "bess", "other_der",
                                    "switch", "circuit_breaker"}, {"feeds", "lt", "der"}),
    ({"lt_feeder"}, {"smart_meter", "consumer", "solar_pv", "other_der"}, {"lt", "der"}),
    ({"smart_meter"}, {"consumer"}, {"lt"}),
    ({"solar_pv", "wind", "bess", "other_der"}, {"busbar", "feeder", "distribution_transformer", "switch",
                                                  "circuit_breaker", "lt_feeder", "power_transformer"}, {"der"}),
    ({"feeder", "switch", "circuit_breaker", "distribution_transformer"},
     {"feeder", "switch", "circuit_breaker", "distribution_transformer"}, {"tie"}),
]

ALLOWED_CONNECTIONS: dict[tuple[str, str], set[str]] = {}
for _froms, _tos, _ctypes in _RULES:
    for _f in _froms:
        for _t in _tos:
            ALLOWED_CONNECTIONS.setdefault((_f, _t), set()).update(_ctypes)

# `feeds` edges into these types may have several parents (parallel transformers on one bus)
MULTI_PARENT_EXEMPT = frozenset({"busbar"})
VOLTAGE_TOLERANCE = 0.02
