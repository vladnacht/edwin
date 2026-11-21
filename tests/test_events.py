"""Rate limiting of the events the voice worker streams to the web server (no server, no real clock)."""

import asyncio
from types import SimpleNamespace

import pytest

from jarvis.web import events


@pytest.fixture
def clock(monkeypatch):
    """A controllable monotonic clock; resets the module's rate-limit state and records what would be sent."""
    now = [1000.0]
    fired: list[tuple[str, dict]] = []
    monkeypatch.setattr(events, "time", SimpleNamespace(monotonic=lambda: now[0], time=lambda: 1_700_000_000.0))
    monkeypatch.setattr(events, "fire", lambda kind, **data: fired.append((kind, data)))
    for name, value in (("_last_level", 0.0), ("_last_text", 0.0), ("_last_text_kind", ""), ("_paused_until", 0.0), ("_client", None)):
        monkeypatch.setattr(events, name, value)
    return SimpleNamespace(fired=fired, advance=lambda seconds: now.__setitem__(0, now[0] + seconds))


def test_audio_levels_are_limited_to_twelve_per_second(clock):
    events.level(0.5)
    events.level(0.6)  # 0 ms later: dropped
    clock.advance(0.05)
    events.level(0.7)  # 50 ms later: still dropped
    clock.advance(0.04)
    events.level(0.8)  # 90 ms after the first: goes through
    assert clock.fired == [("level", {"value": 0.5}), ("level", {"value": 0.8})]


@pytest.mark.parametrize(("raw", "sent"), [(-1.0, 0.0), (0.12345, 0.123), (3.0, 1.0), (0, 0.0)])
def test_audio_levels_are_clamped_and_rounded(clock, raw, sent):
    events.level(raw)
    assert clock.fired == [("level", {"value": sent})]


def test_streaming_text_is_limited_to_five_per_second(clock):
    events.text("heard", "Bon")
    events.text("heard", "Bonjour")  # same stream, too soon: dropped
    clock.advance(0.1)
    events.text("heard", "Bonjour Edwin")  # still inside 200 ms
    clock.advance(0.11)
    events.text("heard", "Bonjour Edwin, quelle heure ?")
    assert [d["text"] for _, d in clock.fired] == ["Bon", "Bonjour Edwin, quelle heure ?"]


def test_a_different_kind_of_text_is_never_held_back(clock):
    events.text("heard", "Quelle heure est-il ?")
    events.text("answer", "Il est")
    events.text("heard", "Merci")  # back to the first kind within 200 ms: the kind changed, so it is sent
    assert [(k, d["text"]) for k, d in clock.fired] == [("heard", "Quelle heure est-il ?"), ("answer", "Il est"), ("heard", "Merci")]


class FakeClient:
    def __init__(self, fail: bool) -> None:
        self.fail, self.posts = fail, []

    async def post(self, url, json):
        self.posts.append((url, json))
        if self.fail:
            raise ConnectionError("no server listening")


def emit(kind: str = "speaking") -> None:
    asyncio.run(events.emit(kind))


def test_an_event_is_posted_to_the_server_with_a_timestamp(clock, monkeypatch):
    client = FakeClient(fail=False)
    monkeypatch.setattr(events, "_client", client)
    emit("thinking")
    assert client.posts == [("/internal/event", {"kind": "thinking", "t": 1_700_000_000.0})]


def test_without_a_server_events_pause_for_fifteen_seconds(clock, monkeypatch):
    client = FakeClient(fail=True)
    monkeypatch.setattr(events, "_client", client)
    emit()
    emit()  # dropped without trying: the server was just found absent
    assert len(client.posts) == 1
    clock.advance(14)
    emit()
    assert len(client.posts) == 1
    clock.advance(1.1)
    emit()
    assert len(client.posts) == 2


class SlowClient:
    """Each post takes a moment, the first one longest: unordered posts would arrive shuffled."""

    def __init__(self) -> None:
        self.posts: list[dict] = []
        self.delay = 0.03

    async def post(self, url, json):
        delay, self.delay = self.delay, 0.0
        await asyncio.sleep(delay)
        self.posts.append(json)


def test_lip_cues_are_posted_in_the_order_they_were_made(monkeypatch):
    client = SlowClient()
    monkeypatch.setattr(events, "_client", client)
    monkeypatch.setattr(events, "_paused_until", 0.0)

    async def scenario() -> None:
        for f0 in (0, 50, 120):
            events.voice(stream=1, f0=f0, at=10.0, env=[1], hiss=[0])
        await asyncio.sleep(0.1)

    asyncio.run(scenario())
    assert [p["f0"] for p in client.posts] == [0, 50, 120]
    assert all(p["kind"] == "voice" for p in client.posts)


def test_lip_cues_outside_an_event_loop_are_dropped():
    events.voice(stream=1, stop=1.0)  # no running loop (a plain call from a script): nothing to send with
