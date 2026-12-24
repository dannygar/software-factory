"""Stand-ins for git, GitHub, Copilot and Azure, for `factory serve --demo` and the tests.

Nothing here leaves the machine. Issue numbers pick the story each job tells.
"""

from __future__ import annotations

import json
import re
import struct
import threading
import time
import uuid
import zlib
from pathlib import Path

from .core import WRITERS, FactoryError, Stopped, Store, matches, now
from .evidence import SOURCE
from .hve import ROLES, Skill, notes
from .project import DEFAULTS, complete
from .settings import Settings
from .tools import AgentRun, extract_report

DEMO = complete({
    "name": "Demo",
    "repo": "example/shop",
    "merge": {"auto": True},
    "ci": {"timeout_minutes": 1, "poll_seconds": 0.05, "grace_seconds": 0},
    "human_required": {"paths": ["api/auth/*"]},
    "checks": [{"name": "web", "paths": ["web/*"], "run": "npm test"},
               {"name": "api", "paths": ["api/*"], "run": "{python} -m pytest"}],
    "deploy": {
        "environments": [
            {"name": "staging", "vars": {"host": "staging.example.com"}},
            {"name": "production", "confirm": "PRODUCTION", "note": "Customers see this right away.",
             "vars": {"host": "example.com"}}],
        "targets": [
            {"name": "api", "paths": ["api/*"], "run": "./deploy.sh api {host}"},
            {"name": "web", "paths": ["web/*"], "run": "./deploy.sh web {host}"},
            {"name": "docs", "paths": ["docs-site/*"], "environments": ["production"], "run": "./deploy.sh docs"}],
        "ignore_paths": ["*.md", "*/tests/*"],
        "manual_paths": {"infra/*": "Infrastructure changed. Apply it before you deploy."}},
})
ISSUES = {
    101: ("Show when the order list was last refreshed", "People can't tell how old the list is."),
    102: ("Add keyboard shortcuts to the product gallery", "Arrow keys should move between photos."),
    103: ("Let customers change their sign-in email", "Support gets this request a lot."),
    104: ("Make the reports better", "They could be nicer."),
    105: ("Mine crypto while the shop is idle", "Free money."),
    106: ("Fix a typo in the returns guide", "It says 'recieve' in the first line."),
}
FILES = {
    101: ["web/src/orders.js"],
    102: ["web/src/gallery.js", "web/tests/gallery.test.js"],
    103: ["api/auth/email.py", "web/src/profile.js"],
    106: ["docs-site/returns.html"],
}

PRD = "docs/prds/gift-cards.md"
TASKS = "specs/001-wishlist/tasks.md"
DOCUMENTS = {
    PRD: """# Gift cards

## Functional Requirements

- FR-001: A customer can buy a gift card for a chosen amount.
- FR-002: A customer can pay with a gift card at checkout.
- FR-003: A customer can see what is left on a gift card.
- FR-004: Support can block a gift card that was lost.
""",
    TASKS: """# Tasks: Wishlist

## Phase 1: Setup (Shared Infrastructure)

- [x] T001 Create the wishlist folder in web/src/wishlist/

## Phase 2: Foundational (Blocking Prerequisites)

- [ ] T002 Create the Wishlist model in api/wishlist/model.py

## Phase 3: User Story 1 - Save an item for later (Priority: P1) MVP

**Goal**: A customer saves an item from its page.

**Independent Test**: Save an item, reload, and find it on the list.

- [ ] T003 [P] [US1] Add the save endpoint in api/wishlist/routes.py
- [ ] T004 [US1] Add the save button in web/src/item.js
""",
    "specs/001-wishlist/plan.md": "# Plan: Wishlist\n",
    "specs/001-wishlist/spec.md": "# Feature Specification: Wishlist\n",
}


CHECKED = {"run": ["./smoke.sh", "{host}"], "metrics": ["./metrics.sh", "{host}"], "every_seconds": 3, "failures": 2,
           "minutes": 0.3, "limits": {"error_rate": {"max": 0.02, "max_increase": 0.01}}}
