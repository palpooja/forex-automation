"""Encrypts the local extract cache at rest. The key is generated once per
Windows user and kept in Windows Credential Manager (via keyring), so another
user or a copied file cannot read it."""
from __future__ import annotations

from pathlib import Path

import keyring
from cryptography.fernet import Fernet

_SERVICE = "ForexAutomation"
_ACCOUNT = "cache-key"


def _fernet() -> Fernet:
    key = keyring.get_password(_SERVICE, _ACCOUNT)
    if key is None:
        key = Fernet.generate_key().decode("ascii")
        keyring.set_password(_SERVICE, _ACCOUNT, key)
    return Fernet(key.encode("ascii"))


def write_encrypted(path: Path, data: bytes) -> None:
    Path(path).write_bytes(_fernet().encrypt(data))


def read_encrypted(path: Path) -> bytes:
    return _fernet().decrypt(Path(path).read_bytes())
