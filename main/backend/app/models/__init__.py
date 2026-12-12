"""Import every core model so `Base.metadata` is complete (Alembic / create_all)."""
from app.models.base import Base  # noqa: F401
from app.models.security import (  # noqa: F401
    AppSetting, AuditLog, Permission, RefreshToken, Role, User, role_permissions, user_roles,
)
from app.models.assets import (  # noqa: F401
    Asset, AssetConnection, AssetHistory, Consumer, MaintenanceRecord, OrgUnit,
)
from app.models.telemetry import (  # noqa: F401
    Telemetry, TelemetryDaily, TelemetryHourly, TelemetryLatest,
)
