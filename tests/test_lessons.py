"""Learning from corrections, with a local model only: noted, verified on the Internet, used at once, kept for training."""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from jarvis import lessons, missions, tools, websearch
from jarvis.brain import Brain
from jarvis.config import settings
from jarvis.web import server

EXAMPLES = [{"question": f"Combien font un plus un ? (variante {i})", "answer": "Deux : ajouter une unité à une unité donne deux."} for i in range(10)]
PROOF = {"verdict": "confirmed", "why": "Par définition de l'addition des entiers, 1 + 1 = 2.",
         "sources": ["https://fr.wikipedia.org/wiki/Addition", "https://www.ilemaths.net/sujet-1-1.html"], "examples": EXAMPLES}


@pytest.fixture
def local(settings_db, monkeypatch):
    monkeypatch.setattr(settings, "brain", "local")
    monkeypatch.setattr(settings, "local_model", "qwen3-coder-30b")
    monkeypatch.setattr(settings, "local_model_url", "http://localhost:1234")
    return settings_db


def corrected() -> lessons.Lesson:
    return lessons.add("Combien font 1 + 1 ?", "3", "2")


# ---------- the ledger ----------

def test_learning_is_on_with_a_local_model_and_off_with_claude(local, monkeypatch):
    assert lessons.enabled()
    monkeypatch.setattr(settings, "brain", "claude")
    assert not lessons.enabled()


def test_a_correction_waits_for_its_verification_then_is_confirmed_with_its_reason(local):
    lesson = corrected()
    assert (lesson.id, lesson.state, lesson.right) == (1, "pending", "2")
    confirmed = lessons.conclude(lesson.id, **PROOF)
    assert confirmed.state == "confirmed" and confirmed.why.startswith("Par définition") and len(confirmed.examples) == 10
    assert lessons.everything() == [confirmed]


@pytest.mark.parametrize("changes, word", [
    ({"verdict": "maybe"}, "verdict"), ({"sources": []}, "source"), ({"why": " "}, "justification"),
    ({"examples": EXAMPLES[:3]}, "exemples"), ({"examples": [{"question": "x", "answer": ""}] * 10}, "exemples"),
])
def test_a_confirmation_without_proof_is_refused_with_what_is_missing(local, changes, word):
    lesson = corrected()
    refusal = lessons.conclude(lesson.id, **{**PROOF, **changes})
    assert isinstance(refusal, str) and word in refusal.lower() and lessons.get(lesson.id).state == "pending"
    assert isinstance(lessons.conclude(99, **PROOF), str)


def test_a_contested_correction_is_kept_with_the_reason_but_never_learnt(local):
    lesson = corrected()
    contested = lessons.conclude(lesson.id, "contested", "Les sources donnent 2, pas 4.", ["https://fr.wikipedia.org/wiki/Addition"], [])
    assert contested.state == "contested" and lessons.as_prompt() == "" and lessons.dataset() == []


def test_a_verified_lesson_is_used_from_the_next_reply(local):
    lessons.conclude(corrected().id, **PROOF)
    said = lessons.as_prompt()
    assert "Combien font 1 + 1 ?" in said and "→ 2" in said and "Par définition" in said and "3" not in said  # the wrong answer is not repeated


def test_removing_a_lesson_forgets_it(local):
    lessons.conclude(corrected().id, **PROOF)
    lessons.delete(1)
    assert lessons.everything() == [] and lessons.as_prompt() == ""


def test_a_conversation_under_way_is_told_the_verdict_with_its_next_message(local, monkeypatch):
    monkeypatch.setattr(lessons, "notes", [])
    monkeypatch.setattr(missions, "manager", None)
    lessons.conclude(corrected().id, **PROOF)
    sent: list[str] = []

    async def turn(self, prompt, on_text):
        sent.append(prompt)
        return "Bien, Monsieur."

    monkeypatch.setattr(Brain, "_turn", turn)
    b = Brain()
    asyncio.run(b.ask("Combien font 1 + 1 ?", "voix"))
    asyncio.run(b.ask("Merci.", "voix"))
    assert sent[0].startswith("[leçons: lesson 1 confirmed: « Combien font 1 + 1 ? » → 2 (Par définition")
    assert sent[0].endswith("Combien font 1 + 1 ?") and not sent[1].startswith("[leçons")


# ---------- what training will be given ----------

def test_the_examples_become_a_training_set_and_a_control_set(local, tmp_path):
    lessons.conclude(corrected().id, **PROOF)
    rows = lessons.dataset()
    assert len(rows) == 11 and rows[0] == {"messages": [{"role": "user", "content": "Combien font 1 + 1 ?"},
                                                        {"role": "assistant", "content": "2. Par définition de l'addition des entiers, 1 + 1 = 2."}]}
    train, control = lessons.export(tmp_path)
    assert (train, control) == (9, 2)  # one in five is held back to check what was learnt
    written = [json.loads(line) for line in (tmp_path / "train.jsonl").read_text().splitlines()]
    assert len(written) == 9 and written[0]["messages"][0]["role"] == "user"
    assert len((tmp_path / "valid.jsonl").read_text().splitlines()) == 2
    assert [lesson.id for lesson in lessons.untrained()] == [1]


