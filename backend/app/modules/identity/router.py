"""/api/v1/auth endpoints.

Refresh-token cookie
--------------------
``revnex_refresh`` is HttpOnly (JavaScript cannot read it, so an XSS bug
cannot steal it), SameSite=Strict, Secure outside local development, and
scoped to ``/api/v1/auth`` so it is not sent with any other request.

CSRF
----
The two endpoints that act on the cookie (refresh, logout) are protected by
three independent checks:

1. SameSite=Strict: browsers do not attach the cookie to cross-site requests.
2. The header ``X-Requested-With: revnex-web``. Browsers only let a page add
   custom headers to cross-origin requests after a CORS preflight, which our
   explicit CORS allow-list rejects for foreign sites.
3. When the browser sends ``Origin`` (or ``Sec-Fetch-Site``), it must be one
   of CORS_ORIGINS (or same-origin).

Login throttling
----------------
Besides the per-IP and per-email attempt limits, repeated FAILED sign-ins
for one email temporarily block that account (``LoginFailureThrottle``).
"""

import logging
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Cookie, Depends, Header, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import Settings, get_settings
from app.core.email import EmailSender, get_email_sender
from app.core.exceptions import AppError, AuthenticationError, PermissionDeniedError
from app.core.rate_limit import (
    LoginFailureThrottle,
    RateLimiter,
    client_ip,
    enforce_rate_limit,
    get_rate_limiter,
)
from app.db.session import Database, DbSession, get_database
from app.modules.identity.dependencies import (
    CurrentAuthDep,
    PasswordServiceDep,
    TokenServiceDep,
)
from app.modules.identity.schemas import (
    AuthTokenResponse,
    ChangePasswordRequest,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    LoginRequest,
    MeResponse,
    RegisterRequest,
    ResetPasswordRequest,
    RevokeSessionsResponse,
    SessionRead,
    UserRead,
)
from app.modules.identity.security import PasswordService, TokenService
from app.modules.identity.service import AuthService, IssuedTokens
from app.schemas.common import MessageResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_COOKIE = "revnex_refresh"
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "revnex-web"

SettingsDep = Annotated[Settings, Depends(get_settings)]
LimiterDep = Annotated[RateLimiter, Depends(get_rate_limiter)]
_optional_bearer = HTTPBearer(auto_error=False)

_AUTH_ERRORS: dict[int | str, dict[str, str]] = {
    401: {"description": "Not authenticated / token invalid"},
    429: {"description": "Too many attempts"},
}


def _cookie_path(settings: Settings) -> str:
    return f"{settings.api_v1_prefix}/auth"


def _set_refresh_cookie(response: Response, settings: Settings, issued: IssuedTokens) -> None:
    max_age = int((issued.refresh_expires_at - datetime.now(UTC)).total_seconds())
    response.set_cookie(
        REFRESH_COOKIE,
        issued.refresh_token,
        max_age=max(max_age, 0),
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
        path=_cookie_path(settings),
    )


def _clear_refresh_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        REFRESH_COOKIE,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
        path=_cookie_path(settings),
    )


def _token_response(
    response: Response, settings: Settings, issued: IssuedTokens
) -> AuthTokenResponse:
    _set_refresh_cookie(response, settings, issued)
    response.headers["Cache-Control"] = "no-store"
    return AuthTokenResponse(
        access_token=issued.access_token,
        expires_in=issued.access_expires_in,
        user=UserRead.model_validate(issued.user),
    )


def require_csrf_header(
    request: Request,
    settings: SettingsDep,
    x_requested_with: Annotated[str | None, Header(alias=CSRF_HEADER)] = None,
) -> None:
    if x_requested_with != CSRF_VALUE:
        raise AppError(f"Missing {CSRF_HEADER}: {CSRF_VALUE} header.", code="csrf_check_failed")
    # Defence in depth: a browser always tells us where a request comes from.
    origin = request.headers.get("origin")
    if origin is not None and origin.rstrip("/") not in settings.cors_origins:
        raise PermissionDeniedError("Request origin is not allowed.", code="origin_not_allowed")
    if request.headers.get("sec-fetch-site") == "cross-site" and origin is None:
        raise PermissionDeniedError("Cross-site request refused.", code="origin_not_allowed")


def _service(
    session: DbSession,
    settings: SettingsDep,
    passwords: PasswordServiceDep,
    tokens: TokenServiceDep,
) -> AuthService:
    return AuthService(session, settings, passwords, tokens)


