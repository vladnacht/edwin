"""Google Calendar (with Meet) and Gmail tools, through the owner's OAuth connection."""

import base64
import re
import uuid
from datetime import datetime, timedelta
from email.message import EmailMessage
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from claude_agent_sdk import tool

from . import integrations
from .config import settings

CALENDAR = "https://www.googleapis.com/calendar/v3"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"


def _ok(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def _err(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "is_error": True}


async def _google(method: str, url: str, **kwargs) -> Any:
    try:
        token = await integrations.access_token("google")
    except integrations.NotConfigured:
        raise RuntimeError("Google n'est pas connecté : Réglages → Connexions → Google.")
    async with httpx.AsyncClient(timeout=30) as http:
        r = await http.request(method, url, headers={"Authorization": f"Bearer {token}"}, **kwargs)
    if r.status_code >= 400:
        detail = r.json().get("error", {}).get("message", r.text[:200]) if r.headers.get("content-type", "").startswith("application/json") else r.text[:200]
        raise RuntimeError(f"Google a répondu {r.status_code} : {detail}")
    return r.json() if r.content else {}


def _tz() -> ZoneInfo:
    return ZoneInfo(settings.timezone)


def _when(ev: dict) -> str:
    start = ev.get("start", {})
    if "date" in start:
        return f"{start['date']} (journée)"
    dt = datetime.fromisoformat(start["dateTime"]).astimezone(_tz())
    end = ev.get("end", {}).get("dateTime")
    end_s = f"–{datetime.fromisoformat(end).astimezone(_tz()):%H:%M}" if end else ""
    return f"{dt:%a %d/%m %H:%M}{end_s}"


def _event_line(ev: dict) -> str:
    meet = ev.get("hangoutLink") or next((e["uri"] for e in ev.get("conferenceData", {}).get("entryPoints", []) if e.get("entryPointType") == "video"), "")
    people = ", ".join(a.get("email", "") for a in ev.get("attendees", []) if not a.get("self"))
    bits = [f"[{ev.get('id')}] {_when(ev)} — {ev.get('summary', '(sans titre)')}"]
    if ev.get("location"):
        bits.append(f"lieu : {ev['location']}")
    if people:
        bits.append(f"avec : {people}")
    if meet:
        bits.append(f"Meet : {meet}")
    return " · ".join(bits)


def _range(period: str) -> tuple[datetime, datetime]:
    now = datetime.now(_tz())
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "today":
        return today, today + timedelta(days=1)
    if period == "tomorrow":
        return today + timedelta(days=1), today + timedelta(days=2)
    if period == "week":
        return today, today + timedelta(days=7)
    return now, now + timedelta(days=30)  # "next"


@tool("calendar_events", "List the owner's Google Calendar events (with Google Meet links) for a period.",
      {"type": "object",
       "properties": {"period": {"type": "string", "enum": ["today", "tomorrow", "week", "next"], "description": "today, tomorrow, the next 7 days, or the next 30 days"},
                      "max": {"type": "integer"}},
       "required": ["period"]})
async def calendar_events(args):
    start, end = _range(args["period"])
    try:
        data = await _google("GET", f"{CALENDAR}/calendars/primary/events", params={
            "timeMin": start.isoformat(), "timeMax": end.isoformat(), "singleEvents": "true", "orderBy": "startTime",
            "maxResults": int(args.get("max") or 15)})
    except RuntimeError as e:
        return _err(str(e))
    items = data.get("items", [])
    if not items:
        return _ok("Aucun événement sur cette période.")
    return _ok("\n".join(_event_line(ev) for ev in items))


@tool("calendar_create_event", "Create a Google Calendar event; with meet=true a Google Meet link is added and invitations are e-mailed to attendees.",
      {"type": "object",
       "properties": {"title": {"type": "string"},
                      "start": {"type": "string", "description": "local date-time, ISO 8601, e.g. 2026-10-23T15:00"},
                      "end": {"type": "string", "description": "local date-time; default start + 1 hour"},
                      "attendees": {"type": "array", "items": {"type": "string"}, "description": "e-mail addresses"},
                      "description": {"type": "string"},
                      "meet": {"type": "boolean", "description": "add a Google Meet link"}},
       "required": ["title", "start"]})
async def calendar_create_event(args):
    tz = _tz()
    try:
        start = datetime.fromisoformat(args["start"])
        start = start.replace(tzinfo=tz) if start.tzinfo is None else start
        end = datetime.fromisoformat(args["end"]) if args.get("end") else start + timedelta(hours=1)
        end = end.replace(tzinfo=tz) if end.tzinfo is None else end
    except ValueError:
        return _err("Date invalide ; utilisez le format 2026-10-23T15:00.")
    body: dict[str, Any] = {"summary": args["title"], "description": args.get("description", ""),
                            "start": {"dateTime": start.isoformat(), "timeZone": settings.timezone},
                            "end": {"dateTime": end.isoformat(), "timeZone": settings.timezone}}
    if args.get("attendees"):
        body["attendees"] = [{"email": e} for e in args["attendees"]]
    if args.get("meet"):
        body["conferenceData"] = {"createRequest": {"requestId": uuid.uuid4().hex, "conferenceSolutionKey": {"type": "hangoutsMeet"}}}
    try:
        ev = await _google("POST", f"{CALENDAR}/calendars/primary/events",
                           params={"conferenceDataVersion": 1, "sendUpdates": "all"}, json=body)
    except RuntimeError as e:
        return _err(str(e))
    return _ok("Événement créé : " + _event_line(ev) + (f"\nLien : {ev.get('htmlLink')}" if ev.get("htmlLink") else ""))


@tool("calendar_delete_event", "Delete a Google Calendar event by its id (ask the owner first).", {"event_id": str})
async def calendar_delete_event(args):
    try:
        await _google("DELETE", f"{CALENDAR}/calendars/primary/events/{args['event_id']}", params={"sendUpdates": "all"})
    except RuntimeError as e:
        return _err(str(e))
    return _ok("Événement supprimé.")


def _header(msg: dict, name: str) -> str:
    return next((h["value"] for h in msg.get("payload", {}).get("headers", []) if h["name"].lower() == name.lower()), "")


@tool("gmail_search", "Search the owner's Gmail (Gmail query syntax, e.g. 'is:unread', 'from:x newer_than:2d', 'label:Factures'); returns id, from, subject, date, labels, snippet.",
      {"type": "object", "properties": {"query": {"type": "string"}, "max": {"type": "integer"}}, "required": ["query"]})
async def gmail_search(args):
    try:
        ids = await _google("GET", f"{GMAIL}/messages", params={"q": args["query"], "maxResults": int(args.get("max") or 10)})
        lines = []
        for m in ids.get("messages", []):
            msg = await _google("GET", f"{GMAIL}/messages/{m['id']}",
                                params={"format": "metadata", "metadataHeaders": ["From", "Subject", "Date"]})
            labels = [name for name in msg.get("labelIds", []) if not name.startswith("CATEGORY_")]
            lines.append(f"[{m['id']}] {_header(msg, 'Date')[:22]} · de {_header(msg, 'From')} · « {_header(msg, 'Subject')} » "
                         f"· {', '.join(labels)}\n    {msg.get('snippet', '')[:160]}")
    except RuntimeError as e:
        return _err(str(e))
    return _ok("\n".join(lines) if lines else "Aucun message.")


def _text_of(payload: dict) -> str:
    if payload.get("mimeType") == "text/plain" and payload.get("body", {}).get("data"):
        return base64.urlsafe_b64decode(payload["body"]["data"] + "==").decode(errors="replace")
    for part in payload.get("parts", []) or []:
        text = _text_of(part)
        if text:
            return text
    if payload.get("mimeType") == "text/html" and payload.get("body", {}).get("data"):
        html = base64.urlsafe_b64decode(payload["body"]["data"] + "==").decode(errors="replace")
        return re.sub(r"<[^>]+>", " ", html)
    return ""


@tool("gmail_read", "Read one Gmail message in full by id.", {"message_id": str})
async def gmail_read(args):
    try:
        msg = await _google("GET", f"{GMAIL}/messages/{args['message_id']}", params={"format": "full"})
    except RuntimeError as e:
        return _err(str(e))
    text = " ".join(_text_of(msg.get("payload", {})).split())[:6000]
    return _ok(f"De : {_header(msg, 'From')}\nÀ : {_header(msg, 'To')}\nDate : {_header(msg, 'Date')}\nObjet : {_header(msg, 'Subject')}\n"
               f"Libellés : {', '.join(msg.get('labelIds', []))}\nFil : {msg.get('threadId')}\n\n{text or msg.get('snippet', '')}")


@tool("gmail_labels", "List the owner's Gmail labels (for triage).", {})
async def gmail_labels(args):
    try:
        data = await _google("GET", f"{GMAIL}/labels")
    except RuntimeError as e:
        return _err(str(e))
    names = sorted(label["name"] for label in data.get("labels", []) if label.get("type") == "user") + ["INBOX", "UNREAD", "STARRED", "IMPORTANT", "SPAM", "TRASH"]
    return _ok(", ".join(names))


@tool("gmail_modify", "Add or remove labels on a message: triage (label names), archive (remove INBOX), mark read (remove UNREAD), star (add STARRED).",
      {"type": "object",
       "properties": {"message_id": {"type": "string"}, "add": {"type": "array", "items": {"type": "string"}},
                      "remove": {"type": "array", "items": {"type": "string"}}},
       "required": ["message_id"]})
async def gmail_modify(args):
    try:
        labels = {label["name"].lower(): label["id"] for label in (await _google("GET", f"{GMAIL}/labels")).get("labels", [])}
        def ids(names):  # system labels are their own id (INBOX, UNREAD…); user labels map by name
            return [labels.get(n.lower(), n) for n in names or []]
        await _google("POST", f"{GMAIL}/messages/{args['message_id']}/modify",
                      json={"addLabelIds": ids(args.get("add")), "removeLabelIds": ids(args.get("remove"))})
    except RuntimeError as e:
        return _err(str(e))
    return _ok("Libellés mis à jour.")


def _mime(to: str, subject: str, body: str, reply_to: dict | None) -> str:
    msg = EmailMessage()
    msg["To"] = to
    msg["Subject"] = subject
    if reply_to:
        msg["In-Reply-To"] = reply_to.get("message_id", "")
        msg["References"] = reply_to.get("message_id", "")
    msg.set_content(body)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


async def _reply_context(message_id: str | None) -> dict | None:
    if not message_id:
        return None
    msg = await _google("GET", f"{GMAIL}/messages/{message_id}", params={"format": "metadata", "metadataHeaders": ["Message-ID", "From", "Subject"]})
    return {"message_id": _header(msg, "Message-ID"), "thread": msg.get("threadId"), "from": _header(msg, "From"), "subject": _header(msg, "Subject")}


@tool("gmail_draft", "Create a Gmail draft (never sent by itself). To answer a message, pass reply_to_id: the recipient and subject are taken from it when omitted.",
      {"type": "object",
       "properties": {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"},
                      "reply_to_id": {"type": "string", "description": "id of the message being answered"}},
       "required": ["body"]})
async def gmail_draft(args):
    try:
        ctx = await _reply_context(args.get("reply_to_id"))
        to = args.get("to") or (ctx or {}).get("from", "")
        subject = args.get("subject") or (("Re: " + ctx["subject"]) if ctx else "")
        if not to:
            return _err("Destinataire manquant.")
        message: dict[str, Any] = {"raw": _mime(to, subject, args["body"], ctx)}
        if ctx:
            message["threadId"] = ctx["thread"]
        draft = await _google("POST", f"{GMAIL}/drafts", json={"message": message})
    except RuntimeError as e:
        return _err(str(e))
    return _ok(f"Brouillon créé pour {to} (« {subject} »), id {draft.get('id')}. Il attend dans Gmail → Brouillons.")


@tool("gmail_send", "Send an e-mail from the owner's Gmail. Only after the owner explicitly confirmed the recipient and the text in this conversation.",
      {"type": "object",
       "properties": {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"},
                      "reply_to_id": {"type": "string"}},
       "required": ["body"]})
async def gmail_send(args):
    try:
        ctx = await _reply_context(args.get("reply_to_id"))
        to = args.get("to") or (ctx or {}).get("from", "")
        subject = args.get("subject") or (("Re: " + ctx["subject"]) if ctx else "")
        if not to:
            return _err("Destinataire manquant.")
        message: dict[str, Any] = {"raw": _mime(to, subject, args["body"], ctx)}
        if ctx:
            message["threadId"] = ctx["thread"]
        await _google("POST", f"{GMAIL}/messages/send", json=message)
    except RuntimeError as e:
        return _err(str(e))
    return _ok(f"E-mail envoyé à {to} (« {subject} »).")


async def _label_id(name: str) -> str:
    """Id of a user label, created if it does not exist."""
    labels = (await _google("GET", f"{GMAIL}/labels")).get("labels", [])
    for label in labels:
        if label["name"].lower() == name.lower():
            return label["id"]
    created = await _google("POST", f"{GMAIL}/labels", json={"name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"})
    return created["id"]


@tool("gmail_filters", "List the owner's Gmail filters (automatic rules).", {})
async def gmail_filters(args):
    try:
        data = await _google("GET", f"{GMAIL}/settings/filters")
        labels = {label["id"]: label["name"] for label in (await _google("GET", f"{GMAIL}/labels")).get("labels", [])}
    except RuntimeError as e:
        return _err(str(e) + (" (reconnectez Google dans Réglages → Connexions pour autoriser les filtres)" if "403" in str(e) else ""))
    lines = []
    for f in data.get("filter", []):
        c = f.get("criteria", {})
        a = f.get("action", {})
        crit = " ".join(f"{k}:{v}" for k, v in c.items())
        act = ", ".join([*(f"+{labels.get(i, i)}" for i in a.get("addLabelIds", [])), *(f"-{labels.get(i, i)}" for i in a.get("removeLabelIds", []))])
        lines.append(f"[{f['id']}] si {crit} → {act}")
    return _ok("\n".join(lines) or "Aucun filtre.")


@tool("gmail_create_filter", "Create a Gmail filter: messages matching the criteria get a label (created if needed) and can skip the inbox or be marked read. Permanent rule, applies to future mail.",
      {"type": "object",
       "properties": {"from_": {"type": "string", "description": "sender contains"}, "subject": {"type": "string", "description": "subject contains"},
                      "query": {"type": "string", "description": "any Gmail search query, e.g. 'list:newsletter OR unsubscribe'"},
                      "label": {"type": "string", "description": "label to apply"},
                      "archive": {"type": "boolean", "description": "skip the inbox"}, "mark_read": {"type": "boolean"}},
       "required": []})
async def gmail_create_filter(args):
    criteria = {k: v for k, v in {"from": args.get("from_"), "subject": args.get("subject"), "query": args.get("query")}.items() if v}
    if not criteria:
        return _err("Donnez au moins un critère (expéditeur, objet ou requête).")
    try:
        action: dict[str, list[str]] = {"addLabelIds": [], "removeLabelIds": []}
        if args.get("label"):
            action["addLabelIds"].append(await _label_id(args["label"]))
        if args.get("archive"):
            action["removeLabelIds"].append("INBOX")
        if args.get("mark_read"):
            action["removeLabelIds"].append("UNREAD")
        f = await _google("POST", f"{GMAIL}/settings/filters", json={"criteria": criteria, "action": action})
    except RuntimeError as e:
        return _err(str(e) + (" (reconnectez Google dans Réglages → Connexions pour autoriser les filtres)" if "403" in str(e) else ""))
    return _ok(f"Filtre créé (id {f.get('id')}) : {criteria} → {args.get('label') or ''}{' archivé' if args.get('archive') else ''}.")


@tool("gmail_delete_filter", "Delete a Gmail filter by id.", {"filter_id": str})
async def gmail_delete_filter(args):
    try:
        await _google("DELETE", f"{GMAIL}/settings/filters/{args['filter_id']}")
    except RuntimeError as e:
        return _err(str(e))
    return _ok("Filtre supprimé.")


TOOLS = [gmail_filters, gmail_create_filter, gmail_delete_filter, calendar_events, calendar_create_event, calendar_delete_event, gmail_search, gmail_read, gmail_labels, gmail_modify, gmail_draft, gmail_send]
