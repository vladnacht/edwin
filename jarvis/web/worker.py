"""The voice assistant runs as a separate process, started and stopped by the web server."""

import os
import signal
import subprocess
import sys

from ..paths import ROOT


class Worker:
    def __init__(self, port: int) -> None:
        self.port = port
        self._proc: subprocess.Popen | None = None

    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> bool:
        if self.alive():
            return False
        env = {**os.environ, "KAIROS_PORT": str(self.port), "EDWIN_SERVER_PID": str(os.getpid())}
        self._proc = subprocess.Popen([sys.executable, "-m", "jarvis", "voice"], cwd=ROOT, env=env)
        return True

    def stop(self) -> bool:
        if not self.alive():
            return False
        self._proc.send_signal(signal.SIGTERM)
        try:
            self._proc.wait(10)
        except subprocess.TimeoutExpired:
            self._proc.kill()
        return True

    def status(self) -> str:
        if self.alive():
            return "running"
        if self._proc is not None and self._proc.returncode not in (0, None, -signal.SIGTERM):
            return "crashed"
        return "stopped"