AuthServiceDep = Annotated[AuthService, Depends(_service)]


def _login_throttle(limiter: LimiterDep, settings: SettingsDep) -> LoginFailureThrottle:
    return LoginFailureThrottle(
        limiter,
        limit=settings.login_failure_limit,
        window_seconds=settings.login_failure_window_seconds,
    )


LoginThrottleDep = Annotated[LoginFailureThrottle, Depends(_login_throttle)]


async def _limit(limiter: RateLimiter, settings: Settings, scope: str, identity: str) -> None:
    await enforce_rate_limit(
        limiter,
        f"{scope}:{identity}",
        limit=settings.auth_rate_limit_attempts,
        window_seconds=settings.auth_rate_limit_window_seconds,
    )


@router.post(
    "/register",
    response_model=AuthTokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an account and its first organization",
    responses={409: {"description": "Email already registered"}, **_AUTH_ERRORS},
)
async def register(
    data: RegisterRequest,
    request: Request,
    response: Response,
    service: AuthServiceDep,
    settings: SettingsDep,
    limiter: LimiterDep,
) -> AuthTokenResponse:
    await _limit(limiter, settings, "register:ip", client_ip(request))
    issued = await service.register(data, request.headers.get("user-agent"))
    return _token_response(response, settings, issued)


@router.post("/login", response_model=AuthTokenResponse, summary="Sign in", responses=_AUTH_ERRORS)
async def login(
    data: LoginRequest,
    request: Request,
    response: Response,
    service: AuthServiceDep,
    settings: SettingsDep,
    limiter: LimiterDep,
    throttle: LoginThrottleDep,
) -> AuthTokenResponse:
    # Per IP (one attacker, many accounts) and per account (many IPs, one account).
    await _limit(limiter, settings, "login:ip", client_ip(request))
    await _limit(limiter, settings, "login:email", data.email)
    try:
        await throttle.ensure_allowed(data.email)
    except AppError:
        logger.warning("Sign-in throttled after repeated failures")
        await service.record_login_throttled()
        raise
    try:
        issued = await service.login(data, request.headers.get("user-agent"))
    except AuthenticationError:
        await throttle.record_failure(data.email)
        raise
    await throttle.clear(data.email)
    return _token_response(response, settings, issued)


@router.post(
    "/refresh",
    response_model=AuthTokenResponse,
    summary="Exchange the refresh cookie for a new access token (rotates the cookie)",
    dependencies=[Depends(require_csrf_header)],
    responses=_AUTH_ERRORS,
)
async def refresh(
    request: Request,
    response: Response,
    service: AuthServiceDep,
    settings: SettingsDep,
    limiter: LimiterDep,
    refresh_cookie: Annotated[str | None, Cookie(alias=REFRESH_COOKIE)] = None,
) -> AuthTokenResponse:
    await enforce_rate_limit(
        limiter,
        f"refresh:ip:{client_ip(request)}",
        limit=settings.auth_rate_limit_attempts * 10,
        window_seconds=settings.auth_rate_limit_window_seconds,
    )
    if not refresh_cookie:
        # Nobody is signed in on this browser (different from a session that ended).
        raise AuthenticationError("No refresh token.", code="refresh_token_missing")
    try:
        issued = await service.refresh(refresh_cookie)
    except AuthenticationError:
        # A dead cookie is useless to keep; clear it so the browser stops sending it.
        # (Raising discards `response`, so the error carries the Set-Cookie itself.)
        cleared = Response()
        _clear_refresh_cookie(cleared, settings)
        raise AuthenticationError(
            "Your session has ended. Please sign in again.",
            code="invalid_refresh_token",
            headers={"WWW-Authenticate": "Bearer", "Set-Cookie": cleared.headers["set-cookie"]},
        ) from None
    return _token_response(response, settings, issued)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Sign out this device (revokes its session)",
    dependencies=[Depends(require_csrf_header)],
)
async def logout(
    service: AuthServiceDep,
    settings: SettingsDep,
    tokens: TokenServiceDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_optional_bearer)],
    refresh_cookie: Annotated[str | None, Cookie(alias=REFRESH_COOKIE)] = None,
) -> Response:
    session_id = None
    if credentials is not None:
        try:
            session_id = tokens.decode_access_token(credentials.credentials).session_id
        except AuthenticationError:
            session_id = None  # an expired access token must not block logout
    await service.logout(refresh_cookie, session_id)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_refresh_cookie(response, settings)
    return response


