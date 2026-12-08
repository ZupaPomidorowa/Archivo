"""Encrypting users' third-party API keys at rest.

A key is stored as a Fernet token (AES-128-CBC with an HMAC) made with a key derived from
`OCR_SESSION_SECRET`, so a copy of the database alone does not reveal it. Anyone holding both the
database and the application secret can decrypt it, because the worker must use the key. Changing
the session secret makes saved keys unreadable; users enter them again. The plain key is never
logged, returned by the API, or copied onto a job.
"""

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken


class SecretBox:
    def __init__(self, settings):
        seed = settings.session_secret.get_secret_value().encode()
        digest = hashlib.sha256(b"ocr-archive-api-keys-v1\0" + seed).digest()
        self._fernet = Fernet(base64.urlsafe_b64encode(digest))

    def encrypt(self, value: str) -> str:
        return self._fernet.encrypt(value.encode()).decode()

    def decrypt(self, token: str) -> str | None:
        """The plain value, or None if the token is damaged or made with another secret."""
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except (InvalidToken, ValueError):
            return None
