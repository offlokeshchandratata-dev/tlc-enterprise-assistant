"""Authentication endpoints: OAuth2 password flow → JWT access token.

In an enterprise deployment this endpoint is usually replaced by SSO (OIDC
with Okta/Azure AD): the API then only *verifies* tokens issued by the IdP,
and roles/departments come from IdP groups. The verification path
(``get_current_principal``) is the same either way.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select

from app.api.deps import ContainerDep
from app.api.schemas import MeResponse, TokenResponse
from app.database.models import User
from app.security.auth import (
    AuthenticationError,
    CurrentPrincipal,
    create_access_token,
    hash_password,
    revoke_token,
    verify_password,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

# Verifying against a dummy hash when the user does not exist keeps response
# time the same, so attackers cannot enumerate valid usernames by timing.
_DUMMY_HASH = hash_password("dummy-password-for-timing")


@router.post("/token", response_model=TokenResponse)
async def login(
    request: Request,
    form: Annotated[OAuth2PasswordRequestForm, Depends()],
    container: ContainerDep,
) -> TokenResponse:
    async with container.db.session() as s:
        user = await s.scalar(select(User).where(User.username == form.username))
    valid = verify_password(form.password, user.password_hash if user else _DUMMY_HASH)
    request_id = getattr(request.state, "request_id", None)
    if user is None or not valid or not user.is_active:
        await container.audit.record(
            action="auth.login",
            outcome="denied",
            user_id=user.id if user else None,
            request_id=request_id,
            details={"username": form.username[:64]},
        )
        raise AuthenticationError("Incorrect username or password")
    token, ttl = create_access_token(user, container.settings.auth)
    await container.audit.record(
        action="auth.login", outcome="success", user_id=user.id, request_id=request_id
    )
    return TokenResponse(access_token=token, expires_in=ttl)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(principal: CurrentPrincipal, container: ContainerDep) -> None:
    await revoke_token(
        container.redis.client, principal, container.settings.auth.access_token_ttl_s
    )


@router.get("/me", response_model=MeResponse)
async def me(principal: CurrentPrincipal) -> MeResponse:
    return MeResponse(
        user_id=principal.user_id,
        username=principal.username,
        roles=sorted(principal.roles),
        departments=sorted(principal.departments),
        clearance_level=principal.clearance_level,
    )
