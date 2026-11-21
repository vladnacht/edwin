"""A local model as the brain: the same engine, pointed at LM Studio or Ollama instead of Claude."""

import asyncio

import httpx
import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolUseBlock

from jarvis import brain, local_model
from jarvis.config import settings


@pytest.fixture
def local(monkeypatch):
    """The owner chose a local model; a Claude key is still saved from before."""
    monkeypatch.setattr(settings, "brain", "local")
    monkeypatch.setattr(settings, "local_model_url", "http://localhost:1234")
    monkeypatch.setattr(settings, "local_model", "qwen3-coder-30b")
    monkeypatch.setattr(settings, "local_model_key", "")
    monkeypatch.setattr(settings, "claude_api_key", "sk-test-claude")


class FakeSession:
    """The Claude Agent SDK client, answering one turn with the messages it was given."""

    replies: list = []
    started = 0

    def __init__(self, options) -> None:
        self.options = options

    async def connect(self) -> None:
        type(self).started += 1

    async def disconnect(self) -> None:
        pass

    async def query(self, prompt: str) -> None:
        self.prompt = prompt

    async def receive_response(self):
        for message in self.replies:
            yield message


@pytest.fixture
def session(monkeypatch):
    monkeypatch.setattr(brain, "ClaudeSDKClient", FakeSession)
    monkeypatch.setattr(FakeSession, "started", 0)
    return FakeSession


def said(*blocks, error=None) -> AssistantMessage:
    return AssistantMessage(content=list(blocks), model="qwen3-coder-30b", error=error)


def ended(is_error=False, status=None) -> ResultMessage:
    return ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=is_error, num_turns=1, session_id="s1",
                         api_error_status=status)


def one_turn(text: str = "Bonjour") -> tuple[str, brain.Brain]:
    async def go():
        b = brain.Brain()
        try:
            return await b.ask(text, "texte"), b
        finally:
            await b.close()
    return asyncio.run(go())


# ---------- what the engine is told ----------

def test_the_engine_is_pointed_at_the_local_server(local):
    env = local_model.env()
    assert env["ANTHROPIC_BASE_URL"] == "http://localhost:1234"
    assert env["ANTHROPIC_AUTH_TOKEN"]  # LM Studio and Ollama want one, whatever it says
    assert env["ANTHROPIC_API_KEY"] == ""
    assert "sk-test-claude" not in env.values()  # the Claude key never goes to another server
    for alias in ("ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL"):
        assert env[alias] == "qwen3-coder-30b"


@pytest.mark.parametrize("typed", ["http://localhost:1234/", "http://localhost:1234/v1", "http://localhost:1234/v1/", "localhost:1234",
                                   " http://localhost:1234/v1/messages "])
def test_the_address_is_understood_however_it_is_typed(local, monkeypatch, typed):
    monkeypatch.setattr(settings, "local_model_url", typed)
    assert local_model.base_url() == "http://localhost:1234"


def test_the_address_defaults_to_lm_studio(local, monkeypatch):
    monkeypatch.setattr(settings, "local_model_url", "")
    assert local_model.base_url() == "http://localhost:1234"


def test_the_servers_own_key_is_used_when_there_is_one(local, monkeypatch):
    monkeypatch.setattr(settings, "local_model_key", "lm-secret")
    assert local_model.env()["ANTHROPIC_AUTH_TOKEN"] == "lm-secret"


