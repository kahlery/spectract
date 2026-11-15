"""Bring-your-own-key storage.

API keys (LLM provider, GitHub) are entered in the UI, encrypted with a server secret and stored in the
database. They are never sent back to the browser (only a masked hint), never written to logs and never
passed to the processes that run the merge request's code.
"""

from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .config import settings


def _fernet() -> Fernet:
    secret = os.environ.get("SPECTRACT_SECRET_KEY", "")
    if not secret:
        path: Path = settings.data_dir / "secret.key"
        if path.exists():
            secret = path.read_text().strip()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            secret = base64.urlsafe_b64encode(os.urandom(32)).decode()
            path.write_text(secret)
            path.chmod(0o600)
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
    return Fernet(key)


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(token: str) -> str | None:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        return None


def mask(value: str | None) -> str | None:
    if not value:
        return None
    return f"{value[:6]}…{value[-4:]}" if len(value) > 12 else "…" + value[-2:]
