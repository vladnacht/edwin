"""Entry point: `edwin` (web app) | `edwin voice | chat | check | permissions | stop`."""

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
    from . import scheduler
    from .brain import Brain
    from .voice import loop, tts

    async def remind(text: str) -> None:
        print(f"⏰ {text}")
        await tts.say(text)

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
    brain = Brain()
    reminders = asyncio.create_task(scheduler.run(remind))
    try:
        await loop.run(brain)
    except asyncio.CancelledError:
        print(f"{settings.assistant_name} s'éteint. À bientôt.")
    finally:
        reminders.cancel()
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


def serve() -> None:
    """Start the web app (setup wizard + globe) and open it in the browser."""
    import threading
    import webbrowser

    import uvicorn

    from .web.server import app

    url = f"http://127.0.0.1:{settings.port}"
    print(f"{settings.assistant_name} — interface : {url}")
    threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=settings.port, log_level="warning")


def main() -> None:
    _setup_logging()
    command = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if command == "serve":
        serve()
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
    elif command == "stop":
        stop()
    elif command == "permissions":
        from .permissions import main as permissions
        permissions(sys.argv[2:])
    else:
        sys.exit(f"Commande inconnue {command!r}. Utilisez : serve | voice | chat | check | permissions | stop")


if __name__ == "__main__":
    main()
