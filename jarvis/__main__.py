"""Entry point: `edwin` (web app) | `edwin voice | chat | check | alerts | permissions | install | uninstall | stop`."""

import asyncio
import logging
import os
import signal
import sys

from .config import DATA, settings

PID_FILE = DATA / "jarvis.pid"


def _setup_logging() -> None:
    (DATA / "logs").mkdir(parents=True, exist_ok=True)
    file = logging.FileHandler(DATA / "logs" / "jarvis.log")
    file.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    console = logging.StreamHandler()
    console.setLevel(logging.WARNING)
    console.setFormatter(logging.Formatter("[%(name)s] %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[file, console])


async def chat() -> None:
    from . import scheduler, tools
    from .brain import Brain

    async def show(text: str) -> None:
        print(text, end="", flush=True)

    async def remind(text: str) -> None:
        print(f"\n⏰ {text}\nvous › ", end="", flush=True)

    brain = Brain()
    reminders = asyncio.create_task(scheduler.run(remind))
    print(f"{settings.assistant_name} — chat texte (Ctrl-D pour quitter)")
    try:
        while True:
            try:
                line = await asyncio.to_thread(input, "\nvous › ")
            except EOFError:
                break
            if line.strip():
                print(f"{settings.assistant_name.lower()} › ", end="", flush=True)
                await brain.ask(line, "texte", show)
                print()
                if tools.stop_requested:
                    break
    finally:
        reminders.cancel()
        await brain.close()


async def voice() -> None:
    from . import missions, outbox, resources, scheduler, tools, watch
    from .brain import Brain
    from .channels import imessage
    from .voice import hearing, loop, tts

    brain = Brain()
    # Every part has a memory ceiling; this is how each one gives memory back when it reaches it.
    governor = resources.governor = resources.Governor(resources.worker_meter())
    governor.manage("assistant", trim=loop.give_back, stop=lambda: loop.give_back(everything=True))
    async def lighten() -> object:  # the brain is over its ceiling: a background mission gives way before the conversation
        return await missions.manager.shed() or await brain.rest()

    governor.manage("cerveau", stop=lighten)
    governor.manage("navigateur", stop=lambda: brain.browser(False))
    governor.extra = lambda: {"loaded": ", ".join(hearing.loaded()) or "none",
                              "mode": "awake" if brain.connected or "full" in hearing.loaded() else "standby"}
    channels: dict = {}
    if settings.imessage_enabled and imessage.available() and settings.imessage_chat_id:
        channels["imessage"] = imessage.IMessage(brain)
    if settings.discord_enabled and settings.discord_bot_token and settings.discord_owner_id:
        from .channels import discord
        channels["discord"] = discord.Discord(brain)
    box = outbox.Outbox(channels)
    tools.outbox = box.send if channels else None
    tools.caller = channels["discord"].call_in_background if "discord" in channels else None

    async def mission_ended(mission: missions.Mission) -> None:  # the full report to the phone; without one, a word aloud
        said = {"done": "est terminée", "failed": "a échoué"}.get(mission.state, mission.state)
        print(f"🛰  mission {mission.id} {said}")
        if channels:
            await box.send(f"Mission {mission.id} {said} — « {mission.goal} »\n\n{mission.result}")
        else:
            await tts.say(f"{settings.owner_title or 'Monsieur'}, la mission {mission.id} {said}.")

    missions.manager = missions.Missions(lambda: Brain(mission=True), mission_ended)

    async def remind(text: str) -> None:
        print(f"⏰ {text}")
        if channels:
            try:
                await box.send(text)
            except Exception as e:
                logging.getLogger("jarvis").warning("reminder to the phone failed: %s", e)
        await tts.say(text)

    async def briefing() -> None:
        await outbox.morning_briefing(brain, box)

    async def alert(text: str) -> None:  # proactive alerts go to the phone only
        print(f"📣 {text}")
        await box.send(text)

    async def urgent(mails: str) -> None:  # he reads what the new mails are about and calls if one cannot wait
        await brain.ask(watch.URGENT.format(mails=mails), "veille")

    # `edwin stop`, the web page or Ctrl-C: shut down cleanly, once, even if several signals arrive.
    task = asyncio.current_task()
    stopping = False

    def request_stop() -> None:
        nonlocal stopping
        if not stopping:
            stopping = True
            task.cancel()

    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, request_stop)
    PID_FILE.write_text(str(os.getpid()))
    reminders = asyncio.create_task(scheduler.run(remind, briefing if channels else None))
    governing = asyncio.create_task(governor.run())
    listeners = [asyncio.create_task(channel.run()) for channel in channels.values()]
    alerts = asyncio.create_task(watch.run(alert, urgent=urgent if "discord" in channels else None)) if channels else None
    try:
        await loop.run(brain)
    except asyncio.CancelledError:
        print(f"{settings.assistant_name} s'éteint. À bientôt.")
    finally:
        reminders.cancel()
        governing.cancel()
        for task in (*listeners, alerts):
            if task:
                task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(missions.manager.stop_all()), 5)
        except (asyncio.CancelledError, Exception):
            pass
        try:
            await asyncio.wait_for(asyncio.shield(brain.close()), 5)
        except (asyncio.CancelledError, Exception):
            pass
        PID_FILE.unlink(missing_ok=True)


