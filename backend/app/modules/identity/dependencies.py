"""FastAPI dependencies for authentication.

``CurrentAuthDep`` turns ``Authorization: Bearer <jwt>`` into a ``CurrentAuth``.
Besides checking the JWT itself, it loads the user and the login session from
the database on every request, so a disabled account or a revoked session
(logout, password change, refresh-token reuse) stops working immediately,
not only when the access token expires.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from app.core.exceptions import AuthenticationError
from app.db.session import DbSession
from app.db.tenancy import set_current_user
from app.modules.identity.models import AuthSession, User
from app.modules.identity.security import PasswordService, TokenService

_bearer = HTTPBearer(auto_error=False, description="Access token from /auth/login")


def get_password_service(request: Request) -> PasswordService:
    service: PasswordService = request.app.state.password_service
    return service


def get_token_service(request: Request) -> TokenService:
    service: TokenService = request.app.state.token_service
    return service


PasswordServiceDep = Annotated[PasswordService, Depends(get_password_service)]
TokenServiceDep = Annotated[TokenService, Depends(get_token_service)]


@dataclass(frozen=True, slots=True)
class CurrentAuth:
    user: User
    session_id: uuid.UUID


async def get_current_auth(
    session: DbSession,
    tokens: TokenServiceDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> CurrentAuth:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationError()
    claims = tokens.decode_access_token(credentials.credentials)

    row = (
        await session.execute(
            select(User, AuthSession)
            .join(AuthSession, AuthSession.user_id == User.id)
            .where(User.id == claims.user_id, AuthSession.id == claims.session_id)
        )
    ).first()
    if row is None:
        raise AuthenticationError("Session is no longer valid.", code="session_revoked")
    user, auth_session = row
    if auth_session.revoked_at is not None or auth_session.expires_at <= datetime.now(UTC):
        raise AuthenticationError("Session is no longer valid.", code="session_revoked")
    if not user.is_active:
        raise AuthenticationError("This account is disabled.", code="account_disabled")
    # Row-Level Security: from now on this transaction may see the user's own
    # memberships (and nothing organization-owned until one is selected).
    await set_current_user(session, user.id)
    return CurrentAuth(user=user, session_id=auth_session.id)


CurrentAuthDep = Annotated[CurrentAuth, Depends(get_current_auth)]
