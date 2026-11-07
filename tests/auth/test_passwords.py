from __future__ import annotations

import pytest

from auth.domain import AuthError
from auth.passwords import PasswordHasher, PasswordPolicy, temporary_password


@pytest.mark.parametrize(
    "password", ["short!", "LongWithoutSpecial123", "Long password!123", "LongPassword123\x00"]
)
def test_password_policy_rejects_invalid_input(password: str) -> None:
    with pytest.raises(AuthError):
        PasswordPolicy().validate(password)


def test_password_policy_accepts_exact_fifteen_and_generated_credentials() -> None:
    PasswordPolicy().validate("Abcdefghijklm1!")
    values = {temporary_password() for _ in range(20)}
    assert len(values) == 20
    for value in values:
        PasswordPolicy().validate(value)
        assert len(value) >= 16
        assert any(c.isupper() for c in value)
        assert any(c.islower() for c in value)
        assert any(c.isdigit() for c in value)


def test_salted_hashes_use_hex_format_and_constant_time_verification() -> None:
    hasher = PasswordHasher(iterations=1000)
    first = hasher.hash("LongTestPassword!123")
    second = hasher.hash("LongTestPassword!123")
    assert first != second
    name, iterations, salt, digest = first.split("$")
    assert name == "pbkdf2_sha256" and iterations == "1000"
    assert len(bytes.fromhex(salt)) >= 16 and len(bytes.fromhex(digest)) == 32
    assert hasher.verify("LongTestPassword!123", first)
    assert not hasher.verify("WrongPassword!123", first)
    assert not hasher.verify("\ud800", first)
    for broken in ("bad", "pbkdf2_sha256$999999999999$x$x", "pbkdf2_sha256$1000$00$00"):
        assert not hasher.verify("LongTestPassword!123", broken)