def stop() -> None:
    try:
        os.kill(int(PID_FILE.read_text()), signal.SIGTERM)
        print(f"{settings.assistant_name} va s'éteindre.")
    except (FileNotFoundError, ProcessLookupError, ValueError):
        PID_FILE.unlink(missing_ok=True)
        print(f"{settings.assistant_name} n'est pas en marche.")


def serve(open_browser: bool = True) -> None:
    """Start the web app (setup wizard + globe) and, unless --no-browser (launchd), open it in the browser."""
    import threading
    import webbrowser

    import uvicorn

    from .web.server import app

    url = f"http://127.0.0.1:{settings.port}"
    print(f"{settings.assistant_name} — interface : {url}")
    if open_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=settings.port, log_level="warning")


def install() -> None:
    """Start at login: write and load the LaunchAgent (macOS)."""
    from . import autostart

    busy = autostart.port_in_use(settings.port)
    try:
        print(autostart.install())
    except RuntimeError as e:
        sys.exit(str(e))
    if busy:
        print(f"Un serveur tourne déjà sur le port {settings.port} : launchd prendra le relais dès qu'il s'arrêtera.")
    print(f"Interface : http://127.0.0.1:{settings.port} — journaux : data/logs/launchd.err.log — définition : {autostart.PLIST}")
    print("Lancé par launchd, l'assistant est le binaire Python lui-même aux yeux de macOS : vérifiez la carte Permissions "
          "(Réglages → Connexions) et réaccordez-lui l'écran, l'accessibilité, le micro ou le disque si besoin.")


def uninstall() -> None:
    from . import autostart

    print(autostart.uninstall())


def main() -> None:
    _setup_logging()
    command = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if command == "serve":
        serve(open_browser="--no-browser" not in sys.argv[2:])
    elif command == "check":
        from .check import main as check
        asyncio.run(check())
    elif command == "chat":
        asyncio.run(chat())
    elif command == "voice":
        try:
            asyncio.run(voice())
        except KeyboardInterrupt:  # Ctrl-C: voice() already said goodbye
            pass
    elif command == "alerts":
        from .watch import once
        asyncio.run(once(really_send="--send" in sys.argv[2:]))
    elif command == "stop":
        stop()
    elif command == "install":
        install()
    elif command == "uninstall":
        uninstall()
    elif command == "permissions":
        from .permissions import main as permissions
        permissions(sys.argv[2:])
    else:
        sys.exit(f"Commande inconnue {command!r}. Utilisez : serve [--no-browser] | voice | chat | check | alerts | permissions | install | uninstall | stop")


if __name__ == "__main__":
    main()
