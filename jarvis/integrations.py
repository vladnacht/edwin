"""OAuth connections to Google, GitHub and Notion.

The publisher registers each application once (client id + secret, saved in the settings);
every user then just clicks « Connecter », approves in the browser, and lands back here.
Tokens are stored encrypted; Google access tokens are refreshed automatically.
"""

import base64
import json
import secrets
import sqlite3
import time
from datetime import UTC, datetime
from urllib.parse import urlencode

import httpx

from . import vault
from .config import settings
from .paths import DATA

PROVIDERS: dict[str, dict] = {
    "google": {
        "label": "Google",
        "auth": "https://accounts.google.com/o/oauth2/v2/auth",
        "token": "https://oauth2.googleapis.com/token",
        "scopes": ["openid", "email", "profile",
                   "https://www.googleapis.com/auth/gmail.modify", "https://www.googleapis.com/auth/gmail.settings.basic",
                   "https://www.googleapis.com/auth/calendar"],
        "extra": {"access_type": "offline", "prompt": "consent"},
    },
    "github": {
        "label": "GitHub",
        "auth": "https://github.com/login/oauth/authorize",
        "token": "https://github.com/login/oauth/access_token",
        "scopes": ["repo", "read:user", "user:email", "notifications"],
        "extra": {},
    },
    "notion": {
        "label": "Notion",
        "auth": "https://api.notion.com/v1/oauth/authorize",
        "token": "https://api.notion.com/v1/oauth/token",
        "scopes": [],
        "extra": {"owner": "user", "response_type": "code"},
    },
}

_db = sqlite3.connect(DATA / "jarvis.db", check_same_thread=False)
_db.execute(
    """CREATE TABLE IF NOT EXISTS integrations (
        provider TEXT PRIMARY KEY,
        tokens BLOB NOT NULL,
        account TEXT NOT NULL,
        connected_at TEXT NOT NULL
    )"""
)
_db.commit()
_pending: dict[str, tuple[str, float]] = {}  # state -> (provider, expiry)


class NotConfigured(Exception):
    pass


def credentials(provider: str) -> tuple[str, str]:
    client_id = getattr(settings, f"{provider}_client_id", "")
    secret = getattr(settings, f"{provider}_client_secret", "")
    if not client_id or not secret:
        raise NotConfigured(f"{PROVIDERS[provider]['label']} : identifiants de l'application manquants (à enregistrer une fois).")
    return client_id, secret


def redirect_uri(provider: str) -> str:
    # Notion refuses redirect URIs with an IP address; `localhost` reaches the same server.
    host = "localhost" if provider == "notion" else "127.0.0.1"
    return f"http://{host}:{settings.port}/oauth/{provider}/callback"


def start_url(provider: str) -> str:
    cfg = PROVIDERS[provider]
    client_id, _ = credentials(provider)
    state = secrets.token_urlsafe(24)
    _pending[state] = (provider, time.time() + 600)
    params = {"client_id": client_id, "redirect_uri": redirect_uri(provider), "state": state, **cfg["extra"]}
    if provider != "notion":
        params["response_type"] = "code"
    if cfg["scopes"]:
        params["scope"] = " ".join(cfg["scopes"])
    return f"{cfg['auth']}?{urlencode(params)}"


async def finish(provider: str, code: str, state: str) -> str:
    """Exchange the code for tokens, identify the account, store everything. Returns the account label."""
    pending = _pending.pop(state, None)
    if not pending or pending[0] != provider or pending[1] < time.time():
        raise ValueError("Session de connexion expirée ou invalide ; réessayez.")
    tokens = await _exchange(provider, code)
    account = await _identity(provider, tokens)
    if "expires_in" in tokens:
        tokens["expires_at"] = time.time() + float(tokens["expires_in"])
    _db.execute(
        "INSERT INTO integrations (provider, tokens, account, connected_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(provider) DO UPDATE SET tokens = excluded.tokens, account = excluded.account, connected_at = excluded.connected_at",
        (provider, vault.encrypt(json.dumps(tokens)), account, datetime.now(UTC).isoformat()),
    )
    _db.commit()
    return account


