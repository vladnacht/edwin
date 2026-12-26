"""The brain: one persistent session of the Claude Agent SDK. Claude by default (Console API key first, Max login
as backup); a local model when the owner chose one, through the same engine (see local_model.py)."""

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from claude_agent_sdk import (
    AgentDefinition,
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    HookMatcher,
    ResultMessage,
    StreamEvent,
    TextBlock,
    ToolUseBlock,
)

from . import consent, desktop, extensions, lessons, local_model, memory, missions, resources, tools
from .config import DATA, ROOT, settings
from .identity import NAME_MEANINGS

log = logging.getLogger("jarvis.brain")

# A stray key in the environment would silently replace the Max login, so the
# key is only ever handed to the CLI explicitly (see _options).
os.environ.pop("ANTHROPIC_API_KEY", None)

AUTH_ERRORS = {"authentication_failed", "billing_error"}
AUTH_HTTP_STATUSES = {401, 402, 403}
WORKSPACE = DATA / "workspace"

OnText = Callable[[str], Awaitable[None]]

TITLES_EN = {"monsieur": "Sir", "madame": "Madam", "mademoiselle": "Miss"}



class AuthFailed(Exception):
    pass


class LocalDown(Exception):
    """The local server is not there (no `status`) or answered with an error (its HTTP status)."""

    def __init__(self, why: str, status: int | None = None) -> None:
        super().__init__(why)
        self.status = status


PLAYWRIGHT_BIN = ROOT / "node_modules" / ".bin" / "mcp-server-playwright"
BROWSER_PROFILE = DATA / "browser"  # the assistant's own Chrome profile: sign in there once, it stays signed in
BROWSER_IDLE = 600  # seconds without a browser tool call before the Playwright bridge (and Chrome) is stopped
BROWSER_CHECK = 30  # how often the idle timer is checked


def mcp_servers(mission: bool = False, local: bool = False) -> dict:
    """The session's MCP servers. Playwright is declared here but only runs on demand: see Brain.browser.
    A background mission has the assistant's own tools only: the screen and the browser stay with the conversation."""
    own = tools.kit(mission, local)[0]
    if mission:
        return {tools.SERVER_NAME: own}
    servers = {tools.SERVER_NAME: own, desktop.SERVER_NAME: desktop.server}
    if PLAYWRIGHT_BIN.exists():
        BROWSER_PROFILE.mkdir(parents=True, exist_ok=True)
        servers["playwright"] = {
            "type": "stdio",
            "command": str(PLAYWRIGHT_BIN),
            "args": ["--browser", "chrome", "--user-data-dir", str(BROWSER_PROFILE), "--viewport-size", "1280x800"],
        }
    else:
        log.warning("Playwright MCP not installed (npm install at the project root): no browser control")
    return servers


