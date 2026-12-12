from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.core.db import get_db
from app.core.deps import current_user, require
from app.core.errors import not_found
from app.core.principal import Principal
from app.models.security import AppSetting

router = APIRouter(prefix="/settings", tags=["settings"])


class SettingsUpdate(BaseModel):
    values: dict[str, Any]


class SettingValue(BaseModel):
    value: Any


@router.get("")
def list_settings(category: str | None = Query(None), user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    """Any authenticated user can read settings; secrets are masked unless the caller holds admin:config."""
    stmt = select(AppSetting).order_by(AppSetting.category, AppSetting.key)
    if category:
        stmt = stmt.where(AppSetting.category == category)
    reveal = user.has("admin:config")
    return {"items": [ss.serialize(r, reveal) for r in db.scalars(stmt)]}


@router.get("/thresholds")
def get_thresholds(user: Principal = Depends(current_user)):
    """Structured thresholds + colour semantics for GIS/SLD/RMS/LF UIs and engines."""
    return {**ss.thresholds(), "data_class": "configuration"}


@router.put("")
def update_many(body: SettingsUpdate, user: Principal = Depends(require("admin:config")), db: Session = Depends(get_db)):
    rows = ss.update_settings(db, user, body.values)
    return {"items": [ss.serialize(r, True) for r in rows]}


@router.put("/{key:path}")
def update_one(key: str, body: SettingValue, user: Principal = Depends(require("admin:config")), db: Session = Depends(get_db)):
    if db.scalar(select(AppSetting.id).where(AppSetting.key == key)) is None:
        raise not_found(f"Unknown setting '{key}'", "unknown_setting")
    rows = ss.update_settings(db, user, {key: body.value})
    return ss.serialize(rows[0], True) if rows else {"key": key, "unchanged": True}
