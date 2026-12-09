"""Authentication: password hashing, JWT issuing/verification, FastAPI deps.

* Passwords: scrypt (memory-hard, stdlib, no native deps) with per-user salt.
* Tokens: short-lived HS256 JWTs with issuer/audience/expiry checks and a
  ``jti`` that can be revoked (deny-list in Redis) on logout or compromise.
* Authorization data (roles, departments, clearance) travels in the token so
  every request does not need a database lookup; the trade-off is that a role
  change takes effect at the next token refresh (TTL), or immediately if the
  token is revoked.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
import uuid
from collections.abc import Callable, Coroutine
from typing import Annotated, Any

import jwt
from fastapi import Depends, Request
from fastapi.security import OAuth2PasswordBearer

from app.config.settings import AuthSettings, Settings
from app.core.exceptions import AppError
from app.database.models import Role, User
from app.security.rbac import Principal

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1
_REVOKED_PREFIX = "auth:revoked:"


class AuthenticationError(AppError):
    status_code = 401
    code = "unauthenticated"


class PermissionDeniedError(AppError):
    status_code = 403
    code = "forbidden"


# ------------------------------------------------------------------ passwords


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32
    )
    salt_b64 = base64.b64encode(salt).decode()
    digest_b64 = base64.b64encode(digest).decode()
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt_b64}${digest_b64}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, digest_b64 = encoded.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest_b64)
        actual = hashlib.scrypt(
            password.encode(),
            salt=base64.b64decode(salt_b64),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)  # constant-time


# ------------------------------------------------------------------ tokens


def create_access_token(user: User, settings: AuthSettings) -> tuple[str, int]:
    now = int(time.time())
    claims: dict[str, Any] = {
        "sub": str(user.id),
        "username": user.username,
        "roles": list(user.roles),
        "departments": list(user.departments),
        "clearance": user.clearance_level,
        "iat": now,
        "nbf": now,
        "exp": now + settings.access_token_ttl_s,
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "jti": uuid.uuid4().hex,
    }
    token = jwt.encode(
        claims, settings.jwt_secret.get_secret_value(), algorithm=settings.jwt_algorithm
    )
    return token, settings.access_token_ttl_s


def decode_access_token(token: str, settings: AuthSettings) -> Principal:
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[settings.jwt_algorithm],  # pin: prevents alg=none / alg confusion
            audience=settings.jwt_audience,
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "iat", "sub", "jti", "iss", "aud"]},
        )
        return Principal(
            user_id=uuid.UUID(claims["sub"]),
            username=str(claims["username"]),
            roles=frozenset(claims.get("roles", [])),
            departments=frozenset(claims.get("departments", [])),
            clearance_level=int(claims["clearance"]),
            token_id=str(claims["jti"]),
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthenticationError("Token expired") from exc
    except (jwt.InvalidTokenError, KeyError, ValueError) as exc:
        raise AuthenticationError("Invalid token") from exc


# ------------------------------------------------------------------ FastAPI dependencies

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/token", auto_error=False)


async def get_current_principal(
    request: Request, token: Annotated[str | None, Depends(oauth2_scheme)]
) -> Principal:
    if not token:
        raise AuthenticationError("Missing bearer token")
    settings: Settings = request.app.state.settings
    principal = decode_access_token(token, settings.auth)
    redis = getattr(request.app.state, "redis", None)
    if redis is not None and principal.token_id:
        try:
            if await redis.client.exists(_REVOKED_PREFIX + principal.token_id):
                raise AuthenticationError("Token revoked")
        except AuthenticationError:
            raise
        except Exception:  # noqa: BLE001,S110 - fail open on cache outage; token is still verified
            pass
    request.state.principal = principal  # for audit logging / rate limiting
    return principal


async def revoke_token(redis_client: Any, principal: Principal, ttl_s: int) -> None:
    if principal.token_id:
        await redis_client.set(_REVOKED_PREFIX + principal.token_id, "1", ex=ttl_s)


CurrentPrincipal = Annotated[Principal, Depends(get_current_principal)]


def require_role(role: Role) -> Callable[[Principal], Coroutine[Any, Any, Principal]]:
    async def checker(principal: CurrentPrincipal) -> Principal:
        if not principal.has_role(role):
            raise PermissionDeniedError(f"Requires role '{role.value}'")
        return principal

    return checker
