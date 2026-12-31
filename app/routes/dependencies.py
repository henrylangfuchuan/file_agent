from __future__ import annotations

import secrets
from collections.abc import Generator

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from sqlalchemy.orm import Session

from app.config import Settings


basic_scheme = HTTPBasic(auto_error=False)


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_session(request: Request) -> Generator[Session, None, None]:
    session_factory = request.app.state.session_factory
    with session_factory() as session:
        yield session


def require_auth(
    request: Request,
    credentials: HTTPBasicCredentials | None = Depends(basic_scheme),
) -> str:
    settings: Settings = request.app.state.settings
    valid = credentials is not None
    username = credentials.username if credentials is not None else ""
    password = credentials.password if credentials is not None else ""
    user_ok = secrets.compare_digest(
        username.encode("utf-8"), settings.web_user.encode("utf-8")
    )
    password_ok = secrets.compare_digest(
        password.encode("utf-8"), settings.web_password.encode("utf-8")
    )
    if not (valid and user_ok and password_ok):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="需要有效的用户名和密码",
            headers={"WWW-Authenticate": 'Basic realm="Agent KB", charset="UTF-8"'},
        )
    return username


def verify_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if not origin:
        raise HTTPException(status_code=403, detail="写操作缺少 Origin 请求头")
    expected = f"{request.url.scheme}://{request.url.netloc}"
    if origin.rstrip("/") != expected.rstrip("/"):
        raise HTTPException(status_code=403, detail="写操作 Origin 校验失败")
