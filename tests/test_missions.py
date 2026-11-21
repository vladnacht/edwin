"""Missions: long work carried out in the background, each in a session of its own, while he keeps answering."""

import asyncio

import pytest

from jarvis import brain as brain_module
from jarvis import missions, resources, tools
from jarvis.brain import Brain
from jarvis.config import settings
from jarvis.missions import Missions


class FakeBrain:
    """A session of its own that answers when the test lets it."""

    made: list["FakeBrain"] = []

    def __init__(self) -> None:
        self.gate, self.asked, self.closed, self.fails = asyncio.Event(), None, False, False
        type(self).made.append(self)

    async def ask(self, text: str, channel: str) -> str:
        self.asked = (text, channel)
        await self.gate.wait()
        if self.fails:
            raise RuntimeError("le serveur a coupé")
        return "Trois hôtels trouvés, le moins cher à 92 euros."

    async def close(self) -> None:
        self.closed = True


@pytest.fixture
def desk(monkeypatch):
    """A mission manager whose sessions are fakes, and what it reported to the owner."""
    monkeypatch.setattr(FakeBrain, "made", [])
    reported: list[missions.Mission] = []

    async def report(mission: missions.Mission) -> None:
        reported.append(mission)

    return Missions(FakeBrain, report), reported


def run(scenario):
    return asyncio.run(scenario())


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


# ---------- beside the conversation ----------

def test_a_mission_starts_at_once_and_reports_when_it_is_done(desk):
    manager, reported = desk

    async def scenario():
        mission = manager.start("Trouver un hôtel à Lyon pour jeudi.")
        await settle()
        assert (mission.id, mission.state) == (1, "running") and reported == []
        assert FakeBrain.made[0].asked == ("[mission en arrière-plan n° 1] Trouver un hôtel à Lyon pour jeudi.", "mission")
        FakeBrain.made[0].gate.set()
        await settle()
        return mission

    mission = run(scenario)
    assert (mission.state, mission.result) == ("done", "Trois hôtels trouvés, le moins cher à 92 euros.")
    assert reported == [mission] and FakeBrain.made[0].closed  # its session is given back as soon as it ends


def test_two_run_together_and_a_third_is_refused_with_the_reason(desk):
    manager, _ = desk

    async def scenario():
        first, second = manager.start("Un."), manager.start("Deux.")
        refused = manager.start("Trois.")
        await manager.stop_all()
        return first, second, refused

    first, second, refused = run(scenario)
    assert (first.id, second.id) == (1, 2)
    assert isinstance(refused, str) and "deux" in refused.lower()


def test_a_mission_is_stopped_on_request_without_a_report(desk):
    manager, reported = desk

    async def scenario():
        mission = manager.start("Une longue recherche.")
        await settle()
        stopped = await manager.stop(mission.id)
        return mission, stopped, await manager.stop(99)

    mission, stopped, unknown = run(scenario)
    assert stopped is mission and mission.state == "stopped" and FakeBrain.made[0].closed
    assert reported == [] and unknown is None and manager.take_notes() == []  # he asked for it: nothing more to tell him


def test_a_mission_that_fails_says_so(desk):
    manager, reported = desk

    async def scenario():
        mission = manager.start("Une recherche.")
        await settle()
        FakeBrain.made[0].fails = True
        FakeBrain.made[0].gate.set()
        await settle()
        return mission

    mission = run(scenario)
    assert mission.state == "failed" and "le serveur a coupé" in mission.result and reported == [mission]


def test_what_ended_is_told_to_the_conversation_once(desk):
    manager, _ = desk

    async def scenario():
        manager.start("Trouver un hôtel à Lyon.")
        await settle()
        FakeBrain.made[0].gate.set()
        await settle()

    run(scenario)
    (note,) = manager.take_notes()
    assert "mission 1" in note and "Trouver un hôtel à Lyon." in note and "92 euros" in note
    assert manager.take_notes() == []


def test_the_list_says_what_runs_and_what_ended(desk):
    manager, _ = desk

    async def scenario():
        manager.start("Première.")
        manager.start("Seconde.")
        await settle()
        FakeBrain.made[0].gate.set()
        await settle()
        text = manager.describe()
        await manager.stop_all()
        return text

    text = run(scenario)
    assert "1 · done" in text and "2 · running" in text and "Seconde." in text and "92 euros" in text
    assert Missions(FakeBrain).describe() == "No mission yet."


