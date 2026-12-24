"""Encryption at rest for connection credentials.

The key comes from CONNECTOR_ENC_KEY in .env. Generate one with:
    python -m src.connectors.crypto
"""

from __future__ import annotations

import json
import os

from cryptography.fernet import Fernet
from dotenv import load_dotenv


def generate_key() -> str:
    return Fernet.generate_key().decode()


def _fernet() -> Fernet:
    load_dotenv()
    key = os.getenv("CONNECTOR_ENC_KEY")
    if not key:
        raise RuntimeError(
            "CONNECTOR_ENC_KEY is not set. Generate one with "
            "`python -m src.connectors.crypto` and add it to .env."
        )
    return Fernet(key.encode())


def encrypt_credentials(credentials: dict) -> str:
    return _fernet().encrypt(json.dumps(credentials).encode()).decode()


def decrypt_credentials(blob: str) -> dict:
    return json.loads(_fernet().decrypt(blob.encode()).decode())


if __name__ == "__main__":
    print(generate_key())
