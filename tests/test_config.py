"""Settings come from three layers: process environment > web setup (database) > .env file."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis import config, settings_store


@pytest.fixture
def layers(monkeypatch, settings_db, tmp_path):
    """Fresh settings fed by a temporary .env, the throwaway settings database and a clean environment."""
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setattr(config, "_local_timezone", lambda: "Europe/Paris")
    for key in list(config.os.environ):
        if key.startswith("KAIROS_") or key in {"ASSISTANT_NAME", "BRIEFING_TIME", "OWNER_TITLE", "CLAUDE_API_KEY", "TIMEZONE"}:
            monkeypatch.delenv(key)

    def write_env(**values: str) -> None:
        (tmp_path / ".env").write_text("".join(f"{k}={v}\n" for k, v in values.items()))

    def load() -> config.Settings:
        loaded = config.Settings()
        loaded.reload()
        return loaded

    return SimpleNamespace(env_file=write_env, db=settings_store.set_many, load=load)


def test_defaults_without_any_layer(layers):
    s = layers.load()
    assert (s.assistant_name, s.briefing_time, s.port, s.imessage_enabled, s.setup_completed) == ("Edwin", "08:00", 8787, False, False)
    assert (s.model, s.claude_auth, s.owner_handles) == ("claude-haiku-5-5", "key_then_subscription", ())


def test_the_env_file_is_the_lowest_layer(layers):
    layers.env_file(ASSISTANT_NAME="FromFile", OWNER_TITLE="Monsieur")
    s = layers.load()
    assert (s.assistant_name, s.owner_title) == ("FromFile", "Monsieur")


def test_the_web_setup_overrides_the_env_file(layers):
    layers.env_file(ASSISTANT_NAME="FromFile", OWNER_TITLE="Monsieur")
    layers.db({"ASSISTANT_NAME": "FromDatabase"})
    s = layers.load()
    assert (s.assistant_name, s.owner_title) == ("FromDatabase", "Monsieur")  # the other keys still come through


def test_the_environment_overrides_everything(layers, monkeypatch):
    layers.env_file(ASSISTANT_NAME="FromFile", OWNER_TITLE="Monsieur")
    layers.db({"ASSISTANT_NAME": "FromDatabase"})
    monkeypatch.setenv("ASSISTANT_NAME", "FromEnvironment")
    assert layers.load().assistant_name == "FromEnvironment"


def test_kairos_variables_work_from_the_environment_alone(layers, monkeypatch):
    monkeypatch.setenv("KAIROS_PORT", "9001")
    assert layers.load().port == 9001


def test_secrets_saved_by_the_web_setup_are_decrypted(layers):
    layers.db({"CLAUDE_API_KEY": "sk-secret"})
    assert layers.load().claude_api_key == "sk-secret"


def test_values_are_stripped(layers):
    layers.db({"OWNER_TITLE": "  Monsieur \n"})
    assert layers.load().owner_title == "Monsieur"


def test_typed_settings(layers):
    layers.db({"IMESSAGE_ENABLED": "True", "IMESSAGE_CHAT_ID": "42", "CLAP_THRESHOLD": "7000", "SETUP_COMPLETED": "true",
               "OWNER_HANDLES": "+33612345678, me@example.com ,,"})
    s = layers.load()
    assert s.imessage_enabled is True
    assert (s.imessage_chat_id, s.clap_threshold, s.setup_completed) == (42, 7000, True)
    assert s.owner_handles == ("+33612345678", "me@example.com")


def test_an_empty_briefing_time_is_kept_to_disable_the_briefing(layers):
    layers.db({"BRIEFING_TIME": ""})
    assert layers.load().briefing_time == ""


def test_the_time_zone_defaults_to_the_macs_own(layers):
    assert layers.load().timezone == "Europe/Paris"
    layers.db({"TIMEZONE": "America/New_York"})
    assert layers.load().timezone == "America/New_York"


def test_reload_updates_the_object_in_place(layers):
    s = layers.load()
    layers.db({"ASSISTANT_NAME": "Kairos"})
    s.reload()
    assert s.assistant_name == "Kairos"
    assert s.as_dict()["assistant_name"] == "Kairos"


@pytest.mark.parametrize(("link", "zone"), [
    ("/var/db/timezone/zoneinfo/Europe/Paris", "Europe/Paris"),
    ("/usr/share/zoneinfo/America/Argentina/Buenos_Aires", "America/Argentina/Buenos_Aires"),
    ("/etc/something-else", "UTC"),
])
def test_the_local_time_zone_is_read_from_the_localtime_link(monkeypatch, link, zone):
    monkeypatch.setattr(config, "os", SimpleNamespace(readlink=lambda path: link))
    assert config._local_timezone() == zone


def test_the_local_time_zone_falls_back_to_utc_without_a_link(monkeypatch):
    def no_link(path):
        raise FileNotFoundError(path)

    monkeypatch.setattr(config, "os", SimpleNamespace(readlink=no_link))
    assert config._local_timezone() == "UTC"


# ---------- keys and tokens: the database only ----------

def test_a_key_in_the_env_file_moves_to_the_database_and_leaves_the_file(layers, tmp_path):
    layers.env_file(ASSISTANT_NAME="Edwin", CLAUDE_API_KEY="sk-test-from-the-file", ELEVENLABS_API_KEY="eleven-test")
    s = layers.load()
    assert (s.claude_api_key, s.elevenlabs_api_key) == ("sk-test-from-the-file", "eleven-test")
    assert settings_store.get_all()["CLAUDE_API_KEY"] == "sk-test-from-the-file"
    left = (tmp_path / ".env").read_text()
    assert "sk-test-from-the-file" not in left and "eleven-test" not in left
    assert "ASSISTANT_NAME=Edwin" in left  # the other settings stay where they were


def test_a_moved_key_is_stored_encrypted(layers, settings_db):
    layers.env_file(CLAUDE_API_KEY="sk-test-from-the-file")
    layers.load()
    value, secret = settings_db.execute("SELECT value, secret FROM settings WHERE key = 'CLAUDE_API_KEY'").fetchone()
    assert secret == 1 and b"sk-test-from-the-file" not in bytes(value)


def test_the_database_keeps_its_own_key_over_one_found_in_the_file(layers, tmp_path):
    layers.db({"CLAUDE_API_KEY": "sk-test-saved-in-settings"})
    layers.env_file(CLAUDE_API_KEY="sk-test-older-one")
    assert layers.load().claude_api_key == "sk-test-saved-in-settings"
    assert "sk-test-older-one" not in (tmp_path / ".env").read_text()


def test_a_key_is_never_read_from_the_environment(layers, monkeypatch):
    layers.db({"CLAUDE_API_KEY": "sk-test-saved-in-settings"})
    monkeypatch.setenv("CLAUDE_API_KEY", "sk-test-from-the-shell")
    assert layers.load().claude_api_key == "sk-test-saved-in-settings"


def test_an_env_file_without_keys_is_left_untouched(layers, tmp_path):
    layers.env_file(ASSISTANT_NAME="Edwin", CLAUDE_API_KEY="")
    before = (tmp_path / ".env").read_text()
    layers.load()
    assert (tmp_path / ".env").read_text() == before


def test_the_example_file_asks_for_no_key():
    example = (Path(__file__).parent.parent / ".env.example").read_text()
    names = {line.split("=", 1)[0] for line in example.splitlines() if "=" in line and not line.startswith("#")}
    assert not names & settings_store.SECRET_KEYS


# ---------- the brain: Claude unless a local model is chosen ----------

def test_claude_is_the_brain_by_default(layers):
    s = layers.load()
    assert (s.brain, s.local_model_url, s.local_model, s.local_model_key) == ("claude", "http://localhost:1234", "", "")


def test_a_local_model_is_chosen_in_the_settings(layers):
    layers.db({"BRAIN": "local", "LOCAL_MODEL_URL": "http://localhost:11434", "LOCAL_MODEL": "qwen3-coder:30b", "LOCAL_MODEL_KEY": "lm-secret"})
    s = layers.load()
    assert (s.brain, s.local_model_url, s.local_model, s.local_model_key) == ("local", "http://localhost:11434", "qwen3-coder:30b", "lm-secret")


def test_an_unknown_brain_is_claude(layers):
    layers.db({"BRAIN": "gpt"})
    assert layers.load().brain == "claude"


def test_the_local_servers_key_is_a_secret(layers, settings_db):
    layers.db({"LOCAL_MODEL_KEY": "lm-secret"})
    value, secret = settings_db.execute("SELECT value, secret FROM settings WHERE key = 'LOCAL_MODEL_KEY'").fetchone()
    assert secret == 1 and b"lm-secret" not in bytes(value)
