"""How deep a job is worked on: the steps it gets, chosen by rules from what intake rated and what really changed.

An agent never picks these. It rates the work, and the rules here turn that into steps. A job can only go deeper.
"""

from __future__ import annotations

from .core import PROFILES, matches

SIZES = ("small", "normal", "wide")
STEPS = {
    "express": frozenset(),
    "standard": frozenset({"spec", "tests"}),
    "thorough": frozenset({"spec", "tests", "research", "critique", "refine"}),
    "critical": frozenset({"spec", "tests", "research", "critique", "refine", "challenge", "approval"}),
}
CHOICES = ("research", "critique", "refine")


def depth(profile: str | None) -> int:
    return PROFILES.index(profile) if profile else -1


def choose(config: dict, risk: str, surfaces: list[str], size: str, part: bool, asked: str | None) -> tuple[str, str]:
    """The profile for a job that intake has rated, and why. Wishes count only when they go deeper."""
    rules = config["execution"]
    if risk == "high":
        found, why = "critical", "Intake rated it high risk."
    elif size == "wide":
        found, why = "thorough", "Intake says that it reaches across components."
    elif risk == "low" and size == "small" and "security" not in surfaces and not part:
        found, why = "express", "It's small and low risk."
    else:
        found, why = "standard", "It's an ordinary change."
    if found == "express" and "always" in (rules["research"], rules["critique"]):
        found, why = "standard", "This project always researches or criticizes a plan."
    for name, by in ((rules["profile"], "This project asks for it."), (asked, "You asked for it.")):
        if name in PROFILES and depth(name) > depth(found):
            found, why = name, by
    return found, why


def steps(config: dict, profile: str | None) -> set[str]:
    """What a job gets beyond building, testing, reviewing and deciding. Without a profile: as before there were any."""
    if not profile:
        return {"spec", *(("research", "critique") if config["hve"]["rpi"] else ())}
    found = set(STEPS[profile])
    for name in CHOICES:
        rule = config["execution"][name]
        if rule == "always":
            found.add(name)
        elif rule == "never" and (profile != "critical" or name == "refine"):  # that one is no safeguard
            found.discard(name)
    return found


def outgrown(config: dict, job: dict, files: list[str], lines: int) -> tuple[str, str] | None:
    """The deeper profile that a job needs after all, and why, judged by what it really changed."""
    found, why = job["profile"], ""
    if not found:
        return None
    rules = config["execution"]
    for small, limit, big in (("express", rules["express_max_lines"], "standard"),
                              ("standard", rules["standard_max_lines"], "thorough")):
        if found == small and lines > limit:
            found, why = big, f"It changes {lines} lines, more than the {limit} for {small} work."
    guarded = [path for path in files if matches(path, config["human_required"]["paths"])]
    if guarded and depth(found) < depth("critical"):
        found, why = "critical", f"It changes a guarded file: {guarded[0]}."
    if depth(job["asked_profile"]) > depth(found):
        found, why = job["asked_profile"], "You asked for it."
    return (found, why) if found != job["profile"] else None
