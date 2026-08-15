"""Fernet symmetric encryption for the per-user GitHub OAuth token stored
at rest (users.encrypted_oauth_token — see app/services/user_store.py).

Lazily initialized: importing this module (or any module that imports it)
never crashes just because ENCRYPTION_KEY isn't set in an environment that
doesn't actually need it (test collection, a host script that never
touches a stored token) — the same lazy-singleton shape as
app/core/embeddings.py's model loading.
"""

from cryptography.fernet import Fernet

from app.core.config import settings


class EncryptionKeyNotConfigured(RuntimeError):
    pass


_fernet: Fernet | None = None


def _get_fernet() -> Fernet:
    global _fernet
    if _fernet is None:
        if not settings.encryption_key:
            raise EncryptionKeyNotConfigured(
                "ENCRYPTION_KEY is not set — required to store or read a per-user GitHub OAuth "
                'token. Generate one with: python -c "from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())"'
            )
        _fernet = Fernet(settings.encryption_key.encode())
    return _fernet


def encrypt_token(token: str) -> str:
    return _get_fernet().encrypt(token.encode()).decode()


def decrypt_token(encrypted: str) -> str:
    return _get_fernet().decrypt(encrypted.encode()).decode()
