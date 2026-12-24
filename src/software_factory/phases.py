"""A job told in five phases: research, plan, implementation, review and follow-up.

The stages say what the factory does next. The phases say what a person wants to read, so each one gathers the
stops, reports and agent runs that belong together. Everything here is worked out from the saved job.
"""

from __future__ import annotations

import re

PHASES = {"research": "Research", "plan": "Plan", "implementation": "Implementation", "review": "Review",
          "follow-up": "Follow-up"}
# needs-info, needs-human and rejected belong to the stop before them.
PHASE_OF = {"intake": "research", "planned": "plan", "spec": "plan", "build": "implementation",
            "gate": "implementation", "review": "review", "approve": "review", "merging": "review",
            "deploy": "follow-up", "deploying": "follow-up", "verifying": "follow-up",
            "deploy-failed": "follow-up", "done": "follow-up"}
ASKS = ("needs-info", "needs-human", "planned", "deploy", "deploy-failed")
ROLES = {"intake": "research", "breakdown": "research", "challenger": "research", "researcher": "research",
         "spec": "plan", "critic": "plan", "tester": "implementation", "builder": "implementation",
         "diagnoser": "implementation", "setup": "implementation", "refiner": "review", "approver": "review"}
# What to read, in this order. Everything else is a file to look up.
REPORTS = {"research": ("issue.md", "intake.md", "challenge.md", "research.md"),
           "plan": ("breakdown.md", "spec.md", "critique.md"),
           "implementation": ("tests.md", "tests-before.md", "build.md", "checks.md", "diagnosis.md"),
           "review": ("pictures.md", "review-", "refine.md", "comments.md", "decision.md", "merge-checks.md")}


def phases(job: dict, files: list[str], live: bool) -> list[dict]:
    """Each phase of a job: how far it is, and per round what it wrote and which agent runs it took."""
    keys = [key for key in PHASES if job["kind"] != "breakdown" or key not in ("implementation", "review")]
    steps, where, rounds, ends = job["history"], [], [], []
    for step in steps:
        where.append(PHASE_OF.get(step["stage"]) or where[-1])
        if step["stage"] == "build":
            if rounds and rounds[-1]:
                ends.append(step["note"])
            rounds.append(rounds[-1] + 1 if rounds else 1)
        else:
            rounds.append(rounds[-1] if rounds else 0)
    states, notes = _states(job, steps, where, keys, live), _notes(job, steps, files)
    if "review" in notes and states.get("review") == "done":
        states["review"] = "skipped"
    if "plan" in notes:
        states["plan"] = "skipped"
    ran = {key: {number for number, phase in zip(rounds, where) if phase == key and number}
           for key in ("implementation", "review")}
    groups = _groups(job, files, max(rounds), ran)
    return [{"key": key, "title": PHASES[key], "state": states[key], "note": notes.get(key, ""),
             "rounds": len(ran.get(key, ())),
             "groups": [{"round": number, "end": ends[number - 1] if 0 < number <= len(ends) else "", **group}
                        for number, group in sorted(groups[key].items(), reverse=True)]} for key in keys]


def _states(job: dict, steps: list[dict], where: list[str], keys: list[str], live: bool) -> dict[str, str]:
    order, states = list(PHASES), dict.fromkeys(PHASES, "waiting")
    for phase, after in zip(where, where[1:]):
        if order.index(after) > order.index(phase):
            states[phase] = "done"
        elif after != phase:
            # An answer or another breakdown starts the plan over. A return to the builder is a verdict.
            states[phase] = "sent-back" if after == "implementation" else "waiting"
    stage, now = steps[-1]["stage"], where[-1]
    if stage == "rejected":
        states[now] = "dropped"
    elif stage == "done":
        states[now] = "done"
    elif job["error"] or stage in ASKS:
        states[now] = "needs-you"
    else:
        states[now] = "active" if live else "waiting"
    if stage == "rejected" or now == "follow-up":
        states.update({key: "skipped" for key in keys if key not in where})
    return states


def _notes(job: dict, steps: list[dict], files: list[str]) -> dict[str, str]:
    notes, stages = {}, [step["stage"] for step in steps]
    if job["profile"] in ("express", "standard") and "research.md" not in files:
        notes["research"] = f"No separate research ran, because it's {job['profile']} work."
    elif "spec" in stages and "research.md" not in files and not job["profile"]:
        notes["research"] = "No separate research ran. That's part of HVE Core's RPI, which this job doesn't use."
    if "build" in stages and "spec" not in stages:
        notes["plan"] = "It's small work, so intake's scope and criteria are the plan."
    early = "The pull request was merged on GitHub before this was finished."
    for stage, after in zip(stages, stages[1:]):
        if after == "deploy" and stage in ("build", "gate"):
            notes["implementation"] = early
        if after == "deploy" and stage in ("review", "approve"):
            notes["review"] = early
    return notes


def _groups(job: dict, files: list[str], last: int, ran: dict[str, set[int]]) -> dict[str, dict[int, dict]]:
    """Sort every file and agent run into its phase and round. Round 0 is for phases without rounds."""
    groups: dict[str, dict[int, dict]] = {key: {} for key in PHASES}

    def group(phase: str, number: int) -> dict:
        number = (number or last or 1) if phase in ran else 0
        return groups[phase].setdefault(number, {"reports": [], "files": [], "runs": []})

    for phase, numbers in ran.items():
        for number in numbers:
            group(phase, number)
    for name in files:
        phase, number, short = _place(name)
        if name in ("build.md", "decision.md") and f"round-{last}/{name}" in files:
            continue  # the same report as the last round's
        kind = "reports" if any(short.startswith(start) for start in REPORTS.get(phase, ("feedback-",))) else "files"
        group(phase, number)[kind].append(name)
    for index, run in enumerate(job["agents"]):
        group(ROLES.get(run["role"], "review"), run["round"])["runs"].append(index)
    for phase, order in REPORTS.items():
        for found in groups[phase].values():
            found["reports"].sort(key=lambda name: (
                [_place(name)[2].startswith(start) for start in order].index(True), name))
    return groups


def _place(name: str) -> tuple[str, int, str]:
    """Which phase and round a file belongs to, and its name without the round."""
    log = re.fullmatch(r"(?:logs|prompts)/(.+?)(?:-r(\d+))?(?:-\d+)?\.(?:log|md)", name)
    if log:
        role = log[1]
        phase = "review" if role.startswith("reviewer-") else ROLES.get(role, "follow-up")
        return phase, int(log[2] or 0), ""
    round_file = re.fullmatch(r"round-(\d+)/(.+)", name)
    number, short = (int(round_file[1]), round_file[2]) if round_file else (0, name)
    if short.startswith(("build.", "checks.", "tests.", "tests-before.", "diagnosis.")):
        return "implementation", number, short
    if short.startswith("earlier/"):
        return "plan", 0, short
    if round_file or short in ("decision.md", "rules.md"):
        return "review", number, short
    phase = next((phase for phase in ("research", "plan") if short in REPORTS[phase]), "follow-up")
    return ("research" if short == "source.md" else phase), 0, short
