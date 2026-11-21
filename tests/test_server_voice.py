"""The web server relays the lip cues to the page without touching the assistant's state."""

import asyncio

import pytest

from jarvis.web import server


@pytest.fixture
def broadcasts(monkeypatch):
    sent: list[dict] = []

    async def record(message: dict) -> None:
        sent.append(message)

    monkeypatch.setattr(server, "broadcast", record)
    monkeypatch.setattr(server.time, "time", lambda: 1000.0)
    monkeypatch.setitem(server.live, "status", "speaking")
    return sent


def test_lip_cues_are_relayed_with_the_server_clock(broadcasts):
    cue = server.Event(kind="voice", stream=3, f0=25, at=1000.12, env=[10, 80], hiss=[0, 5], marks=[("Oui", [25.0, 27.5])])
    asyncio.run(server.event(cue))
    assert broadcasts == [{"kind": "voice", "stream": 3, "f0": 25, "at": 1000.12, "env": [10, 80], "hiss": [0, 5],
                           "marks": [("Oui", [25.0, 27.5])], "now": 1000.0}]
    assert server.live["status"] == "speaking"  # a cue is not a state


def test_a_stop_cue_carries_only_what_it_says(broadcasts):
    asyncio.run(server.event(server.Event(kind="voice", stream=3, stop=1000.5)))
    assert broadcasts == [{"kind": "voice", "stream": 3, "stop": 1000.5, "now": 1000.0}]
