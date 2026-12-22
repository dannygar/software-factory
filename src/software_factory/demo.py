"""Stand-ins for git, GitHub, Copilot and Azure, for `factory serve --demo` and the tests.

Nothing here leaves the machine. Issue numbers pick the story each job tells.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from .core import FactoryError, Stopped
from .project import complete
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
        return [{"number": i["number"], "title": i["title"], "url": i["url"], "createdAt": ""}
                for i in self.issues.values() if i["state"] == "OPEN" and label in i["labels"]]

    def issue(self, number):
        if number not in self.issues:
            raise FactoryError(f"No issue #{number}.")
        return {**self.issues[number], "comments": list(self.issues[number]["comments"]),
                "labels": list(self.issues[number]["labels"])}

    def create_issue(self, title, body):
        with self.lock:
            number = max(self.issues) + 1
            self.issues[number] = {**self.issues[101], "number": number, "title": title, "body": body, "comments": [],
                                   "state": "OPEN",
                                   "url": f"https://github.com/{self.config['repo']}/issues/{number}",
                                   "labels": [self.config["labels"]["queue"]]}
            return number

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

    def remove_worktree(self, job):
        self.heads.pop(job["worktree"], None)

    def delete_remote_branch(self, job):
        pass

    def head(self, worktree):
        return self.heads[str(worktree)]

    def dirty(self, worktree):
        return ""

    def ahead(self, worktree):
        return 1

    def changed(self, worktree):
        return self._files(self._number(str(worktree))), 42

    @staticmethod
    def _files(number):
        return FILES.get(number, ["web/src/app.js"])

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
        return ""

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
               judge=False):
        self.calls.append(("agent", job_id, role, model))
        self._pause(job_id, 2.0 if role == "builder" else 1.0)
        number = self._number(job_id)
        prompt = Path(prompt_file).read_text(encoding="utf-8")
        turn = int(prompt.split("- Round: ")[1].split("\n")[0])
        if role == "builder":
            worktree = str(cwd)
            with self.lock:
                self.heads[worktree] = f"{int(self.heads.get(worktree, '0'), 16) + number * 1000 + 1:040x}"
        body = self._story(role, number, turn, len(self.issues[number]["comments"]))
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(f"[demo] {role} on {model}\n<<<REPORT\n{body}\nREPORT>>>\n", encoding="utf-8")
        credits = {"builder": 41.5, "spec": 12.0, "approver": 6.2, "intake": 4.1}.get(role, 2.4)
        return AgentRun(extract_report(log.read_text(encoding="utf-8"), role), credits, session or "demo")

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
            return (f"DECISION: ACCEPT\nRISK: {risk}\nSURFACES: {surfaces}\n\n## Summary\n- Worth building.\n"
                    f"- {title}.\n\n## Scope\nOnly what the issue asks for.")
        if role == "spec":
            return (f"SPEC: READY\n\n## Summary\n- {title}.\n- Three acceptance criteria, each with a test.\n\n"
                    "## Acceptance criteria\n1. The change is visible where the issue asks.\n"
                    "2. Existing behavior stays the same.\n3. New behavior has a test.")
        if role == "builder":
            return (f"STATUS: READY\n\n## Summary\n- Round {turn}: {title}.\n- Added a test.\n\n"
                    "## Verification\nRan the affected tests; all pass.")
        if role.startswith("reviewer-"):
            if number == 102 and turn == 2 and role == "reviewer-ux":
                return ("VERDICT: CHANGES\n\n## Summary\n- The shortcuts fire while typing in the search box.\n\n"
                        "## Blocking\n1. Ignore arrow keys when an input has focus.")
            return "VERDICT: PASS\n\n## Summary\n- Does what the spec asks.\n- Nothing blocking."
        return ("DECISION: APPROVE\n\n## Summary\n- Meets the spec.\n- Tests and reviews pass.\n\n"
                "## Risk\nSmall and easy to revert.")

    # Checks

    def _checks(self, *, job_id, worktree, files, log):
        self._pause(job_id)
        turn = int(log.parent.name.split("-")[1])
        ok = not (self._number(job_id) == 102 and turn == 1)
        text = "318 passed" if ok else "FAILED gallery.test.js: arrow keys move the photo"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(text + "\n", encoding="utf-8")
        return [{"name": "web", "ok": ok, "seconds": 3, "tail": text}]

    # Deploys

    def deploy(self, *, job_id, env, commit, targets, log):
        self.calls.append(("deploy", job_id, env, tuple(targets)))
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(f"[demo] Deploying {', '.join(targets)} to {env} from {commit[:8]}\n")
        time.sleep(self.delay * 2)
        if env in self.fail_deploys:
            raise FactoryError(f"{targets[0]} failed to deploy (exit 1). Nothing after it ran.")
        return f"Deployed {', '.join(targets)}."
