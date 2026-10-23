"""Settings come from three layers: process environment > web setup (database) > .env file."""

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
