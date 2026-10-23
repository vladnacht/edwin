"""The iMessage channel: his own messages are ignored, the self-thread is found, `imsg` output is read (no imsg, no Messages)."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from jarvis.channels import imessage


class FakeBrain:
    def __init__(self, reply: str = "Bien reçu, Monsieur.") -> None:
        self.reply, self.asked = reply, []

    async def ask(self, text: str, channel: str) -> str:
        self.asked.append((text, channel))
        return self.reply


@pytest.fixture
def channel(monkeypatch, tmp_path):
    """An IMessage whose replies are collected instead of being sent, with its state in a temporary file."""
    monkeypatch.setattr(imessage, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(imessage.settings, "imessage_chat_id", 42)
    sent: list[tuple[str, int]] = []

    async def send(text, chat_id, file=None):
        sent.append((text, chat_id))

    monkeypatch.setattr(imessage, "send", send)
    chan = imessage.IMessage(FakeBrain())
    chan.sent = sent
    return chan


def handle(chan, message: dict) -> None:
    asyncio.run(chan._handle(message))


def test_the_signature_is_an_invisible_character():
    assert imessage.MARK == "​"
    assert imessage.MARK.isprintable() is False


def test_his_own_messages_are_ignored(channel):
    handle(channel, {"id": 10, "text": imessage.MARK + "Voici le point du matin."})
    assert channel.brain.asked == []
    assert channel.sent == []


def test_a_mark_after_whitespace_is_still_his_own(channel):
    handle(channel, {"id": 11, "text": "  " + imessage.MARK + "Rappel : appeler Paul"})
    assert channel.brain.asked == []


def test_a_message_from_the_owner_is_answered_in_the_same_thread(channel):
    handle(channel, {"id": 12, "text": "  Quelle heure est-il ?  "})
    assert channel.brain.asked == [("Quelle heure est-il ?", "imessage")]
    assert channel.sent == [("Bien reçu, Monsieur.", 42)]


@pytest.mark.parametrize("kind", ["edited", "unsent"])
def test_edits_and_unsent_messages_are_not_answered(channel, kind):
    handle(channel, {"id": 13, "type": kind, "text": "Quelle heure est-il ?"})
    assert channel.brain.asked == []


def test_an_empty_message_gets_no_answer(channel):
    handle(channel, {"id": 14, "text": "   "})
    assert channel.brain.asked == []


def test_the_last_message_seen_is_remembered_across_restarts(channel):
    handle(channel, {"id": 20, "text": imessage.MARK + "à lui"})
    handle(channel, {"id": 15, "text": imessage.MARK + "plus ancien"})  # never goes backwards
    assert json.loads(imessage.STATE_FILE.read_text()) == {"last_id": 20}
    assert imessage.IMessage(FakeBrain())._state == {"last_id": 20}


@pytest.mark.parametrize(("handle_in", "normalized"), [
    ("+33 6 12 34 56 78", "+33612345678"),
    ("06.12.34.56.78", "0612345678"),
    ("  Me@Example.COM ", "me@example.com"),
])
def test_handles_are_compared_without_formatting(handle_in, normalized):
    assert imessage._normalize(handle_in) == normalized


CHATS = [
    {"id": 1, "participants": ["+33698765432"]},                           # a conversation with someone else
    {"id": 2, "participants": ["+33612345678", "+33698765432"]},           # a group that includes the owner
    {"id": 3, "participants": ["+33 6 12 34 56 78"]},                      # the « to myself » thread
    {"id": 4, "participants": []},
    {"id": 5},
]


def test_the_self_thread_is_the_direct_chat_with_the_owners_own_handle(monkeypatch):
    monkeypatch.setattr(imessage, "list_chats", lambda: CHATS)
    assert imessage.find_self_chat(("+33612345678",))["id"] == 3


def test_the_self_thread_is_found_by_e_mail_too(monkeypatch):
    monkeypatch.setattr(imessage, "list_chats", lambda: [{"id": 7, "participants": ["Me@Example.com"]}])
    assert imessage.find_self_chat(("+33612345678", "me@example.com"))["id"] == 7


def test_no_self_thread_when_the_owner_has_none(monkeypatch):
    monkeypatch.setattr(imessage, "list_chats", lambda: CHATS)
    assert imessage.find_self_chat(("+33600000000",)) is None


def fake_imsg(stdout: str = "", stderr: str = "", returncode: int = 0):
    return SimpleNamespace(run=lambda *a, **k: SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode))


def test_imsg_chats_are_read_line_by_line_ignoring_noise(monkeypatch):
    output = 'imsg 1.2 starting\n{"id": 1, "participants": ["a@b.c"]}\n\n  {"id": 2}\nnot json either\n'
    monkeypatch.setattr(imessage, "subprocess", fake_imsg(stdout=output))
    assert imessage.list_chats() == [{"id": 1, "participants": ["a@b.c"]}, {"id": 2}]


def test_a_failing_imsg_reports_the_end_of_its_error(monkeypatch):
    monkeypatch.setattr(imessage, "subprocess", fake_imsg(stderr="x" * 500 + "Full Disk Access denied", returncode=1))
    with pytest.raises(RuntimeError, match="Full Disk Access denied") as error:
        imessage.list_chats()
    assert len(str(error.value)) == 200


def test_every_outgoing_message_is_signed(monkeypatch):
    commands = []

    async def fake_exec(*cmd, **kwargs):
        commands.append(cmd)
        return SimpleNamespace(returncode=0, communicate=lambda: asyncio.sleep(0, (b"", b"")))

    monkeypatch.setattr(imessage.asyncio, "create_subprocess_exec", fake_exec)
    asyncio.run(imessage.send("Bonjour", 42))
    (cmd,) = commands
    assert cmd[cmd.index("--text") + 1] == imessage.MARK + "Bonjour"
    assert cmd[cmd.index("--chat-id") + 1] == "42"


def test_a_failed_send_raises_with_the_error_of_imsg(monkeypatch):
    async def fake_exec(*cmd, **kwargs):
        return SimpleNamespace(returncode=1, communicate=lambda: asyncio.sleep(0, (b"", b"Messages is not allowed")))

    monkeypatch.setattr(imessage.asyncio, "create_subprocess_exec", fake_exec)
    with pytest.raises(RuntimeError, match="Messages is not allowed"):
        asyncio.run(imessage.send("Bonjour", 42))
