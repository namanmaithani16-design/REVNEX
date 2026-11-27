"""Authentication business logic: register, login, refresh, logout, passwords.

How a sign-in works (see docs/architecture.md for the diagram):

1. Login verifies the password and creates an ``AuthSession`` (one per device).
2. The client gets a short-lived JWT *access token* (in the JSON body, kept
   in memory by the browser) and an opaque *refresh token* (HttpOnly cookie).
3. When the access token expires, the client calls /auth/refresh. The
   refresh token is exchanged for a NEW one (rotation); the old one is marked
   used. If a used token is ever presented again, someone copied it: the whole
   session is revoked ("reuse detection").
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.email import EmailMessage, EmailSender
from app.core.exceptions import (
    AppError,
    AuthenticationError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
)
from app.modules.audit.service import AuditEventType, record_event
from app.modules.identity.models import AuthSession, PasswordResetToken, RefreshToken, User
from app.modules.identity.schemas import (
    ChangePasswordRequest,
    LoginRequest,
    MembershipSummary,
    MeResponse,
    RegisterRequest,
    ResetPasswordRequest,
    SessionRead,
    UserRead,
)
from app.modules.identity.security import (
    PasswordService,
    TokenService,
    hash_opaque_token,
    new_opaque_token,
)
from app.modules.organizations import service as organizations
from app.modules.organizations.permissions import permissions_for
from app.modules.organizations.schemas import OrganizationCreate

logger = logging.getLogger(__name__)

INVALID_CREDENTIALS = "Invalid email or password."


@dataclass(frozen=True, slots=True)
class IssuedTokens:
    access_token: str
    access_expires_in: int
    refresh_token: str
    refresh_expires_at: datetime
    user: User


class AuthService:
    def __init__(
        self,
        session: AsyncSession,
        settings: Settings,
        passwords: PasswordService,
        tokens: TokenService,
    ) -> None:
        self.session = session
        self.settings = settings
        self.passwords = passwords
        self.tokens = tokens

    # --- helpers -----------------------------------------------------------

    def _now(self) -> datetime:
        return datetime.now(UTC)

    async def _issue_refresh_token(self, auth_session: AuthSession) -> tuple[str, datetime]:
        raw = new_opaque_token()
        expires_at = min(
            self._now() + timedelta(days=self.settings.refresh_token_ttl_days),
            auth_session.expires_at,
        )
        self.session.add(
            RefreshToken(
                session_id=auth_session.id,
                token_hash=hash_opaque_token(raw),
                expires_at=expires_at,
            )
        )
        return raw, expires_at

    async def _start_session(self, user: User, user_agent: str | None) -> IssuedTokens:
        auth_session = AuthSession(
            user_id=user.id,
            expires_at=self._now() + timedelta(days=self.settings.session_max_age_days),
            last_used_at=self._now(),
            user_agent=(user_agent or "")[:255] or None,
        )
        self.session.add(auth_session)
        await self.session.flush()
        refresh, refresh_expires = await self._issue_refresh_token(auth_session)
        access, _ = self.tokens.create_access_token(user.id, auth_session.id)
        return IssuedTokens(
            access_token=access,
            access_expires_in=int(self.tokens.access_token_ttl.total_seconds()),
            refresh_token=refresh,
            refresh_expires_at=refresh_expires,
            user=user,
        )

    async def _revoke_sessions(
        self, user_id: uuid.UUID, reason: str, *, except_session: uuid.UUID | None = None
    ) -> int:
        query = (
            update(AuthSession)
            .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=self._now(), revoked_reason=reason)
        )
        if except_session is not None:
            query = query.where(AuthSession.id != except_session)
        result = await self.session.execute(query)
        return int(getattr(result, "rowcount", 0) or 0)

    # --- register / login --------------------------------------------------

    async def register(self, data: RegisterRequest, user_agent: str | None) -> IssuedTokens:
        """Create user + organization + owner membership + session, atomically."""
        existing = await self.session.scalar(select(User.id).where(User.email == data.email))
        if existing is not None:
            raise ConflictError("An account with this email already exists.", code="email_taken")
        user = User(
            email=data.email,
            password_hash=self.passwords.hash(data.password.get_secret_value()),
            first_name=data.first_name,
            last_name=data.last_name,
            last_login_at=self._now(),
        )
        self.session.add(user)
        try:
            await self.session.flush()
        except IntegrityError as exc:  # two registrations raced for the same email
            await self.session.rollback()
            raise ConflictError(
                "An account with this email already exists.", code="email_taken"
            ) from exc

        organization, _ = await organizations.create_organization(
            self.session, user, OrganizationCreate(name=data.organization_name)
        )
        record_event(
            self.session,
            AuditEventType.USER_REGISTERED,
            actor_user_id=user.id,
            organization_id=organization.id,
            resource_type="user",
            resource_id=user.id,
        )
        issued = await self._start_session(user, user_agent)
        await self.session.commit()
        return issued

    async def login(self, data: LoginRequest, user_agent: str | None) -> IssuedTokens:
        password = data.password.get_secret_value()
        user = await self.session.scalar(select(User).where(User.email == data.email))
        if user is None:
            self.passwords.verify_dummy(password)  # same timing as a wrong password
            await self._record_failed_login(None, "unknown_email")
            raise AuthenticationError(INVALID_CREDENTIALS, code="invalid_credentials")
        if not self.passwords.verify(user.password_hash, password):
            await self._record_failed_login(user.id, "wrong_password")
            raise AuthenticationError(INVALID_CREDENTIALS, code="invalid_credentials")
        # Only revealed to someone who knows the correct password.
        if not user.is_active:
            await self._record_failed_login(user.id, "account_disabled")
            raise PermissionDeniedError("This account is disabled.", code="account_disabled")

        if self.passwords.needs_rehash(user.password_hash):
            user.password_hash = self.passwords.hash(password)
        user.last_login_at = self._now()
        issued = await self._start_session(user, user_agent)
        record_event(
            self.session,
            AuditEventType.LOGIN_SUCCEEDED,
            actor_user_id=user.id,
            resource_type="user",
            resource_id=user.id,
        )
        await self.session.commit()
        return issued

    async def record_login_throttled(self) -> None:
        # No user id: the throttle is keyed by email and must not reveal
        # whether that email has an account.
        record_event(self.session, AuditEventType.LOGIN_THROTTLED, actor_user_id=None)
        await self.session.commit()

    async def _record_failed_login(self, user_id: uuid.UUID | None, reason: str) -> None:
        record_event(
            self.session,
            AuditEventType.LOGIN_FAILED,
            actor_user_id=user_id,
            resource_type="user" if user_id else None,
            resource_id=user_id,
            metadata={"reason": reason},
        )
        await self.session.commit()

    # --- refresh / logout --------------------------------------------------

    async def refresh(self, raw_refresh_token: str | None) -> IssuedTokens:
        if not raw_refresh_token:
            raise AuthenticationError("No refresh token.", code="refresh_token_missing")
        row = (
            await self.session.execute(
                select(RefreshToken, AuthSession, User)
                .join(AuthSession, AuthSession.id == RefreshToken.session_id)
                .join(User, User.id == AuthSession.user_id)
                .where(RefreshToken.token_hash == hash_opaque_token(raw_refresh_token))
                # Row lock: two simultaneous refreshes with one token cannot both win.
                .with_for_update(of=RefreshToken)
            )
        ).first()
        invalid = AuthenticationError("Refresh token is invalid.", code="invalid_refresh_token")
        if row is None:
            raise invalid
        token, auth_session, user = row
        now = self._now()

        if token.used_at is not None:
            # Reuse of a rotated token: assume theft and end the whole session.
            if auth_session.revoked_at is None:
                auth_session.revoked_at = now
                auth_session.revoked_reason = "refresh_token_reuse"
                record_event(
                    self.session,
                    AuditEventType.REFRESH_TOKEN_REUSE,
                    actor_user_id=user.id,
                    resource_type="auth_session",
                    resource_id=auth_session.id,
                )
                await self.session.commit()
                logger.warning(
                    "Refresh token reuse detected; session revoked",
                    extra={"user_id": str(user.id), "session_id": str(auth_session.id)},
                )
            raise invalid
        if (
            auth_session.revoked_at is not None
            or auth_session.expires_at <= now
            or token.expires_at <= now
        ):
            raise invalid
        if not user.is_active:
            raise AuthenticationError("This account is disabled.", code="account_disabled")

        token.used_at = now
        auth_session.last_used_at = now
        refresh, refresh_expires = await self._issue_refresh_token(auth_session)
        access, _ = self.tokens.create_access_token(user.id, auth_session.id)
        await self.session.commit()
        return IssuedTokens(
            access_token=access,
            access_expires_in=int(self.tokens.access_token_ttl.total_seconds()),
            refresh_token=refresh,
            refresh_expires_at=refresh_expires,
            user=user,
        )

    async def logout(
        self, raw_refresh_token: str | None, access_session_id: uuid.UUID | None
    ) -> None:
        """Revoke the session identified by the refresh cookie and/or access token."""
        session_ids: set[uuid.UUID] = set()
        if access_session_id is not None:
            session_ids.add(access_session_id)
        if raw_refresh_token:
            found = await self.session.scalar(
                select(RefreshToken.session_id).where(
                    RefreshToken.token_hash == hash_opaque_token(raw_refresh_token)
                )
            )
            if found is not None:
                session_ids.add(found)
        if not session_ids:
            return
        sessions = await self.session.scalars(
            select(AuthSession).where(
                AuthSession.id.in_(session_ids), AuthSession.revoked_at.is_(None)
            )
        )
        for auth_session in sessions:
            auth_session.revoked_at = self._now()
            auth_session.revoked_reason = "logout"
            record_event(
                self.session,
                AuditEventType.LOGOUT,
                actor_user_id=auth_session.user_id,
                resource_type="auth_session",
                resource_id=auth_session.id,
            )
        await self.session.commit()

    # --- passwords ---------------------------------------------------------

    async def request_password_reset(self, email: str, email_sender: EmailSender) -> None:
        """Create a one-time reset token and email the link.

        Callers must respond identically whether or not the account exists.
        """
        user = await self.session.scalar(select(User).where(User.email == email))
        if user is None or not user.is_active:
            return
        now = self._now()
        # Only the newest link works: older unused tokens are retired.
        await self.session.execute(
            update(PasswordResetToken)
            .where(PasswordResetToken.user_id == user.id, PasswordResetToken.used_at.is_(None))
            .values(used_at=now)
        )
        raw = new_opaque_token()
        self.session.add(
            PasswordResetToken(
                user_id=user.id,
                token_hash=hash_opaque_token(raw),
                expires_at=now + timedelta(minutes=self.settings.password_reset_ttl_minutes),
            )
        )
        record_event(
            self.session,
            AuditEventType.PASSWORD_RESET_REQUESTED,
            actor_user_id=user.id,
            resource_type="user",
            resource_id=user.id,
            metadata={"delivery": email_sender.delivery},
        )
        await self.session.commit()

        # The token is in the URL *fragment* (#...), which browsers never send
        # to servers, so it does not end up in access logs or Referer headers.
        link = f"{str(self.settings.frontend_base_url).rstrip('/')}/reset-password#token={raw}"
        await email_sender.send(
            EmailMessage(
                to=user.email,
                subject="Reset your REVNEX password",
                body=(
                    f"Hi {user.first_name},\n\n"
                    "Someone asked to reset the password for your REVNEX account.\n"
                    f"Open this link within {self.settings.password_reset_ttl_minutes} minutes "
                    f"to choose a new password:\n\n{link}\n\n"
                    "If this wasn't you, you can ignore this email; your password is unchanged."
                ),
            )
        )

    async def reset_password(self, data: ResetPasswordRequest) -> str:
        """Set the new password; returns the account's email (to clear its login throttle)."""
        row = (
            await self.session.execute(
                select(PasswordResetToken, User)
                .join(User, User.id == PasswordResetToken.user_id)
                .where(PasswordResetToken.token_hash == hash_opaque_token(data.token))
                .with_for_update(of=PasswordResetToken)
            )
        ).first()
        now = self._now()
        if (
            row is None
            or row[0].used_at is not None
            or row[0].expires_at <= now
            or not row[1].is_active
        ):
            raise AppError(
                "This password reset link is invalid or has expired. Request a new one.",
                code="invalid_reset_token",
            )
        reset_token, user = row
        reset_token.used_at = now
        user.password_hash = self.passwords.hash(data.new_password.get_secret_value())
        # Whoever had the old password must not stay signed in anywhere.
        await self._revoke_sessions(user.id, "password_reset")
        record_event(
            self.session,
            AuditEventType.PASSWORD_RESET_COMPLETED,
            actor_user_id=user.id,
            resource_type="user",
            resource_id=user.id,
        )
        await self.session.commit()
        return user.email

    async def change_password(
        self, user: User, current_session_id: uuid.UUID, data: ChangePasswordRequest
    ) -> None:
        if not self.passwords.verify(user.password_hash, data.current_password.get_secret_value()):
            raise AppError("The current password is incorrect.", code="invalid_current_password")
        new_password = data.new_password.get_secret_value()
        if self.passwords.verify(user.password_hash, new_password):
            raise AppError(
                "The new password must be different from the current one.",
                code="password_unchanged",
            )
        user.password_hash = self.passwords.hash(new_password)
        # Sign out every OTHER device; this one stays signed in.
        await self._revoke_sessions(user.id, "password_changed", except_session=current_session_id)
        record_event(
            self.session,
            AuditEventType.PASSWORD_CHANGED,
            actor_user_id=user.id,
            resource_type="user",
            resource_id=user.id,
        )
        await self.session.commit()

    # --- signed-in devices (sessions) -------------------------------------

    async def list_sessions(self, user: User, current_session_id: uuid.UUID) -> list[SessionRead]:
        """The user's sessions that can still be used (not revoked, not expired)."""
        rows = await self.session.scalars(
            select(AuthSession)
            .where(
                AuthSession.user_id == user.id,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > func.now(),
            )
            .order_by(AuthSession.last_used_at.desc().nulls_last(), AuthSession.id)
        )
        return [
            SessionRead(
                id=row.id,
                created_at=row.created_at,
                last_used_at=row.last_used_at,
                expires_at=row.expires_at,
                user_agent=row.user_agent,
                current=row.id == current_session_id,
            )
            for row in rows
        ]

    async def revoke_session(self, user: User, session_id: uuid.UUID) -> None:
        """Sign out one of the user's devices (its tokens stop working immediately)."""
        auth_session = await self.session.scalar(
            select(AuthSession)
            .where(
                AuthSession.id == session_id,
                # Only your own sessions: someone else's id is simply "not found".
                AuthSession.user_id == user.id,
                AuthSession.revoked_at.is_(None),
            )
            .with_for_update()
        )
        if auth_session is None:
            raise NotFoundError("Session not found.")
        auth_session.revoked_at = self._now()
        auth_session.revoked_reason = "revoked_by_user"
        record_event(
            self.session,
            AuditEventType.SESSION_REVOKED,
            actor_user_id=user.id,
            resource_type="auth_session",
            resource_id=auth_session.id,
        )
        await self.session.commit()

    async def revoke_other_sessions(self, user: User, current_session_id: uuid.UUID) -> int:
        revoked = await self._revoke_sessions(
            user.id, "revoked_by_user", except_session=current_session_id
        )
        record_event(
            self.session,
            AuditEventType.OTHER_SESSIONS_REVOKED,
            actor_user_id=user.id,
            resource_type="user",
            resource_id=user.id,
            metadata={"revoked": revoked},
        )
        await self.session.commit()
        return revoked

    # --- current user ------------------------------------------------------

    async def me(self, user: User) -> MeResponse:
        rows = await organizations.list_user_organizations(self.session, user.id)
        return MeResponse(
            user=UserRead.model_validate(user),
            memberships=[
                MembershipSummary(
                    membership_id=membership.id,
                    organization_id=organization.id,
                    organization_name=organization.name,
                    organization_slug=organization.slug,
                    role=membership.role,
                    status=membership.status,
                    permissions=sorted(p.value for p in permissions_for(membership.role)),
                )
                for organization, membership in rows
            ],
        )
