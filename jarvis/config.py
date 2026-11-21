"""Settings, from three layers: process environment > web setup (database) > .env file.

The database is what the web setup writes; .env stays for developers; an explicit
environment variable wins over both (handy for tests). Keys and tokens are the exception:
they are read from the database only, where they are encrypted, never from a file or the
environment, so that none can end up in the code or in a commit.
"""

import os
from dataclasses import dataclass, fields

from dotenv import dotenv_values

from . import settings_store
from .paths import DATA, ROOT  # noqa: F401  (re-exported for older imports)


def _local_timezone() -> str:
    """The Mac's own time zone (IANA name), so the assistant tells the time where the owner actually is."""
    try:
        target = os.readlink("/etc/localtime")
        return target.split("zoneinfo/", 1)[1]
    except (OSError, IndexError):
        return "UTC"


def _int(value: str | None) -> int:
    """A numeric setting typed by hand (a Discord id, say): 0 when empty or not a number, never an exception."""
    try:
        return int((value or "0").strip())
    except ValueError:
        return 0


CHANNELS = ("imessage", "discord", "both")  # PREFERRED_CHANNEL: where reminders, the briefing and alerts go


MOVED = "is kept encrypted in the database (Réglages), no longer in this file"


def adopt_secrets() -> list[str]:
    """Keys and tokens live in the database only, encrypted. One found in `.env` (an older installation, or a
    developer's habit) is moved there, unless the database already has its own, and its line leaves the file."""
    path = ROOT / ".env"
    if not path.exists():
        return []
    found = {k: v.strip() for k, v in dotenv_values(path).items() if k in settings_store.SECRET_KEYS and v and v.strip()}
    if not found:
        return []
    saved = settings_store.get_all()
    settings_store.set_many({k: v for k, v in found.items() if not saved.get(k)})

    def without_secret(line: str) -> str:
        name = line.split("=", 1)[0].removeprefix("export ").strip()
        return f"# {name} {MOVED}" if "=" in line and name in found else line

    draft = path.with_name(".env.tmp")
    draft.write_text("\n".join(without_secret(line) for line in path.read_text().splitlines()) + "\n")
    draft.chmod(0o600)
    draft.replace(path)  # in one step: the server and the worker may both be starting
    return sorted(found)


def _layers() -> dict[str, str]:
    adopt_secrets()
    secret = settings_store.SECRET_KEYS
    values = {k: v for k, v in dotenv_values(ROOT / ".env").items() if v is not None and k not in secret}
    values.update(settings_store.get_all())
    values.update({k: os.environ[k] for k in values if k in os.environ and k not in secret})  # a key is never read from the environment
    values.update({k: v for k, v in os.environ.items() if k.startswith("KAIROS_")})
    return {k: v.strip() for k, v in values.items()}


