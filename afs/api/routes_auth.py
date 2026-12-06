"""鉴权路由。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header
from sqlalchemy.orm import Session

from ..common.auth import UserSession, verify_password
from ..common.errors import AuthError
from ..common.models import User
from ..database import get_db
from .deps import current_user, get_state
from .schemas import LoginIn, LoginOut, MeOut

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", response_model=LoginOut)
def login(body: LoginIn, db: Session = Depends(get_db)) -> LoginOut:
    user = db.get(User, body.user)
    if not user or not verify_password(body.password, user.password_hash):
        raise AuthError("invalid username or password")
    token = get_state().token_store.issue(user.user, user.role)
    return LoginOut(token=token, user=user.user, role=user.role)


@router.post("/logout")
def logout(authorization: str | None = Header(default=None)) -> dict:
    if authorization and authorization.lower().startswith("bearer "):
        get_state().token_store.revoke(authorization.split(None, 1)[1].strip())
    return {"ok": True}


@router.get("/me", response_model=MeOut)
def me(user: UserSession = Depends(current_user)) -> MeOut:
    return MeOut(user=user.user, role=user.role)
