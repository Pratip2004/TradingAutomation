"""/api/auth: login, logout, me."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel

from app.api.deps import State, User
from app.api.security import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    SESSION_TTL,
    issue,
    new_csrf,
    verify_password,
)
from app.core.logging import get_logger

log = get_logger(__name__)
router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginIn(BaseModel):
    username: str
    password: str


class Me(BaseModel):
    username: str
    live_trading_enabled: bool
    app_env: str


def _me(st: State, user: str) -> Me:
    return Me(
        username=user,
        live_trading_enabled=st.settings.live_trading_enabled,
        app_env=st.settings.app_env,
    )


@router.post("/login")
async def login(body: LoginIn, response: Response, st: State) -> Me:
    s = st.settings
    if not s.admin_username or not s.admin_password_hash.get_secret_value():
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "login isn't configured: run `uv run indalgo auth setup`",
        )
    if not s.jwt_secret.get_secret_value():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "JWT_SECRET is not set")
    if st.throttle.locked():
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many attempts: wait a minute")
    ok = body.username == s.admin_username and verify_password(
        body.password, s.admin_password_hash.get_secret_value()
    )
    if not ok:
        st.throttle.failed()
        log.warning("auth.login_failed")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong username or password")
    st.throttle.ok()
    token = issue(body.username, s.jwt_secret.get_secret_value(), st.clock.now())
    secure = s.app_env != "local"
    age = int(SESSION_TTL.total_seconds())
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=age,
        httponly=True,
        samesite="strict",
        secure=secure,
        path="/",
    )
    response.set_cookie(
        CSRF_COOKIE,
        new_csrf(),
        max_age=age,
        httponly=False,
        samesite="strict",
        secure=secure,
        path="/",
    )
    log.info("auth.login")
    return _me(st, body.username)


@router.post("/logout", status_code=204)
async def logout(response: Response, _user: User) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")


@router.get("/me")
async def me(st: State, user: User) -> Me:
    return _me(st, user)