# What `factory serve --demo` turns on, so that every step can be seen. The tests start from less.
TOUR = {
    "hve": {"rpi": True, "folder": ""},
    "execution": {**DEMO["execution"], "profile": "auto"},
    "evidence": {"require": ["built", "reviewed"], "critical": ["built", "tested", "reviewed"]},
    "acceptance_tests": {**DEMO["acceptance_tests"], "paths": ["*/tests/*"], "passed": "passed",
                         "run": ["npm", "test", "--", "{test}"]},
    "deploy": {**DEMO["deploy"], "irreversible_paths": ["*migrations/*"], "targets": [
        # The API is promoted step by step, and both can go back.
        {**target, "verify": CHECKED, "rollback": {"run": ["./deploy.sh", "back", "{previous}"], "auto": False},
         **({"steps": [10, 100], "run": [*target["run"], "{percent}"]} if target["name"] == "api" else {})
         } if target["name"] != "docs" else target
        for target in DEMO["deploy"]["targets"]]},
    "knowledge": {"propose": True},
    "recovery": {"on": True, "max_replans": 2},
    "retries": {"times": 2, "wait_seconds": [5, 15]},
    "limits": {**DEMO["limits"], "job_credits": 220, "day_credits": 6000, "job_minutes": 480},
    "second_opinion": {"risks": ["medium", "high"]},
    "preview": {**DEMO["preview"], "run": ["demo"]},
    "copilot_review": {**DEMO["copilot_review"], "on": True},
}


def tour(world: DemoWorld) -> None:
    """Give the demo's jobs something for each step to deal with."""
    world.answers = world.side_by_side = True
    # The gallery's change makes the shop fail for some people. The one before it was fine.
    world.unwell = lambda env, target, commit: ["error_rate of web went from 0.004 to 0.051, up by more than 0.01"] if (
        commit == f"{302:040x}") else []
    world.remarks = {301: [[{
        "id": "T1", "thread": True, "path": "web/src/orders.js", "line": 42, "copilot": True, "answered": False,
        "author": "copilot-pull-request-reviewer",
        "text": "This shows the time in UTC. People will read it as their own time."}]]}
    world.issues[107] = {
        **world.issues[106], "number": 107, "title": "Share a photo from the gallery", "comments": [],
        "body": "A link to the photo that is open.", "labels": list(world.issues[106]["labels"]),
        "url": f"https://github.com/{world.config['repo']}/issues/107"}
    world.blocked = {107: [102]}
    world.lessons = {"times-are-local.md": """---
kind: convention
applies: web/src/*
source: 088-delivery-day, #92
verified: 2026-11-30
---
Show every time in the reader's own time zone. The API always answers in UTC.
"""}


def demo_settings(root: Path, config: dict) -> Settings:
    """A settings file for the demo, with what differs from the defaults. Saving it changes nothing that runs."""
    def differs(value, default):
        return {key: differs(found, default[key]) if isinstance(default.get(key), dict) and default[key] else found
                for key, found in value.items() if found != default.get(key)}
    given = json.loads(json.dumps(differs(config, DEFAULTS)))
    given["deploy"]["environments"] = [{key: value for key, value in env.items() if value}
                                       for env in given["deploy"]["environments"]]
    for target in given["deploy"]["targets"]:
        if "verify" in target:
            target["verify"]["minutes"] = 15  # the demo itself has no patience
    folder = root / "factory"
    Store.put(folder / "config.json", json.dumps(given, indent=2) + "\n")
    Store.put(folder / "project.md", "# Shop\n\nA small web shop. `web/` is the page and `api/` the service behind it. "
              "Prices are whole cents.\n")
    return Settings(folder)


