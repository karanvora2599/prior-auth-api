"""Who is calling.

The identity service (faked here) issues each caller a signed token whose subject is their
user ID and which carries their role. We verify the signature, then load the user so we know
which practice or member record they act for.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from prior_auth.config import Settings
from prior_auth.db import DbSession
from prior_auth.errors import ApiError
from prior_auth.models import Role, User


@dataclass(frozen=True)
class Caller:
    id: uuid.UUID
    role: Role
    practice_id: uuid.UUID | None = None  # office staff only
    member_id: uuid.UUID | None = None  # members only


_bearer = HTTPBearer(
    auto_error=False,
    description="A token from the identity service. Locally, mint one with `dev-token`.",
)


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def issue_token(
    settings: Settings,
    user_id: uuid.UUID,
    role: Role,
    now: datetime,
    lifetime: timedelta = timedelta(hours=12),
) -> str:
    """Stand-in for the identity service. Used by the dev-token command and the tests."""
    claims = {"sub": str(user_id), "role": role.value, "iat": now, "exp": now + lifetime}
    return jwt.encode(
        claims,
        settings.identity_token_secret.get_secret_value(),
        algorithm=settings.identity_token_algorithm,
    )


def _unauthenticated(detail: str) -> ApiError:
    return ApiError(401, "unauthenticated", "Authentication required.", detail)


def resolve_caller(session: Session, settings: Settings, token: str | None) -> Caller:
    """Verify an identity token and return who it identifies, or raise a 401."""
    if not token:
        raise _unauthenticated("Send an identity token as 'Authorization: Bearer <token>'.")
    try:
        claims = jwt.decode(
            token,
            settings.identity_token_secret.get_secret_value(),
            algorithms=[settings.identity_token_algorithm],
            options={"require": ["sub", "role", "exp"]},
        )
        user_id = uuid.UUID(claims["sub"])
        role = Role(claims["role"])
    except (jwt.PyJWTError, ValueError) as error:
        raise _unauthenticated("The identity token is invalid or has expired.") from error

    user = session.get(User, user_id)
    if user is None or user.role is not role:
        raise _unauthenticated("The identity token does not match a known user.")
    return Caller(
        id=user.id, role=user.role, practice_id=user.practice_id, member_id=user.member_id
    )


def authenticate(
    session: DbSession,
    settings: Annotated[Settings, Depends(get_app_settings)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Caller:
    return resolve_caller(session, settings, credentials.credentials if credentials else None)


def require_role(role: Role):
    """Dependency that admits only callers with the given role."""

    def dependency(caller: Annotated[Caller, Depends(authenticate)]) -> Caller:
        if caller.role is not role:
            raise ApiError(
                403,
                "forbidden",
                "Your role cannot use this endpoint.",
                f"This endpoint is for the '{role.value}' role.",
            )
        return caller

    return dependency


MemberCaller = Annotated[Caller, Depends(require_role(Role.MEMBER))]
OfficeCaller = Annotated[Caller, Depends(require_role(Role.OFFICE))]
ReviewerCaller = Annotated[Caller, Depends(require_role(Role.REVIEWER))]
AdminCaller = Annotated[Caller, Depends(require_role(Role.ADMIN))]
