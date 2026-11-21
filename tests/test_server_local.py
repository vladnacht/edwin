"""The settings page chooses the brain: what the server lets it write, list and try."""

import asyncio

import pytest

from jarvis import local_model, settings_store
from jarvis.config import settings
from jarvis.web import checks, server


@pytest.fixture
def local(monkeypatch):
    monkeypatch.setattr(settings, "brain", "local")
    monkeypatch.setattr(settings, "local_model_url", "http://localhost:1234")
    monkeypatch.setattr(settings, "local_model", "qwen3-coder-30b")
    monkeypatch.setattr(settings, "local_model_key", "")


class FakeBrain:
    """A brain whose one turn is written in advance."""

    reply, tools, failure = "OK", ["mcp__jarvis__resource_usage"], ""
    made: list[str | None] = []

    def __init__(self, auth: str | None = None) -> None:
        type(self).made.append(auth)
        self.used_tools: list[str] = []

    async def ask(self, text: str, channel: str) -> str:
        self.used_tools = list(self.tools)
        return self.reply

    async def close(self) -> None:
        pass


@pytest.fixture
def fake_brain(monkeypatch):
    import jarvis.brain

    monkeypatch.setattr(jarvis.brain, "Brain", FakeBrain)
    monkeypatch.setattr(FakeBrain, "made", [])
    return FakeBrain


def test_the_page_may_write_the_brain_and_never_reads_the_key_back():
    assert {"BRAIN", "LOCAL_MODEL_URL", "LOCAL_MODEL", "LOCAL_MODEL_KEY"} <= server.EDITABLE
    assert "LOCAL_MODEL_KEY" in settings_store.SECRET_KEYS and "LOCAL_MODEL_KEY" not in server.PUBLIC


def test_the_models_of_a_running_server_are_offered(local, monkeypatch):
    async def models(url=None):
        assert url == "http://localhost:11434"
        return ["qwen3-coder:30b", "gemma3:12b"]

    monkeypatch.setattr(local_model, "models", models)
    found = asyncio.run(server.local_models("http://localhost:11434"))
    assert found["ok"] and found["models"] == ["qwen3-coder:30b", "gemma3:12b"]


def test_a_server_that_is_not_running_is_said_with_its_address(local, monkeypatch):
    async def models(url=None):
        raise ConnectionError("refused")

    monkeypatch.setattr(local_model, "models", models)
    found = asyncio.run(server.local_models(""))
    assert not found["ok"] and "localhost:1234" in found["detail"] and "models" not in found


def test_a_local_model_that_answers_and_calls_a_tool_is_fit(local, fake_brain):
    result = asyncio.run(checks.local_model_check())
    assert result["ok"] and "qwen3-coder-30b" in result["detail"]
    assert fake_brain.made == ["local"]  # tried as the local brain, whichever brain is in use


def test_a_local_model_that_calls_no_tool_is_refused_with_the_reason(local, fake_brain, monkeypatch):
    monkeypatch.setattr(fake_brain, "tools", [])
    result = asyncio.run(checks.local_model_check())
    assert not result["ok"] and "outil" in result["detail"]


def test_a_local_server_that_is_down_fails_the_check(local, fake_brain, monkeypatch):
    monkeypatch.setattr(fake_brain, "reply", local_model.down())
    monkeypatch.setattr(fake_brain, "failure", "server_error")
    result = asyncio.run(checks.local_model_check())
    assert not result["ok"] and "localhost:1234" in result["detail"]


def test_the_check_asks_for_a_model_first(local, fake_brain, monkeypatch):
    monkeypatch.setattr(settings, "local_model", "")
    assert not asyncio.run(checks.local_model_check())["ok"] and fake_brain.made == []


def test_the_home_page_names_the_model_that_thinks(local, monkeypatch):
    assert server.who_thinks() == {"brain": "qwen3-coder-30b", "engineer": "qwen3-coder-30b", "strategist": "qwen3-coder-30b",
                                   "navigator": "qwen3-coder-30b"}
    monkeypatch.setattr(settings, "brain", "claude")
    monkeypatch.setattr(settings, "model", "claude-haiku-5-5")
    assert server.who_thinks()["brain"] == "Haiku 5 5"