def specialists(local: str = "") -> dict[str, AgentDefinition]:
    """Heavier work goes to specialists on stronger models; the conversation itself stays fast. With a local
    model (`local`, its name) there is one model for everything, and no web search: that is a service of Anthropic's."""
    common = ("Tu travailles pour Kairos, l'assistant personnel de son propriétaire. Réponds dans la langue de la "
              "demande. Rends un compte rendu clair et complet, sans fioritures ; les fichiers que tu crées vont "
              "dans le dossier de travail courant.")
    agents = {
        "ingenieur": AgentDefinition(
            description="Développement, code, scripts, analyse technique, rédaction longue, automatisation.",
            prompt=f"Tu es l'ingénieur. {common} Travaille avec rigueur, teste ce qui peut l'être, explique tes choix.",
            tools=["Read", "Write", "Edit", "Glob", "Grep", "WebSearch", "WebFetch"],
            model=settings.model_engineer,
            effort="high",
        ),
        "stratege": AgentDefinition(
            description="Tâches denses et complexes demandant une longue réflexion : architecture, plans, analyses "
                        "approfondies, décisions difficiles, synthèses de grands volumes.",
            prompt=f"Tu es le stratège. {common} Prends le temps de raisonner en profondeur, pèse les options, "
                   "puis conclus nettement.",
            tools=["Read", "Glob", "Grep", "WebSearch", "WebFetch"],
            model=settings.model_strategist,
            effort="max",
        ),
        "navigateur": AgentDefinition(
            description="Tout ce qui se fait DANS un site web ou une application web : lire une page, remplir un formulaire, "
                        "écrire un message dans Gemini ou ChatGPT, envoyer un fichier, cliquer, naviguer. Pas pour simplement ouvrir une URL.",
            prompt=f"Tu es le navigateur. {common} Tu pilotes le navigateur avec les outils Playwright (mcp__playwright__*) : "
                   "navigue, prends un instantané (browser_snapshot) pour voir la page, agis sur les éléments, puis vérifie le résultat "
                   "par un nouvel instantané. Si une connexion est demandée, arrête-toi et explique que le propriétaire doit se "
                   "connecter une fois dans cette fenêtre. Ne devine jamais un résultat : constate-le.",
            tools=None,  # inherits everything, including the Playwright tools
            model=settings.model_navigator,
            effort="medium",
        ),
        "ordinateur": AgentDefinition(
            description="Agir sur le Mac lui-même comme une personne assise devant : n'importe quelle application (Claude, Discord, "
                        "Finder, Notes, Réglages…), sur n'importe lequel des écrans — regarder, lire une fenêtre, cliquer, survoler, "
                        "faire défiler, glisser-déposer, taper, raccourcis, menus, presse-papiers.",
            prompt=f"Tu es les mains et les yeux sur l'ordinateur ; tu t'en sers comme une personne. {common} "
                   "Regarder : `windows` dit quelles fenêtres sont ouvertes et sur quel écran ; `activate` met une application "
                   "(et une de ses fenêtres) devant ; `ui_elements` liste les boutons, champs et liens de la fenêtre avec un numéro "
                   "— c'est le moyen le plus sûr de trouver une cible, à préférer à la capture ; `ui_read` lit tout le texte d'une "
                   "fenêtre sans la faire défiler ; `screenshot` montre un écran (celui de la fenêtre active, ou `screen` pour un "
                   "autre) et `zoom` grossit un détail illisible. "
                   "Agir : `ui_click` sur un numéro quand l'élément est listé, sinon `click` aux coordonnées de la DERNIÈRE capture ; "
                   "`move` pour survoler ; `scroll` sur le contenu à faire défiler (il dit quand rien n'a bougé) ; `drag` ; "
                   "`type_text` après avoir cliqué dans le champ ; `press_keys` ; `menu` pour la barre de menus ; "
                   "`clipboard_write` puis cmd+v pour un long texte, cmd+c puis `clipboard_read` pour récupérer une sélection ; "
                   "`wait` quand une page charge. "
                   "Méthode : une action à la fois, puis constate son effet (`ui_elements`, `ui_read` ou capture) avant la "
                   "suivante ; si rien n'a changé, ne répète pas la même action : cherche pourquoi (mauvaise fenêtre devant, "
                   "mauvais écran, élément hors champ, fenêtre de dialogue ouverte). Une application Electron ou Chrome ne livre "
                   "ses éléments que lorsqu'elle est devant : `activate` d'abord. "
                   "Limites : avant toute action irréversible (envoyer, supprimer, payer, publier, valider un formulaire), "
                   "arrête-toi et demande confirmation, sauf si la demande l'ordonne expressément. Ne tape jamais de mot de "
                   "passe, de code de carte ni de code de validation : dis au propriétaire de le faire. Ne ferme pas et ne "
                   "modifie pas ce que tu n'as pas ouvert toi-même sans qu'on te le demande. Ne devine jamais un résultat : "
                   "constate-le.",
            tools=[*desktop.tool_names, "Read"],
            model=settings.model_navigator,
            effort="medium",
        ),
    }
    if local:
        for agent in agents.values():
            agent.model = local
            agent.tools = agent.tools and [t for t in agent.tools if t != "WebSearch"]
    return agents


def keep_in_foreground(tool_input: dict) -> dict:
    """The PreToolUse answer for a delegation. The model sometimes starts a specialist in the background:
    the turn then ends on « il s'en occupe » and the specialist's result never reaches the owner (seen on a
    real mission). A delegation always runs in the foreground: its result is part of the same reply. Said
    explicitly even when the model left the choice out: the engine then decides, and it may choose the background."""
    if tool_input.get("run_in_background") is False:
        return {}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                   "updatedInput": {**tool_input, "run_in_background": False}}}


def connected_services() -> str:
    from . import integrations

    lines = []
    for s in integrations.status():
        if s["connected"]:
            what = {"google": "Google Calendar, Google Meet and Gmail (calendar_* and gmail_* tools)",
                    "github": "GitHub repositories, issues, pull requests, workflow runs and notifications (github_* tools)",
                    "notion": "Notion"}[s["id"]]
            lines.append(f"- {s['label']} ({s['account']}): {what}")
    if settings.imessage_enabled and settings.imessage_chat_id:
        lines.append("- iMessage: the owner's phone (message_owner)")
    if settings.discord_enabled and settings.discord_bot_token and settings.discord_owner_id:
        lines.append("- Discord: private messages with the owner (message_owner) and live conversations in the voice channel "
                     "(call_owner: when he asks for a call, or for what cannot wait)")
    return "\n".join(lines) or "(none yet — the owner can connect Google, GitHub and Notion in Réglages → Connexions)"


