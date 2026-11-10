"""Proactive alerts: the assistant writes to the phone by himself when something deserves it.

Three gentle watches, one sweep every few minutes (never a tight loop, so the worker stays cool):
- GitHub: a workflow run (deployment, CI) that failed since the last sweep;
- Gmail: new unread mail marked important in the primary inbox, grouped in one message;
- Calendar: an event starting in about ten minutes, with its Meet link.
Everything sent is remembered in data/jarvis.db (table `alerts`), so nothing is ever sent twice,
even across restarts. Between 23:00 and 07:00 only meeting reminders go out; the rest waits.
Each watch has its own switch (ALERTS_DEPLOYS, ALERTS_MAIL, ALERTS_MEETINGS), re-read at every sweep.
`edwin alerts` runs one sweep by hand (dry run; `--send` really sends and records).
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr
from zoneinfo import ZoneInfo

from . import store
from .config import settings

log = logging.getLogger("jarvis.watch")

INTERVAL = 180  # seconds between two sweeps: a meeting is announced 10 to 13 minutes ahead
QUIET_FROM, QUIET_TO = 23, 7  # local hours: only meeting reminders between the two
MEETING_LEAD = 10  # minutes before the start of an event
ACTIVE_REPO_DAYS = 7  # only repositories pushed recently are polled for failed runs
MAX_REPOS = 8
LOOKBACK = timedelta(hours=24)  # after a long pause, older failures and mail are not reported
STARTUP_DELAY = 30  # seconds: let the worker load its models before the first network calls

Send = Callable[[str], Awaitable[None]]
_last_error: dict[str, str] = {}


def _tz() -> ZoneInfo:
    return ZoneInfo(settings.timezone)


def _title() -> str:
    return settings.owner_title or "Monsieur"


def is_quiet(local: datetime) -> bool:
    return local.hour >= QUIET_FROM or local.hour < QUIET_TO


def _since(kind: str, now: datetime) -> datetime:
    """Where the previous sweep of this kind stopped (never more than LOOKBACK ago; `now` on the first sweep)."""
    stored = store.watch_get(f"{kind}_since")
    try:
        last = datetime.fromisoformat(stored) if stored else now
    except ValueError:
        last = now
    return max(last, now - LOOKBACK)


# ---------- GitHub: failed workflow runs ----------

async def deploys(send: Send, since: datetime, now: datetime, record: bool = True) -> None:
    from .tools_github import _github

    repos = await _github("GET", "/user/repos", params={"sort": "pushed", "per_page": 30, "affiliation": "owner,collaborator"})
    active = [r for r in repos if datetime.fromisoformat(r["pushed_at"]) >= now - timedelta(days=ACTIVE_REPO_DAYS)][:MAX_REPOS]
    for repo in active:
        data = await _github("GET", f"/repos/{repo['full_name']}/actions/runs", params={"status": "failure", "per_page": 5})
        for run in data.get("workflow_runs", []):
            key = str(run["id"])
            if datetime.fromisoformat(run["updated_at"]) <= since or store.alert_sent("deploy", key):
                continue
            await send(f"{_title()}, le déploiement {run['name']} de {repo['full_name']} a échoué sur {run['head_branch']} : {run['html_url']}")
            if record:
                store.mark_alert("deploy", key, now)


# ---------- Gmail: new important mail ----------

async def mail(send: Send, since: datetime, now: datetime, record: bool = True) -> None:
    from .tools_google import GMAIL, _google, _header

    query = f"in:inbox category:primary is:important is:unread after:{int(since.timestamp())}"
    found = await _google("GET", f"{GMAIL}/messages", params={"q": query, "maxResults": 10})
    new = [m["id"] for m in found.get("messages", []) if not store.alert_sent("mail", m["id"])]
    lines = []
    for message_id in new:
        msg = await _google("GET", f"{GMAIL}/messages/{message_id}", params={"format": "metadata", "metadataHeaders": ["From", "Subject"]})
        name, address = parseaddr(_header(msg, "From"))
        lines.append(f"{name or address or 'expéditeur inconnu'} — « {_header(msg, 'Subject') or 'sans objet'} »")
    if not lines:
        return
    if len(lines) == 1:
        text = f"{_title()}, un nouveau message important : {lines[0]}."
    else:
        text = f"{_title()}, {len(lines)} nouveaux messages importants :\n" + "\n".join(f"• {line}" for line in lines)
    await send(text)
    if record:
        for message_id in new:
            store.mark_alert("mail", message_id, now)


# ---------- Calendar: an event starting soon ----------

def _meet_link(ev: dict) -> str:
    return ev.get("hangoutLink") or next((e["uri"] for e in ev.get("conferenceData", {}).get("entryPoints", []) if e.get("entryPointType") == "video"), "")


def _declined(ev: dict) -> bool:
    return any(a.get("self") and a.get("responseStatus") == "declined" for a in ev.get("attendees", []))


async def meetings(send: Send, now: datetime, record: bool = True) -> None:
    from .tools_google import CALENDAR, _google

    window = timedelta(minutes=MEETING_LEAD) + timedelta(seconds=INTERVAL)
    data = await _google("GET", f"{CALENDAR}/calendars/primary/events", params={
        "timeMin": now.isoformat(), "timeMax": (now + window).isoformat(),
        "singleEvents": "true", "orderBy": "startTime", "maxResults": 10})
    for ev in data.get("items", []):
        start = ev.get("start", {}).get("dateTime")  # all-day events have no dateTime: no reminder
        if not start or ev.get("status") == "cancelled" or _declined(ev) or store.alert_sent("meeting", ev["id"]):
            continue
        start_at = datetime.fromisoformat(start)
        if start_at < now:
            continue
        minutes = max(1, round((start_at - now).total_seconds() / 60))
        text = f"{_title()}, « {ev.get('summary') or 'sans titre'} » commence dans {minutes} minute{'s' if minutes > 1 else ''}, à {start_at.astimezone(_tz()):%H:%M}."
        if meet := _meet_link(ev):
            text += f" Lien Meet : {meet}"
        await send(text)
        if record:
            store.mark_alert("meeting", ev["id"], now)


# ---------- the sweep ----------

async def _guarded(kind: str, coro: Awaitable[None]) -> bool:
    """Runs one watch; a failure (Google not connected, network down…) is logged once, not every three minutes."""
    try:
        await coro
    except Exception as e:  # noqa: BLE001 — the watch must survive anything
        message = str(e) or type(e).__name__
        if _last_error.get(kind) != message:
            _last_error[kind] = message
            log.warning("watch %s: %s", kind, message)
        return False
    if _last_error.pop(kind, None):
        log.info("watch %s: back to normal", kind)
    return True


async def sweep(send: Send, now: datetime | None = None, record: bool = True) -> None:
    """One pass over the three watches. With record=False nothing is written: a dry run."""
    now = now or datetime.now(UTC)
    if settings.alerts_meetings:
        await _guarded("meetings", meetings(send, now, record))
    if is_quiet(now.astimezone(_tz())):
        return  # deploys and mail wait for 7:00; their cursors stay where they are
    for kind, enabled, watch in (("deploys", settings.alerts_deploys, deploys), ("mail", settings.alerts_mail, mail)):
        if not enabled:
            continue
        since = _since(kind, now)
        if await _guarded(kind, watch(send, since, now, record)) and record:
            store.watch_set(f"{kind}_since", now.isoformat())


async def run(send: Send, every: float = INTERVAL) -> None:
    """The watch loop of the worker: one sweep every `every` seconds, switches re-read each time."""
    await asyncio.sleep(STARTUP_DELAY)
    store.prune_alerts(datetime.now(UTC) - timedelta(days=30))
    log.info("watch: one sweep every %ss (deploys=%s mail=%s meetings=%s)", every, settings.alerts_deploys, settings.alerts_mail, settings.alerts_meetings)
    while True:
        try:
            settings.reload()  # the switches on the Connexions page apply without a restart
            await sweep(send)
        except Exception:
            log.exception("watch sweep failed")
        await asyncio.sleep(every)


async def once(really_send: bool = False) -> None:
    """`edwin alerts [--send]`: one sweep by hand, printed; with --send also delivered (PREFERRED_CHANNEL) and recorded."""
    from . import outbox

    box = outbox.standalone()
    sent: list[str] = []

    async def show(text: str) -> None:
        print(f"→ {text}")
        if really_send:
            await box.send(text)
        sent.append(text)

    if really_send and not box.channels:
        raise SystemExit("Aucun canal n'est configuré (iMessage : IMESSAGE_CHAT_ID ; Discord : DISCORD_BOT_TOKEN et DISCORD_OWNER_ID).")
    local = datetime.now(_tz())
    print(f"Veille : déploiements={'on' if settings.alerts_deploys else 'off'} mails={'on' if settings.alerts_mail else 'off'} "
          f"réunions={'on' if settings.alerts_meetings else 'off'} · {local:%H:%M}"
          f"{' (heures calmes : réunions seulement)' if is_quiet(local) else ''}")
    await sweep(show, record=really_send)
    for kind, error in _last_error.items():
        print(f"✗ {kind} : {error}")
    if not sent:
        print("Rien à signaler.")
    elif really_send:
        print(f"{len(sent)} message(s) envoyé(s) et mémorisé(s).")
    else:
        print(f"{len(sent)} message(s) à envoyer (essai à blanc : rien n'est mémorisé ; ajoutez --send).")