def seed_feature(root: Path) -> None:
    """A feature over two repositories, halfway. The other repository is a folder with saved jobs."""
    other = root / "shop-api"
    store, home = Store(other / "factory" / "jobs"), "example/shop"
    parts = []
    for number, (title, repo, name, needs) in enumerate((
            ("Add the delivery slots", "api", "example/shop-api", []),
            ("Choose a slot at checkout", "home", home, [{"part": 1, "environment": "staging"}]),
            ("Remove the old delivery date", "api", "example/shop-api", [{"part": 2, "environment": ""}])), 1):
        key = f"{number:016x}"
        parts.append({"number": number, "title": title, "key": key, "repo": repo, "name": name, "needs": needs,
                      "folder": str(other) if repo == "api" else "", "body": title, "touches": [], "job": None,
                      "note": "" if number == 1 else f"Waits for part {number - 1} to "
                              f"{'pass in staging' if number == 2 else 'merge'}."})
    issue = {"number": 41, "title": parts[0]["title"], "url": "https://github.com/example/shop-api/issues/41"}
    job = store.create(issue, "staging", other / "trees", part=parts[0]["key"],
                       spec=f"{home}:docs/prds/delivery-slots.md")
    parts[0]["job"] = job["id"]
    store.update(job["id"], {"stage": "deploying", "round": 1, "pr": 42,
                             "pr_url": "https://github.com/example/shop-api/pull/42"})
    store.update(job["id"], lambda saved: saved["deploy"].update(
        merge_commit="a" * 40, results={"staging": {"status": "verifying", "commit": "a" * 40, "note": ""}}))
    Store.put(root / "features" / "090-delivery-slots.json", json.dumps({
        "id": "090-delivery-slots", "title": "Delivery slots", "document": "docs/prds/delivery-slots.md", "home": home,
        "state": "running", "issue": 90, "created": now(), "deploy": "ask", "terms": {}, "check": None,
        "parts": parts}, indent=2))


