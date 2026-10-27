"""Encryption at rest for secrets (API keys, OAuth tokens).

The encryption key lives in the macOS Keychain; on other systems, or if the
Keychain is unavailable, in a file only the current user can read.
"""

import logging
import platform
import subprocess

from cryptography.fernet import Fernet

from .paths import DATA

log = logging.getLogger("jarvis.vault")

KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT = "kairos-vault", "kairos"
KEY_FILE = DATA / "vault.key"
_fernet: Fernet | None = None


def _keychain_key() -> bytes | None:
    if platform.system() != "Darwin":
        return None
    base = ["security", "-a", KEYCHAIN_ACCOUNT, "-s", KEYCHAIN_SERVICE]
    found = subprocess.run(["security", "find-generic-password", *base[1:], "-w"], capture_output=True, text=True)
    if found.returncode == 0 and found.stdout.strip():
        return found.stdout.strip().encode()
    key = Fernet.generate_key()
    added = subprocess.run(["security", "add-generic-password", *base[1:], "-w", key.decode(), "-U"], capture_output=True)
    if added.returncode == 0:
        return key
    log.warning("Keychain unavailable, falling back to %s", KEY_FILE)
    return None


def _file_key() -> bytes:
    if KEY_FILE.exists():
        return KEY_FILE.read_bytes().strip()
    key = Fernet.generate_key()
    KEY_FILE.write_bytes(key)
    KEY_FILE.chmod(0o600)
    return key


def _cipher() -> Fernet:
    global _fernet
    if _fernet is None:
        _fernet = Fernet(_keychain_key() or _file_key())
    return _fernet


def encrypt(text: str) -> bytes:
    return _cipher().encrypt(text.encode())


def decrypt(blob: bytes) -> str:
    return _cipher().decrypt(blob).decode()
