"""What he learns from being corrected — with a local model only; with Claude all of this is off.

The owner corrects a fact (« non, 1 + 1 font 2 »). The correction is noted, then verified on the Internet by a
background mission, which concludes: confirmed, with the reason, its sources and a series of examples (the same
question asked in other ways, each with the right answer and why); or contested, with what the sources say.
A confirmed lesson is used from the very next reply (it is part of the prompt), and its examples are what the
local model is later trained on, so that the model itself knows it, even started alone in LM Studio or Ollama.
"""

import json
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from . import settings_store
from .config import settings

MIN_EXAMPLES = 8  # fewer does not teach a model anything it will keep
IN_PROMPT = 40  # the newest confirmed lessons he is reminded of with every conversation
HELD_BACK = 5  # one example in this many is kept out of training, to check afterwards what was learnt


@dataclass
class Lesson:
    id: int
    question: str
    wrong: str  # what he had answered
    right: str  # what the owner says
    state: str = "pending"  # pending (being verified) | confirmed | contested
    why: str = ""
    sources: list[str] = field(default_factory=list)
    examples: list[dict] = field(default_factory=list)  # {"question", "answer"}: the answer says why
    created: str = ""
    trained: str = ""  # when the local model was last trained on it ("" = not yet)


def enabled() -> bool:
    return settings.brain == "local"


def _table() -> sqlite3.Connection:
    db = settings_store._db
    db.execute("CREATE TABLE IF NOT EXISTS lessons (id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL)")
    return db


def _store(lesson: Lesson) -> Lesson:
    db = _table()
    db.execute("UPDATE lessons SET body = ? WHERE id = ?", (json.dumps(asdict(lesson), ensure_ascii=False), lesson.id))
    db.commit()
    return lesson


def everything() -> list[Lesson]:
    return [Lesson(**{**json.loads(body), "id": row}) for row, body in _table().execute("SELECT id, body FROM lessons ORDER BY id")]


def get(lesson_id: int) -> Lesson | None:
    return next((lesson for lesson in everything() if lesson.id == lesson_id), None)


def add(question: str, wrong: str, right: str) -> Lesson:
    db = _table()
    row = db.execute("INSERT INTO lessons (body) VALUES ('{}')").lastrowid
    return _store(Lesson(row, question.strip(), wrong.strip(), right.strip(), created=datetime.now(UTC).isoformat()))


def delete(lesson_id: int) -> None:
    db = _table()
    db.execute("DELETE FROM lessons WHERE id = ?", (lesson_id,))
    db.commit()


def conclude(lesson_id: int, verdict: str, why: str, sources: list[str], examples: list[dict]) -> Lesson | str:
    """Save what the verification found; or what is missing for it to count, for the verifier to complete."""
    lesson = get(lesson_id)
    if lesson is None:
        return f"Aucune leçon ne porte le numéro {lesson_id}."
    if verdict not in ("confirmed", "contested"):
        return "Le verdict doit être « confirmed » ou « contested »."
    if not why.strip():
        return "Il manque la justification : pourquoi la réponse est juste, ou ce que disent les sources."
    sources = [s.strip() for s in sources if s.strip()]
    if not sources:
        return "Il manque au moins une source : l'adresse d'une page qui le dit."
    kept = [{"question": e.get("question", "").strip(), "answer": e.get("answer", "").strip()} for e in examples]
    kept = [e for e in kept if e["question"] and e["answer"]]
    if verdict == "confirmed" and len(kept) < MIN_EXAMPLES:
        return (f"Il faut au moins {MIN_EXAMPLES} exemples complets (question et réponse avec sa raison) pour une leçon confirmée ; "
                f"{len(kept)} reçus.")
    lesson.state, lesson.why, lesson.sources = verdict, why.strip(), sources
    lesson.examples = kept if verdict == "confirmed" else []
    notes.append(f"lesson {lesson.id} confirmed: « {lesson.question} » → {lesson.right} ({lesson.why})" if verdict == "confirmed" else
                 f"lesson {lesson.id} contested, « {lesson.question} » is NOT « {lesson.right} » as far as the sources say: {lesson.why}")
    return _store(lesson)


# What was concluded since the conversation's last turn. A conversation that is resumed keeps the prompt it
# started with (measured: only a new session gets the lessons in its prompt), so a lesson is also told with the
# conversation's next message.
notes: list[str] = []


def take_notes() -> list[str]:
    taken = notes[:]
    notes.clear()
    return taken


def confirmed() -> list[Lesson]:
    return [lesson for lesson in everything() if lesson.state == "confirmed"]


def untrained() -> list[Lesson]:
    """The confirmed lessons the local model has not been trained on yet."""
    return [lesson for lesson in confirmed() if not lesson.trained]


def as_prompt() -> str:
    """The verified lessons, for the prompt: used from the next reply, before any training."""
    known = confirmed()[-IN_PROMPT:]
    if not known:
        return ""
    return ("\n\nWhat the owner corrected you on, verified since — answer accordingly, and give the reason when asked:\n"
            + "\n".join(f"- {lesson.question} → {lesson.right} ({lesson.why})" for lesson in known))


def verification_goal(lesson: Lesson) -> str:
    """The mission that checks a correction and prepares what the model will be trained on."""
    return (f"Verify lesson {lesson.id}. To the question « {lesson.question} » you had answered « {lesson.wrong} »; the owner says the "
            f"right answer is « {lesson.right} ». 1) Check it on the Internet: `web_search`, then read at least two independent "
            "pages with WebFetch. 2) Conclude: `confirmed` when the sources support the owner's answer, `contested` when they do "
            "not. 3) Write the justification in two or three sentences, in the owner's language: why this answer is the right "
            f"one. 4) If confirmed, write {MIN_EXAMPLES + 4} examples in the owner's language: the same question asked in "
            "different ways, and close variants, each with the right answer followed by its reason in one or two sentences. "
            "5) Save all of it with `conclude_lesson` (it tells you what is missing). 6) Report in three lines: the verdict, "
            "the reason, the sources.")


# ---- what training is given

def _row(question: str, answer: str) -> dict:
    return {"messages": [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]}


def dataset(chosen: list[Lesson] | None = None) -> list[dict]:
    """Chat-format examples of the confirmed lessons: the correction itself, then its examples."""
    rows = []
    for lesson in confirmed() if chosen is None else chosen:
        rows.append(_row(lesson.question, f"{lesson.right}. {lesson.why}"))
        rows += [_row(e["question"], e["answer"]) for e in lesson.examples]
    return rows


def export(folder: Path, chosen: list[Lesson] | None = None) -> tuple[int, int]:
    """Write `train.jsonl` and `valid.jsonl` (the control set: examples the model is not trained on). Their sizes."""
    rows = dataset(chosen)
    control = [row for i, row in enumerate(rows) if i % HELD_BACK == HELD_BACK - 1]
    train = [row for i, row in enumerate(rows) if i % HELD_BACK != HELD_BACK - 1]
    folder.mkdir(parents=True, exist_ok=True)
    for name, part in (("train.jsonl", train), ("valid.jsonl", control)):
        (folder / name).write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in part))
    return len(train), len(control)
