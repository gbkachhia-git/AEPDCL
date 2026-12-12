"""Receivers (inbound insights from the main platform) and admin (API keys, users)."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from ..db import get_db
from ..receivers import ALIAS_TARGET, ReceiverError, Receivers
from ..runtime import runtime as rt
from ..security import ALL_KEY_SCOPES, Principal, hash_key, hash_password, invalidate_key_cache, new_api_key, require

router = APIRouter()


def _receive(body: dict, p: Principal, target: str | None = None):
    try:
        ack = rt.receivers.process(body, channel="rest", sender=p.name, target_override=target)
    except ReceiverError as e:
        return JSONResponse({"ack": False, "error": e.detail, "status": e.status}, status_code=e.status)
    return JSONResponse(ack, status_code=200)


@router.post("/integration/receive-insight", tags=["receivers"])
def receive_insight(body: dict = Body(...), p: Principal = Depends(require("publish"))):
    return _receive(body, p)


def _alias(system: str, target: str):
    def endpoint(body: dict = Body(...), p: Principal = Depends(require("publish"))):
        return _receive(body, p, target)
    endpoint.__name__ = f"inbox_{system}"
    router.add_api_route(f"/{system}/inbox", endpoint, methods=["POST"], tags=["receivers"], summary=f"{target} inbox (receives AI insights)")


for _sys, _tgt in ALIAS_TARGET.items():
    _alias(_sys, _tgt)


@router.get("/integration/received", tags=["receivers"])
def received(target_system: str | None = None, kind: str | None = None, asset_id: str | None = None, since: str | None = None,
             limit: int = Query(100, ge=1, le=1000), offset: int = 0, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    from datetime import datetime
    from sqlalchemy import func
    stmt = select(m.ReceivedInsight)
    if target_system:
        stmt = stmt.where(m.ReceivedInsight.target_system == target_system.upper())
    if kind:
        stmt = stmt.where(m.ReceivedInsight.kind == kind)
    if asset_id:
        stmt = stmt.where(m.ReceivedInsight.asset_id == asset_id)
    if since:
        stmt = stmt.where(m.ReceivedInsight.received_at > datetime.fromisoformat(since.replace("Z", "+00:00")))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(stmt.order_by(m.ReceivedInsight.received_at.desc()).limit(limit).offset(offset)).scalars().all()
    return {"items": [Receivers.row_public(r) for r in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/integration/received/{receipt_id}", tags=["receivers"])
def received_one(receipt_id: str, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    r = db.get(m.ReceivedInsight, receipt_id)
    if not r:
        raise HTTPException(404, "receipt not found")
    return Receivers.row_public(r, full=True)


@router.get("/integration/stats", tags=["receivers"])
def integration_stats(db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    return rt.receivers.stats(db)


class ReceiverConfigIn(BaseModel):
    mode: Literal["normal", "reject_next_n", "offline", "slow"]
    n: int | None = Field(None, ge=1, le=1000)
    delay_ms: int | None = Field(None, ge=0, le=60000)


@router.get("/integration/receiver-config", tags=["receivers"])
def receiver_config_get(_: Principal = Depends(require("read"))):
    return rt.receivers.config()


@router.put("/integration/receiver-config", tags=["receivers"])
def receiver_config(body: ReceiverConfigIn, _: Principal = Depends(require("control"))):
    try:
        return rt.receivers.configure(body.mode, body.n, body.delay_ms)
    except ReceiverError as e:
        raise HTTPException(e.status, e.detail)


# --------------------------------------------------------------------------------------------- admin
class KeyIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    scopes: list[Literal["read", "publish", "control"]] = Field(default_factory=lambda: list(ALL_KEY_SCOPES))


class KeyPatch(BaseModel):
    active: bool | None = None
    scopes: list[Literal["read", "publish", "control"]] | None = None


def _key_pub(k: m.ApiKey) -> dict:
    return {"id": k.id, "name": k.name, "prefix": k.prefix, "scopes": k.scopes, "active": k.active, "created_at": k.created_at.isoformat(),
            "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None}


@router.get("/admin/api-keys", tags=["admin"])
def keys_list(db: Session = Depends(get_db), _: Principal = Depends(require("admin"))):
    return {"items": [_key_pub(k) for k in db.execute(select(m.ApiKey).order_by(m.ApiKey.id)).scalars()]}


@router.post("/admin/api-keys", tags=["admin"], status_code=201)
def keys_create(body: KeyIn, db: Session = Depends(get_db), _: Principal = Depends(require("admin"))):
    if db.execute(select(m.ApiKey).where(m.ApiKey.name == body.name)).scalar_one_or_none():
        raise HTTPException(409, "a key with this name exists")
    key = new_api_key()
    row = m.ApiKey(name=body.name, key_hash=hash_key(key), prefix=key[:10], scopes=list(body.scopes))
    db.add(row)
    db.commit()
    return {**_key_pub(row), "api_key": key, "note": "store this key now — it is shown only once"}


@router.patch("/admin/api-keys/{key_id}", tags=["admin"])
def keys_patch(key_id: int, body: KeyPatch, db: Session = Depends(get_db), _: Principal = Depends(require("admin"))):
    k = db.get(m.ApiKey, key_id)
    if not k:
        raise HTTPException(404, "key not found")
    if body.active is not None:
        k.active = body.active
    if body.scopes is not None:
        k.scopes = list(body.scopes)
    db.commit()
    invalidate_key_cache()
    return _key_pub(k)


@router.delete("/admin/api-keys/{key_id}", tags=["admin"])
def keys_delete(key_id: int, db: Session = Depends(get_db), _: Principal = Depends(require("admin"))):
    k = db.get(m.ApiKey, key_id)
    if not k:
        raise HTTPException(404, "key not found")
    if k.name == "default":
        raise HTTPException(409, "the default key cannot be deleted (deactivate or rotate via env)")
    db.delete(k)
    db.commit()
    invalidate_key_cache()
    return {"deleted": key_id}


class UserIn(BaseModel):
    username: str = Field(min_length=3, max_length=60)
    password: str = Field(min_length=8)
    role: Literal["sim_admin", "sim_operator", "sim_viewer"] = "sim_viewer"


class UserPatch(BaseModel):
    password: str | None = Field(None, min_length=8)
    role: Literal["sim_admin", "sim_operator", "sim_viewer"] | None = None
    active: bool | None = None


@router.get("/admin/users", tags=["admin"])
def users_list(db: Session = Depends(get_db), _: Principal = Depends(require("admin"))):
    return {"items": [{"id": u.id, "username": u.username, "role": u.role, "active": u.active} for u in db.execute(select(m.User).order_by(m.User.id)).scalars()]}


@router.post("/admin/users", tags=["admin"], status_code=201)
def users_create(body: UserIn, db: Session = Depends(get_db), _: Principal = Depends(require("admin"))):
    if db.execute(select(m.User).where(m.User.username == body.username)).scalar_one_or_none():
        raise HTTPException(409, "username exists")
    u = m.User(username=body.username, password_hash=hash_password(body.password), role=body.role)
    db.add(u)
    db.commit()
    return {"id": u.id, "username": u.username, "role": u.role, "active": u.active}


@router.patch("/admin/users/{uid}", tags=["admin"])
def users_patch(uid: int, body: UserPatch, db: Session = Depends(get_db), _: Principal = Depends(require("admin"))):
    u = db.get(m.User, uid)
    if not u:
        raise HTTPException(404, "user not found")
    if body.password:
        u.password_hash = hash_password(body.password)
    if body.role:
        u.role = body.role
    if body.active is not None:
        u.active = body.active
    db.commit()
    return {"id": u.id, "username": u.username, "role": u.role, "active": u.active}


@router.delete("/admin/users/{uid}", tags=["admin"])
def users_delete(uid: int, db: Session = Depends(get_db), p: Principal = Depends(require("admin"))):
    u = db.get(m.User, uid)
    if not u:
        raise HTTPException(404, "user not found")
    if u.username == p.name:
        raise HTTPException(409, "you cannot delete your own account")
    db.delete(u)
    db.commit()
    return {"deleted": uid}
