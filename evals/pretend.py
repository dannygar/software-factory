"""A GitHub that is a folder: issues, comments and pull requests in one JSON file, and branches in a bare repository."""

from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path

from software_factory.core import FactoryError, now


class PretendGitHub:
    """What the factory's engine asks of GitHub, and nothing that leaves the computer."""

    knows_order = True

    def __init__(self, folder: Path, origin: Path, labels: dict[str, str]):
        self.path, self.origin, self.labels = Path(folder) / "github.json", Path(origin), labels
        self._lock = threading.RLock()
        self.issues: dict[int, dict] = {}
        self.prs: dict[int, dict] = {}

    def _save(self) -> None:
        self.path.write_text(json.dumps({"issues": self.issues, "prs": self.prs}, indent=1), encoding="utf-8")

    def _head(self, branch: str) -> str:
        found = subprocess.run(["git", "rev-parse", f"refs/heads/{branch}"], cwd=self.origin, capture_output=True,
                               text=True)
        return found.stdout.strip()

    # Issues

    def ensure_labels(self):
        pass

    def create_issue(self, title, body, queued=True):
        with self._lock:
            number = len(self.issues) + len(self.prs) + 1
            self.issues[number] = {
                "number": number, "title": title, "body": body, "state": "OPEN", "author": "owner", "comments": [],
                "url": f"https://example.com/shop/issues/{number}", "labels": [self.labels["queue"]] if queued else [],
                "createdAt": now(), "blocked_by": []}
            self._save()
            return number

    def issue(self, number):
        if number not in self.issues:
            raise FactoryError(f"No issue #{number}.")
        return json.loads(json.dumps(self.issues[number]))

    def queue(self):
        return []

    def find_issue(self, marker):
        return next((number for number, issue in self.issues.items() if marker in issue["body"]), None)

    def show_order(self, number, before):
        pass

    def add_queue_label(self, number):
        self.label(number, add="queue")

    def label(self, number, add=None, remove=()):
        with self._lock:
            labels = self.issues[number]["labels"]
            labels[:] = [name for name in labels if name not in [self.labels[key] for key in remove]]
            if add and self.labels[add] not in labels:
                labels.append(self.labels[add])
            self._save()

    def comment(self, number, text, factory=True):
        with self._lock:
            where = self.issues.get(number) or self.prs[number]
            where["comments"].append({"author": "owner", "body": text, "at": now().replace("+00:00", "Z"),
                                      "factory": factory})
            self._save()

    def answer(self, number, text):
        self.comment(number, text, factory=False)

    # Pull requests

    def open_pr(self, job, body):
        with self._lock:
            number = len(self.issues) + len(self.prs) + 1
            self.prs[number] = {"branch": job["branch"], "state": "OPEN", "draft": True, "body": body, "comments": []}
            self._save()
            return number, f"https://example.com/shop/pull/{number}"

    def pr(self, number):
        found = self.prs[number]
        return {"state": found["state"], "head": self._head(found["branch"]), "draft": found["draft"],
                "merge_commit": None, "files": []}

    def ready(self, number):
        self.prs[number]["draft"] = False

    def close_pr(self, number):
        self.prs[number]["state"] = "CLOSED"

    def comments(self, number):
        return []

    def ci(self, number):
        return []

    def merge(self, number, head):
        raise FactoryError("The evaluation ends before a merge.")
