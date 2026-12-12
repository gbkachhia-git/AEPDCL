"""Permission catalogue and seeded role matrix (docs/05 §2). Roles are editable in the DB afterwards."""
from __future__ import annotations

ALL_PERMISSIONS: list[tuple[str, str]] = [
    ("dashboard:read", "View executive dashboard"),
    ("gis:read", "View GIS map"),
    ("assets:read", "View assets and hierarchy"),
    ("assets:write", "Create/modify assets"),
    ("assets:delete", "Delete assets"),
    ("assets:connectivity", "Manage asset connectivity"),
    ("sld:read", "View single-line diagrams"),
    ("sld:edit", "Create/edit single-line diagrams"),
    ("sld:approve", "Approve SLD changes into the network topology"),
    ("loadflow:read", "View load-flow results"),
    ("loadflow:run", "Run load-flow analysis"),
    ("whatif:run", "Run what-if studies"),
    ("telemetry:read", "View telemetry / RMS data"),
    ("alerts:read", "View alerts and events"),
    ("alerts:ack", "Acknowledge alerts"),
    ("alerts:assign", "Assign alerts"),
    ("alerts:resolve", "Resolve alerts"),
    ("alerts:configure", "Configure alert rules"),
    ("outages:read", "View outages"),
    ("outages:manage", "Manage outages"),
    ("integration:read", "View integration hub"),
    ("integration:manage", "Manage integrations / ingestion"),
    ("integration:publish", "Publish outbound messages"),
    ("ai:copilot", "Use AI Copilot"),
    ("ai:nlq", "Use natural-language database querying"),
    ("ai:agents:read", "View agents and runs"),
    ("ai:agents:run", "Run agents"),
    ("ai:agents:manage", "Create/configure agents"),
    ("ai:approve", "Approve AI proposals / operational actions"),
    ("ops:switch", "Perform switching operations"),
    ("reports:read", "View reports"),
    ("reports:generate", "Generate reports"),
    ("knowledge:read", "View knowledge base"),
    ("knowledge:manage", "Manage knowledge base"),
    ("admin:users", "Manage users"),
    ("admin:roles", "Manage roles and permissions"),
    ("admin:config", "Manage platform configuration"),
    ("audit:read", "View audit trail"),
]
PERM_NAMES = [p for p, _ in ALL_PERMISSIONS]

_OPERATOR = [
    "dashboard:read", "gis:read", "assets:read", "sld:read", "loadflow:read", "telemetry:read",
    "alerts:read", "alerts:ack", "alerts:assign", "alerts:resolve", "outages:read", "outages:manage",
    "integration:read", "ai:copilot", "ai:nlq", "ai:agents:read", "ai:agents:run", "ai:approve",
    "ops:switch", "reports:read", "reports:generate", "knowledge:read",
]

ROLE_DESCRIPTIONS: dict[str, str] = {
    "system_admin": "System Administrator — full access",
    "discom_admin": "DISCOM Administrator — all except role/permission administration",
    "control_room_operator": "Control Room Operator",
    "electrical_engineer": "Electrical Engineer",
    "gis_engineer": "GIS Engineer",
    "asset_manager": "Asset Manager",
    "management_viewer": "Management Viewer (read-mostly)",
    "ai_analyst": "AI Analyst",
}

ROLE_PERMISSIONS: dict[str, list[str]] = {
    "system_admin": list(PERM_NAMES),
    "discom_admin": [p for p in PERM_NAMES if p != "admin:roles"],
    "control_room_operator": list(_OPERATOR),
    "electrical_engineer": [p for p in _OPERATOR if p != "ops:switch"]
    + ["sld:edit", "loadflow:run", "whatif:run", "assets:write", "alerts:configure", "ai:agents:manage"],
    "gis_engineer": [
        "dashboard:read", "gis:read", "assets:read", "assets:write", "assets:connectivity", "sld:read", "sld:edit",
        "telemetry:read", "integration:read", "reports:read", "ai:copilot",
    ],
    "asset_manager": [
        "dashboard:read", "gis:read", "assets:read", "assets:write", "assets:delete", "assets:connectivity",
        "sld:read", "sld:approve", "outages:read", "reports:read", "reports:generate", "ai:copilot", "ai:nlq",
    ],
    "management_viewer": [
        "dashboard:read", "gis:read", "assets:read", "alerts:read", "outages:read", "reports:read",
        "reports:generate", "ai:copilot", "ai:nlq", "knowledge:read",
    ],
    "ai_analyst": [
        "dashboard:read", "gis:read", "assets:read", "loadflow:read", "telemetry:read", "ai:copilot", "ai:nlq",
        "ai:agents:read", "ai:agents:run", "ai:agents:manage", "reports:read", "reports:generate",
        "knowledge:read", "knowledge:manage",
    ],
}

# username -> (role, full name)
SEED_USERS: dict[str, tuple[str, str]] = {
    "sysadmin": ("system_admin", "System Administrator"),
    "discomadmin": ("discom_admin", "DISCOM Administrator"),
    "operator": ("control_room_operator", "Control Room Operator"),
    "engineer": ("electrical_engineer", "Electrical Engineer"),
    "gisengineer": ("gis_engineer", "GIS Engineer"),
    "assetmgr": ("asset_manager", "Asset Manager"),
    "viewer": ("management_viewer", "Management Viewer"),
    "analyst": ("ai_analyst", "AI Analyst"),
}