async def _request_reset_in_background(
    database: Database,
    settings: Settings,
    passwords: PasswordService,
    tokens: TokenService,
    email: str,
    email_sender: EmailSender,
) -> None:
    try:
        async with database.session_factory() as session:
            await AuthService(session, settings, passwords, tokens).request_password_reset(
                email, email_sender
            )
    except Exception:
        logger.exception("Password reset request could not be processed")


@router.post(
    "/forgot-password",
    response_model=ForgotPasswordResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Request a password-reset email",
    responses={429: _AUTH_ERRORS[429]},
)
async def forgot_password(
    data: ForgotPasswordRequest,
    request: Request,
    background: BackgroundTasks,
    settings: SettingsDep,
    limiter: LimiterDep,
    passwords: PasswordServiceDep,
    tokens: TokenServiceDep,
    database: Annotated[Database, Depends(get_database)],
    email_sender: Annotated[EmailSender, Depends(get_email_sender)],
) -> ForgotPasswordResponse:
    await _limit(limiter, settings, "forgot:ip", client_ip(request))
    await _limit(limiter, settings, "forgot:email", data.email)
    # The lookup runs after the response is sent, so the response time is the
    # same whether or not the account exists (no account enumeration).
    background.add_task(
        _request_reset_in_background,
        database,
        settings,
        passwords,
        tokens,
        data.email,
        email_sender,
    )
    if email_sender.delivery == "disabled":
        message = (
            "Email delivery is not configured on this server, so no reset email can be sent. "
            "Contact your administrator."
        )
    else:
        message = "If an account exists for this email, a reset link has been sent."
    return ForgotPasswordResponse(message=message, delivery=email_sender.delivery)


@router.post(
    "/reset-password",
    response_model=MessageResponse,
    summary="Set a new password using a reset token",
    responses={400: {"description": "Invalid or expired token"}, 429: _AUTH_ERRORS[429]},
)
async def reset_password(
    data: ResetPasswordRequest,
    request: Request,
    service: AuthServiceDep,
    settings: SettingsDep,
    limiter: LimiterDep,
    throttle: LoginThrottleDep,
) -> MessageResponse:
    await _limit(limiter, settings, "reset:ip", client_ip(request))
    email = await service.reset_password(data)
    # Whoever proved control of the mailbox may sign in again right away.
    await throttle.clear(email)
    return MessageResponse(message="Your password has been reset. Please sign in.")


@router.get("/me", response_model=MeResponse, summary="The signed-in user and their organizations")
async def me(auth: CurrentAuthDep, service: AuthServiceDep) -> MeResponse:
    return await service.me(auth.user)


@router.post(
    "/change-password",
    response_model=MessageResponse,
    summary="Change your password (signs out your other devices)",
    responses=_AUTH_ERRORS,
)
async def change_password(
    data: ChangePasswordRequest,
    auth: CurrentAuthDep,
    service: AuthServiceDep,
    settings: SettingsDep,
    limiter: LimiterDep,
) -> MessageResponse:
    await _limit(limiter, settings, "change-password:user", str(auth.user.id))
    await service.change_password(auth.user, auth.session_id, data)
    return MessageResponse(message="Password changed. Your other devices have been signed out.")


@router.get(
    "/sessions",
    response_model=list[SessionRead],
    summary="Your signed-in devices (active sessions)",
    responses=_AUTH_ERRORS,
)
async def list_sessions(auth: CurrentAuthDep, service: AuthServiceDep) -> list[SessionRead]:
    return await service.list_sessions(auth.user, auth.session_id)


@router.delete(
    "/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Sign out one of your devices",
    responses={404: {"description": "No such active session of yours"}, **_AUTH_ERRORS},
)
async def revoke_session(
    session_id: uuid.UUID, auth: CurrentAuthDep, service: AuthServiceDep
) -> Response:
    await service.revoke_session(auth.user, session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/sessions/revoke-others",
    response_model=RevokeSessionsResponse,
    summary="Sign out all your other devices",
    responses=_AUTH_ERRORS,
)
async def revoke_other_sessions(
    auth: CurrentAuthDep, service: AuthServiceDep
) -> RevokeSessionsResponse:
    revoked = await service.revoke_other_sessions(auth.user, auth.session_id)
    return RevokeSessionsResponse(revoked=revoked)