LOCAL_NOTE = ("\n\nYou are running on a local model on the owner's machine, not on Claude. The engine's WebSearch tool does not "
              "exist in this mode: search the web with `web_search`, then read a page with WebFetch. Your specialists run on the "
              "same model as you. When the owner corrects a FACT you stated, call `learn_correction` (the question, what you had "
              "answered, what he says): the correction is verified on the Internet in the background, and once confirmed you keep "
              "it and are trained on it. Tell him in one sentence that you are checking; do not argue, and do not just agree. A message that begins with "
              "`[leçons: …]` carries what a verification concluded since: answer accordingly from then on, and tell him the "
              "verdict and its reason briefly.")


MISSION_NOTE = ("\n\nYou are carrying out a mission in the background, alone, in a session of your own: the owner is not "
                "listening and cannot answer a question. Do the whole task with the tools, specialists and extensions you have, "
                "then end with a report written to be read on a phone: what you found or did, the facts and figures that matter, "
                "and what is left for him to decide. You have neither the Mac's screen nor the browser in this mode: if the "
                "task needs them, say so in the report instead of guessing. Never do anything irreversible (send, delete, pay, "
                "publish) unless the mission says so expressly.")


def system_prompt(local: bool = False) -> str:
    owner = settings.owner_name or settings.owner_title or "your owner"
    title = settings.owner_title or settings.owner_name
    return (Path(__file__).parent / "prompts" / "system.md").read_text().format(
        services=connected_services(),
        title=title or "Oui",
        name=settings.assistant_name,
        name_meaning=NAME_MEANINGS.get(settings.assistant_name.upper(), ""),
        owner=owner,
        address_rule=(f"- Mandatory: call {owner} « {title} » (in English « {TITLES_EN.get(title.lower(), title)} ») — "
                      "when answering a call, in greetings, and regularly in your replies. "
                      f"« {title} » alone is the normal form; « {title} {settings.owner_name} » only occasionally, "
                      "never the first name alone." if title and settings.owner_name else
                      f"- Mandatory: call {owner} « {title} » (in English « {TITLES_EN.get(title.lower(), title)} ») — "
                      "when answering a call, in greetings, and regularly in your replies." if title else ""),
        memory=memory.as_prompt(),
    ) + (LOCAL_NOTE + lessons.as_prompt() if local else "")


def context_line(channel: str) -> str:
    now = datetime.now(ZoneInfo(settings.timezone))
    return f"[contexte: {now:%A %Y-%m-%d %H:%M} ({settings.timezone}) · canal: {channel}]"


async def _said(sentence: str, on_text: OnText | None) -> str:
    """A sentence of his own, not the model's: passed on like a reply, so the voice says it too."""
    if on_text:
        await on_text(sentence)
    return sentence


