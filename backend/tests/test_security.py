"""Unit tests for password hashing, JWT access tokens and opaque tokens."""

import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.core.exceptions import AuthenticationError
from app.modules.identity.security import (
    PasswordService,
    TokenService,
    hash_opaque_token,
    new_opaque_token,
)
from tests.conftest import TEST_JWT_SECRET, make_settings


@pytest.fixture
def passwords() -> PasswordService:
    return PasswordService(make_settings())


@pytest.fixture
def tokens() -> TokenService:
    return TokenService(make_settings())


class TestPasswords:
    def test_hash_is_argon2id_and_never_the_plaintext(self, passwords: PasswordService) -> None:
        hashed = passwords.hash("correct horse battery staple")
        assert hashed.startswith("$argon2id$")
        assert "correct horse" not in hashed

    def test_same_password_hashes_differently_each_time(self, passwords: PasswordService) -> None:
        assert passwords.hash("same-password-123") != passwords.hash("same-password-123")

    def test_verify(self, passwords: PasswordService) -> None:
        hashed = passwords.hash("correct horse battery staple")
        assert passwords.verify(hashed, "correct horse battery staple") is True
        assert passwords.verify(hashed, "wrong horse battery staple") is False

    def test_verify_never_raises_on_garbage_hash(self, passwords: PasswordService) -> None:
        assert passwords.verify("not-a-hash", "anything") is False

    def test_weaker_hash_needs_rehash(self) -> None:
        weak = PasswordService(make_settings(password_hash_memory_kib=1024))
        strong = PasswordService(make_settings(password_hash_memory_kib=2048))
        assert strong.needs_rehash(weak.hash("some-password-1")) is True
        assert strong.needs_rehash(strong.hash("some-password-1")) is False


class TestAccessTokens:
    def test_round_trip(self, tokens: TokenService) -> None:
        user_id, session_id = uuid.uuid4(), uuid.uuid4()
        token, expires_at = tokens.create_access_token(user_id, session_id)
        claims = tokens.decode_access_token(token)
        assert claims.user_id == user_id
        assert claims.session_id == session_id
        assert claims.token_id
        assert abs((expires_at - claims.expires_at).total_seconds()) < 1

    def test_claims_contain_identity_only(self, tokens: TokenService) -> None:
        token, _ = tokens.create_access_token(uuid.uuid4(), uuid.uuid4())
        payload = jwt.decode(token, options={"verify_signature": False})
        assert set(payload) == {"sub", "sid", "typ", "jti", "iat", "nbf", "exp", "iss", "aud"}
        assert payload["typ"] == "access"
        # Roles/organizations are resolved server-side, never trusted from the token.
        assert "role" not in payload and "org" not in payload

    def test_each_token_has_a_unique_id(self, tokens: TokenService) -> None:
        user_id, session_id = uuid.uuid4(), uuid.uuid4()
        first, _ = tokens.create_access_token(user_id, session_id)
        second, _ = tokens.create_access_token(user_id, session_id)
        assert (
            tokens.decode_access_token(first).token_id
            != tokens.decode_access_token(second).token_id
        )

    def test_expired_token_rejected(self, tokens: TokenService) -> None:
        long_ago = datetime.now(UTC) - timedelta(hours=2)
        token, _ = tokens.create_access_token(uuid.uuid4(), uuid.uuid4(), now=long_ago)
        with pytest.raises(AuthenticationError) as excinfo:
            tokens.decode_access_token(token)
        assert excinfo.value.code == "token_expired"

    def test_wrong_signature_rejected(self) -> None:
        other = TokenService(make_settings(jwt_secret_key="another-secret-0123456789-abcdefghijkl"))
        token, _ = other.create_access_token(uuid.uuid4(), uuid.uuid4())
        with pytest.raises(AuthenticationError) as excinfo:
            TokenService(make_settings()).decode_access_token(token)
        assert excinfo.value.code == "invalid_token"

    def test_alg_none_rejected(self, tokens: TokenService) -> None:
        now = int(datetime.now(UTC).timestamp())
        unsigned = jwt.encode(
            {
                "sub": str(uuid.uuid4()),
                "sid": str(uuid.uuid4()),
                "typ": "access",
                "jti": "x",
                "iat": now,
                "exp": now + 600,
                "iss": "revnex",
                "aud": "revnex-api",
            },
            key=None,
            algorithm="none",
        )
        with pytest.raises(AuthenticationError):
            tokens.decode_access_token(unsigned)

    @pytest.mark.parametrize(
        ("claim", "value"),
        [("aud", "another-api"), ("iss", "someone-else"), ("typ", "refresh")],
    )
    def test_wrong_audience_issuer_or_type_rejected(
        self, tokens: TokenService, claim: str, value: str
    ) -> None:
        now = int(datetime.now(UTC).timestamp())
        claims = {
            "sub": str(uuid.uuid4()),
            "sid": str(uuid.uuid4()),
            "typ": "access",
            "jti": "x",
            "iat": now,
            "exp": now + 600,
            "iss": "revnex",
            "aud": "revnex-api",
            claim: value,
        }
        token = jwt.encode(claims, TEST_JWT_SECRET, algorithm="HS256")
        with pytest.raises(AuthenticationError):
            tokens.decode_access_token(token)

    def test_garbage_rejected(self, tokens: TokenService) -> None:
        with pytest.raises(AuthenticationError):
            tokens.decode_access_token("not.a.jwt")


class TestOpaqueTokens:
    def test_tokens_are_long_random_and_unique(self) -> None:
        values = {new_opaque_token() for _ in range(100)}
        assert len(values) == 100
        assert all(len(v) >= 43 for v in values)  # 32 bytes, base64url

    def test_hash_is_sha256_hex_and_not_the_token(self) -> None:
        token = new_opaque_token()
        digest = hash_opaque_token(token)
        assert len(digest) == 64
        assert token not in digest
        assert hash_opaque_token(token) == digest
