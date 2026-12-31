"""接口的訪問控制。所有 /api 路由都經過這裡的 guard，新增路由不需要、也不應該自己寫權限判斷。

登錄功能關閉時（預設）：guard 什麼都不攔，操作者記為 local。
登錄功能開啟時：

  誰能做什麼                      只讀 viewer   研究員 analyst   管理員 admin
  前台：看數據、指標、報告            ✓              ✓               ✓
  前台：建情境 / 事件 / 推演 / 報告、問答              ✓               ✓
  後台：任何操作（包括查看）                                          ✓

規則是按「站點 + 請求方法」統一判斷的，不是逐個路由標註，所以不會漏：
  - 後台的一切都要管理員。
  - 前台的 GET 要登錄；前台會改東西的請求（POST / PATCH / DELETE）要研究員。
    例外是 READ_ONLY_POSTS：用 POST 只是為了傳參數、實際不保存任何東西的試算。
  - PUBLIC 裡的幾個地址不用登錄（登錄本身、查詢自己是誰、站點信息）。健康檢查 /api/health 另外掛載，完全不經過這裡。

另外兩道防護：
  - 會話 cookie 是 HttpOnly + SameSite=Lax，頁面腳本讀不到，別的網站發來的寫請求也帶不上它。
  - 會改東西的請求如果帶了 Origin 頭，必須和本站一致（防跨站請求偽造的第二道保險）。
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from .. import access, auth
from ..models import UserAccount
from .deps import DB, AppState, get_state

COOKIE = "crudelab_session"
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
PUBLIC = ("/api/auth/login", "/api/auth/logout", "/api/auth/me", "/api/site")
READ_ONLY_POSTS = (re.compile(r"^/api/refineries/[^/]+/scenario$"),)


def set_session_cookie(response: Response, state: AppState, token: str) -> None:
    response.set_cookie(COOKIE, token, max_age=state.settings.session_hours * 3600, httponly=True, samesite="lax",
                        secure=state.settings.cookie_secure, path="/")


def clear_session_cookie(response: Response, state: AppState) -> None:
    response.delete_cookie(COOKIE, path="/", httponly=True, samesite="lax", secure=state.settings.cookie_secure)


def required_role(site: str, method: str, path: str) -> str | None:
    """這個請求最低需要什麼角色。None = 不用登錄。"""
    if path in PUBLIC:
        return None
    if site == "admin":
        return "admin"
    if path == "/api/auth/password":        # 改自己的密碼：登錄了就能改，只讀帳號也一樣
        return "viewer"
    if method in SAFE_METHODS or any(p.match(path) for p in READ_ONLY_POSTS):
        return "viewer"
    return "analyst"


def guard(request: Request, state: AppState = Depends(get_state), session: Session = DB) -> None:
    request.state.user = None
    # 來源檢查不管有沒有開登錄都做：沒開登錄時，瀏覽器裡打開的任何別的網頁都能向 127.0.0.1 發不帶內容的 POST
    #（撤銷導入、執行任務……），攔它只能靠這裡。瀏覽器的跨站寫請求一定帶 Origin；命令行、腳本不帶，不受影響
    if request.method not in SAFE_METHODS:
        origin = request.headers.get("origin")
        if origin:
            try:
                netloc: str | None = urlparse(origin).netloc
            except ValueError:                  # 寫壞了的來源（http://[invalid）：解析不了，當作不一致
                netloc = None
            if netloc != request.headers.get("host"):
                raise HTTPException(403, "請求來源和本站不一致，已拒絕")
    if not state.settings.auth_enabled:
        return
    user = auth.resolve_session(session, request.cookies.get(COOKIE))
    request.state.user = user
    needed = required_role(state.site, request.method, request.url.path)
    if needed is None:
        return
    if user is None:
        raise HTTPException(401, "請先登錄")
    if auth.rank(user.role) < auth.rank(needed):
        raise HTTPException(403, f"權限不足：這個操作需要「{auth.ROLE_NAMES[needed]}」，"
                                 f"你的帳號是「{auth.ROLE_NAMES[user.role]}」")
    if state.site == "front":
        # 前台防批量取數：每個帳號每分鐘、每天的上限，並記下取了多少（access.py）。管理員只記不限
        try:
            access.tracker.check(user.username, request.url.path, state.cfg.access, limited=user.role != "admin")
        except access.Limited as exc:
            raise HTTPException(429, exc.message) from None


def current_user(request: Request) -> UserAccount | None:
    return getattr(request.state, "user", None)
