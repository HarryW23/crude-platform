"""登錄、登出、改自己的密碼（兩個站點都有）；帳號管理（只在後台）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ... import auth
from ...models import UserAccount, iso_utc
from ..deps import DB, AppState, get_actor, get_state
from ..security import COOKIE, clear_session_cookie, current_user, set_session_cookie

router = APIRouter(tags=["auth"])
admin_router = APIRouter(tags=["users"])


class Login(BaseModel):
    username: str = Field(max_length=128)
    password: str = Field(max_length=1024)        # 沒登錄就能調用：不限長度的話，超長密碼會白白消耗算雜湊的 CPU 和內存


class PasswordChange(BaseModel):
    current_password: str = Field(max_length=1024)
    new_password: str = Field(max_length=1024)


class NewUser(BaseModel):
    username: str
    password: str
    role: str = "viewer"


class UserPatch(BaseModel):
    role: str | None = None
    active: bool | None = None
    password: str | None = None        # 管理員重設別人的密碼
    unlock: bool = False               # 清掉連錯造成的暫時鎖定


def _me(user: UserAccount | None) -> dict | None:
    return None if user is None else {"username": user.username, "role": user.role,
                                      "role_name": auth.ROLE_NAMES[user.role]}


def _user(session: Session, u: UserAccount) -> dict:
    return {"id": u.id, "username": u.username, "role": u.role, "role_name": auth.ROLE_NAMES[u.role],
            "active": u.active, "created_at": u.created_at, "last_login_at": u.last_login_at,
            "locked_until": iso_utc(auth.locked_until(session, u.username))}


@router.post("/auth/login")
def login(body: Login, response: Response, session: Session = DB,
          state: AppState = Depends(get_state)):
    if not state.settings.auth_enabled:
        raise HTTPException(400, "登錄功能沒有啟用")
    try:
        user = auth.authenticate(session, body.username, body.password)
    except auth.TooManyAttempts:
        session.commit()
        raise HTTPException(429, f"連續輸錯太多次，帳號暫時鎖定，請 {auth.FAILURE_WINDOW_SECONDS // 60} 分鐘後再試，"
                                 "或請管理員在後台「帳號」頁解鎖") from None
    except auth.LoginFailed:
        session.commit()                    # 失敗記錄要留下
        raise HTTPException(401, "用戶名或密碼不正確") from None
    set_session_cookie(response, state, auth.create_session(session, user, state.settings.session_hours))
    return _me(user)


@router.post("/auth/logout")
def logout(request: Request, response: Response, session: Session = DB,
           state: AppState = Depends(get_state)):
    auth.revoke(session, request.cookies.get(COOKIE))
    clear_session_cookie(response, state)
    return {"ok": True}


@router.get("/auth/me")
def me(request: Request, state: AppState = Depends(get_state)):
    return {"enabled": state.settings.auth_enabled, "user": _me(current_user(request))}


@router.post("/auth/password")
def change_own_password(body: PasswordChange, request: Request, response: Response,
                        session: Session = DB, state: AppState = Depends(get_state)):
    """改自己的密碼。成功後其他地方的登錄全部失效，當前這個瀏覽器換發新的登錄。"""
    user = current_user(request)
    if user is None:
        raise HTTPException(400, "登錄功能沒有啟用")
    if not auth.verify_password(body.current_password, user.password_hash):
        raise HTTPException(400, "目前的密碼不正確")
    try:
        auth.set_password(session, user.id, body.new_password, actor=user.username)
    except auth.AuthError as exc:
        raise HTTPException(400, str(exc)) from exc
    set_session_cookie(response, state, auth.create_session(session, user, state.settings.session_hours))
    return {"ok": True}


# ------------------------------ 帳號管理（後台） ------------------------------

@admin_router.get("/access/usage")
def front_usage(session: Session = DB, state: AppState = Depends(get_state)):
    """前台的取數記錄：最近 14 天每個帳號每天發了多少請求、看了多少個不同指標的歷史、被拒絕幾次，以及現在的上限。"""
    from ... import access
    access.tracker.flush()
    limits = state.cfg.access
    return {"enabled": state.settings.auth_enabled, "requests_per_minute": limits.requests_per_minute,
            "histories_per_day": limits.histories_per_day, "rows": access.recent_usage(session)}


@admin_router.get("/users")
def list_users(session: Session = DB):
    return [_user(session, u) for u in session.scalars(select(UserAccount).order_by(UserAccount.id))]


@admin_router.post("/users")
def create_user(body: NewUser, session: Session = DB, actor: str = Depends(get_actor)):
    try:
        return _user(session, auth.create_user(session, body.username, body.password, body.role, actor))
    except auth.AuthError as exc:
        raise HTTPException(400, str(exc)) from exc


@admin_router.patch("/users/{user_id}")
def update_user(user_id: int, body: UserPatch, session: Session = DB,
                actor: str = Depends(get_actor)):
    try:
        user = auth.update_user(session, user_id, role=body.role, active=body.active, actor=actor)
        if body.password is not None:
            auth.set_password(session, user_id, body.password, actor)
        if body.unlock:
            auth.unlock(session, user.username, actor)
    except auth.AuthError as exc:
        raise HTTPException(400, str(exc)) from exc
    return _user(session, user)
