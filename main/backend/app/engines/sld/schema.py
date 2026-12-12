"""Single-line-diagram JSON schema (React Flow compatible).

A diagram is ``{schema_version, id, name, nodes[], edges[], meta{}}``.
Nodes follow the React Flow node shape (``id, type, position{x,y}, width, height, data{...}``) and edges the
React Flow edge shape (``id, source, target, sourceHandle, targetHandle, type, data{...}``); unknown extra fields
sent by the UI (``selected``, ``dragging``, ``measured`` ...) are preserved.  ``rotation`` (degrees) is a first-class
node field so asymmetric equipment (transformers) can be rotated.

Handles ("ports") are fixed per node type (see ``PORTS``); the UI must use exactly these handle ids.
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "1.0"

NODE_TYPES = [
    "grid_source", "busbar", "power_transformer", "circuit_breaker", "isolator", "switch", "feeder",
    "distribution_transformer", "capacitor_bank", "generator", "solar_pv", "battery", "load", "meter",
]
NodeType = Literal[
    "grid_source", "busbar", "power_transformer", "circuit_breaker", "isolator", "switch", "feeder",
    "distribution_transformer", "capacitor_bank", "generator", "solar_pv", "battery", "load", "meter",
]

# Types that switch (series devices that can open/close)
SWITCHING_TYPES = ("circuit_breaker", "isolator", "switch")
SOURCE_TYPES = ("grid_source", "generator", "solar_pv", "battery")
TRANSFORMER_TYPES = ("power_transformer", "distribution_transformer")

# Port specification: handle id -> {side, role, max_connections (None = unlimited), voltage_attr}
PORTS: dict[str, dict[str, dict[str, Any]]] = {
    "grid_source": {"out": {"side": "bottom", "role": "out", "max": None, "v": "voltage_kv"}},
    "busbar": {"top": {"side": "top", "role": "bus", "max": None, "v": "voltage_kv"},
               "bottom": {"side": "bottom", "role": "bus", "max": None, "v": "voltage_kv"}},
    "power_transformer": {"hv": {"side": "top", "role": "hv", "max": 1, "v": "hv_kv"},
                          "lv": {"side": "bottom", "role": "lv", "max": 1, "v": "lv_kv"}},
    "distribution_transformer": {"hv": {"side": "top", "role": "hv", "max": 1, "v": "hv_kv"},
                                 "lv": {"side": "bottom", "role": "lv", "max": 1, "v": "lv_kv"}},
    "circuit_breaker": {"a": {"side": "top", "role": "a", "max": 1, "v": "voltage_kv"}, "b": {"side": "bottom", "role": "b", "max": 1, "v": "voltage_kv"}},
    "isolator": {"a": {"side": "top", "role": "a", "max": 1, "v": "voltage_kv"}, "b": {"side": "bottom", "role": "b", "max": 1, "v": "voltage_kv"}},
    "switch": {"a": {"side": "top", "role": "a", "max": 1, "v": "voltage_kv"}, "b": {"side": "bottom", "role": "b", "max": 1, "v": "voltage_kv"}},
    "feeder": {"in": {"side": "top", "role": "in", "max": 1, "v": "voltage_kv"}, "out": {"side": "bottom", "role": "out", "max": None, "v": "voltage_kv"}},
    "capacitor_bank": {"conn": {"side": "top", "role": "tap", "max": 1, "v": "voltage_kv"}},
    "generator": {"conn": {"side": "top", "role": "gen", "max": 1, "v": "voltage_kv"}},
    "solar_pv": {"conn": {"side": "top", "role": "gen", "max": 1, "v": "voltage_kv"}},
    "battery": {"conn": {"side": "top", "role": "gen", "max": 1, "v": "voltage_kv"}},
    "load": {"conn": {"side": "top", "role": "load", "max": 1, "v": "voltage_kv"}},
    "meter": {"conn": {"side": "top", "role": "tap", "max": 1, "v": "voltage_kv"}},
}

# Handle used when drawing parent -> child (downstream) / child <- parent (upstream) in generated layouts
DOWN_PORT = {"grid_source": "out", "busbar": "bottom", "power_transformer": "lv", "distribution_transformer": "lv", "circuit_breaker": "b",
             "isolator": "b", "switch": "b", "feeder": "out"}
UP_PORT = {"busbar": "top", "power_transformer": "hv", "distribution_transformer": "hv", "circuit_breaker": "a", "isolator": "a", "switch": "a",
           "feeder": "in", "capacitor_bank": "conn", "generator": "conn", "solar_pv": "conn", "battery": "conn", "load": "conn", "meter": "conn"}

DEFAULT_SIZE = {
    "grid_source": (70, 60), "busbar": (200, 14), "power_transformer": (60, 80), "circuit_breaker": (40, 40), "isolator": (40, 40),
    "switch": (40, 40), "feeder": (120, 36), "distribution_transformer": (60, 80), "capacitor_bank": (50, 60), "generator": (60, 60),
    "solar_pv": (60, 60), "battery": (60, 60), "load": (70, 50), "meter": (40, 40),
}

_CFG = ConfigDict(populate_by_name=True, extra="allow")


class XY(BaseModel):
    model_config = _CFG
    x: float = 0.0
    y: float = 0.0


class SldNodeData(BaseModel):
    model_config = _CFG
    label: str = ""
    asset_id: Optional[str] = None
    voltage_kv: Optional[float] = None          # nominal voltage (not used for transformers)
    hv_kv: Optional[float] = None               # transformers
    lv_kv: Optional[float] = None
    rating: Optional[float] = None
    rating_unit: Optional[str] = None           # kVA | MVA | A | kW
    state: Optional[Literal["open", "closed"]] = None   # switching devices
    status: Optional[str] = None                # in_service | out_of_service | proposed ...
    normally_open: bool = False
    stub: bool = False                          # placeholder for an element outside the diagram scope
    change_status: Optional[Literal["existing", "new", "modified", "removed", "proposed"]] = None


class SldNode(BaseModel):
    model_config = _CFG
    id: str
    type: NodeType
    position: XY = Field(default_factory=XY)
    width: Optional[float] = None
    height: Optional[float] = None
    rotation: float = 0.0
    data: SldNodeData = Field(default_factory=SldNodeData)


class SldEdgeData(BaseModel):
    model_config = _CFG
    connection_type: str = "line"               # line | feeds | tie | switch | busbar | lt | der
    voltage_kv: Optional[float] = None
    asset_id: Optional[str] = None
    normally_open: bool = False
    conductor_type: Optional[str] = None
    length_km: Optional[float] = None
    change_status: Optional[Literal["existing", "new", "modified", "removed", "proposed"]] = None


class SldEdge(BaseModel):
    model_config = _CFG
    id: str
    source: str
    target: str
    source_handle: Optional[str] = Field(default=None, alias="sourceHandle")
    target_handle: Optional[str] = Field(default=None, alias="targetHandle")
    type: str = "smoothstep"
    animated: bool = False
    data: SldEdgeData = Field(default_factory=SldEdgeData)


class SldDiagram(BaseModel):
    model_config = _CFG
    schema_version: str = SCHEMA_VERSION
    id: str = "sld-new"
    name: str = "Untitled SLD"
    nodes: list[SldNode] = Field(default_factory=list)
    edges: list[SldEdge] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)

    def node_map(self) -> dict[str, SldNode]:
        return {n.id: n for n in self.nodes}

    def to_json(self) -> dict:
        """JSON-serialisable dict using the React Flow field names (sourceHandle/targetHandle)."""
        return self.model_dump(mode="json", by_alias=True, exclude_none=False)

    @classmethod
    def from_json(cls, d: dict) -> "SldDiagram":
        return cls.model_validate(d)


def diagram_json_schema() -> dict:
    """JSON Schema of the diagram document (what the editor saves / the API accepts)."""
    s = SldDiagram.model_json_schema(by_alias=True)
    s["x-ports"] = {t: {h: {k: v for k, v in spec.items()} for h, spec in ports.items()} for t, ports in PORTS.items()}
    s["x-node-types"] = NODE_TYPES
    return s


def node_voltage(node: SldNode, handle: str) -> Optional[float]:
    spec = PORTS.get(node.type, {}).get(handle)
    if not spec:
        return None
    return getattr(node.data, spec["v"], None)
