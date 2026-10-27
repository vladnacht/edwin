"""Project paths, importable by every module without pulling in settings."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
WEB_DIST = ROOT / "web" / "dist"

DATA.mkdir(exist_ok=True)
