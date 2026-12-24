"""Credential encryption at rest."""

import pytest

from src.connectors import crypto


@pytest.fixture(autouse=True)
def no_dotenv(monkeypatch):
    """Keep .env out of these tests — the key comes from the environment only."""
    monkeypatch.setattr(crypto, "load_dotenv", lambda *a, **k: None)


def test_roundtrip(monkeypatch):
    monkeypatch.setenv("CONNECTOR_ENC_KEY", crypto.generate_key())
    blob = crypto.encrypt_credentials({"api_key": "super-secret"})
    assert "super-secret" not in blob
    assert crypto.decrypt_credentials(blob) == {"api_key": "super-secret"}


def test_missing_key_raises(monkeypatch):
    monkeypatch.delenv("CONNECTOR_ENC_KEY", raising=False)
    with pytest.raises(RuntimeError, match="CONNECTOR_ENC_KEY"):
        crypto.encrypt_credentials({"api_key": "x"})


def test_wrong_key_cannot_decrypt(monkeypatch):
    monkeypatch.setenv("CONNECTOR_ENC_KEY", crypto.generate_key())
    blob = crypto.encrypt_credentials({"api_key": "super-secret"})
    monkeypatch.setenv("CONNECTOR_ENC_KEY", crypto.generate_key())
    with pytest.raises(Exception):
        crypto.decrypt_credentials(blob)
