"""Why a round failed, and where the job goes from there.

A script names the causes that it can see. A judge, the diagnoser, picks one from a fixed list for the rest. The way
back follows from the cause and from what is left of the rounds and new plans, so no agent decides where a job goes.
"""

from __future__ import annotations

import re

# Each cause that the diagnoser may name, and the way back from it.
WAYS = {"defect": "builder", "missing-facts": "research", "wrong-design": "spec", "unclear-requirement": "question",
        "weak-tests": "tester"}


def mark(results: list[dict]) -> str:
    """A name for how checks failed. The same failure gets the same name, also when times, numbers and paths differ."""
    found = []
    for result in results:
        if not result["ok"]:
            lines = [line.strip() for line in result["tail"].splitlines() if line.strip()][-8:]
            text = re.sub(r"\x1b\[[0-9;]*m", "", " ".join(lines))
            text = re.sub(r"(?:[A-Za-z]:)?(?:[\\/][\w.@~-]+)+", "<path>", text)
            text = re.sub(r"0x[0-9a-fA-F]+|\b[0-9a-f]{7,40}\b|\d+(?:[.,:]\d+)*(?:\s?(?:ms|s|m))?\b", "#", text)
            found.append(f"{result['name']}: {text}")
    return "\n".join(sorted(found))[:4000]


def decide(kind: str, failure: str, seen: list[dict], diagnosis: str | None = None, *, plans_left: bool,
           rounds_left: bool, tester: bool, can_ask: bool) -> tuple[str, str, str]:
    """The cause of a failed round, who found it, and where the job goes.

    ``kind`` is what ended the round: ``tests``, ``review``, ``conflict``, ``replan`` or ``blocked``. ``failure`` is
    its :func:`mark`, and ``seen`` holds the failed rounds before it. When the answer is ``diagnoser``, ask that one
    and call again with its ``diagnosis``.
    """
    same = sum(bool(failure) and before["mark"] == failure for before in seen)
    if same >= 2:
        return "repeated", "script", "person"
    if kind == "replan":
        cause, by = "wrong-design", "builder"
    elif kind == "conflict":
        cause, by = "conflict", "script"
    elif diagnosis is not None:
        cause, by = diagnosis if diagnosis in WAYS else "defect", "diagnoser"
    elif same or kind == "blocked" or any(before["kind"] != "conflict" for before in seen):
        return "repeated" if same else "", "script", "diagnoser"
    else:
        cause, by = "defect", "script"
    way = WAYS.get(cause, "builder")
    if way == "tester" and not tester:
        way = "builder"
    if (way in ("spec", "research") and not plans_left or way == "question" and not can_ask
            or way in ("builder", "tester") and not rounds_left or way == "builder" and kind == "blocked"):
        way = "person"
    return cause, by, way
