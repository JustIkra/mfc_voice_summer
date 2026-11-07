from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import string
import unicodedata

from auth.domain import AuthError


class PasswordPolicy:
    def validate(self, password: str) -> None:
        if not 15 <= len(password) <= 1024:
            raise AuthError(422, "Пароль должен содержать минимум 15 символов", "password_length")
        if any(ch.isspace() or unicodedata.category(ch).startswith("C") for ch in password):
            raise AuthError(
                422,
                "Пароль не должен содержать пробелы или управляющие символы",
                "password_characters",
            )
        if not any(not ch.isalnum() for ch in password):
            raise AuthError(422, "Добавьте минимум один спецсимвол", "password_special_required")


class PasswordHasher:
    def __init__(self, iterations: int = 600000) -> None:
        if not 1000 <= iterations <= 2000000:
            raise ValueError("PBKDF2 iteration count outside supported bounds")
        self.iterations = iterations

    def hash(self, password: str) -> str:
        salt = secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, self.iterations)
        return f"pbkdf2_sha256${self.iterations}${salt.hex()}${digest.hex()}"

    def valid_encoding(self, encoded: str) -> bool:
        try:
            name, rounds, salt, digest = encoded.split("$")
            return (
                name == "pbkdf2_sha256"
                and 1000 <= int(rounds) <= 2000000
                and len(bytes.fromhex(salt)) >= 16
                and len(salt) <= 128
                and len(bytes.fromhex(digest)) == 32
            )
        except (ValueError, TypeError):
            return False

    def verify(self, password: str, encoded: str) -> bool:
        if not self.valid_encoding(encoded) or len(password) > 1024:
            return False
        _, rounds, salt, digest = encoded.split("$")
        try:
            encoded_password = password.encode()
        except UnicodeError:
            return False
        calculated = hashlib.pbkdf2_hmac(
            "sha256", encoded_password, bytes.fromhex(salt), int(rounds)
        )
        return hmac.compare_digest(calculated, bytes.fromhex(digest))


def normalize_username(value: str) -> str:
    username = value.strip().casefold()
    if re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,63}", username) is None:
        raise AuthError(
            422,
            "Логин: от 3 до 64 латинских букв, цифр, точек, дефисов или подчёркиваний",
            "username_invalid",
        )
    return username


def temporary_password() -> str:
    alphabet = string.ascii_letters + string.digits + "!@#$%&*+-_=?"
    while True:
        value = "".join(secrets.choice(alphabet) for _ in range(20))
        if (
            any(c.islower() for c in value)
            and any(c.isupper() for c in value)
            and any(c.isdigit() for c in value)
            and any(not c.isalnum() for c in value)
        ):
            return value