@dataclass
class Settings:
    assistant_name: str = "Edwin"
    claude_api_key: str = ""
    claude_auth: str = "key_then_subscription"  # key_then_subscription | key | subscription
    model: str = "claude-haiku-5-5"  # the conversation: fast
    model_engineer: str = "claude-opus-5-5"  # development, long writing, technical analysis
    model_strategist: str = "claude-fable-5-1"  # dense, complex work needing long reflection
    model_navigator: str = "claude-sonnet-5-5"  # drives the browser and the Mac: needs reliable vision and judgement
    effort: str = "low"
    brain: str = "claude"  # claude | local: who thinks. Claude unless the owner chose a local model
    local_model_url: str = "http://localhost:1234"  # the local server (LM Studio's default; Ollama: http://localhost:11434)
    local_model: str = ""  # the model, as that server names it
    local_model_key: str = ""  # only when the owner set a key on his local server (secret, encrypted in the database)
    elevenlabs_api_key: str = ""
    voice_id: str = ""  # default voice
    voice_id_fr: str = ""  # native French voice, used when speaking French
    voice_id_en: str = ""  # native English voice, used when speaking English
    tts_model: str = "eleven_flash_v2_5"
    voice_energy: str = "lively"  # calm | balanced | lively
    hearing: str = "auto"  # auto | mlx | faster | elevenlabs
    whisper_model: str = "mlx-community/whisper-large-v3-turbo-q4"
    whisper_quick_model: str = "mlx-community/whisper-base-mlx"  # cheap first pass on ambient speech: listens for the name
    faster_whisper_model: str = "turbo"
    faster_whisper_quick_model: str = "base"
    clap_threshold: int = 9000
    openai_api_key: str = ""
    gemini_api_key: str = ""
    hf_token: str = ""
    owner_name: str = ""
    owner_title: str = ""
    timezone: str = ""  # empty = the Mac's own zone
    imessage_enabled: bool = False
    imessage_chat_id: int = 0  # the owner's « to myself » thread in Messages
    briefing_time: str = "08:00"  # weekday morning briefing by iMessage ("" to disable)
    alerts_deploys: bool = True  # proactive iMessage alerts (jarvis/watch.py): failed GitHub workflow runs
    alerts_mail: bool = True  # new unread important mail in the primary inbox
    alerts_meetings: bool = True  # an event starting in ten minutes
    alerts_calls: bool = True  # a new mail he judges cannot wait: he calls on Discord and talks about it
    owner_handles: tuple[str, ...] = ()
    discord_enabled: bool = False
    discord_bot_token: str = ""  # the bot's token from the developer portal (secret, encrypted in the database)
    discord_owner_id: int = 0  # the owner's own Discord user id: the only person the bot answers
    discord_guild_id: int = 0  # the private server shared with the bot (found automatically when it is the only one)
    discord_voice_channel_id: int = 0  # the voice channel used for calls (the server's first one when empty)
    preferred_channel: str = "imessage"  # imessage | discord | both
    google_client_id: str = ""
    google_client_secret: str = ""
    github_client_id: str = ""
    github_client_secret: str = ""
    notion_client_id: str = ""
    notion_client_secret: str = ""
    resource_budget_mb: int = 0  # memory ceiling for the whole assistant, in MB (0 = three tenths of the machine's memory)
    standby_after: int = 300  # seconds without an exchange before he goes back to standby (speech model and Claude session put down)
    port: int = 8787
    setup_completed: bool = False

    def reload(self) -> None:
        """Re-read every layer and update this object in place (modules keep their reference)."""
        v = _layers()
        self.assistant_name = v.get("ASSISTANT_NAME") or "Edwin"
        self.claude_api_key = v.get("CLAUDE_API_KEY", "")
        self.claude_auth = v.get("CLAUDE_AUTH") or "key_then_subscription"
        self.model = v.get("JARVIS_MODEL") or "claude-haiku-5-5"
        self.model_engineer = v.get("JARVIS_MODEL_ENGINEER") or "claude-opus-5-5"
        self.model_strategist = v.get("JARVIS_MODEL_STRATEGIST") or "claude-fable-5-1"
        self.model_navigator = v.get("JARVIS_MODEL_NAVIGATOR") or "claude-sonnet-5-5"
        self.effort = v.get("JARVIS_EFFORT") or "low"
        self.brain = "local" if (v.get("BRAIN") or "").lower() == "local" else "claude"
        self.local_model_url = v.get("LOCAL_MODEL_URL") or "http://localhost:1234"
        self.local_model = v.get("LOCAL_MODEL", "")
        self.local_model_key = v.get("LOCAL_MODEL_KEY", "")
        self.elevenlabs_api_key = v.get("ELEVENLABS_API_KEY", "")
        self.voice_id = v.get("ELEVENLABS_VOICE_ID", "")
        self.voice_id_fr = v.get("ELEVENLABS_VOICE_ID_FR", "")
        self.voice_id_en = v.get("ELEVENLABS_VOICE_ID_EN", "")
        self.tts_model = v.get("ELEVENLABS_MODEL") or "eleven_flash_v2_5"
        self.voice_energy = v.get("VOICE_ENERGY") or "lively"
        self.hearing = v.get("HEARING") or "auto"
        self.whisper_model = v.get("WHISPER_MODEL") or "mlx-community/whisper-large-v3-turbo-q4"
        self.whisper_quick_model = v.get("WHISPER_QUICK_MODEL") or "mlx-community/whisper-base-mlx"
        self.faster_whisper_model = v.get("FASTER_WHISPER_MODEL") or "turbo"
        self.faster_whisper_quick_model = v.get("FASTER_WHISPER_QUICK_MODEL") or "base"
        self.clap_threshold = int(v.get("CLAP_THRESHOLD") or 9000)
        self.openai_api_key = v.get("OPENAI_API_KEY", "")
        self.gemini_api_key = v.get("GEMINI_API_KEY", "")
        self.hf_token = v.get("HF_TOKEN", "")
        self.owner_name = v.get("OWNER_NAME", "")
        self.owner_title = v.get("OWNER_TITLE", "")
        self.timezone = v.get("TIMEZONE") or _local_timezone()
        self.imessage_enabled = (v.get("IMESSAGE_ENABLED") or "false").lower() == "true"
        self.imessage_chat_id = int(v.get("IMESSAGE_CHAT_ID") or 0)
        self.briefing_time = v.get("BRIEFING_TIME", "08:00").strip()
        self.alerts_deploys = (v.get("ALERTS_DEPLOYS") or "true").lower() != "false"
        self.alerts_mail = (v.get("ALERTS_MAIL") or "true").lower() != "false"
        self.alerts_meetings = (v.get("ALERTS_MEETINGS") or "true").lower() != "false"
        self.alerts_calls = (v.get("ALERTS_CALLS") or "true").lower() != "false"
        self.owner_handles = tuple(h.strip() for h in v.get("OWNER_HANDLES", "").split(",") if h.strip())
        self.discord_enabled = (v.get("DISCORD_ENABLED") or "false").lower() == "true"
        self.discord_bot_token = v.get("DISCORD_BOT_TOKEN", "")
        self.discord_owner_id = _int(v.get("DISCORD_OWNER_ID"))
        self.discord_guild_id = _int(v.get("DISCORD_GUILD_ID"))
        self.discord_voice_channel_id = _int(v.get("DISCORD_VOICE_CHANNEL_ID"))
        preferred = (v.get("PREFERRED_CHANNEL") or "imessage").lower()
        self.preferred_channel = preferred if preferred in CHANNELS else "imessage"
        for provider in ("google", "github", "notion"):
            setattr(self, f"{provider}_client_id", v.get(f"{provider.upper()}_CLIENT_ID", ""))
            setattr(self, f"{provider}_client_secret", v.get(f"{provider.upper()}_CLIENT_SECRET", ""))
        self.resource_budget_mb = max(_int(v.get("RESOURCE_BUDGET_MB")), 0)
        self.standby_after = max(_int(v.get("STANDBY_AFTER")) or 300, 30)
        self.port = int(v.get("KAIROS_PORT") or 8787)
        self.setup_completed = (v.get("SETUP_COMPLETED") or "false").lower() == "true"

    def as_dict(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}


settings = Settings()
settings.reload()
