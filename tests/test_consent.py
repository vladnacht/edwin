"""The barrier before an action that cannot be undone: only the owner's own yes opens it, once, for that exact call."""

import re

from jarvis import consent

MAIL = {"to": "a@b.c", "subject": "Bonjour", "body": "Le texte"}
TOOL = "mcp__jarvis__gmail_send"


def refused(answer: dict) -> bool:
    return answer.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


def test_the_first_call_is_refused_and_tells_the_model_to_ask():
    gate = consent.Consent()
    answer = gate.check(TOOL, MAIL)
    assert refused(answer)
    assert "envoyer un e-mail" in answer["hookSpecificOutput"]["permissionDecisionReason"]


def test_the_owners_yes_lets_the_same_call_through_once():
    gate = consent.Consent()
    gate.check(TOOL, MAIL)
    gate.heard("Oui, vas-y.")
    assert gate.check(TOOL, MAIL) == {}
    assert refused(gate.check(TOOL, MAIL))  # once only


def test_a_yes_does_not_cover_other_parameters():
    gate = consent.Consent()
    gate.check(TOOL, MAIL)
    gate.heard("oui")
    assert refused(gate.check(TOOL, {**MAIL, "to": "autre@b.c"}))


def test_anything_but_a_yes_withdraws_the_request():
    gate = consent.Consent()
    gate.check(TOOL, MAIL)
    gate.heard("Attends, change l'objet.")
    gate.heard("oui")  # a yes to nothing: the request was withdrawn
    assert refused(gate.check(TOOL, MAIL))


def test_a_yes_before_anything_was_asked_grants_nothing():
    gate = consent.Consent()
    gate.heard("Oui")
    assert refused(gate.check(TOOL, MAIL))


def test_the_matcher_covers_every_sensitive_tool_and_nothing_else():
    pattern = re.compile(consent.matcher("jarvis"))
    for name in consent.SENSITIVE:
        assert pattern.fullmatch(f"mcp__jarvis__{name}")
    assert not pattern.fullmatch("mcp__jarvis__gmail_draft")


def test_yes_in_both_languages():
    for said in ("Oui", "ouais envoie", "OK", "Vas-y", "je confirme", "Yes please", "sure", "c'est bon"):
        assert consent.YES.match(said), said
    for said in ("non", "pas encore", "attends", "oublie"):
        assert not consent.YES.match(said), said
