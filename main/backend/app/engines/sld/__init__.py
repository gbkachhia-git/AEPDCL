"""Single-line-diagram engine: schema, grid-rule validation, auto-layout, version diff, topology change extraction."""
from .diff import diff_versions, topology_changes  # noqa: F401
from .layout import ASSET_TO_SLD, LayoutOptions, autolayout  # noqa: F401
from .rules import (  # noqa: F401
    ALLOWED_CONNECTIONS,
    ConnectionCheck,
    Issue,
    ValidationReport,
    check_connection,
    check_operation,
    types_may_connect,
    validate,
    voltage_compatible,
)
from .schema import (  # noqa: F401
    DOWN_PORT,
    NODE_TYPES,
    PORTS,
    SCHEMA_VERSION,
    UP_PORT,
    SldDiagram,
    SldEdge,
    SldEdgeData,
    SldNode,
    SldNodeData,
    diagram_json_schema,
)

__all__ = [
    "ALLOWED_CONNECTIONS", "ASSET_TO_SLD", "ConnectionCheck", "DOWN_PORT", "Issue", "LayoutOptions", "NODE_TYPES", "PORTS", "SCHEMA_VERSION",
    "SldDiagram", "SldEdge", "SldEdgeData", "SldNode", "SldNodeData", "UP_PORT", "ValidationReport", "autolayout", "check_connection",
    "check_operation", "diagram_json_schema", "diff_versions", "topology_changes", "types_may_connect", "validate", "voltage_compatible",
]
