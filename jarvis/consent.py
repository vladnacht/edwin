"""The barrier before an action that cannot be undone (send a mail, invite people, delete an event, open an issue).

The model cannot open it: the first call of such a tool is refused and remembered, and only the owner's own next
turn, read here by the code, can let that exact call through, once. The model then calls the tool again with the
same parameters. Anything else he says, or five minutes without an answer, and the call must be asked again."""

import json
import re
import time

SENSITIVE = {
    "gmail_send": "envoyer un e-mail",
    "calendar_create_event": "créer un événement (les invités reçoivent une invitation)",
    "calendar_delete_event": "supprimer un événement",
    "gmail_create_filter": "créer une règle Gmail permanente",
    "gmail_delete_filter": "supprimer une règle Gmail",
    "github_create_issue": "publier une issue GitHub",
}
YES = re.compile(r"^\W*(oui|ouais|vas[- ]y|go|ok(ay)?|d'accord|je confirme|confirme|valide|envoie|c'est bon|"
                 r"yes|yeah|yep|sure|confirm(ed)?|do it|send it)\b", re.IGNORECASE)
PATIENCE = 300  # seconds an asked or granted action stays valid


def matcher(server: str) -> str:
    """The PreToolUse matcher for the sensitive tools of Edwin's own MCP server."""
    return f"mcp__{server}__({'|'.join(SENSITIVE)})"


def _key(tool: str, tool_input: dict) -> str:
    return tool + json.dumps(tool_input, sort_keys=True, ensure_ascii=False)


class Consent:
    def __init__(self) -> None:
        self.asked: dict[str, float] = {}
        self.granted: dict[str, float] = {}

    def heard(self, text: str) -> None:
        """The owner's turn: a yes grants what was just asked; anything else withdraws it."""
        now = time.monotonic()
        fresh = [k for k, t in self.asked.items() if now - t < PATIENCE]
        if YES.match(text or ""):
            self.granted.update(dict.fromkeys(fresh, now))
        self.asked.clear()

    def check(self, tool: str, tool_input: dict) -> dict:
        """The PreToolUse answer: {} lets a granted call through (once); otherwise it is refused and remembered."""
        key, now = _key(tool, tool_input), time.monotonic()
        if now - self.granted.pop(key, -PATIENCE) < PATIENCE:
            return {}
        self.asked[key] = now
        what = SENSITIVE.get(tool.rsplit("__", 1)[-1], "cette action")
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": (
                f"Bloqué en attendant l'accord du propriétaire ({what}). Dis-lui exactement ce qui va partir "
                "(destinataires, objet, texte, date) et demande-lui de confirmer. S'il répond oui, rappelle cet outil "
                "avec exactement les mêmes paramètres ; s'il change quelque chose, redemande-lui. Une mission ne peut "
                "pas obtenir cet accord : laisse l'action à la conversation.")}}
