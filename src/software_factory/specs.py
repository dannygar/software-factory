"""Specs in the repository, cut into parts that are each small enough for one job.

A Spec Kit ``tasks.md`` says where to cut, so a script does it. A BRD or PRD doesn't, so an agent
proposes the parts and a person accepts them. This module only reads text; the engine does the rest.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import PurePosixPath

from .core import FactoryError

MAX_PARTS = 20
MAX_BODY = 60_000  # GitHub takes 65,536 characters in an issue
TASK = re.compile(r"^\s*[-*] \[([ xX])\] (T\d+\w*)\b")
REQUIREMENT = re.compile(r"\bFR-\d{3,}\b")
LIKELY = re.compile(r"(^|[/_-])(tasks|spec|brds?|prds?)[/_.-]", re.I)
CONSTITUTION = ".specify/memory/constitution.md"


def clean_path(text: str) -> str:
    """A Markdown file's path from the repository root, with forward slashes."""
    path = PurePosixPath(text.strip().replace("\\", "/"))
    if not path.name or path.is_absolute() or ".." in path.parts or ":" in str(path) or path.suffix.lower() != ".md":
        raise FactoryError(f"{text!r} isn't a Markdown file in this repository. Give its path from the repository "
                           "root, such as docs/prds/checkout.md.")
    return str(path)


def likely(names: list[str]) -> list[str]:
    """The files that look like specs, for suggestions."""
    return [name for name in names if LIKELY.search(name)]


def beside(path: str, names: list[str]) -> list[str]:
    """The Markdown files that explain a ``tasks.md``: its folder's, and the project's constitution."""
    folder = f"{PurePosixPath(path).parent}/"
    found = [name for name in names if name != path and folder != "./" and name.startswith(folder)]
    return found[:30] + [name for name in names if name == CONSTITUTION]


def is_tasks(path: str, text: str) -> bool:
    return PurePosixPath(path).name.lower() == "tasks.md" or any(TASK.match(line) for line in text.splitlines())


def title(path: str, text: str) -> str:
    found = re.search(r"^# +(.*\S)", text, re.M)
    return found.group(1)[:150] if found else path


def tasks(text: str) -> list[dict]:
    """One part for each phase that still has open tasks, in order."""
    feature, phases, fenced = "", [], False
    current = {"title": "", "lines": [], "open": []}
    seen = False
    for line in re.sub(r"<!--.*?-->", "", text, flags=re.S).splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif not fenced:
            heading = re.match(r"(#{1,2}) +(.*\S)", line)
            if heading and heading.group(1) == "#" and not feature:
                feature = re.sub(r"^Tasks:\s*", "", heading.group(2))
                continue
            if heading:
                current = {"title": heading.group(2), "lines": [], "open": []}
                phases.append(current)
                continue
            task = TASK.match(line)
            if task:
                seen = True
                if task.group(1) == " ":
                    if not phases:
                        raise FactoryError(f"{task.group(2)} isn't in a phase. Put every task below a `## Phase` "
                                           "heading, so the factory knows what to build together.")
                    current["open"].append(task.group(2))
        current["lines"].append(line)
    if not seen:
        raise FactoryError("There are no tasks in it. The factory reads lines such as `- [ ] T001 Create the model`.")
    parts = []
    for phase in phases:
        if phase["open"]:
            name = re.sub(r"^Phase +\w+ *[:.-] *", "", phase["title"])
            name = re.sub(r"\s*\(Priority:.*$", "", name)
            body = re.sub(r"(\n\s*---+\s*)+$", "", "\n".join(phase["lines"]).strip() + "\n").strip()
            parts.append({"title": f"{feature}: {name}" if feature else name, "text": body})
    if not parts:
        raise FactoryError("Every task in it is ticked, so there's nothing left to build.")
    return parts


def proposed(text: str) -> list[dict]:
    """The parts an agent wrote, each below a ``### 1. Title`` heading."""
    found = re.split(r"^### +(?:\d+[.)] *)?(.+)$", text, flags=re.M)
    parts = [{"title": name.strip(), "text": body.strip()} for name, body in zip(found[1::2], found[2::2])]
    if not parts or any(not part["text"] for part in parts):
        raise FactoryError("The report has no valid Parts section (expected `### 1. Title`, then what to build).")
    if len(parts) > MAX_PARTS:
        raise FactoryError(f"The report has {len(parts)} parts, and {MAX_PARTS} is the most. Split the document.")
    if len({part["title"].lower() for part in parts}) < len(parts):
        raise FactoryError("The report has two parts with the same title.")
    return parts


def coverage(document: str, answer: str) -> str:
    """What a person should know about the document's FR ids. Empty when all of them are accounted for."""
    wanted = sorted(set(REQUIREMENT.findall(document)))
    if not wanted:
        return "The document has no FR-001 style ids, so nothing could check that the parts cover it."
    missing = [name for name in wanted if name not in set(REQUIREMENT.findall(answer))]
    return f"No part mentions {', '.join(missing)}." if missing else ""


def key(path: str, part: dict) -> str:
    """Names a part however many of its tasks are ticked, so adding a spec again finds the same jobs."""
    text = re.sub(r"\[[xX]\]", "[ ]", "\n".join((path, part["title"], part["text"])))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def issue_body(path: str, part: dict, number: int, total: int, design: list[str]) -> str:
    lines = [part["text"], "", "## Where this comes from", "",
             f"Part {number} of {total} of a spec in this repository, `{path}`. The parts are built in order. Build "
             "all of this part and nothing from the others."]
    if design:
        lines += ["", "Read the design first:", "", *(f"- `{name}`" for name in design)]
    if any(TASK.match(line) for line in part["text"].splitlines()):
        lines += ["", f"Tick each task in `{path}` in the same change that finishes it."]
    body = "\n".join(lines) + "\n"
    if len(body) > MAX_BODY:
        raise FactoryError(f"{part['title']!r} is too long for a GitHub issue. Split it in {path}.")
    return body
