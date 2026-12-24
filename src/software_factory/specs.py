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
            # Spec Kit marks what can go together inside a phase, not between phases, so these stay one after another.
            parts.append({"title": f"{feature}: {name}" if feature else name, "text": body, "touches": [],
                          "needs": [len(parts)] if parts else []})
    if not parts:
        raise FactoryError("Every task in it is ticked, so there's nothing left to build.")
    return parts


def proposed(text: str, places: dict[str, list[str]] | None = None) -> list[dict]:
    """The parts an agent wrote, each below a ``### 1. Title`` heading, with what each one needs and touches.

    ``places`` holds the repositories that a part can be for, each with its environments.
    """
    found = re.split(r"^### +(?:\d+[.)] *)?(.+)$", text, flags=re.M)
    parts = [_part(number, name, body) for number, (name, body) in enumerate(zip(found[1::2], found[2::2]), 1)]
    if not parts or any(not part["text"] for part in parts):
        raise FactoryError("The report has no valid Parts section (expected `### 1. Title`, then what to build).")
    if len(parts) > MAX_PARTS:
        raise FactoryError(f"The report has {len(parts)} parts, and {MAX_PARTS} is the most. Split the document.")
    if len({part["title"].lower() for part in parts}) < len(parts):
        raise FactoryError("The report has two parts with the same title.")
    for number, part in enumerate(parts, 1):
        if part["repo"] not in (places or {"home": []}):
            raise FactoryError(f"Part {number} is for {part['repo']!r}, which isn't one of the repositories: "
                               f"{', '.join(places or ['home'])}.")
        for need, environment in part["environments"].items():
            where = parts[int(need) - 1]["repo"]
            if environment not in (places or {}).get(where, ()):
                raise FactoryError(f"Part {number} waits for part {need} in {environment}, and {where} has no such "
                                   "environment that the factory deploys to.")
    last = set(range(1, len(parts) + 1)) - {number for part in parts for number in part["needs"]}
    if len(last) > 1:
        raise FactoryError(f"Nothing comes after parts {', '.join(map(str, sorted(last)))}, so nobody would check them "
                           "together. End with one part that needs them all and checks the whole.")
    return parts


def _part(number: int, name: str, body: str) -> dict:
    """One part. Its lines with ``Needs:``, ``Touches:`` and ``Repo:`` stay out of the text, which :func:`key` names."""
    said = {key.lower(): value.strip() for key, value in re.findall(
        r"^(Needs|Touches|Repo):[ \t]*(.*)$", body, re.M | re.I)}
    text = re.sub(r"^(?:Needs|Touches|Repo):.*\n?", "", body, flags=re.M | re.I).strip()
    # An environment after a number means that the part has to run there, and not only be merged.
    waits = {found[1]: found[2] for found in re.finditer(r"(\d+)\s*\(([\w-]+)\)", said.get("needs", ""))}
    # Without the line, it comes after the one before it, as every part did once.
    listed = re.sub(r"\([^)]*\)", "", said.get("needs", ""))
    needs = sorted({int(found) for found in re.findall(r"\d+", listed)}) if "needs" in said else (
        [number - 1] if number > 1 else [])
    if any(not 1 <= need < number for need in needs):
        raise FactoryError(f"Part {number} needs {', '.join(map(str, needs))}. A part can only need parts before it.")
    paths = [path.strip(" `").removeprefix("./") for path in re.split(r"[,\s]+", said.get("touches", ""))]
    return {"title": name.strip(), "text": text, "needs": needs, "environments": waits,
            "repo": said.get("repo", "").strip("` ").lower() or "home",
            "touches": [path for path in paths if path and path.lower().rstrip(".") != "none"]}


def needs(parts: list[dict], number: int) -> list[int]:
    """The numbers of the parts that one needs. Parts saved before 0.3.2 each need the one before."""
    return parts[number - 1].get("needs", [number - 1] if number > 1 else [])


def steps(parts: list[dict]) -> list[list[int]]:
    """The parts by when they can start: first those that need nothing, then those that need only them, and so on."""
    depth: dict[int, int] = {}
    for number in range(1, len(parts) + 1):
        depth[number] = 1 + max((depth[need] for need in needs(parts, number)), default=0)
    return [[number for number, at in depth.items() if at == step] for step in range(1, max(depth.values()) + 1)]


def coverage(document: str, answer: str) -> str:
    """What a person should know about the document's FR ids. Empty when all of them are accounted for."""
    wanted = sorted(set(REQUIREMENT.findall(document)))
    if not wanted:
        return "The document has no FR-001 style ids, so nothing could check that the parts cover it."
    missing = [name for name in wanted if name not in set(REQUIREMENT.findall(answer))]
    return f"No part mentions {', '.join(missing)}." if missing else ""


def key(path: str, part: dict) -> str:
    """Names a part however many of its tasks are ticked, so adding a spec again finds the same jobs."""
    # The same words for another repository are another part.
    place = [part["repo"]] if part.get("repo", "home") != "home" else []
    text = re.sub(r"\[[xX]\]", "[ ]", "\n".join((path, part["title"], part["text"], *place)))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def issue_body(path: str, parts: list[dict], number: int, design: list[str]) -> str:
    part, before = parts[number - 1], needs(parts, number)
    order = "The parts are built in order." if all(len(step) == 1 for step in steps(parts)) else (
        (f"It builds on part {' and '.join(map(str, before))}, and that's merged. " if before else "")
        + "Other parts may be built at the same time, so stay out of what belongs to them.")
    lines = [part["text"], "", "## Where this comes from", "",
             f"Part {number} of {len(parts)} of a spec in this repository, `{path}`. {order} Build "
             "all of this part and nothing from the others."]
    if design:
        lines += ["", "Read the design first:", "", *(f"- `{name}`" for name in design)]
    if any(TASK.match(line) for line in part["text"].splitlines()):
        lines += ["", f"Tick each task in `{path}` in the same change that finishes it."]
    body = "\n".join(lines) + "\n"
    if len(body) > MAX_BODY:
        raise FactoryError(f"{part['title']!r} is too long for a GitHub issue. Split it in {path}.")
    return body