def test_the_models_of_the_server_are_listed(local, monkeypatch):
    asked = []

    def server(request: httpx.Request) -> httpx.Response:
        asked.append((str(request.url), request.headers.get("authorization")))
        return httpx.Response(200, json={"object": "list", "data": [{"id": "qwen3-coder-30b"}, {"id": "gemma-3-12b"}]})

    monkeypatch.setattr(local_model, "client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(server)))
    assert asyncio.run(local_model.models("http://localhost:11434/v1")) == ["qwen3-coder-30b", "gemma-3-12b"]
    assert asked == [("http://localhost:11434/v1/models", "Bearer local")]


# ---------- the session ----------

def test_a_local_brain_keeps_the_tools_and_the_specialists_on_the_local_model(local):
    options = brain.Brain()._options()
    assert options.model == "qwen3-coder-30b"
    assert options.env == local_model.env()
    assert "Agent" in options.tools and "mcp__jarvis__remember" in options.allowed_tools
    assert "WebSearch" not in options.tools and "WebSearch" not in options.allowed_tools  # a service of Anthropic's
    for name, agent in options.agents.items():
        assert agent.model == "qwen3-coder-30b", name
        assert "WebSearch" not in (agent.tools or []), name


def test_claude_stays_the_brain_unless_the_local_one_is_chosen(local, monkeypatch):
    monkeypatch.setattr(settings, "brain", "claude")
    options = brain.Brain()._options()
    assert options.model == settings.model and "WebSearch" in options.tools
    assert options.env == {"ANTHROPIC_API_KEY": "sk-test-claude"}
    assert options.agents["ingenieur"].model == settings.model_engineer


def test_a_check_of_claude_tests_claude_even_when_the_brain_is_local(local):
    b = brain.Brain(auth="key")
    assert (b.mode, b.model) == ("key", settings.model)
    assert "ANTHROPIC_BASE_URL" not in b._options().env


def test_a_local_reply_is_passed_on_with_the_tools_it_used(local, session):
    session.replies = [said(ToolUseBlock(id="t1", name="mcp__jarvis__resource_usage", input={})),
                       said(TextBlock("Un gigaoctet, Monsieur.")), ended()]
    reply, b = one_turn("Combien consommez-vous ?")
    assert reply == "Un gigaoctet, Monsieur."
    assert b.used_tools == ["mcp__jarvis__resource_usage"]


def test_a_local_server_that_is_down_is_said_plainly(local, session):
    session.replies = [said(TextBlock("API Error: Connection refused — a firewall or proxy may be blocking it (ECONNREFUSED)"),
                            error="server_error"), ended(is_error=True)]
    reply, b = one_turn()
    assert reply == local_model.down() and b.failure
    assert "localhost:1234" in reply and "API Error" not in reply
    assert not b.connected  # the next request starts a fresh session, once the server is back


def test_a_local_brain_never_falls_back_to_claude(local, session):
    session.replies = [said(TextBlock("Invalid API key"), error="authentication_failed"), ended(is_error=True, status=401)]
    reply, b = one_turn()
    assert reply == local_model.refused(401) and b.mode == "local"
    assert session.started == 1  # no second session on the Claude login


def test_a_server_that_answers_with_a_refusal_is_not_called_unreachable(local, session):
    session.replies = [said(TextBlock("API Error: 400 messages: role 'system' is not supported"), error="invalid_request"),
                       ended(is_error=True, status=400)]
    reply, b = one_turn()
    assert reply == local_model.refused(400) and "400" in reply and "joindre" not in reply
    assert b.failure and not b.connected


def test_a_good_turn_leaves_no_failure_behind(local, session):
    session.replies = [said(TextBlock("Oui, Monsieur.")), ended()]
    reply, b = one_turn()
    assert (reply, b.failure) == ("Oui, Monsieur.", "")


def test_a_local_model_is_told_it_cannot_search_the_web(local, monkeypatch):
    assert "WebSearch" in brain.system_prompt(local=True).split("local model")[1]
    monkeypatch.setattr(settings, "brain", "claude")
    assert "local model" not in brain.Brain()._options().system_prompt


def test_without_a_chosen_model_he_says_what_to_set(local, session, monkeypatch):
    monkeypatch.setattr(settings, "local_model", "")
    reply, _ = one_turn()
    assert "Réglages" in reply and session.started == 0


def test_what_he_says_of_a_server_that_is_down_is_spoken_too(local, session):
    session.replies = [said(TextBlock("API Error: Connection refused"), error="server_error"), ended(is_error=True)]
    heard: list[str] = []

    async def go():
        async def on_text(delta: str) -> None:
            heard.append(delta)
        return await brain.Brain().ask("Bonjour", "texte", on_text)

    assert [asyncio.run(go())] == heard == [local_model.down()]
