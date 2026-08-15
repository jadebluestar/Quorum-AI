import pytest

from app.core.encryption import EncryptionKeyNotConfigured, decrypt_token, encrypt_token
import app.core.encryption as encryption_module


def test_encrypt_then_decrypt_roundtrips():
    encrypted = encrypt_token("gh-real-oauth-token")

    assert encrypted != "gh-real-oauth-token"
    assert decrypt_token(encrypted) == "gh-real-oauth-token"


def test_raises_a_clear_error_when_key_is_not_configured(monkeypatch):
    monkeypatch.setattr("app.core.encryption.settings.encryption_key", "")
    monkeypatch.setattr(encryption_module, "_fernet", None)  # force re-init past the lazy cache

    with pytest.raises(EncryptionKeyNotConfigured):
        encrypt_token("anything")
