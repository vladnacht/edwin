"""New important mail: the written alert, and the hand-over to the assistant who decides whether to call."""

import asyncio
from datetime import UTC, datetime

import pytest

from jarvis import store, tools_google, watch

NOW = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)
MAILS = {
    "m1": {"From": "Banque Atlantique <alerte@banque.example>", "Subject": "Opération suspecte sur votre compte",
           "snippet": "Un paiement de 2 400 000 FCFA   vient d'être tenté.\nConfirmez sous 2 heures."},
    "m2": {"From": "lettre@journal.example", "Subject": "Votre lettre du mardi", "snippet": ""},
}


@pytest.fixture
def inbox(monkeypatch):
    """Gmail answering with MAILS, and an alert memory that starts empty."""
    marked: list[str] = []

    async def google(method, url, params=None, **_):
        if url.endswith("/messages"):
            return {"messages": [{"id": i} for i in MAILS]}
        mail = MAILS[url.rsplit("/", 1)[-1]]
        return {"snippet": mail["snippet"], "payload": {"headers": [{"name": k, "value": mail[k]} for k in ("From", "Subject")]}}

    monkeypatch.setattr(tools_google, "_google", google)
    monkeypatch.setattr(store, "alert_sent", lambda kind, key: key in marked)
    monkeypatch.setattr(store, "mark_alert", lambda kind, key, now: marked.append(key))
    monkeypatch.setattr(watch.settings, "owner_title", "Monsieur")
    monkeypatch.setattr(watch.settings, "alerts_calls", True)
    return marked


def sweep_mail(record=True, with_urgent=True):
    sent, judged = [], []

    async def send(text):
        sent.append(text)

    async def urgent(mails):
        judged.append(mails)

    asyncio.run(watch.mail(send, NOW, NOW, record, urgent if with_urgent else None))
    return sent, judged


def test_new_mail_is_announced_then_handed_over_with_what_it_says(inbox):
    sent, judged = sweep_mail()
    assert len(sent) == 1 and sent[0].startswith("Monsieur, 2 nouveaux messages importants")
    assert judged == ["• Banque Atlantique — « Opération suspecte sur votre compte » — début du message : "
                      "Un paiement de 2 400 000 FCFA vient d'être tenté. Confirmez sous 2 heures.\n"
                      "• lettre@journal.example — « Votre lettre du mardi » — début du message : (vide)"]
    assert inbox == ["m1", "m2"]


def test_mail_already_announced_is_never_judged_twice(inbox):
    sweep_mail()
    assert sweep_mail() == ([], [])


def test_the_switch_keeps_the_written_alert_and_drops_the_call(inbox, monkeypatch):
    monkeypatch.setattr(watch.settings, "alerts_calls", False)
    sent, judged = sweep_mail()
    assert len(sent) == 1 and judged == []


def test_a_dry_run_judges_nothing(inbox):
    sent, judged = sweep_mail(record=False)
    assert len(sent) == 1 and judged == [] and inbox == []


def test_without_discord_there_is_nobody_to_call(inbox):
    sent, judged = sweep_mail(with_urgent=False)
    assert len(sent) == 1 and judged == []


def test_a_failure_to_judge_does_not_lose_the_alert(inbox):
    sent = []

    async def send(text):
        sent.append(text)

    async def urgent(mails):
        raise RuntimeError("Claude ne répond pas")

    asyncio.run(watch.mail(send, NOW, NOW, True, urgent))
    assert len(sent) == 1 and inbox == ["m1", "m2"]


def test_the_question_put_to_the_assistant_names_the_tool_and_the_default():
    asked = watch.URGENT.format(mails="• X — « Y »")
    assert "call_owner" in asked and "Dans le doute, n'appelle pas" in asked and "• X — « Y »" in asked