# ---------- the web search of a local brain ----------

PAGE = '''<div class="result"><a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Ffr.wikipedia.org%2Fwiki%2FAddition&amp;rut=abc">Addition &#8212; <b>Wikip&eacute;dia</b></a>
<a class="result__snippet" href="x">L'<b>addition</b> est une op&eacute;ration : 1 + 1 = 2.</a></div>
<div class="result"><a rel="nofollow" class="result__a" href="https://www.ilemaths.net/sujet-1-1.html">Combien font 1+1 ?</a>
<a class="result__snippet" href="y">Tout est ici.</a></div>'''


def test_search_results_are_read_from_the_page():
    assert websearch.parse(PAGE) == [
        websearch.Result("Addition — Wikipédia", "https://fr.wikipedia.org/wiki/Addition", "L'addition est une opération : 1 + 1 = 2."),
        websearch.Result("Combien font 1+1 ?", "https://www.ilemaths.net/sujet-1-1.html", "Tout est ici.")]


# ---------- his tools ----------

class FakeMissions:
    def __init__(self) -> None:
        self.goals: list[str] = []

    def start(self, goal: str):
        self.goals.append(goal)
        return missions.Mission(7, goal)


def text(result: dict) -> str:
    return result["content"][0]["text"]


def test_a_correction_is_noted_and_its_verification_starts_in_the_background(local, monkeypatch):
    desk = FakeMissions()
    monkeypatch.setattr(missions, "manager", desk)
    result = asyncio.run(tools.learn_correction.handler({"question": "Combien font 1 + 1 ?", "wrong_answer": "3", "right_answer": "2"}))
    assert "lesson 1" in text(result).lower() and "mission 7" in text(result).lower()
    (goal,) = desk.goals
    assert "lesson 1" in goal.lower() and "« 3 »" in goal and "« 2 »" in goal and "conclude_lesson" in goal and "web_search" in goal


def test_with_claude_nothing_is_learnt(local, monkeypatch):
    monkeypatch.setattr(settings, "brain", "claude")
    result = asyncio.run(tools.learn_correction.handler({"question": "q", "wrong_answer": "a", "right_answer": "b"}))
    assert result["is_error"] and lessons.everything() == []


def test_the_verification_saves_its_conclusion_with_a_tool(local):
    corrected()
    refused = asyncio.run(tools.conclude_lesson.handler({"id": 1, "verdict": "confirmed", "justification": "Parce que.", "sources": [], "examples": []}))
    saved = asyncio.run(tools.conclude_lesson.handler({"id": 1, "verdict": "confirmed", "justification": PROOF["why"], "sources": PROOF["sources"], "examples": EXAMPLES}))
    assert refused["is_error"] and "source" in text(refused).lower()
    assert "confirmed" in text(saved) and lessons.get(1).state == "confirmed"


def test_a_local_brain_searches_the_web_with_its_own_tool(local, monkeypatch):
    async def search(query: str, limit: int = 6):
        return [websearch.Result("Addition — Wikipédia", "https://fr.wikipedia.org/wiki/Addition", "1 + 1 = 2.")]

    monkeypatch.setattr(websearch, "search", search)
    found = text(asyncio.run(tools.web_search.handler({"query": "combien font 1+1"})))
    assert "Addition — Wikipédia" in found and "https://fr.wikipedia.org/wiki/Addition" in found


# ---------- which brain gets what ----------

def test_only_a_local_brain_learns(local, monkeypatch):
    lessons.conclude(corrected().id, **PROOF)
    learning = {"mcp__jarvis__learn_correction", "mcp__jarvis__conclude_lesson", "mcp__jarvis__web_search"}
    options = Brain()._options()
    assert learning <= set(options.allowed_tools) and "Combien font 1 + 1 ?" in options.system_prompt and "learn_correction" in options.system_prompt
    mission = Brain(mission=True)._options()
    assert {"mcp__jarvis__conclude_lesson", "mcp__jarvis__web_search"} <= set(mission.allowed_tools)
    assert "mcp__jarvis__learn_correction" not in mission.allowed_tools
    monkeypatch.setattr(settings, "brain", "claude")
    claude = Brain()._options()
    assert not learning & set(claude.allowed_tools) and "Combien font 1 + 1 ?" not in claude.system_prompt


# ---------- the settings page ----------

def test_the_page_lists_what_he_learnt_and_can_forget_it(local):
    page = TestClient(server.app, base_url="http://127.0.0.1:8787")
    lessons.conclude(corrected().id, **PROOF)
    lessons.add("Capitale de l'Australie ?", "Sydney", "Canberra")
    listed = page.get("/api/lessons").json()
    assert listed["enabled"] and listed["untrained"] == 1
    assert [(entry["id"], entry["state"], entry["examples"]) for entry in listed["lessons"]] == [(2, "pending", 0), (1, "confirmed", 10)]
    assert page.delete("/api/lessons/1").json() == {"ok": True}
    assert [entry["id"] for entry in page.get("/api/lessons").json()["lessons"]] == [2]
