"""What proves that each acceptance criterion is met: files, tests, a review, and where it runs.

Agents make the claims, in a strict form. What a script can check is checked before it counts: a file has to be in the
diff, a test has to exist and its check has to pass at that commit. The record is one JSON file for each job.
"""

from __future__ import annotations

import json
import re

from .core import FINISHED, FactoryError, Store, matches
from .core import PROOF as KINDS

NAME = "evidence.json"
LACKS = {"built": "nothing in the change builds it", "tested": "no test proves it",
         "reviewed": "the code reviewer didn't accept it"}
_LINE = r"^[-*][ \t]*\**(AC-\d{2,})\**"
_NEXT = r"(?=^[-*][ \t]*\**AC-\d|\Z)"
CRITERION = re.compile(_LINE + r"[ \t]*(?:\(([^)\n]*)\))?\**[ \t]*:\**[ \t]*(.*?)" + _NEXT, re.M | re.S)
ANSWER = re.compile(_LINE + r"[ \t]*:\**[ \t]*\**(not met|met|accepted|rejected)\b\**(.*?)" + _NEXT, re.M | re.S | re.I)
TESTED = re.compile(_LINE + r"[ \t]*:\**[ \t]*(.*?)" + _NEXT, re.M | re.S)
DELIVERED = "## What the parts before this one delivered"  # in an issue, and it isn't what that issue is for
SOURCE = re.compile(r"\b(?:FR|NFR|AC)-\d{2,}\b|\bT\d{3,}[a-z]?\b")


def section(report: str, title: str) -> str:
    found = re.search(rf"^## {title}[ \t]*\r?\n(.*?)(?=^## |\Z)", report, re.S | re.M)
    return found.group(1).strip() if found else ""


def criteria(plan: str) -> list[dict]:
    """The criteria of a plan. Empty when it numbers none, as plans from before 0.2.10 do."""
    found = [{"id": name, "covers": SOURCE.findall(source or ""), "text": " ".join(text.split())}
             for name, source, text in CRITERION.findall(section(plan, "Acceptance criteria"))]
    names = [item["id"] for item in found]
    twice = sorted({name for name in names if names.count(name) > 1})
    if twice:
        raise FactoryError(f"the plan has two criteria called {', '.join(twice)}.")
    return found


def numbered(text: str) -> str:
    """Give plainly numbered or listed criteria the ids that the rest works with."""
    if CRITERION.search(text):
        return text
    lines = re.findall(r"^(?:[-*]|\d+[.)])[ \t]+(.*\S)", text, re.M) or [" ".join(text.split())]
    return "\n".join(f"- AC-{number:02}: {line}" for number, line in enumerate(lines, 1))


def start(job: dict, plan: str, old: dict | None) -> dict | None:
    """A new record for a plan. What was proven for a criterion that didn't change is kept, except its verdicts."""
    kept = {item["id"]: item for item in (old or {}).get("criteria", ())}
    found = []
    for item in criteria(plan):
        was = kept.get(item["id"])
        same = was if was and was["text"] == item["text"] else {}
        found.append({**item, "tasks": same.get("tasks", []), "files": same.get("files", []),
                      "tests": [{**test, "passed_at": None} for test in same.get("tests", [])], "review": None,
                      "exception": same.get("exception"), "deployed": [],
                      **({"untested": same["untested"]} if "untested" in same else {})})
    return {"version": 1, "job": job["id"], "issue": job["issue"], "spec": job["spec"], "commit": None,
            **({"apart": True} if (old or {}).get("apart") else {}), "criteria": found} if found else None


def answers(report: str, record: dict) -> tuple[dict[str, tuple[str, str]], str]:
    """Each criterion's answer in a report, and what's wrong with them."""
    found = {name: (said.lower(), text.strip(" \t\r\n;:.,"))
             for name, said, text in ANSWER.findall(section(report, "Acceptance criteria"))}
    known = [item["id"] for item in record["criteria"]]
    missing, unknown = [name for name in known if name not in found], [name for name in found if name not in known]
    trouble = " ".join(filter(None, (
        missing and f"it doesn't answer {', '.join(missing)} under `## Acceptance criteria`.",
        unknown and f"it answers {', '.join(unknown)}, which the plan doesn't have.")))
    return found, trouble


