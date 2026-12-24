"""Lessons: what one job found out the hard way, for the agents of later ones.

An agent proposes them, a person accepts them, and they're files in the repository like any other setting. Agents
read them from the base branch only, so a branch can't teach its own reviewers.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from .core import FactoryError, matches, slugify
from .evidence import section

FOLDER = "factory/knowledge"
KINDS = ("convention", "failure", "testing", "deployment", "solution")
MOST = 3  # that one job may propose
GIVEN, LENGTH = 20, 20_000  # that one agent gets, and how many characters
OLD = 180  # days after which a lesson should be looked at again
LEARNERS = ("researcher", "spec", "tester", "builder", "reviewer-code")
PLANNERS = LEARNERS[:3]  # these also hear what other lessons there are
NAMED = re.compile(r"[\w.@-]+(?:/[\w.@*-]+)+|\b[\w-]+\.\w{1,8}\b")


def read(name: str, text: str) -> dict | None:
    """One lesson from its file. None when the file is something else, such as a README."""
    found = re.match(r"---\r?\n(.*?)\r?\n---\r?\n(.*)", text.lstrip("\ufeff"), re.S)
    if not found:
        return None
    head = dict(re.findall(r"^(\w+):[ \t]*(.*\S)", found[1], re.M))
    applies = [part.strip() for part in head.get("applies", "").split(",") if part.strip()]
    if head.get("kind") not in KINDS or not applies or not found[2].strip():
        return None
    return {"name": name, "kind": head["kind"], "applies": applies, "source": head.get("source", ""),
            "verified": head.get("verified", ""), "text": found[2].strip()}


def write(lesson: dict) -> str:
    return (f"---\nkind: {lesson['kind']}\napplies: {', '.join(lesson['applies'])}\nsource: {lesson['source']}\n"
            f"verified: {lesson['verified']}\n---\n{lesson['text']}\n")


def load(git) -> list[dict]:
    """The lessons on the base branch."""
    found = [read(name, text) for name, text in sorted(git.base_folder(FOLDER).items())]
    return [lesson for lesson in found if lesson]


def proposed(report: str) -> list[dict]:
    """The lessons in an agent's report. One without evidence, a kind or a place is no lesson."""
    parts = re.split(r"^### +(?:\d+[.)] *)?(.+)$", section(report, "Lessons"), flags=re.M)
    lessons = []
    for title, body in zip(parts[1::2], parts[2::2]):
        said = {key.lower(): value.strip(" `") for key, value in
                re.findall(r"^(Kind|Applies|Evidence|Repeats):[ \t]*(.*)$", body, re.M)}
        text = re.sub(r"^(?:Kind|Applies|Evidence|Repeats):.*\n?", "", body, flags=re.M).strip()
        applies = [part.strip(" `").removeprefix("./") for part in said.get("applies", "").split(",")]
        applies = [part for part in applies if part]
        if said.get("kind") in KINDS and applies and said.get("evidence") and text:
            lessons.append({"title": title.strip(), "kind": said["kind"], "applies": applies, "text": text[:2000],
                            "evidence": said["evidence"], "repeats": Path(said.get("repeats", "")).name,
                            "state": "new"})
    return lessons[:MOST]


def keep(folder: Path, lesson: dict, job: dict, today: date) -> str:
    """Write an accepted lesson into the operator's checkout. One that repeats another only confirms it."""
    source = f"{job['id']}, #{job['pr'] or job['issue']}"
    known = folder / lesson["repeats"] if lesson["repeats"] else None
    if known and known.is_file() and (old := read(known.name, known.read_text(encoding="utf-8"))):
        sources = old["source"] if job["id"] in old["source"] else f"{old['source']}; {source}".lstrip("; ")
        text = write({**old, "source": sources, "verified": today.isoformat()})
        known.write_text(text, encoding="utf-8", newline="\n")
        return known.name
    folder.mkdir(parents=True, exist_ok=True)
    base = path = folder / f"{slugify(lesson['title'])}.md"
    number = 1
    while path.exists():
        number += 1
        path = base.with_stem(f"{base.stem}-{number}")
    text = write({**lesson, "source": source, "verified": today.isoformat()})
    path.write_text(text, encoding="utf-8", newline="\n")
    return path.name


def named(*texts: str) -> list[str]:
    """What looks like a file or a folder in some reports."""
    return list(dict.fromkeys(name.strip(".") for text in texts for name in NAMED.findall(text)))


def fits(lesson: dict, files: list[str]) -> bool:
    return any(matches(name, lesson["applies"]) or any(
        pattern.rstrip("*").rstrip("/") == name.rstrip("/") for pattern in lesson["applies"]) for name in files)


def hand_out(lessons: list[dict], files: list[str], planner: bool) -> tuple[str, list[str], int]:
    """What an agent is told: the lessons for the files it works on. Returns the text, their names and how many
    didn't fit."""
    chosen, size = [], 0
    ours = [lesson for lesson in lessons if fits(lesson, files)]
    # The one that was confirmed last is the likeliest to hold.
    for lesson in sorted(ours, key=lambda lesson: lesson["verified"], reverse=True):
        if len(chosen) < GIVEN and size + len(lesson["text"]) <= LENGTH:
            chosen.append(lesson)
            size += len(lesson["text"])
    left = len(ours) - len(chosen)
    others = [lesson for lesson in lessons if lesson not in ours] if planner else []
    if not chosen and not others:
        return "", [], 0
    lines = ["## Lessons from earlier jobs", "", "People here accepted these. They're advice about this code, and the "
             "request and the plan win where they differ."]
    for lesson in chosen:
        about = f"{lesson['kind']}, for {', '.join(lesson['applies'])}"
        lines += ["", f"**{lesson['name']}** ({about})", "", lesson["text"]]
    if left:
        lines += ["", f"{left} more apply, but don't fit here. They're in {FOLDER}/ on the base branch."]
    if others:
        lines += ["", "There are others, for files that nobody has named yet. When you get to one of those files, read "
                  f"its lesson in {FOLDER}/:", ""]
        lines += [f"- {lesson['name']}: {lesson['text'].splitlines()[0][:120]} ({', '.join(lesson['applies'])[:120]})"
                  for lesson in others[:100]]
    return "\n".join(lines), [lesson["name"] for lesson in chosen], left


def stale(lessons: list[dict], files: list[str], today: date) -> tuple[list[str], list[str]]:
    """Lessons that match no file any more, and those that nobody has confirmed for a long time."""
    lost = [lesson["name"] for lesson in lessons if not any(matches(name, lesson["applies"]) for name in files)]

    def age(lesson: dict) -> int:
        try:
            return (today - date.fromisoformat(lesson["verified"])).days
        except ValueError:
            return OLD + 1
    return lost, [lesson["name"] for lesson in lessons if age(lesson) > OLD]


def troubled(job: dict) -> bool:
    """Whether a finished job had the kind of trouble that others could learn from."""
    return bool(job["deploy"]["merge_commit"]) and (job["round"] > 1 or bool(job["replans"]) or bool(job["feedback"]))


def refuse(job: dict) -> None:
    if job["kind"] == "breakdown" or job["round"] < 1:
        raise FactoryError(f"{job['id']} has built nothing, so there is nothing to learn from it.")
