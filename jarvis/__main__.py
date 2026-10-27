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
    from . import scheduler, watch
    from .brain import Brain
    from .channels import imessage
    from .voice import loop, tts

    brain = Brain()
    channel = imessage.IMessage(brain) if settings.imessage_enabled and imessage.available() and settings.imessage_chat_id else None

    async def remind(text: str) -> None:
        print(f"⏰ {text}")
        if channel:
            try:
                await channel.message_owner(text)
            except Exception as e:
                logging.getLogger("jarvis").warning("reminder by iMessage failed: %s", e)
        await tts.say(text)

    async def briefing() -> None:
        if channel:
            await imessage.morning_briefing(brain, channel)

    async def alert(text: str) -> None:  # proactive alerts go to the phone only
        print(f"📣 {text}")
        await channel.message_owner(text)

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
    reminders = asyncio.create_task(scheduler.run(remind, briefing if channel else None))
    messages = asyncio.create_task(channel.run()) if channel else None
    alerts = asyncio.create_task(watch.run(alert)) if channel else None
    try:
        await loop.run(brain)
    except asyncio.CancelledError:
        print(f"{settings.assistant_name} s'éteint. À bientôt.")
    finally:
        reminders.cancel()
        for task in (messages, alerts):
            if task:
                task.cancel()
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
