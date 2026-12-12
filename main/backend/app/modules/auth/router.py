from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import current_user
from app.core.principal import Principal
from app.modules.auth import service

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class RefreshIn(BaseModel):
    refresh_token: str


class LogoutIn(BaseModel):
    refresh_token: str | None = None
    everywhere: bool = False


class ChangePasswordIn(BaseModel):
    old_password: str
    new_password: str = Field(min_length=1, max_length=256)


@router.post("/login")
def login(body: LoginIn, db: Session = Depends(get_db)):
    return service.login(db, body.username, body.password)


@router.post("/refresh")
def refresh(body: RefreshIn, db: Session = Depends(get_db)):
    return service.refresh(db, body.refresh_token)


@router.post("/logout")
def logout(body: LogoutIn | None = None, user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    body = body or LogoutIn()
    service.logout(db, user, body.refresh_token, body.everywhere)
    return {"ok": True}


@router.get("/me")
def me(user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    return service.me_payload(db, user)


@router.post("/change-password")
def change_password(body: ChangePasswordIn, user: Principal = Depends(current_user), db: Session = Depends(get_db)):
    return service.change_password(db, user, body.old_password, body.new_password)