def test_when_memory_is_short_the_newest_mission_gives_way_and_he_is_told_why(desk):
    manager, reported = desk

    async def scenario():
        first, second = manager.start("Première."), manager.start("Seconde.")
        await settle()
        shed = await manager.shed()
        states = (first.state, second.state)
        await manager.stop_all()
        return shed, states

    shed, states = run(scenario)
    assert shed and states == ("running", "stopped")
    (note,) = manager.take_notes()
    assert "mission 2" in note and "mémoire" in note
    assert run(Missions(FakeBrain).shed) is False  # nothing to give back


# ---------- what a mission may use ----------

def test_a_mission_has_no_hands_on_the_mac_and_cannot_start_missions():
    options = Brain(mission=True)._options()
    assert not {"ordinateur", "navigateur"} & set(options.agents) and {"ingenieur", "stratege"} <= set(options.agents)
    assert not [t for t in options.allowed_tools if t.startswith(("mcp__desktop", "mcp__playwright"))]
    assert set(options.mcp_servers) == {tools.SERVER_NAME}
    hidden = {f"mcp__jarvis__{name}" for name in tools.NOT_IN_A_MISSION}
    assert hidden >= {"mcp__jarvis__start_mission", "mcp__jarvis__stop_assistant", "mcp__jarvis__call_owner"}
    assert not hidden & set(options.allowed_tools) and "mcp__jarvis__remember" in options.allowed_tools
    assert options.system_prompt.endswith(brain_module.MISSION_NOTE) and options.model == settings.model_navigator


def test_the_conversation_keeps_everything_and_gains_the_mission_tools():
    options = Brain()._options()
    assert {"mcp__jarvis__start_mission", "mcp__jarvis__list_missions", "mcp__jarvis__stop_mission"} <= set(options.allowed_tools)
    assert "ordinateur" in options.agents and brain_module.MISSION_NOTE not in options.system_prompt


def test_the_conversation_is_told_what_ended_with_the_next_message(desk, monkeypatch):
    manager, _ = desk
    manager.notes.append("mission 1 (« Trouver un hôtel ») done: Trois hôtels trouvés.")
    monkeypatch.setattr(missions, "manager", manager)
    monkeypatch.setattr(resources, "governor", None)
    sent: list[str] = []

    async def turn(self, prompt, on_text):
        sent.append(prompt)
        return "Bien, Monsieur."

    monkeypatch.setattr(Brain, "_turn", turn)
    monkeypatch.setattr(brain_module, "ClaudeSDKClient", None)
    b = Brain()
    asyncio.run(b.ask("Du nouveau ?", "voix"))
    asyncio.run(b.ask("Merci.", "voix"))
    assert sent[0].startswith("[missions: mission 1") and sent[0].endswith("Du nouveau ?") and not sent[1].startswith("[missions")


# ---------- his tools ----------

def test_he_starts_lists_and_stops_missions_with_his_tools(desk, monkeypatch):
    manager, _ = desk
    monkeypatch.setattr(missions, "manager", manager)

    async def scenario():
        started = await tools.start_mission.handler({"goal": "Trouver un hôtel à Lyon."})
        listed = await tools.list_missions.handler({})
        stopped = await tools.stop_mission.handler({"id": 1})
        missing = await tools.stop_mission.handler({"id": 7})
        return [r["content"][0]["text"] for r in (started, listed, stopped, missing)], missing.get("is_error")

    (started, listed, stopped, missing), is_error = run(scenario)
    assert "Mission 1" in started and "1 · running" in listed and "Mission 1 stopped" in stopped
    assert "7" in missing and is_error


def test_without_the_voice_worker_there_is_no_mission(monkeypatch):
    monkeypatch.setattr(missions, "manager", None)
    result = asyncio.run(tools.start_mission.handler({"goal": "x"}))
    assert result["is_error"]


# ---------- memory ----------

def test_each_session_has_its_share_of_the_brains_budget():
    assert resources.budget_of("cerveau", sessions=1) == resources.BUDGETS["cerveau"]
    assert resources.budget_of("cerveau", sessions=3) == 3 * resources.BUDGETS["cerveau"]
    assert resources.budget_of("cerveau", sessions=0) == resources.BUDGETS["cerveau"]
    assert resources.budget_of("assistant", sessions=3) == resources.BUDGETS["assistant"]
