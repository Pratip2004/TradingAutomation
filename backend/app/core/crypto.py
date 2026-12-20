"""Fernet encryption for secrets at rest (access token)."""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken


class SecretCipher:
    def __init__(self, key: str) -> None:
        if not key:
            raise ValueError("FERNET_KEY is not set")
        self._f = Fernet(key.encode())

    def encrypt(self, plaintext: str) -> str:
        return self._f.encrypt(plaintext.encode()).decode()

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self._f.decrypt(ciphertext.encode()).decode()
        except InvalidToken as e:
            raise ValueError("cannot decrypt: wrong FERNET_KEY or corrupted value") from e
