"""Password hashing and token primitives.

* Passwords: Argon2id (memory-hard, the OWASP-recommended algorithm).
* Access tokens: signed JWTs, short-lived (default 15 min). They prove *who*
  the caller is; they never carry organization roles, which the server looks
  up on every request.
* Opaque tokens (refresh / password reset): 256 random bits, given to the
  client once. Only their SHA-256 hash is stored, so a database leak does not
  reveal usable tokens.
"""

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import Settings
from app.core.exceptions import AuthenticationError

ACCESS_TOKEN_TYPE = "access"  # noqa: S105 - a claim value, not a password


class PasswordService:
    def __init__(self, settings: Settings) -> None:
        self._hasher = PasswordHasher(
            time_cost=settings.password_hash_time_cost,
            memory_cost=settings.password_hash_memory_kib,
            parallelism=settings.password_hash_parallelism,
            type=Type.ID,
        )
        # Verifying against this when the email is unknown makes "no such user"
        # take as long as "wrong password", so timing does not reveal accounts.
        self._dummy_hash = self._hasher.hash(secrets.token_urlsafe(16))

    def hash(self, password: str) -> str:
        return self._hasher.hash(password)

    def verify(self, password_hash: str, password: str) -> bool:
        try:
            return self._hasher.verify(password_hash, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    def verify_dummy(self, password: str) -> None:
        self.verify(self._dummy_hash, password)

    def needs_rehash(self, password_hash: str) -> bool:
        """True when the hash was made with older/weaker parameters."""
        return self._hasher.check_needs_rehash(password_hash)


@dataclass(frozen=True, slots=True)
class AccessTokenClaims:
    user_id: uuid.UUID
    session_id: uuid.UUID
    token_id: str
    expires_at: datetime


class TokenService:
    def __init__(self, settings: Settings) -> None:
        self._secret = settings.jwt_secret_key
        self._algorithm = settings.jwt_algorithm
        self._issuer = settings.jwt_issuer
        self._audience = settings.jwt_audience
        self._ttl = timedelta(minutes=settings.access_token_ttl_minutes)

    @property
    def access_token_ttl(self) -> timedelta:
        return self._ttl

    def create_access_token(
        self, user_id: uuid.UUID, session_id: uuid.UUID, *, now: datetime | None = None
    ) -> tuple[str, datetime]:
        issued_at = now or datetime.now(UTC)
        expires_at = issued_at + self._ttl
        claims = {
            "sub": str(user_id),
            "sid": str(session_id),
            "typ": ACCESS_TOKEN_TYPE,
            "jti": uuid.uuid4().hex,
            "iat": int(issued_at.timestamp()),
            "nbf": int(issued_at.timestamp()),
            "exp": int(expires_at.timestamp()),
            "iss": self._issuer,
            "aud": self._audience,
        }
        token = jwt.encode(claims, self._secret.get_secret_value(), algorithm=self._algorithm)
        return token, expires_at

    def decode_access_token(self, token: str) -> AccessTokenClaims:
        """Validate signature, algorithm, expiry, issuer, audience and type.

        Raises ``AuthenticationError`` (never a library exception) on failure.
        """
        try:
            claims = jwt.decode(
                token,
                self._secret.get_secret_value(),
                # Pinning the algorithm list blocks "alg: none" and algorithm
                # confusion attacks.
                algorithms=[self._algorithm],
                issuer=self._issuer,
                audience=self._audience,
                options={"require": ["exp", "iat", "sub", "sid", "jti", "typ", "iss", "aud"]},
                leeway=5,
            )
        except jwt.ExpiredSignatureError as exc:
            raise AuthenticationError("Access token expired.", code="token_expired") from exc
        except jwt.PyJWTError as exc:
            raise AuthenticationError("Invalid access token.", code="invalid_token") from exc

        if claims.get("typ") != ACCESS_TOKEN_TYPE:
            raise AuthenticationError("Invalid access token.", code="invalid_token")
        try:
            user_id = uuid.UUID(str(claims["sub"]))
            session_id = uuid.UUID(str(claims["sid"]))
        except ValueError as exc:
            raise AuthenticationError("Invalid access token.", code="invalid_token") from exc
        return AccessTokenClaims(
            user_id=user_id,
            session_id=session_id,
            token_id=str(claims["jti"]),
            expires_at=datetime.fromtimestamp(int(claims["exp"]), tz=UTC),
        )


def new_opaque_token() -> str:
    """A URL-safe random token with 256 bits of entropy."""
    return secrets.token_urlsafe(32)


def hash_opaque_token(token: str) -> str:
    """SHA-256 hex digest. A fast hash is fine here (unlike passwords) because
    the input is already 256 random bits and cannot be guessed."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
