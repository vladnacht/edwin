"""Long-term facts about the owner, kept as a plain bullet list in data/memory.md."""

from .config import DATA

MEMORY_FILE = DATA / "memory.md"


def facts() -> list[str]:
    if not MEMORY_FILE.exists():
        return []
    return [line[2:].strip() for line in MEMORY_FILE.read_text().splitlines() if line.startswith("- ")]


def as_prompt() -> str:
    return "\n".join(f"- {f}" for f in facts()) or "(nothing yet)"


def remember(fact: str) -> None:
    fact = " ".join(fact.split())
    if fact and fact not in facts():
        with MEMORY_FILE.open("a") as f:
            f.write(f"- {fact}\n")


def forget(query: str) -> list[str]:
    """Remove every fact containing `query` (case-insensitive); return what was removed."""
    q = query.lower().strip()
    kept, removed = [], []
    for f in facts():
        (removed if q and q in f.lower() else kept).append(f)
    MEMORY_FILE.write_text("".join(f"- {f}\n" for f in kept))
    return removed