def built(record: dict, report: str, commit: str, changed: list[str], exists, touched) -> None:
    """Take over what the builder says it did, as far as that's true.

    ``exists`` tells whether the checkout has a file, and ``touched`` what changed since a commit.
    """
    found, _ = answers(report, record)
    record["commit"] = commit
    for item in record["criteria"]:
        said, text = found.get(item["id"], ("not met", ""))
        given = {name.lower(): [part.strip(" `\"'") for part in value.split(",") if part.strip(" `\"'")]
                 for name, value in re.findall(r"\b(files|tests|tasks)[ \t]*:[ \t]*([^;\n]*)", text, re.I)}
        item["files"] = [name for name in given.get("files", []) if name in changed] if said == "met" else []
        ours = [test for test in item["tests"] if test["failed_before"] is not None]  # not the builder's to name
        item["tests"] = [{**test, "passed_at": None} for test in ours] + [
            {"name": name, "failed_before": None, "passed_at": None} for name in given.get("tests", [])
            if exists(test_file(name)) and name not in {test["name"] for test in ours}]
        item["tasks"], item["review"] = given.get("tasks", item["tasks"]), None
        # A person let this pass as it was. Now it isn't that any more.
        if item["exception"] and set(item["files"]) & set(touched(item["exception"]["commit"])):
            item["exception"] = None


def written(report: str, record: dict, nothing: str = "") -> tuple[dict[str, list[str]], dict[str, str], str]:
    """The tester's answer: each criterion's tests, why others have none, and what's wrong with the answer.

    ``nothing`` is the reason when a program can't test any of it.
    """
    known = [item["id"] for item in record["criteria"]]
    if nothing:
        return {}, dict.fromkeys(known, nothing), ""
    tests, why = {}, {}
    for name, text in TESTED.findall(section(report, "Tests")):
        none = re.match(r"none\b[ \t]*:?[ \t]*(.*)", text.strip(), re.S | re.I)
        if none:
            why[name] = " ".join(none[1].split()) or "The tester gave no reason."
        else:
            tests[name] = [part.strip(" `\r\n") for part in re.split(r",\s+|\n", text) if part.strip(" `\r\n")]
    said = {**{name: found for name, found in tests.items() if found}, **why}
    missing, unknown = [name for name in known if name not in said], [name for name in said if name not in known]
    return tests, why, " ".join(filter(None, (
        missing and f"It doesn't answer {', '.join(missing)} under `## Tests`.",
        unknown and f"It answers {', '.join(unknown)}, which the plan doesn't have.")))


def apart(record: dict, tests: dict[str, list[str]], why: dict[str, str], failed: dict[str, bool]) -> None:
    """Take over the tests by someone other than the builder. From now on, only these prove something."""
    record["apart"] = True
    for item in record["criteria"]:
        item["tests"] = [{"name": name, "failed_before": failed[name], "passed_at": None}
                         for name in tests.get(item["id"], ())]
        item["untested"] = why.get(item["id"], "")


def test_file(name: str) -> str:
    """The file in a test's name: ``tests/test_a.py::test_b``, ``web/a.test.js > shows it``."""
    return re.split(r"::| > |#|:(?=\d)", name)[0].strip()


def tested(record: dict, commit: str, checks: list[dict], results: list[dict], ran: dict[str, bool]) -> None:
    """Mark the tests that passed at a commit. A test that no check covers proves nothing.

    ``ran`` holds the acceptance tests, which each ran by themselves.
    """
    record["commit"] = commit
    outcome: dict[str, bool] = {}
    for result in results:
        outcome[result["name"]] = outcome.get(result["name"], True) and result["ok"]
    for item in record["criteria"]:
        for test in item["tests"]:
            over = [outcome[check["name"]] for check in checks
                    if check["name"] in outcome and matches(test_file(test["name"]), check["paths"])]
            passed = bool(over) and all(over) if test["failed_before"] is None else ran.get(test["name"], False)
            test["passed_at"] = commit if passed else None


def reviewed(record: dict, report: str) -> None:
    found, _ = answers(report, record)
    for item in record["criteria"]:
        said = found.get(item["id"], ("", ""))[0]
        item["review"] = said if said in ("accepted", "rejected") else None


def has(item: dict, record: dict) -> list[str]:
    """What there is for a criterion."""
    proof = {"built": bool(item["files"]), "reviewed": item["review"] == "accepted",
             "tested": any(test["passed_at"] and test["passed_at"] == record["commit"] and (
                 test["failed_before"] or test["failed_before"] is None and not record.get("apart"))
                           for test in item["tests"])}
    return [kind for kind in KINDS if proof[kind]]


def lacks(item: dict, record: dict, wanted) -> list[str]:
    """What a criterion still needs. An exception stands for all of it."""
    there = has(item, record)
    return [] if item["exception"] else [kind for kind in KINDS if kind in wanted and kind not in there]


def gaps(record: dict | None, wanted) -> list[dict]:
    return [{"id": item["id"], "text": item["text"], "lacks": missing} for item in (record or {}).get("criteria", ())
            if (missing := lacks(item, record, wanted))]


