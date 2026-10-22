"""Claude as Jarvis's brain: one persistent session, Console API key first, Max login as backup."""

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from claude_agent_sdk import (
    AgentDefinition,
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    StreamEvent,
    TextBlock,
)

from . import desktop, memory, tools
from .config import DATA, ROOT, settings

log = logging.getLogger("jarvis.brain")

# A stray key in the environment would silently replace the Max login, so the
# key is only ever handed to the CLI explicitly (see _options).
os.environ.pop("ANTHROPIC_API_KEY", None)

AUTH_ERRORS = {"authentication_failed", "billing_error"}
AUTH_HTTP_STATUSES = {401, 402, 403}
WORKSPACE = DATA / "workspace"

OnText = Callable[[str], Awaitable[None]]

TITLES_EN = {"monsieur": "Sir", "madame": "Madam", "mademoiselle": "Miss"}

TAGLINES = {
    "EDWIN": "Engine for Digital Workflows, Integrations & Notifications",
    "KAIROS": "Kernel for Automated Infrastructure, Routing & Operational Scheduling",
}

NAME_MEANINGS = {
    "EDWIN": "Your name honours Edwin Jarvis, the Stark family's butler whose name inspired Tony Stark's JARVIS; "
             "written E.D.W.I.N. it stands for Engine for Digital Workflows, Integrations & Notifications. "
             "Say it as a word, never letter by letter.",
    "KAIROS": "Your name is written K.A.I.R.O.S. — Kernel for Automated Infrastructure, Routing & Operational "
              "Scheduling — and kairos is also the ancient Greek word for the opportune moment. Say it as a word, "
              "never letter by letter.",
    "ALFRED": "If asked, your name stands for « Assistant Loyal, Fiable, Rapide Et Discret ».",
    "JARVIS": 'If asked, your name stands for "Just A Rather Very Intelligent System".',
}


class AuthFailed(Exception):
    pass


PLAYWRIGHT_BIN = ROOT / "node_modules" / ".bin" / "mcp-server-playwright"
BROWSER_PROFILE = DATA / "browser"  # the assistant's own Chrome profile: sign in there once, it stays signed in


def mcp_servers() -> dict:
    servers = {tools.SERVER_NAME: tools.server, desktop.SERVER_NAME: desktop.server}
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


def specialists() -> dict[str, AgentDefinition]:
    """Heavier work goes to specialists on stronger models; the conversation itself stays fast."""
    common = ("Tu travailles pour Kairos, l'assistant personnel de son propriétaire. Réponds dans la langue de la "
              "demande. Rends un compte rendu clair et complet, sans fioritures ; les fichiers que tu crées vont "
              "dans le dossier de travail courant.")
    return {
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
            description="Agir dans une application native du Mac (hors navigateur) : écrire dans une app, cliquer sur ses boutons, "
                        "utiliser ses menus, déposer ou envoyer un fichier, lire ce qui est à l'écran.",
            prompt=f"Tu es les mains et les yeux sur l'ordinateur. {common} Méthode : activate(application) → screenshot → repère "
                   "précisément l'élément → click / type_text / press_keys → screenshot pour vérifier, et recommence si besoin. "
                   "Les coordonnées sont celles de la dernière capture. Avant toute action irréversible (envoyer, supprimer, payer), "
                   "arrête-toi et demande confirmation.",
            tools=[*desktop.tool_names, "Read"],
            model=settings.model_navigator,
            effort="medium",
        ),
    }


def system_prompt() -> str:
    owner = settings.owner_name or settings.owner_title or "your owner"
    title = settings.owner_title or settings.owner_name
    return (Path(__file__).parent / "prompts" / "system.md").read_text().format(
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
    )


def context_line(channel: str) -> str:
    now = datetime.now(ZoneInfo(settings.timezone))
    return f"[contexte: {now:%A %Y-%m-%d %H:%M} ({settings.timezone}) · canal: {channel}]"


class Brain:
    def __init__(self, auth: str | None = None, model: str | None = None) -> None:
        self.auth = auth or settings.claude_auth
        self.model = model or settings.model
        self.mode = "key" if self.auth != "subscription" and settings.claude_api_key else "subscription"
        self._client: ClaudeSDKClient | None = None
        self._session_id: str | None = None
        self._lock = asyncio.Lock()

    def _options(self) -> ClaudeAgentOptions:
        WORKSPACE.mkdir(parents=True, exist_ok=True)
        return ClaudeAgentOptions(
            system_prompt=system_prompt(),
            model=self.model,
            effort=settings.effort,
            tools=["WebSearch", "WebFetch", "Agent"],
            allowed_tools=["WebSearch", "WebFetch", "Agent", "Read", "Write", "Edit", "Glob", "Grep",
                           *tools.tool_names, *desktop.tool_names, "mcp__playwright"],
            agents=specialists(),
            mcp_servers=mcp_servers(),
            strict_mcp_config=True,
            setting_sources=[],  # keep the owner's own ~/.claude hooks, plugins and CLAUDE.md out
            permission_mode="dontAsk",
            cwd=WORKSPACE,
            env={"ANTHROPIC_API_KEY": settings.claude_api_key} if self.mode == "key" else {},
            resume=self._session_id,
            include_partial_messages=True,
            verbatim_prompts=True,
            stderr=lambda line: log.debug("cli: %s", line),
        )

    async def connect(self) -> None:
        """Start the Claude session now, so the first question doesn't pay for it."""
        if self._client is None:
            self._client = ClaudeSDKClient(self._options())
            await self._client.connect()
            log.info("Claude connected via %s", "API key" if self.mode == "key" else "Max login")

    async def warm_up(self) -> None:
        """Connect and run one tiny turn: the first turn of a session is several seconds slower."""
        await self.ask("[démarrage du système, pas l'utilisateur] Réponds uniquement : prêt.", "système")

    async def close(self) -> None:
        if self._client:
            await self._client.disconnect()
            self._client = None

    async def ask(self, text: str, channel: str, on_text: OnText | None = None) -> str:
        """Send one user turn; stream reply text to `on_text`; return the full reply."""
        prompt = f"{context_line(channel)}\n{text}"
        async with self._lock:
            try:
                return await self._turn(prompt, on_text)
            except AuthFailed as e:
                if self.mode != "key" or self.auth != "key_then_subscription":
                    log.error("Claude authentication failed (%s, %s)", self.mode, e)
                    return "Je n'arrive pas à joindre Claude : l'authentification a échoué."
                log.warning("API key rejected (%s); switching to the Max login", e)
                self.mode = "subscription"
                await self.close()
                return await self._turn(prompt, on_text)

    async def _turn(self, prompt: str, on_text: OnText | None) -> str:
        await self.connect()
        await self._client.query(prompt)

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
                if msg.error in AUTH_ERRORS:
                    failure = msg.error
                    continue
                texts = [b.text for b in msg.content if isinstance(b, TextBlock)]
                parts += texts
                if on_text and not streamed:
                    for t in texts:
                        await on_text(t)
            elif isinstance(msg, ResultMessage):
                self._session_id = msg.session_id
                if msg.is_error and msg.api_error_status in AUTH_HTTP_STATUSES:
                    failure = failure or f"HTTP {msg.api_error_status}"
        if failure:
            raise AuthFailed(failure)
        return "\n".join(p.strip() for p in parts if p.strip())
