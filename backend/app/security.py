import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import get_settings
from .db import get_db
from .models import ApiToken

ADMIN_COOKIE = "cs_admin"
TOKEN_PREFIX = "cs_"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


async def create_api_token(db: AsyncSession, label: str) -> tuple[ApiToken, str]:
    raw = new_token()
    row = ApiToken(label=label, token_hash=hash_token(raw), prefix=raw[:10])
    db.add(row)
    await db.commit()
    return row, raw


def check_admin_password(username: str, password: str) -> bool:
    s = get_settings()
    if not s.admin_password:
        return False
    ok_user = hmac.compare_digest(username.encode(), s.admin_username.encode())
    ok_pass = hmac.compare_digest(password.encode(), s.admin_password.encode())
    return ok_user and ok_pass


def issue_admin_jwt() -> str:
    s = get_settings()
    now = datetime.now(timezone.utc)
    payload = {"sub": s.admin_username, "role": "admin", "iat": now, "exp": now + timedelta(hours=s.session_ttl_hours)}
    return jwt.encode(payload, s.jwt_secret, algorithm="HS256")


def admin_from_request(request: Request) -> str | None:
    raw = request.cookies.get(ADMIN_COOKIE)
    if not raw:
        return None
    try:
        payload = jwt.decode(raw, get_settings().jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    return payload.get("sub") if payload.get("role") == "admin" else None


class Principal:
    def __init__(self, kind: str, token: ApiToken | None = None, admin: str | None = None):
        self.kind = kind
        self.token = token
        self.admin = admin

    @property
    def token_id(self) -> str | None:
        return self.token.id if self.token else None


async def require_device(request: Request, db: AsyncSession = Depends(get_db)) -> Principal:
    """API auth: a device bearer token, or a logged-in admin browser session."""
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        raw = auth[7:].strip()
        row = (await db.execute(select(ApiToken).where(ApiToken.token_hash == hash_token(raw)))).scalar_one_or_none()
        if row is None or row.revoked:
            raise HTTPException(401, "Invalid or revoked token")
        row.last_used_at = datetime.now(timezone.utc)
        await db.commit()
        return Principal("device", token=row)
    admin = admin_from_request(request)
    if admin:
        return Principal("admin", admin=admin)
    raise HTTPException(401, "Missing bearer token", headers={"WWW-Authenticate": "Bearer"})


async def require_admin(request: Request) -> str:
    admin = admin_from_request(request)
    if not admin:
        raise HTTPException(401, "Admin login required")
    return admin
