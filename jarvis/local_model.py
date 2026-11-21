"""A local model as the brain: LM Studio, Ollama or llama.cpp, through the Anthropic-compatible interface they
serve (`POST /v1/messages`). The engine stays the Claude Agent SDK: its CLI is told to talk to that server
instead of Anthropic, so the tools, the specialists and the MCP servers are the very same.

Tried on a stand-in server (2026-11): every request lands on `/v1/messages`, the token goes as a Bearer header,
a tool call makes its round trip, and a server that is down is known within a second once retries are kept low.
"""

import re

import httpx

from .config import settings

DEFAULT_URL = "http://localhost:1234"  # LM Studio's; Ollama listens on 11434
TOKEN = "local"  # these servers want a token to be there and do not read it, unless the owner set a key on his


def base_url(url: str | None = None) -> str:
    """The server's address, without what gets pasted with it (`/v1`, `/v1/messages`, a final slash)."""
    typed = (settings.local_model_url if url is None else url).strip() or DEFAULT_URL
    if "://" not in typed:
        typed = f"http://{typed}"
    return re.sub(r"(/v1(/messages|/models)?)?/*$", "", typed)


def _token() -> str:
    return settings.local_model_key or TOKEN


def env(model: str | None = None) -> dict[str, str]:
    """What the CLI is given to work with the local server instead of Anthropic."""
    model = model or settings.local_model
    return {
        "ANTHROPIC_BASE_URL": base_url(),
        "ANTHROPIC_AUTH_TOKEN": _token(),
        "ANTHROPIC_API_KEY": "",  # the Claude key stays with Claude
        # every model the CLI may pick by itself (titles, summaries, specialists) is the local one
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": model,
        "CLAUDE_CODE_SUBAGENT_MODEL": model,
        "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS": "1",  # plain requests: fewer fields a local server could refuse
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",  # nothing else leaves the machine
        "CLAUDE_CODE_ATTRIBUTION_HEADER": "0",  # LM Studio's guide: a changing header defeats the server's prompt cache
        "CLAUDE_CODE_MAX_RETRIES": "2",  # a server that is down is said within seconds, not after a minute of retries
    }


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=3)


async def models(url: str | None = None) -> list[str]:
    """The models the server offers, as it names them."""
    async with client() as http:
        r = await http.get(f"{base_url(url)}/v1/models", headers={"Authorization": f"Bearer {_token()}"})
        r.raise_for_status()
        return [m["id"] for m in r.json().get("data", []) if m.get("id")]


def down() -> str:
    """What he says when the local server does not answer (said aloud: no scheme, no error code)."""
    where = base_url().split("://", 1)[1]
    return (f"Je n'arrive pas à joindre le modèle local. Vérifiez que LM Studio ou Ollama est lancé à l'adresse {where} "
            f"et que le modèle {settings.local_model} y est chargé.")


def refused(status: int) -> str:
    """What he says when the server is there but answers with an error (a model or a server too old for this interface)."""
    return (f"Le modèle local a refusé la demande, erreur {status}. Essayez un autre modèle, ou mettez LM Studio ou Ollama à jour ; "
            "le détail est dans le journal.")


def unset() -> str:
    return "Aucun modèle local n'est choisi. Indiquez-le dans Réglages, section Cerveau."