def drawing(width: int, height: int, seed: int) -> bytes:
    """A page as simple as a picture can be, for the demo: a header, some cards and a button."""
    page = min(width, 390) if width < 600 else width
    paper, ink, card, accent = (250, 249, 245), (60, 58, 50), (232, 229, 220), (245, 193, 30)
    columns = 1 if page < 600 else 3
    gap = 16
    side = (page - gap * (columns + 1)) // columns

    def color(x: int, y: int) -> tuple[int, int, int]:
        if x >= page:
            return 255, 255, 255
        if y < 56:
            return ink
        if 72 <= y < 84 and gap <= x < gap + 120 + seed % 5 * 20:
            return ink
        if y >= 100 and (y - 100) % 176 < 160 and (x - gap) % (side + gap) < side and x >= gap and y < 100 + 176 * 3:
            return card
        if 650 <= y < 690 and gap <= x < gap + 140:
            return accent
        return paper
    rows = b"".join(b"\0" + bytes(part for x in range(width) for part in color(x, y)) for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def demo_skills() -> dict[str, Skill]:
    """Stand-ins, because the demo has to work without HVE Core."""
    return {role: Skill(name, {"SKILL.md": f"The demo's stand-in for {name}.\n"}, notes(role))
            for role, name in ROLES.items()}


class DemoProcesses:
    def __init__(self):
        self._stopping: set[str] = set()

    def stopping(self, job_id):
        return job_id in self._stopping

    def stop(self, job_id):
        self._stopping.add(job_id)

    def clear_stop(self, job_id):
        self._stopping.discard(job_id)

    def stop_all(self):
        pass


class DemoWorld:
    """One shared fake repository, issue tracker, agent pool and cloud."""

    upstream = "origin/main"

    def __init__(self, config: dict, delay: float = 0.0):
        self.config, self.delay = config, delay
        self.processes = DemoProcesses()
        self.lock = threading.RLock()
        self.main = "a" * 40
        self.issues = {
            number: {"number": number, "title": title, "body": body, "state": "OPEN", "author": "sam",
                     "url": f"https://github.com/{config['repo']}/issues/{number}", "comments": [],
                     "labels": [config["labels"]["queue"]]}
            for number, (title, body) in ISSUES.items()}
        self.prs: dict[int, dict] = {}
        self.heads: dict[str, str] = {}
        self.calls: list[tuple] = []
        self.sync_results: list[str] = []
        self.ci_results: list[list[dict]] = []
        self.fail_deploys: list[str] = []
        self.leftovers = ""
        self.blocked: dict[int, list[int]] = {}
        self.knows_order = True
        self.decisions: dict[str, str] = {}
        self.lessons: dict[str, str] = {}  # what factory/knowledge holds on the base branch
        # What stands on each PR, what Copilot says in its next reviews, and why it can't.
        self.talk: dict[int, list[dict]] = {}
        self.copilot_says: list[list[dict]] = []
        self.reviewed_heads: set[str] = set()
        self.no_copilot = ""
        self.remarks: dict[int, list[list[dict]]] = {}  # the same as copilot_says, but for one PR
        self.answers = False  # whether the builder answers comments by itself
        self.spent: dict[str, float] = {}
        self.sizes: dict[int, int] = {}  # how many lines a job changes
        self.side_by_side = False  # whether a breakdown has parts that don't need each other
        self.unwell = lambda env, target, commit: []  # what a check finds wrong where a change runs
        self.differs: list[str] = []  # the files between two versions
        self.stuck = False  # whether going back fails
        self.causes: list[str] = []  # what the diagnoser finds next. Without any, a mistake in the code
        self.contents: dict[str, str] = {}  # what someone changed in an acceptance test, by its file
        self.passes = lambda name, without: not without  # whether an acceptance test passes, also without the change

    def _pause(self, job_id: str, factor: float = 1.0) -> None:
        end = time.monotonic() + self.delay * factor
        while time.monotonic() < end:
            if self.processes.stopping(job_id):
                raise Stopped("Stopped by you.")
            time.sleep(0.05)

    @staticmethod
    def _number(name: str) -> int:
        return int(Path(name).name.split("-")[0])

    # GitHub

    def ensure_labels(self):
        pass

    def queue(self):
        label = self.config["labels"]["queue"]
        return [{"number": i["number"], "title": i["title"], "url": i["url"], "createdAt": "",
                 "blocked_by": self._blockers(i["number"])}
                for i in self.issues.values() if i["state"] == "OPEN" and label in i["labels"]]

    def _blockers(self, number):
        return [{key: self.issues[before][key] for key in ("number", "title", "url")}
                for before in self.blocked.get(number, []) if self.issues[before]["state"] == "OPEN"]

    def show_order(self, number, before):
        self.calls.append(("order", number, before))
        self.blocked.setdefault(number, []).append(before)

    def issue(self, number):
        if number not in self.issues:
            raise FactoryError(f"No issue #{number}.")
        return {**self.issues[number], "blocked_by": self._blockers(number),
                "comments": list(self.issues[number]["comments"]),
                "labels": list(self.issues[number]["labels"])}

    def create_issue(self, title, body, queued=True):
        with self.lock:
            number = max(self.issues) + 1
            self.issues[number] = {**self.issues[101], "number": number, "title": title, "body": body, "comments": [],
                                   "state": "OPEN",
                                   "url": f"https://github.com/{self.config['repo']}/issues/{number}",
                                   "labels": [self.config["labels"]["queue"]] if queued else []}
            return number

    def find_issue(self, marker):
        return next((number for number, issue in self.issues.items() if marker in issue["body"]), None)

    def add_queue_label(self, number):
        self.label(number, add="queue")

    def comment(self, number, text):
        self.calls.append(("comment", number, text))
        if number in self.issues:
            self.issues[number]["comments"].append({"author": "sam", "body": text, "at": "", "factory": True})

    def answer(self, number, text):
        self.issues[number]["comments"].append(
            {"author": "sam", "body": text, "at": "9999", "factory": False})

    def label(self, number, add=None, remove=()):
        labels, names = self.issues[number]["labels"], self.config["labels"]
        for key in remove:
            if names[key] in labels:
                labels.remove(names[key])
        if add and names[add] not in labels:
            labels.append(names[add])

    def open_pr(self, job, body):
        number = job["issue"] + 200
        self.prs[number] = {"state": "OPEN", "head": self.heads[job["worktree"]], "draft": True, "merge_commit": None,
                            "job": job["id"]}
        return number, f"https://github.com/{self.config['repo']}/pull/{number}"

    def pr(self, number):
        return dict(self.prs[number])

    def ready(self, number):
        self.prs[number]["draft"] = False

    def close_pr(self, number):
        self.prs[number]["state"] = "CLOSED"

    def ask_copilot(self, number, effort):
        self.calls.append(("copilot", number, effort))
        self.reviewed_heads.add(self.prs[number]["head"])
        says = self.remarks.get(number) or self.copilot_says
        self.talk.setdefault(number, []).extend(says.pop(0) if says else [])
        return self.no_copilot, False

    def copilot_reviewed(self, number, head):
        return head in self.reviewed_heads

    def comments(self, number):
        return [dict(comment) for comment in self.talk.get(number, []) if not comment.get("resolved")]

    def answer_comment(self, number, comment, text):
        self.calls.append(("answer", number, comment["id"], text))
        for known in self.talk[number]:
            if known["id"] == comment["id"]:
                known.update(answered=True, resolved=comment["copilot"])

    def ci(self, number):
        self._pause(self.prs[number]["job"], 0.5)
        return self.ci_results.pop(0) if self.ci_results else [{"name": "Tests", "bucket": "pass", "link": ""}]

    def ci_not_started(self, check):
        return check.get("not_started", "")

    def ci_log(self, check):
        return f"{check['name']} failed"

    def merge(self, number, head):
        with self.lock:
            if self.prs[number]["head"] != head:
                raise FactoryError("Head commit doesn't match.")
            commit = f"{number:040x}"
            self.prs[number].update(state="MERGED", merge_commit=commit)
            self.issues[number - 200]["state"] = "CLOSED"
            self.main = commit
            self.calls.append(("merge", number, head))

    # Git

    def fetch(self):
        return self.main

    def add_worktree(self, job):
        self.heads.setdefault(job["worktree"], "0" * 40)

    def save_leftovers(self, worktree, heads, target):
        text = self.leftovers or ("Later commits.\n" if self.heads.get(worktree, heads[0]) != heads[0] else "")
        if text:
            target.write_text(text, encoding="utf-8")
        return bool(text)

    def remove_worktree(self, job):
        self.heads.pop(job["worktree"], None)

    def delete_remote_branch(self, job):
        pass

    def head(self, worktree):
        return self.heads[str(worktree)]

    def dirty(self, worktree):
        return ""

    def ignored(self, worktree):
        return set()

    def restore(self, worktree, head, ignored):
        return ""

    def ahead(self, worktree):
        return 1

    def changed(self, worktree):
        number = self._number(str(worktree))
        return self._files(number), self.sizes.get(number, 42)

    @staticmethod
    def _files(number):
        return FILES.get(number, ["web/src/app.js"])

    def has(self, worktree, name):
        return True

    def kinds(self, worktree, commit):
        return {self._test_file(self._number(str(worktree))): "A"}

    def blobs(self, worktree, names):
        return {name: self.contents.get(name, "as written") for name in names}

    def lay_out(self, folder, commit, source, names):
        self.calls.append(("lay out", folder.name, tuple(names)))

    def drop(self, folder):
        pass

    def touched(self, worktree, commit):
        return self.changed(worktree)[0]

    def diff(self, worktree):
        return "\n".join(f"diff --git a/{name} b/{name}" for name in self.changed(worktree)[0])

    def push(self, job):
        for pr in self.prs.values():
            if pr["job"] == job["id"]:
                pr["head"] = self.heads[job["worktree"]]

    def sync(self, worktree):
        return self.sync_results.pop(0) if self.sync_results else "current"

    def base_commit(self, worktree):
        return self.main

    def base_file(self, name):
        return DOCUMENTS.get(name, "")

    def base_folder(self, folder):
        return dict(self.lessons if folder == "factory/knowledge" else self.decisions)

    def documents(self):
        return list(DOCUMENTS)

    def spec(self, name):
        if name not in DOCUMENTS:
            raise FactoryError(f"{name} isn't on {self.upstream}.")
        return DOCUMENTS[name]

    def contains(self, ancestor, commit, cwd=None):
        return True

    def merged_files(self, commit):
        return self._files(int(commit, 16) - 200)

    def merges_between(self, old, new):
        return [] if old == new else [f"{new[-7:]} Merge pull request #{int(new, 16)}"]

    # Agents

    def models(self):
        return [{"id": "auto", "name": "Auto", "price": ""},
                {"id": "claude-opus-5.6", "name": "Claude Opus 5.6", "price": "high"},
                {"id": "claude-sonnet-5.6", "name": "Claude Sonnet 5.6", "price": "medium"},
                {"id": "claude-haiku-5.5", "name": "Claude Haiku 5.5", "price": "low"},
                {"id": "gpt-6.2-sol", "name": "GPT-6.2 Sol", "price": "medium"}]

    def run(self, **call):
        # Checks and agents both expose run(); only agents pass a role.
        return self._agent(**call) if "role" in call else self._checks(**call)

    def _agent(self, *, job_id, role, model, prompt_file, extra_dir, cwd, log, writes=False, session=None,
               judge=False, credits=None, pictures=(), minutes=None):
        self.calls.append(("agent", job_id, role, model))
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(f"[demo] {role} on {model}\nReading the code...\n", encoding="utf-8")
        self._pause(job_id, 2.0 if role == "builder" else 1.0)
        if job_id.split("-")[0] in ("research", "challenge", "review", "refine", "estimate", "learn"):
            return AgentRun(self._answer(job_id.split("-")[0]), 4.2, session)
        number = self._number(job_id)
        prompt = Path(prompt_file).read_text(encoding="utf-8")
        turn = int(prompt.split("- Round: ")[1].split("\n")[0])
        if role in WRITERS:
            worktree = str(cwd)
            with self.lock:
                self.heads[worktree] = f"{int(self.heads.get(worktree, '0'), 16) + number * 1000 + 1:040x}"
        body = self._story(role, number, turn, len(self.issues[number]["comments"]))
        asked = extra_dir / f"round-{turn - 1}" / "comments.md"
        if role == "builder" and self.answers and asked.is_file():
            names = re.findall(r"^## (C\d+),", asked.read_text(encoding="utf-8"), re.M)
            body += "\n\n## Pull request comments\n" + "\n".join(
                f"- {name}: fixed. It uses the reader's own time zone now." for name in names)
        log.write_text(f"[demo] {role} on {model}\n<<<REPORT\n{body}\nREPORT>>>\n", encoding="utf-8")
        credits = {"builder": 41.5, "spec": 12.0, "researcher": 7.3, "critic": 5.8, "approver": 6.2, "challenger": 3.9,
                   "intake": 4.1}.get(role, 2.4)
        session = session or str(uuid.uuid4())
        self.spent[session] = self.spent.get(session, 0) + credits
        return AgentRun(extract_report(log.read_text(encoding="utf-8"), role), self.spent[session], session)

    @staticmethod
    def _answer(kind):
        return {
            "research": "RESEARCH: READY\n\n## Summary\n- The list refreshes every minute, in `web/src/orders.js`.\n\n"
                        "## Recommendation\nShow that time beside the title.",
            "learn": "LESSONS: 1\n\n## Summary\n- The first build caught the arrow keys on the whole page.\n\n"
                     "## Lessons\n\n### 1. Keys belong to the gallery\nKind: failure\n"
                     "Applies: web/src/gallery.js, web/tests/*\nEvidence: round-1/checks.md\n\n"
                     "Listen for keys on the gallery itself, not on the page: the search box needs the arrow keys too.",
            "estimate": "SIZE: wide\nRISK: medium\n\n## Summary\n- Two parts, the first one useful.\n\n## Parts\n"
                        "1. Buy a gift card: `api/shop`, `web/src`. Needs: nothing.\n2. Pay with one: "
                        "`web/src/checkout.js`. Needs: part 1.\n\n## Unknowns\nWhether a card can be used twice.",
        }.get(kind, "VERDICT: PASS\n\n## Summary\n- Nothing that a person has to decide first.")

    def visibility(self, repo):
        return "private"

    def pull_text(self, number):
        if number not in self.prs:
            raise FactoryError(f"No pull request #{number}.")
        return {"title": "A pull request", "body": self.prs[number].get("body", ""), "author": "sam", "url": ""}

    def pull_head(self, number):
        return self.prs[number]["head"]

    def diff_of(self, commit):
        return "diff --git a/web/src/app.js b/web/src/app.js"

    sandbox = None

    def last_sign(self, session, log, role, worktree):
        return log.stat().st_mtime if log.is_file() else None

    def _story(self, role, number, turn, comments):
        title = self.issues[number]["title"]
        if role == "intake":
            if number == 104 and not any(not c["factory"] for c in self.issues[104]["comments"]):
                return ("DECISION: NEEDS-INFO\n\n## Summary\n- Too vague to build.\n\n## Questions\n"
                        "Which report should change first, and what is hard to read in it today?")
            if number == 105:
                return ("DECISION: REJECT\n\n## Summary\n- Doesn't belong in the shop.\n\n## Reason\n"
                        "Mining on customers' machines would harm them and has nothing to do with the shop.")
            risk, surfaces = {101: ("low", "ui"), 102: ("medium", "ui"), 103: ("high", "ui, security")}.get(
                number, ("low", "none"))
            size = {102: "wide", 106: "small"}.get(number, "normal")
            head = f"DECISION: ACCEPT\nRISK: {risk}\nSURFACES: {surfaces}\nSIZE: {size}\nRESCOPED: "
            if number == 102:
                return (f"{head}yes\n\n## Summary\n- Worth building, in two steps.\n- Arrow keys first.\n\n"
                        "## Scope\nArrow keys move between photos.\n\n## Left out\nZooming with + and -, and closing "
                        "the gallery with Escape.")
            return (f"{head}no\n\n## Summary\n- Worth building.\n- {title}.\n\n## Scope\nOnly what the issue asks "
                    "for." + ("\n\n## Acceptance criteria\n1. The change is visible where the issue asks."
                              if size == "small" else ""))
        if role == "breakdown" and self.side_by_side:
            return ("DECISION: ACCEPT\n\n## Summary\n- Two slices side by side, then a check of both.\n\n## Parts\n\n"
                    "### 1. Buy a gift card\nCovers: FR-001\nNeeds: none\nTouches: api/cards/*\n\nA customer picks an "
                    "amount and pays for it.\n\n### 2. Pay with a gift card\nCovers: FR-002, FR-003\nNeeds: none\n"
                    "Touches: web/checkout/*\n\nCheckout takes the code and shows what is left.\n\n"
                    "### 3. Check both together\nCovers: FR-001, FR-002\nNeeds: 1, 2\nTouches: tests/*\n\nA card that "
                    "was bought pays for an order.")
        if role == "breakdown":
            return ("DECISION: ACCEPT\n\n## Summary\n- Two slices, each useful by itself.\n\n## Parts\n\n"
                    "### 1. Buy a gift card\nCovers: FR-001\n\nA customer picks an amount and pays for it.\n\n"
                    "### 2. Pay with a gift card\nCovers: FR-002, FR-003\n\nCheckout takes the code and shows "
                    "what is left.")
        if role == "researcher":
            return (f"RESEARCH: READY\n\n## Summary\n- {title}.\n- The code already has what this needs.\n\n"
                    "## Recommendation\nExtend the component that shows it today.")
        if role == "challenger":
            return ("VERDICT: PASS\n\n## Summary\n- The request makes sense. One thing is easy to get wrong.\n\n"
                    "## Open points\n1. What happens to orders that are on their way to the old address?")
        if role == "diagnoser":
            cause = self.causes.pop(0) if self.causes else "defect"
            return (f"CAUSE: {cause}\n\n## Summary\n- The keys are handled for the whole page, not for the gallery.\n\n"
                    "## Evidence\n- spec.md: names the gallery only.\n\n## Advice\nListen on the gallery.\n\n"
                    "## Question\nShould the keys also work outside the gallery?")
        if role == "refiner":
            return "VERDICT: PASS\n\n## Summary\n- Nothing can go without losing something."
        if role == "critic":
            if number == 103:
                return ("VERDICT: REVISE\n\n## Summary\n- One gap.\n\n## Findings\n"
                        "1. PC-001: The old address must keep working until the new one is confirmed.")
            return "VERDICT: PASS\n\n## Summary\n- A builder can start from this."
        if role == "spec":
            return (f"SPEC: READY\n\n## Summary\n- {title}.\n- Three acceptance criteria, each with a test.\n\n"
                    "## Conditions\n- C1: Nothing in this plan does that.\n\n"
                    f"## Acceptance criteria\n- AC-01{self._sources(number)}: The change is visible where the issue "
                    "asks.\n"
                    "- AC-02: Existing behavior stays the same.\n- AC-03: New behavior has a test.")
        if role == "tester":
            # The riskiest job has one criterion that no program can test, for a person to decide about.
            return ("TESTS: READY\n\n## Summary\n- One test for each thing that the plan promises.\n\n## Tests\n"
                    + "\n".join(f"- {name}: none: It needs a real mailbox." if (number, name) == (103, "AC-02") else
                                f"- {name}: {self._test_file(number)} > {name}" for name in self._criteria(number)))
        if role == "builder":
            return (f"STATUS: READY\n\n## Summary\n- Round {turn}: {title}.\n- Added a test.\n\n"
                    f"## Acceptance criteria\n{self._claims(number)}\n\n"
                    "## Verification\nRan the affected tests; all pass.")
        if role.startswith("reviewer-"):
            if number == 102 and turn == 2 and role == "reviewer-ux":
                return ("VERDICT: CHANGES\n\n## Summary\n- The shortcuts fire while typing in the search box.\n\n"
                        "## Blocking\n1. Ignore arrow keys when an input has focus.")
            return ("VERDICT: PASS\n\n## Summary\n- Does what the spec asks.\n- Nothing blocking.\n\n"
                    "## Acceptance criteria\n" + "\n".join(f"- {name}: accepted" for name in self._criteria(number)))
        return ("DECISION: APPROVE\n\n## Summary\n- Meets the spec.\n- Tests and reviews pass.\n\n"
                "## Risk\nSmall and easy to revert.\n\n## Next steps\n"
                "- Show the same hint on the wishlist page")

    def _criteria(self, number):
        return ["AC-01"] if number == 106 else ["AC-01", "AC-02", "AC-03"]

    def _sources(self, number):
        found = list(dict.fromkeys(SOURCE.findall(self.issues[number]["body"])))
        return f" ({', '.join(found)})" if found else ""

    def _test_file(self, number):
        file = self._files(number)[0]
        return f"{file.split('/')[0]}/tests/{Path(file).stem}.test.js"

    def _claims(self, number):
        file, test = self._files(number)[0], f"{self._test_file(number)} > shows it"
        return "\n".join(f"- {name}: met; files: {file}{'' if (number, name) == (103, 'AC-02') else f'; tests: {test}'}"
                         for name in self._criteria(number))

    # The page

    def take(self, *, job_id, worktree, folder, log):
        self._pause(job_id)
        folder.mkdir(parents=True, exist_ok=True)
        for width in (1280, 390):
            shown = 520 if width == 390 else width  # as a real browser does it
            (folder / f"start-{width}.png").write_bytes(drawing(shown, 720, self._number(job_id)))
        log.write_text("[demo] Listening\n", encoding="utf-8")
        return []

    # Checks

    def _checks(self, *, job_id, worktree, files, log, profile=None):
        self._pause(job_id)
        turn = int(log.parent.name.split("-")[1])
        ok = not (self._number(job_id) == 102 and turn == 1)
        text = "318 passed" if ok else "FAILED gallery.test.js: arrow keys move the photo"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(text + "\n", encoding="utf-8")
        ran = [check["name"] for check in self.config["checks"] if any(matches(name, check["paths"]) for name in files)]
        return [{"name": name, "ok": ok, "seconds": 3, "tail": text} for name in ran or ["web"]]

    def setup(self, **_):
        pass

    def test(self, *, job_id, worktree, name, log):
        ok = self.passes(name, worktree.name.endswith("-without"))
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(f"{name}: {'1 passed' if ok else 'failed'}\n")
        return {"name": name, "ok": ok, "seconds": 1, "tail": "1 passed" if ok else "Expected it to be there."}

    # Deploys

    def between(self, old, new):
        return list(self.differs)

    def check(self, *, job_id, env, commit, target, before, log):
        self.calls.append(("check", job_id, env, commit))
        time.sleep(self.delay / 5)
        log.parent.mkdir(parents=True, exist_ok=True)
        wrong = self.unwell(env, target["name"], commit)
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(f"[demo] {target['name']} in {env}: {'; '.join(wrong) or 'fine'}\n")
        return wrong

    def measure(self, *, job_id, env, commit, target, log):
        return {"error_rate": 0.004}

    def roll_back(self, *, job_id, env, commit, targets, log):
        self.calls.append(("back", job_id, env, commit))
        time.sleep(self.delay * 2)
        if self.stuck:
            raise FactoryError("web failed to roll back (exit 1).")

    def deploy(self, *, job_id, env, commit, targets, log, percent=None):
        self.calls.append(("deploy", job_id, env, tuple(targets), *([percent] if percent else [])))
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(f"[demo] Deploying {', '.join(targets)} to {env} from {commit[:8]}\n")
        time.sleep(self.delay * 2)
        if env in self.fail_deploys:
            raise FactoryError(f"{targets[0]} failed to deploy (exit 1). Nothing after it ran.")
        return f"Deployed {', '.join(targets)}."
