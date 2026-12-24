"""What the saved jobs say about cost, time, rounds and reviewers. It only reads, so the factory can be stopped."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from statistics import median

from .core import FactoryError, Store, costs
from .features import totals
from .releases import counts

NOT_RECORDED = "Not recorded (from before 0.2.3)"
QUESTION = "An agent had a question"


def collect(store: Store, days: int | None = None) -> dict:
    """Numbers over every job, or over those that began in the last ``days``.

    Copilot's own figures are ``credits``. ``estimated`` holds what it never said: a run that was cut short, at most
    what it was allowed, and GitHub Copilot's reviews.
    """
    since = datetime.now(timezone.utc) - timedelta(days=days) if days else None
    jobs = [job for job in store.jobs() if not since or datetime.fromisoformat(job["created"]) >= since]
    changes = [job for job in jobs if job["kind"] != "breakdown"]
    merged = [job for job in changes if job["deploy"]["merge_commit"]]
    dropped = [job for job in changes if job["stage"] == "rejected"]
    done = [{"id": job["id"], "issue": job["issue"], "title": job["title"], "risk": job["risk"], "rounds": job["round"],
             "seconds": sum(run["seconds"] for run in job["agents"]), **_spent(job)} for job in merged]
    first = [found for job in changes if (found := _head(store, job, "round-1/checks.md", "GATE"))]
    return {
        "days": days,
        "jobs": {"merged": len(merged), "dropped": len(dropped), "open": len(changes) - len(merged) - len(dropped)},
        "total": {key: round(sum(_spent(job)[key] for job in jobs), 1) for key in ("credits", "estimated")},
        "merged": done,
        "median": {key: round(median(job[key] for job in done), 1) if done else 0
                   for key in ("credits", "estimated", "seconds", "rounds")},
        "first_round": {"passed": first.count("PASS"), "of": len(first)},
        "agents": _agents(jobs),
        "deploys": counts(changes),
        "lessons": _lessons(merged),
        "features": totals(store.root),
        "reviewers": _reviewers(store, jobs),
        "people": [{"reason": reason, "times": times} for reason, times in _people(changes).most_common()]}


def _lessons(merged: list[dict]) -> list[dict]:
    """Merged jobs whose agents got lessons beside those without. Two groups of jobs, not a proof that lessons help."""
    groups = {True: [], False: []}
    for job in merged:
        groups[any(got["given"] for got in job["lessons"].values())].append(job)
    if not groups[True]:
        return []
    return [{"with": got, "jobs": len(jobs), "rounds": round(median(job["round"] for job in jobs), 1),
             "credits": round(median(sum(costs(job["agents"])) for job in jobs), 1)}
            for got, jobs in groups.items() if jobs]


def _estimated(run: dict) -> bool:
    return bool(run.get("cost_unknown") or run.get("estimate"))


def _spent(job: dict) -> dict:
    counted = list(zip(job["agents"], costs(job["agents"])))
    return {"credits": round(sum(cost for run, cost in counted if not _estimated(run)), 1),
            "estimated": round(sum(cost for run, cost in counted if _estimated(run)), 1)}


def _agents(jobs: list[dict]) -> list[dict]:
    rows: dict[tuple[str, str], dict] = {}
    for job in jobs:
        for run, cost in zip(job["agents"], costs(job["agents"])):
            if run.get("outcome", "ok") is None:
                continue  # it's still going
            row = rows.setdefault((run["role"], run["model"]), {
                "role": run["role"], "model": run["model"], "runs": 0, "failed": 0, "stopped": 0, "seconds": 0,
                "credits": 0.0, "estimated": 0.0})
            row["runs"] += 1
            row["seconds"] += run["seconds"]
            row["estimated" if _estimated(run) else "credits"] += cost
            if run.get("outcome") in ("failed", "stopped"):
                row[run["outcome"]] += 1
    for row in rows.values():
        row.update(credits=round(row["credits"], 1), estimated=round(row["estimated"], 1))
    return sorted(rows.values(), key=lambda row: -(row["credits"] + row["estimated"]))


def _reviewers(store: Store, jobs: list[dict]) -> list[dict]:
    """How often each reviewer asked for changes: whether it earns its place."""
    rows: dict[tuple[str, str], dict] = {}
    for job in jobs:
        # One verdict for each round. A run that was repeated in a round counts once, with what it said last.
        last = {(run["role"], run["round"]): run for run in job["agents"] if run["role"].startswith("reviewer-")}
        for (role, number), run in last.items():
            name = role.removeprefix("reviewer-")
            # Jobs from before 0.2.3 have the verdict only in the report.
            verdict = run.get("verdict") or _head(store, job, f"round-{number}/review-{name}.md", "VERDICT")
            if verdict not in ("PASS", "CHANGES"):
                continue
            row = rows.setdefault((name, run["model"]), {"reviewer": name, "model": run["model"], "reviews": 0,
                                                         "changes": 0})
            row["reviews"] += 1
            row["changes"] += verdict == "CHANGES"
    return sorted(rows.values(), key=lambda row: (row["reviewer"], row["model"]))


def _people(jobs: list[dict]) -> Counter:
    found: Counter = Counter()
    for job in jobs:
        for step in job["history"]:
            if step["stage"] == "needs-info":
                found[QUESTION] += 1
            elif step["stage"] == "needs-human":
                found.update({_kind(reason) for reason in step.get("reasons") or [NOT_RECORDED]})
    return found


def _kind(reason: str) -> str:
    """The same reason with other files or numbers is one kind."""
    if reason == NOT_RECORDED:
        return reason
    line = re.split(r"(?<=[.?!])\s|:\s", reason.strip().splitlines()[0])[0].rstrip(".:")
    return re.sub(r"\d[\d,]*", "N", line)[:110]


def _head(store: Store, job: dict, name: str, key: str) -> str:
    try:
        found = re.search(rf"^{key}:[ \t]*([A-Z-]+)", store.read_file(job["id"], name), re.M)
    except (FactoryError, OSError):
        return ""
    return found.group(1) if found else ""


def share(part: int, whole: int) -> str:
    """With few jobs a percentage alone misleads."""
    return f"{part} of {whole} ({100 * part / whole:.0f}%)" if whole else "none yet"


def spent(row: dict) -> str:
    return f"{row['credits']:,.0f}" + (f" + about {row['estimated']:,.0f}" if row["estimated"] else "")


def minutes(seconds: float) -> str:
    return f"{seconds:.0f} s" if seconds < 60 else f"{seconds / 60:.0f} min"


def report(found: dict) -> str:
    """The numbers for a terminal."""
    jobs, middle = found["jobs"], found["median"]
    if not sum(jobs.values()) and not found["agents"]:
        return "No jobs yet." if not found["days"] else f"No job began in the last {found['days']} days."
    period = f" that began in the last {found['days']} days" if found["days"] else ""
    lines = [
        f"Jobs{period}: {jobs['merged']} merged, {jobs['dropped']} dropped, {jobs['open']} open",
        f"Credits: {spent(found['total'])}",
        f"Passed the checks in round one: {share(found['first_round']['passed'], found['first_round']['of'])}"]
    if found["merged"]:
        lines += [f"A merged job, in the middle: {spent(middle)} credits, {minutes(middle['seconds'])} of agents' "
                  f"time, {middle['rounds']:g} rounds", "", *_table(
                      ("Merged job", "Risk", "Rounds", "Time", "Credits"),
                      [(job["id"], job["risk"] or "", str(job["rounds"]), minutes(job["seconds"]), spent(job))
                       for job in found["merged"]])]
    lines += ["", *_table(("Agent", "Model", "Runs", "Failed", "Stopped", "Time", "Credits"), [
        (row["role"], row["model"], str(row["runs"]), str(row["failed"]), str(row["stopped"]), minutes(row["seconds"]),
         spent(row)) for row in found["agents"]])]
    if found["reviewers"]:
        lines += ["", *_table(("Reviewer", "Model", "Asked for changes"), [
            (row["reviewer"], row["model"], share(row["changes"], row["reviews"])) for row in found["reviewers"]])]
    if found["people"]:
        lines += ["", *_table(("Why it came to a person", "Times"), [
            (row["reason"], str(row["times"])) for row in found["people"]])]
    if found["features"]:
        lines += ["", *_table(("Over several repositories", "Parts merged", "Rounds", "Credits"), [
            (row["title"][:60], f"{row['merged']} of {row['parts']}", str(row["rounds"]), f"{row['credits']:,.0f}")
            for row in found["features"]])]
    if found["lessons"]:
        lines += ["", *_table(("Merged jobs", "How many", "Rounds, in the middle", "Credits, in the middle"), [
            ("with lessons" if row["with"] else "without lessons", str(row["jobs"]), f"{row['rounds']:g}",
             f"{row['credits']:,.0f}") for row in found["lessons"]])]
    if found["deploys"]:
        lines += ["", *_table(("Deploys to", "Finished", "Checked and fine", "Failed", "Rolled back"), [
            (row["environment"], *(str(row[key]) for key in ("finished", "verified", "failed", "rolled_back")))
            for row in found["deploys"]])]
    if any(row["estimated"] for row in found["agents"]):
        lines += ["", "\"About\" marks estimates: runs that were cut short, at most what they were allowed, and GitHub "
                  "Copilot's reviews."]
    return "\n".join(lines)


def _table(head: tuple[str, ...], rows: list[tuple[str, ...]]) -> list[str]:
    widths = [max(len(row[index]) for row in (head, *rows)) for index in range(len(head))]
    return ["  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip()
            for row in (head, tuple("-" * width for width in widths), *rows)]