async def _exchange(provider: str, code: str) -> dict:
    cfg = PROVIDERS[provider]
    client_id, secret = credentials(provider)
    async with httpx.AsyncClient(timeout=20) as http:
        if provider == "notion":
            basic = base64.b64encode(f"{client_id}:{secret}".encode()).decode()
            r = await http.post(cfg["token"], headers={"Authorization": f"Basic {basic}", "Notion-Version": "2022-06-28"},
                                json={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(provider)})
        else:
            r = await http.post(cfg["token"], headers={"Accept": "application/json"},
                                data={"client_id": client_id, "client_secret": secret, "code": code,
                                      "redirect_uri": redirect_uri(provider), "grant_type": "authorization_code"})
    data = r.json()
    if r.status_code >= 400 or "access_token" not in data:
        raise ValueError(data.get("error_description") or data.get("error") or f"HTTP {r.status_code}")
    return data


async def _identity(provider: str, tokens: dict) -> str:
    if provider == "notion":
        owner = (tokens.get("owner") or {}).get("user") or {}
        person = owner.get("person") or {}
        return person.get("email") or owner.get("name") or tokens.get("workspace_name") or "Notion"
    url = {"google": "https://www.googleapis.com/oauth2/v3/userinfo", "github": "https://api.github.com/user"}[provider]
    async with httpx.AsyncClient(timeout=20) as http:
        r = await http.get(url, headers={"Authorization": f"Bearer {tokens['access_token']}", "Accept": "application/json"})
    data = r.json() if r.status_code < 400 else {}
    return data.get("email") or data.get("login") or data.get("name") or PROVIDERS[provider]["label"]


def _row(provider: str) -> sqlite3.Row | None:
    _db.row_factory = sqlite3.Row
    return _db.execute("SELECT * FROM integrations WHERE provider = ?", (provider,)).fetchone()


def tokens(provider: str) -> dict | None:
    row = _row(provider)
    return json.loads(vault.decrypt(row["tokens"])) if row else None


async def access_token(provider: str) -> str:
    """A valid access token, refreshed when it has expired (Google's, and GitHub's 8-hour tokens alike)."""
    data = tokens(provider)
    if not data:
        raise NotConfigured(f"{PROVIDERS[provider]['label']} n'est pas connecté.")
    if provider in ("google", "github") and data.get("expires_at", 0) < time.time() + 60 and data.get("refresh_token"):
        client_id, secret = credentials(provider)
        async with httpx.AsyncClient(timeout=20) as http:
            r = await http.post(PROVIDERS[provider]["token"], headers={"Accept": "application/json"}, data={
                "client_id": client_id, "client_secret": secret, "refresh_token": data["refresh_token"],
                "grant_type": "refresh_token"})
        fresh = r.json()
        if "access_token" in fresh:
            data.update(fresh)  # GitHub also rotates the refresh token: keep the new one
            data["expires_at"] = time.time() + float(fresh.get("expires_in", 3600))
            _db.execute("UPDATE integrations SET tokens = ? WHERE provider = ?", (vault.encrypt(json.dumps(data)), provider))
            _db.commit()
    return data["access_token"]


async def disconnect(provider: str) -> None:
    data = tokens(provider)
    if provider == "google" and data:
        try:  # best effort: tell Google the grant is no longer wanted
            async with httpx.AsyncClient(timeout=10) as http:
                await http.post("https://oauth2.googleapis.com/revoke", params={"token": data.get("refresh_token") or data["access_token"]})
        except Exception:
            pass
    _db.execute("DELETE FROM integrations WHERE provider = ?", (provider,))
    _db.commit()


def status() -> list[dict]:
    out = []
    for provider, cfg in PROVIDERS.items():
        row = _row(provider)
        configured = bool(getattr(settings, f"{provider}_client_id", "") and getattr(settings, f"{provider}_client_secret", ""))
        out.append({"id": provider, "label": cfg["label"], "configured": configured, "connected": row is not None,
                    "account": row["account"] if row else "", "connected_at": row["connected_at"] if row else "",
                    "redirect_uri": redirect_uri(provider)})
    return out