def told(gap: dict) -> str:
    """For the pull request too, so without the criterion's text, which nobody wrote for the public."""
    return f"{gap['id']} has no proof yet: {' and '.join(LACKS[kind] for kind in gap['lacks'])}."


def load(store: Store, job_id: str) -> dict | None:
    path = store.folder(job_id) / NAME
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def save(store: Store, job_id: str, record: dict) -> None:
    store.write(job_id, NAME, json.dumps(record, indent=2) + "\n")


def public(record: dict) -> dict:
    """The record without anything that someone wrote: only ids, names and commits."""
    return {**record, "criteria": [{**{key: value for key, value in item.items() if key not in ("text", "untested")},
                                    "exception": bool(item["exception"])} for item in record["criteria"]]}


# ---- A whole document -----------------------------------------------------


def trace(store: Store, path: str, document: str, others=()) -> dict:
    """How far each requirement of a document is, over all the jobs that came from it.

    ``others`` are more repositories with parts of it: a name, the jobs there, and what they call the document.
    """
    wanted = list(dict.fromkeys(SOURCE.findall(document)))
    rows: dict[str, list[dict]] = {name: [] for name in wanted}
    found = [(place, job, name) for name, place, source in (("", store, path), *others) for job in place.jobs()
             if job["spec"] == source]
    for store, job, name_of in found:
        if job["kind"] == "breakdown" or job["stage"] == "rejected":
            continue
        record = load(store, job["id"])
        covers: dict[str, list[dict]] = {}
        for item in (record or {}).get("criteria", ()):
            for name in item["covers"]:
                covers.setdefault(name, []).append(item)
        issue = store.folder(job["id"]) / "issue.md"
        # Before there is a plan, the issue says what the job is for.
        named = SOURCE.findall(issue.read_text(encoding="utf-8").split(DELIVERED)[0]) if issue.is_file() else []
        for name in dict.fromkeys([*covers, *named]):
            if name.startswith("AC-") and name not in wanted:
                continue  # one of the job's own
            items = covers.get(name, [])
            rows.setdefault(name, []).append({
                "id": job["id"], "repo": name_of, "issue": job["issue"], "url": job["url"],
                "pr": job["pr"], "pr_url": job["pr_url"],
                "stage": job["stage"], "merged": bool(job["deploy"]["merge_commit"]),
                "criteria": [{"id": item["id"], "has": has(item, record), "exception": bool(item["exception"])}
                             for item in items],
                "live": [env for env, result in job["deploy"]["results"].items() if result["status"] == "ok"],
                "checked": [env for env, result in job["deploy"]["results"].items() if result.get("verified")]})
    if not document and not rows:
        raise FactoryError(f"{path} isn't on the base branch, and no job came from it.")
    found = [{"id": name, "in_document": name in wanted, "state": _state(jobs), "jobs": jobs}
             for name, jobs in rows.items()]
    count = [row["state"] for row in found if row["in_document"]]
    return {"document": path, "requirements": found,
            "counts": {state: count.count(state) for state in ("no job", "waiting", "under way", "merged", "live")}}


def _state(jobs: list[dict]) -> str:
    """The least far of the jobs that a requirement needs."""
    if not jobs:
        return "no job"
    if all(job["merged"] for job in jobs):
        return "live" if all(job["live"] for job in jobs) else "merged"
    return "under way" if any(job["merged"] or job["stage"] not in ("intake", *FINISHED) for job in jobs) else "waiting"


def report(found: dict) -> str:
    """The progress of a document for a terminal."""
    if not found["requirements"]:
        return f"{found['document']} has no ids such as FR-001, and no job came from it. There's nothing to follow."
    lines = [f"{found['document']}: " + ", ".join(f"{number} {state}" for state, number in found["counts"].items()
                                                  if number), ""]
    for row in found["requirements"]:
        gone = "" if row["in_document"] else " (not in the document any more)"
        lines.append(f"{row['id']:<9} {row['state']}{gone}")
        for job in row["jobs"]:
            where = f"PR #{job['pr']}" if job["pr"] else job["stage"]
            proof = "; ".join(f"{item['id']} {', '.join(item['has']) or 'not proven'}"
                              + (" (accepted without)" if item["exception"] else "") for item in job["criteria"])
            where_live = [f"{env}{' (checked)' if env in job['checked'] else ''}" for env in job["live"]]
            live = f"; live in {', '.join(where_live)}" if job["live"] else ""
            lines.append(f"          {job['repo']}#{job['issue']}, {where}{f': {proof}' if proof else ''}{live}")
    return "\n".join(lines)
