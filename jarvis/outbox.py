"""Where the assistant's own messages go: reminders, the morning briefing, proactive alerts and `message_owner`.

The active channels (iMessage, Discord) are handed over by the voice worker; PREFERRED_CHANNEL decides:
- `imessage` or `discord`: that channel, and the other active one only if it is not set up or the send fails;
- `both`: every active channel.
So with iMessage alone nothing changes, and a message is never lost because the preferred channel is down.
"""

import logging
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from .config import settings

if TYPE_CHECKING:
    from .brain import Brain

log = logging.getLogger("jarvis.outbox")


class Channel(Protocol):
    async def message_owner(self, text: str, voice: bool = False) -> str: ...


def order(preferred: str, active: list[str]) -> list[str]:
    """The channels to use, in the order to try them (all of them for `both`)."""
    if preferred not in active:
        return list(active)
    return [preferred, *(name for name in active if name != preferred)]


class Outbox:
    def __init__(self, channels: dict[str, Channel]) -> None:
        self.channels = channels

    def targets(self) -> list[str]:
        return order(settings.preferred_channel, list(self.channels))

    def primary(self) -> str:
        """The channel the brain writes for (the context line says how the reply will be read)."""
        targets = self.targets()
        return targets[0] if targets else "texte"

    async def send(self, text: str, voice: bool = False) -> str:
        """Deliver to the preferred channel (or every one for `both`); returns what happened, raises if nothing went out."""
        targets = self.targets()
        if not targets:
            raise RuntimeError("Aucun canal n'est configuré (iMessage ou Discord).")
        everywhere = settings.preferred_channel == "both"
        done, failed = [], []
        for name in targets:
            try:
                done.append(await self.channels[name].message_owner(text, voice))
            except Exception as e:  # noqa: BLE001 — try the next channel
                log.warning("%s: message to the owner failed: %s", name, e)
                failed.append(f"{name} : {e}")
                continue
            if not everywhere:
                break
        if not done:
            raise RuntimeError("Échec de l'envoi — " + " ; ".join(failed))
        return " ".join(done)


def configured() -> list[str]:
    """The channels the settings describe as ready (the worker also checks that imsg is installed)."""
    names = []
    if settings.imessage_enabled and settings.imessage_chat_id:
        names.append("imessage")
    if settings.discord_enabled and settings.discord_bot_token and settings.discord_owner_id:
        names.append("discord")
    return names


class _IMessageOnce:
    async def message_owner(self, text: str, voice: bool = False) -> str:
        from .channels import imessage
        await imessage.send(text, settings.imessage_chat_id)
        return "iMessage envoyé."


class _DiscordOnce:
    async def message_owner(self, text: str, voice: bool = False) -> str:
        from .channels import discord
        await discord.send_rest(text)
        return "Message Discord envoyé."


def standalone() -> Outbox:
    """An outbox for a one-off command outside the worker (`edwin alerts --send`): text only, no running channel."""
    makers = {"imessage": _IMessageOnce, "discord": _DiscordOnce}
    return Outbox({name: makers[name]() for name in configured()})


async def morning_briefing(brain: "Brain", outbox: Outbox) -> None:
    """The day's briefing, written by the brain and sent to the phone."""
    today = datetime.now().strftime("%A %d %B")
    prompt = (f"[point du matin, {today}] Rédige le point du jour pour le propriétaire, à envoyer sur son téléphone : "
              "une salutation, la date, les rappels en attente (list_reminders), la météo locale du jour (WebSearch), "
              "et ce qui mérite son attention. Six à dix lignes, ton vif, pas de titres.")
    text = await brain.ask(prompt, outbox.primary())
    if text:
        await outbox.send(text)
        log.info("morning briefing sent")