class Brain:
    def __init__(self, auth: str | None = None, model: str | None = None, mission: bool = False) -> None:
        self.mission = mission  # a background mission: a session of its own, without the screen, the browser or the owner
        self.auth = auth or ("local" if settings.brain == "local" else settings.claude_auth)
        self.local = self.auth == "local"
        # a mission works alone and for long: the model that drives the specialists' tools, not the fast one of the conversation
        self.model = model or (settings.local_model if self.local else settings.model_navigator if mission else settings.model)
        self.mode = "local" if self.local else "key" if self.auth != "subscription" and settings.claude_api_key else "subscription"
        self.used_tools: list[str] = []  # the tools called in the last turn (the check of a local model reads it)
        self.failure = ""  # why the local model gave no reply in the last turn, when it did not
        self._client: ClaudeSDKClient | None = None
        self._session_id: str | None = None
        self._lock = asyncio.Lock()
        self._servers: dict = {}
        self._browser_on = False
        self._browser_used = 0.0
        self._browser_lock = asyncio.Lock()
        self._janitor: asyncio.Task | None = None
        self._used = time.monotonic()  # the last turn, for the idle timer
        self._connecting = asyncio.Lock()
        self.consent = consent.Consent()  # the owner's yes, read by the code, before anything that cannot be undone

    @property
    def connected(self) -> bool:
        return self._client is not None

    def _options(self) -> ClaudeAgentOptions:
        WORKSPACE.mkdir(parents=True, exist_ok=True)
        self._servers = mcp_servers(self.mission, self.local)
        local = self.model if self.local else ""
        agents = {**extensions.specialists(local), **specialists(local)}
        if self.mission:
            agents = {name: agent for name, agent in agents.items() if name not in ("navigateur", "ordinateur")}
        mine = tools.kit(self.mission, self.local)[1]
        own = mine if self.mission else [*mine, *desktop.tool_names, "mcp__playwright"]
        builtin = ["WebFetch", "Agent"] if self.local else ["WebSearch", "WebFetch", "Agent"]
        return ClaudeAgentOptions(
            system_prompt=system_prompt(self.local) + (MISSION_NOTE if self.mission else ""),
            model=self.model,
            effort=settings.effort,
            tools=builtin,
            allowed_tools=[*builtin, "Read", "Write", "Edit", "Glob", "Grep", *own, *extensions.allowed_tools()],
            # the owner's extensions are specialists too; each carries its own server, started only while it works
            agents=agents,
            mcp_servers=self._servers,
            **extensions.plugins(),  # his plugins: loaded by the engine, their hooks off (see extensions.py)
            hooks={"PreToolUse": [HookMatcher(matcher="Agent|Task|mcp__playwright__.*", hooks=[self._before_tool], timeout=30),
                                  HookMatcher(matcher=consent.matcher(tools.SERVER_NAME), hooks=[self._before_sensitive])]},
            strict_mcp_config=True,
            setting_sources=[],  # keep the owner's own ~/.claude hooks, plugins and CLAUDE.md out
            permission_mode="dontAsk",
            cwd=WORKSPACE,
            env=local_model.env(self.model) if self.local else {"ANTHROPIC_API_KEY": settings.claude_api_key} if self.mode == "key" else {},
            resume=self._session_id,
            include_partial_messages=True,
            verbatim_prompts=True,
            stderr=lambda line: log.debug("cli: %s", line),
        )

    async def connect(self) -> None:
        """Start the Claude session now, so the first question doesn't pay for it."""
        async with self._connecting:  # hearing the name starts it early; the turn that follows must not start a second one
            if self._client is not None:
                return
            client = ClaudeSDKClient(self._options())
            await client.connect()
            self._client = client
            log.info("brain connected via %s", {"key": "API key", "subscription": "Max login"}.get(self.mode, f"local model {self.model}"))
            self._browser_on = "playwright" in self._servers  # the CLI started it with the session…
            try:
                await self.browser(False)  # …and it goes away until the navigateur needs it
            except Exception as e:
                log.warning("could not stop the browser bridge: %s", e)
            self._used = time.monotonic()
            self._janitor = asyncio.create_task(self._janitor_loop())

    async def warm_up(self) -> None:
        """Connect and run one tiny turn: the first turn of a session is several seconds slower."""
        await self.ask("[démarrage du système, pas l'utilisateur] Réponds uniquement : prêt.", "système")

    async def close(self) -> None:
        if self._janitor and self._janitor is not asyncio.current_task():
            self._janitor.cancel()
        self._janitor = None
        if self._client:
            await self._client.disconnect()
            self._client = None
        self._browser_on = False

    async def rest(self) -> bool:
        """Put the Claude session down (its process and the browser with it) when no turn is running. The
        conversation is kept: the next turn resumes it, a second or two slower than usual. False if busy."""
        if self._client is None or self._lock.locked():
            return False
        async with self._lock:
            await self.close()
        log.info("Claude session put down; it resumes on the next request")
        return True

    # ---- the browser, on demand
    #
    # The CLI cannot add a stdio MCP server to a running session, so Playwright is declared with the
    # session but switched off as soon as the session is up (its process is gone within 50 ms) and
    # switched back on the first time the `navigateur` specialist is called (150 ms, before the
    # specialist starts, so it inherits the browser tools). Ten minutes without a browser tool call
    # and it is stopped again, Chrome with it.

    async def _before_tool(self, data: dict, tool_use_id: str | None, context: dict) -> dict:
        name, tool_input = data.get("tool_name", ""), data.get("tool_input") or {}
        delegation = name in ("Agent", "Task")
        if not delegation or tool_input.get("subagent_type") == "navigateur":
            try:
                await self.browser(True)
            except Exception as e:
                log.warning("could not start the browser bridge: %s", e)
        return keep_in_foreground(tool_input) if delegation else {}

    async def _before_sensitive(self, data: dict, tool_use_id: str | None, context: dict) -> dict:
        return self.consent.check(data.get("tool_name", ""), data.get("tool_input") or {})

    async def browser(self, on: bool) -> None:
        """Start or stop the Playwright bridge inside the running session."""
        if not self._client or "playwright" not in self._servers:
            return
        async with self._browser_lock:
            if on:
                self._browser_used = time.monotonic()
            if on == self._browser_on:
                return
            await self._client.toggle_mcp_server("playwright", on)
            self._browser_on = on
            log.info("browser bridge %s", "started" if on else "stopped")

    async def _janitor_loop(self) -> None:
        """Nothing stays up that is not being used: the browser after ten idle minutes, the session itself
        after `STANDBY_AFTER`."""
        while True:
            await asyncio.sleep(BROWSER_CHECK)
            if self._lock.locked():
                continue
            if time.monotonic() - self._used > settings.standby_after:
                if await self.rest():
                    return
            elif self._browser_on and time.monotonic() - self._browser_used > BROWSER_IDLE:
                try:
                    await self.browser(False)
                except Exception as e:
                    log.warning("could not stop the browser bridge: %s", e)

    async def ask(self, text: str, channel: str, on_text: OnText | None = None) -> str:
        """Send one user turn; stream reply text to `on_text`; return the full reply."""
        prompt = f"{context_line(channel)}\n{text}"
        if self.local and not self.model:
            return await _said(local_model.unset(), on_text)
        async with self._lock:
            self._used = time.monotonic()
            if not self.mission:  # what the machine and the missions did meanwhile is told to the conversation, not to a mission
                self.consent.heard(text)  # before the turn: only his own words can grant what was asked
                if self.local and (learnt := lessons.take_notes()):
                    prompt = "[leçons: " + " | ".join(learnt) + "]\n" + prompt
                if missions.manager and (ended := missions.manager.take_notes()):
                    prompt = "[missions: " + " | ".join(ended) + "]\n" + prompt
                if resources.governor and (notes := resources.governor.take_notes()):
                    prompt = "[ressources: " + " ".join(notes) + "]\n" + prompt
            try:
                return await self._turn(prompt, on_text)
            except LocalDown as e:  # never a silent fallback to Claude: the owner chose where his words go
                log.error("the local model gave no reply (%s, HTTP %s)", e, e.status)
                self.failure = str(e)
                await self.close()
                return await _said(local_model.refused(e.status) if e.status else local_model.down(), on_text)
            except AuthFailed as e:
                if self.mode != "key" or self.auth != "key_then_subscription":
                    log.error("Claude authentication failed (%s, %s)", self.mode, e)
                    return "Je n'arrive pas à joindre Claude : l'authentification a échoué."
                log.warning("API key rejected (%s); switching to the Max login", e)
                self.mode = "subscription"
                await self.close()
                return await self._turn(prompt, on_text)
            finally:
                self._used = time.monotonic()  # idle time counts from the end of the turn

    async def interrupt(self) -> None:
        """Drop the reply being prepared (the owner spoke over it). The turn then ends by itself with what
        was said so far; the session keeps it, so the next thing he says is understood in context."""
        if self._client is not None and self._lock.locked():
            try:
                await self._client.interrupt()
            except Exception as e:
                log.warning("could not interrupt the reply: %s", e)

    async def _turn(self, prompt: str, on_text: OnText | None) -> str:
        await self.connect()
        await self._client.query(prompt)

        self.used_tools, self.failure = [], ""
        status: int | None = None
        parts: list[str] = []
        streamed = False
        failure: str | None = None
        async for msg in self._client.receive_response():
            if isinstance(msg, StreamEvent):
                ev = msg.event
                if msg.parent_tool_use_id is None and ev.get("type") == "content_block_delta" \
                        and ev.get("delta", {}).get("type") == "text_delta":
                    streamed = True
                    if on_text:
                        await on_text(ev["delta"]["text"])
            elif isinstance(msg, AssistantMessage) and msg.parent_tool_use_id is None:
                if msg.error in AUTH_ERRORS or (self.local and msg.error):
                    said = " ".join(b.text for b in msg.content if isinstance(b, TextBlock))[:300]
                    failure = f"{msg.error}: {said}" if self.local else msg.error  # the server's own words, for the journal
                    continue
                self.used_tools += [b.name for b in msg.content if isinstance(b, ToolUseBlock)]
                texts = [b.text for b in msg.content if isinstance(b, TextBlock)]
                parts += texts
                if on_text and not streamed:
                    for t in texts:
                        await on_text(t)
            elif isinstance(msg, ResultMessage):
                self._session_id = msg.session_id
                status = msg.api_error_status if msg.is_error else None
                if status in AUTH_HTTP_STATUSES or (self.local and status):
                    failure = failure or f"HTTP {status}"
        if failure:
            raise LocalDown(failure, status) if self.local else AuthFailed(failure)
        return "\n".join(p.strip() for p in parts if p.strip())
