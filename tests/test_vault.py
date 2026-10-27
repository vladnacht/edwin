"""Encryption of secrets at rest: Fernet round trip, key storage (Keychain simulated), and the settings database."""

import stat
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet, InvalidToken

from jarvis import settings_store, vault


def test_a_secret_survives_a_round_trip(vault_key):
    blob = vault.encrypt("sk-ant-très-secret 🔑")
    assert vault.decrypt(blob) == "sk-ant-très-secret 🔑"


def test_the_encrypted_blob_does_not_contain_the_secret(vault_key):
    blob = vault.encrypt("sk-ant-visible")
    assert b"sk-ant-visible" not in blob
    assert blob != vault.encrypt("sk-ant-visible")  # a fresh nonce each time


def test_a_blob_cannot_be_read_with_another_key(vault_key, monkeypatch):
    blob = vault.encrypt("secret")
    monkeypatch.setattr(vault, "_fernet", Fernet(Fernet.generate_key()))
    with pytest.raises(InvalidToken):
        vault.decrypt(blob)


def test_without_a_keychain_the_key_lives_in_a_private_file_and_is_reused(monkeypatch, tmp_path):
    monkeypatch.setattr(vault, "_fernet", None)
    monkeypatch.setattr(vault, "_keychain_key", lambda: None)
    monkeypatch.setattr(vault, "KEY_FILE", tmp_path / "vault.key")
    blob = vault.encrypt("secret")
    assert stat.S_IMODE((tmp_path / "vault.key").stat().st_mode) == 0o600
    monkeypatch.setattr(vault, "_fernet", None)  # a new process: same file, same key
    assert vault.decrypt(blob) == "secret"


def test_the_keychain_is_not_used_outside_macos(monkeypatch):
    monkeypatch.setattr(vault, "platform", SimpleNamespace(system=lambda: "Linux"))
    assert vault._keychain_key() is None


def fake_security(monkeypatch, *, stored: str = "", can_add: bool = True) -> list[list[str]]:
    """Stands in for the `security` command of the macOS Keychain; returns the commands it received."""
    calls: list[list[str]] = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[1] == "find-generic-password":
            return SimpleNamespace(returncode=0 if stored else 44, stdout=stored + "\n" if stored else "")
        return SimpleNamespace(returncode=0 if can_add else 1)

    monkeypatch.setattr(vault, "platform", SimpleNamespace(system=lambda: "Darwin"))
    monkeypatch.setattr(vault, "subprocess", SimpleNamespace(run=run))
    return calls


def test_the_key_stored_in_the_keychain_is_returned(monkeypatch):
    key = Fernet.generate_key().decode()
    calls = fake_security(monkeypatch, stored=key)
    assert vault._keychain_key() == key.encode()
    assert [c[1] for c in calls] == ["find-generic-password"]


def test_a_new_key_is_added_to_the_keychain_the_first_time(monkeypatch):
    calls = fake_security(monkeypatch)
    key = vault._keychain_key()
    Fernet(key)  # a valid Fernet key
    assert [c[1] for c in calls] == ["find-generic-password", "add-generic-password"]
    assert key.decode() in calls[1]


def test_a_locked_keychain_falls_back_to_the_key_file(monkeypatch, tmp_path):
    fake_security(monkeypatch, can_add=False)
    monkeypatch.setattr(vault, "_fernet", None)
    monkeypatch.setattr(vault, "KEY_FILE", tmp_path / "vault.key")
    assert vault._keychain_key() is None
    vault.encrypt("secret")  # goes through _cipher(): Keychain unavailable → file key
    assert (tmp_path / "vault.key").exists()


def test_secrets_are_stored_encrypted_and_the_rest_in_clear(settings_db):
    settings_store.set_many({"CLAUDE_API_KEY": "sk-ant-visible", "ASSISTANT_NAME": "Edwin"})
    rows = {k: (bytes(v), s) for k, v, s in settings_db.execute("SELECT key, value, secret FROM settings")}
    assert rows["ASSISTANT_NAME"] == (b"Edwin", 0)
    secret, flagged = rows["CLAUDE_API_KEY"]
    assert flagged == 1
    assert b"sk-ant-visible" not in secret


def test_the_settings_are_read_back_decrypted(settings_db):
    settings_store.set_many({"CLAUDE_API_KEY": "sk-ant-visible", "ASSISTANT_NAME": "Edwin"})
    assert settings_store.get_all() == {"CLAUDE_API_KEY": "sk-ant-visible", "ASSISTANT_NAME": "Edwin"}


def test_saving_again_replaces_the_value(settings_db):
    settings_store.set_many({"ELEVENLABS_API_KEY": "old", "OWNER_TITLE": "Monsieur"})
    settings_store.set_many({"ELEVENLABS_API_KEY": "new"})
    assert settings_store.get_all() == {"ELEVENLABS_API_KEY": "new", "OWNER_TITLE": "Monsieur"}


def test_a_setting_can_be_deleted(settings_db):
    assert settings_store.is_empty()
    settings_store.set_many({"HF_TOKEN": "hf_x", "OWNER_TITLE": "Monsieur"})
    assert not settings_store.is_empty()
    settings_store.delete("HF_TOKEN")
    assert settings_store.get_all() == {"OWNER_TITLE": "Monsieur"}
