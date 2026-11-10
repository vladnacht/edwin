"""Where his messages go (PREFERRED_CHANNEL), and the Discord settings as they are read and stored."""

import asyncio

import pytest

from jarvis import outbox, settings_store
from jarvis.config import settings


class FakeChannel:
    def __init__(self, name: str, fails: bool = False) -> None:
        self.name, self.fails, self.sent = name, fails, []

    async def message_owner(self, text: str, voice: bool = False) -> str:
        if self.fails:
            raise RuntimeError(f"{self.name} is down")
        self.sent.append((text, voice))
        return f"{self.name} ok."


@pytest.mark.parametrize(("preferred", "active", "expected"), [
    ("imessage", ["imessage"], ["imessage"]),                    # today's setup: unchanged
    ("imessage", ["imessage", "discord"], ["imessage", "discord"]),
    ("discord", ["imessage", "discord"], ["discord", "imessage"]),
    ("discord", ["imessage"], ["imessage"]),                     # Discord not set up: iMessage still gets it
    ("imessage", ["discord"], ["discord"]),
    ("both", ["imessage", "discord"], ["imessage", "discord"]),
    ("both", [], []),
])
def test_the_order_of_the_channels(preferred, active, expected):
    assert outbox.order(preferred, active) == expected


def deliver(monkeypatch, preferred: str, **channels: FakeChannel) -> str:
    monkeypatch.setattr(settings, "preferred_channel", preferred)
    return asyncio.run(outbox.Outbox(channels).send("Rappel : appeler Paul", voice=True))


def test_the_preferred_channel_alone_gets_the_message(monkeypatch):
    imessage, discord = FakeChannel("imessage"), FakeChannel("discord")
    assert deliver(monkeypatch, "discord", imessage=imessage, discord=discord) == "discord ok."
    assert discord.sent == [("Rappel : appeler Paul", True)] and imessage.sent == []


def test_when_the_preferred_channel_fails_the_other_one_takes_over(monkeypatch):
    imessage, discord = FakeChannel("imessage"), FakeChannel("discord", fails=True)
    assert deliver(monkeypatch, "discord", imessage=imessage, discord=discord) == "imessage ok."
    assert imessage.sent == [("Rappel : appeler Paul", True)]


def test_both_sends_everywhere_and_survives_one_failure(monkeypatch):
    imessage, discord = FakeChannel("imessage", fails=True), FakeChannel("discord")
    assert deliver(monkeypatch, "both", imessage=imessage, discord=discord) == "discord ok."
    imessage.fails = False
    assert deliver(monkeypatch, "both", imessage=imessage, discord=discord) == "imessage ok. discord ok."


def test_when_every_channel_fails_the_error_says_why(monkeypatch):
    with pytest.raises(RuntimeError, match="imessage is down"):
        deliver(monkeypatch, "imessage", imessage=FakeChannel("imessage", fails=True))


def test_without_any_channel_nothing_is_pretended(monkeypatch):
    with pytest.raises(RuntimeError, match="Aucun canal"):
        deliver(monkeypatch, "imessage")


def test_the_briefing_is_written_for_the_channel_that_will_carry_it(monkeypatch):
    asked = []

    class Brain:
        async def ask(self, text, channel):
            asked.append(channel)
            return "Bonjour Monsieur, voici votre journée."

    discord = FakeChannel("discord")
    monkeypatch.setattr(settings, "preferred_channel", "discord")
    asyncio.run(outbox.morning_briefing(Brain(), outbox.Outbox({"imessage": FakeChannel("imessage"), "discord": discord})))
    assert asked == ["discord"] and discord.sent == [("Bonjour Monsieur, voici votre journée.", False)]


def test_configured_channels_follow_the_settings(monkeypatch):
    for key, value in {"imessage_enabled": True, "imessage_chat_id": 3, "discord_enabled": True,
                       "discord_bot_token": "t", "discord_owner_id": 1}.items():
        monkeypatch.setattr(settings, key, value)
    assert outbox.configured() == ["imessage", "discord"]
    monkeypatch.setattr(settings, "discord_owner_id", 0)
    assert outbox.configured() == ["imessage"]


def test_the_bot_token_is_stored_encrypted(settings_db):
    settings_store.set_many({"DISCORD_BOT_TOKEN": "MTIz.secret", "DISCORD_OWNER_ID": "111"})
    rows = dict(settings_db.execute("SELECT key, secret FROM settings").fetchall())
    assert rows == {"DISCORD_BOT_TOKEN": 1, "DISCORD_OWNER_ID": 0}
    blob = settings_db.execute("SELECT value FROM settings WHERE key = 'DISCORD_BOT_TOKEN'").fetchone()[0]
    assert b"MTIz.secret" not in bytes(blob)
    assert settings_store.get_all()["DISCORD_BOT_TOKEN"] == "MTIz.secret"


def test_discord_settings_are_read_safely(settings_db):
    from jarvis import config

    settings_store.set_many({"DISCORD_ENABLED": "true", "DISCORD_OWNER_ID": " 111 ", "DISCORD_GUILD_ID": "pas un nombre",
                             "PREFERRED_CHANNEL": "Telegram"})
    loaded = config.Settings()
    loaded.reload()
    assert (loaded.discord_enabled, loaded.discord_owner_id, loaded.discord_guild_id) == (True, 111, 0)
    assert loaded.preferred_channel == "imessage"  # anything unknown falls back to today's behaviour
