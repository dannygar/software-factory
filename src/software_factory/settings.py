"""The settings as the dashboard shows and saves them: what each one is, and its only way into factory/config.json.

The page builds its form from :data:`GROUPS`, so a setting that is described here can be changed there. Nothing is
written that the factory couldn't start with.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

from . import hve
from .core import PROFILES, PROOF, RISKS, FactoryError, Models, Store
from .project import DEFAULTS, EVENTS, REVIEW_CREDITS, Project, complete, load_briefs

ABOUT = "project.md"  # the one file beside config.json that every agent reads
RISKY = "This can cost money or change what happens without you."


def _one(path: str, label: str, kind: str, about: str = "", **more) -> dict:
    return {"path": [path] if path == ABOUT else path.split("."), "label": label, "kind": kind, "about": about, **more}


def _in(key: str, label: str, kind: str, about: str = "", **more) -> dict:
    """A field inside a list or a group."""
    return {"key": key, "label": label, "kind": kind, "about": about, **more}


COMMAND = "One command, without && or pipes. Write one with spaces inside an argument as a list: [\"npm\", \"test\"]."
WHERE = (_in("cwd", "Folder to run in", "text", "From the repository root."),
         _in("python", "Virtual environment", "text", "What {python} stands for."),
         _in("timeout_minutes", "Time limit, in minutes", "int"))
VERIFY = _in("verify", "Check it where it runs", "group", "Watch the environment after the deploy.", fields=[
    _in("run", "Check command", "command", "It works or fails."),
    _in("metrics", "Metrics command", "command", "Prints one JSON object of numbers."),
    _in("minutes", "How long to watch, in minutes", "int"),
    _in("every_seconds", "Seconds between two looks", "int"),
    _in("failures", "Bad results in a row that fail it", "int"),
    _in("limits", "Limits for the metrics", "items", named="metric", item="limit", fields=[
        _in("metric", "Metric", "text", needed=True), _in("max", "At most", "number"),
        _in("min", "At least", "number"), _in("max_increase", "At most this much worse than before", "number")])])
ROLLBACK = _in("rollback", "Go back when the check fails", "group", fields=[
    _in("run", "Rollback command", "command", "{previous} is the version to go back to.", needed=True),
    _in("auto", "Go back without asking", "bool", f"{RISKY} It needs the list of changes that can't be undone.")])

GROUPS = [
    {"title": "Start here", "about": "What a new project has to get right.", "settings": [
        _one(ABOUT, "About the project", "long", "What it is, how it's laid out, and what must never go wrong. Every "
             "agent reads this. It's saved in factory/project.md."),
        _one("checks", "Checks", "items", "The commands that decide whether work is good. Use the same as your CI.",
             item="check", fields=[
                 _in("name", "Name", "text", needed=True),
                 _in("paths", "Runs when these change", "lines", "One pattern on each line, such as web/*.",
                     needed=True),
                 _in("run", "Commands", "commands", f"One on each line. {{files}} and {{file}} stand for the changed "
                     f"files. {COMMAND}", needed=True),
                 *WHERE, _in("profiles", "Only for work done as", "several", "Empty means always.",
                             options=list(PROFILES))]),
        _one("setup", "Setup", "items", "Prepares a new checkout, for example by installing packages.", item="step",
             fields=[_in("run", "Commands", "commands", f"One on each line. {COMMAND}", needed=True), *WHERE]),
        _one("human_required.paths", "Files that a person always merges", "lines", "One pattern on each line, such as "
             "api/auth/*. factory/ and .github/ are always guarded."),
        _one("merge.auto", "Merge without me", "bool", f"The factory merges what no rule holds back. {RISKY}")]},
    {"title": "Limits", "about": "0 means no limit.", "settings": [
        _one("limits.job_credits", "Credits for one job", "int"),
        _one("limits.day_credits", "Credits for one day", "int"),
        _one("limits.job_minutes", "Minutes of work for one job", "int"),
        _one("limits.report_credits", "Credits for one question", "int", "This one can't be 0."),
        _one("concurrency", "Jobs at once on this machine", "int", "0 is possible when there are workers."),
        _one("max_rounds", "Builds before a person is asked", "int"),
        _one("agent_max_credits", "Credits for one agent", "numbers by name", "One on each line, such as builder: "
             "3000. default counts for all others."),
        _one("agent_timeout_minutes", "Minutes for one agent", "numbers by name", "The same, such as builder: 120."),
        _one("stall_minutes", "Minutes of silence before an agent counts as quiet", "int")]},
    {"title": "Merging and approval", "about": "When a person has to decide.", "settings": [
        _one("human_required.risks", "Ask me at these risks", "several", options=list(RISKS)),
        _one("human_required.surfaces", "Ask me when it touches", "several", options="surfaces"),
        _one("human_required.max_changed_lines", "Ask me above this many changed lines", "int"),
        _one("merge.method", "How to merge", "choice", options=["merge", "squash", "rebase"]),
        _one("merge.admin", "Merge past branch protection", "bool", f"Needs an admin account. {RISKY}")]},
    {"title": "How deep to work", "settings": [
        _one("execution.profile", "Profile", "choice", "auto picks one for each job. A name is the least that every "
             "job gets. off is how it was before profiles.", options=["off", "auto", *PROFILES]),
        *(_one(f"execution.{key}", label, "choice", options=["adaptive", "always", "never"]) for key, label in (
            ("research", "Research first"), ("critique", "Doubt the plan"), ("refine", "Look for what could go"))),
        _one("execution.express_max_lines", "Most lines for express work", "int"),
        _one("execution.standard_max_lines", "Most lines for standard work", "int"),
        _one("hve.rpi", "Work by HVE Core's RPI skills", "bool", "HVE Core has to be installed. Small work costs about "
             "twice as much with it."),
        _one("hve.folder", "Where those skills are", "text", "Empty means Copilot's plugins.")]},
    {"title": "Proof and tests", "settings": [
        _one("evidence.require", "Every criterion needs to be", "several", options=list(PROOF)),
        _one("evidence.critical", "For critical work, it needs to be", "several", options=list(PROOF)),
        _one("acceptance_tests.run", "Command that runs one acceptance test", "command", "With this, another agent "
             "writes tests before the builder starts. {test} is the test's name."),
        _one("acceptance_tests.paths", "Where new tests go", "lines", "One pattern on each line."),
        _one("acceptance_tests.passed", "What your tool prints when a test passed", "text", "A regular expression, "
             "such as [1-9][0-9]* passed."),
        _one("acceptance_tests.config", "Files that decide how tests run", "lines", "You decide when the builder "
             "changes one."),
        _one("acceptance_tests.cwd", "Folder to run in", "text"),
        _one("acceptance_tests.python", "Virtual environment", "text"),
        _one("acceptance_tests.timeout_minutes", "Minutes for one test", "int")]},
    {"title": "Reviews", "settings": [
        _one("second_opinion.risks", "Second opinion from another AI family at", "several", options=list(RISKS)),
        _one("surface_reviewers", "Reviewers for each surface", "lists by name", "One surface on each line, such as "
             "ui: ux, ui."),
        _one("copilot_review.on", "Let GitHub Copilot review pull requests", "bool", "GitHub charges for each review. "
             f"{RISKY}"),
        _one("copilot_review.effort", "How thorough that review is", "choice", options=list(REVIEW_CREDITS)),
        _one("copilot_review.max_reviews", "Most reviews for one pull request", "int"),
        _one("copilot_review.timeout_minutes", "Minutes to wait for one", "int"),
        _one("preview.run", "Command that starts your app", "command", "For pictures that the UI reviewers see. {port} "
             "is the port to use."),
        _one("preview.cwd", "Folder to start it in", "text"), _one("preview.url", "Its address", "text"),
        _one("preview.pages", "Pages to take pictures of", "lines", "One on each line, such as /orders."),
        _one("preview.wait_seconds", "Seconds to wait until it answers", "int"),
        _one("preview.capture", "Your own command for the pictures", "command")]},
    {"title": "When something fails", "settings": [
        _one("recovery.on", "Find the cause and go back to where it was", "bool"),
        _one("recovery.max_replans", "New plans before a person is asked", "int"),
        _one("retries.times", "Tries again after a lost connection", "int"),
        _one("retries.wait_seconds", "Seconds to wait before each", "numbers", "With commas between them."),
        _one("knowledge.propose", "Propose lessons from jobs that had trouble", "bool", "You accept or refuse each."),
        _one("decisions.write", "Write down architecture decisions", "bool"),
        _one("decisions.folder", "Where those go", "text")]},
    {"title": "Deploying", "about": "These commands run with your real sign-ins.", "settings": [
        _one("deploy.environments", "Environments", "items", "In the order they're deployed.", item="environment",
             fields=[
                 _in("name", "Name", "text", "Such as staging.", needed=True), _in("label", "Shown as", "text"),
                 _in("confirm", "Word to type before a deploy", "text", "Without one, it can deploy by itself."),
                 _in("note", "Note", "text"),
                 _in("vars", "Values for the commands", "text by name", "One on each line, such as app: shop-staging. "
                     "Never a secret.")]),
        _one("deploy.targets", "What to deploy", "items", "In the order they're deployed.", item="target", fields=[
            _in("name", "Name", "text", needed=True),
            _in("paths", "When these change", "lines", "One pattern on each line.", needed=True),
            _in("run", "Deploy command", "command", COMMAND, needed=True),
            _in("environments", "Only to", "several", "Empty means all.", options="environments"),
            _in("before", "Command before any deploy", "command"), _in("after", "Command after it", "command"),
            _in("python", "Virtual environment", "text"), VERIFY,
            _in("steps", "Percent of traffic, step by step", "numbers", "Such as 10, 50, 100."), ROLLBACK]),
        _one("deploy.default", "After a merge", "text", "ask, none, all, or names of environments."),
        _one("deploy.irreversible_paths", "Changes that can't be undone", "lines", "Such as migrations/*. Nothing goes "
             "back over these by itself."),
        _one("deploy.ignore_paths", "Files that never cause a deploy", "lines"),
        _one("deploy.manual_paths", "Files that need a step by hand", "text by name", "One on each line, such as "
             "infra/*: Apply the infrastructure first."),
        _one("deploy.links", "Ignored folders that a deploy needs", "lines", "Such as .azure."),
        _one("deploy.unset_env", "Variables to hide from deploys", "lines"),
        _one("deploy.timeout_minutes", "Minutes for one command", "int")]},
    {"title": "What agents may do", "settings": [
        _one("sandbox.builder", "Keep the builder in a sandbox", "bool", "Turning it off lets its commands reach your "
             "other files."),
        _one("sandbox.read", "It may also read", "lines"), _one("sandbox.write", "It may also write to", "lines"),
        _one("sandbox.deny", "It may never read", "lines"),
        _one("blocked_commands", "Also block these commands", "lines", "Pushing, gh and cloud tools are always on the "
             "list.", adds=True),
        _one("allowed_commands", "Allow these although they're blocked", "lines", RISKY),
        _one("hidden_env", "Also hide these variables", "lines", "Tokens, secrets and cloud sign-ins are always on the "
             "list.", adds=True),
        _one("visible_env", "Show these although they're hidden", "lines", "Such as NPM_TOKEN.")]},
    {"title": "Models", "about": "For everyone who works on this project. The Models button changes them on this "
     "computer only, and wins.", "settings": [_one("models", "Models", "models")]},
    {"title": "Notifications", "settings": [
        _one("notify.command", "Command to run", "command", "It gets a file that says what happened."),
        _one("notify.on", "Tell me about", "several", options=list(EVENTS))]},
    {"title": "Other machines and repositories", "settings": [
        _one("workers", "Workers", "items", "Linux machines that you reach over SSH. The guide says what they need.",
             item="worker", fields=[
                 _in("name", "Name", "text", needed=True), _in("ssh", "SSH host", "text", "Such as factory@build-1.",
                                                               needed=True),
                 _in("root", "Folder there", "text"), _in("slots", "Jobs at once", "int")]),
        _one("repos", "Other repositories", "text by name", "Clones on this computer, such as api: ../orders-api."),
        _one("feature_check.run", "Command that checks the whole", "command", "Runs once every part of a feature has "
             "passed."),
        _one("feature_check.environment", "In this environment", "text")]},
    {"title": "The project itself", "settings": [
        _one("name", "Name", "text", "Empty means the repository's."),
        _one("repo", "Repository on GitHub", "text", "Empty means the one that origin points at."),
        _one("base_branch", "Main branch", "text"),
        _one("port", "Dashboard's port", "int", "0 picks one that stays the same."),
        _one("worktree_root", "Where jobs are checked out", "text", "From the main checkout. Empty means a folder "
             "beside it."),
        _one("labels.queue", "Label for work to build", "text"),
        _one("labels.needs_info", "Label for a question", "text"),
        _one("labels.needs_human", "Label for a decision", "text"),
        _one("ci.timeout_minutes", "Minutes to wait for CI", "int"),
        _one("ci.poll_seconds", "Seconds between two looks at it", "number"),
        _one("ci.grace_seconds", "Seconds for CI to begin", "number")]},
]
PATHS = {tuple(setting["path"]) for group in GROUPS for setting in group["settings"]}


def _default(path) -> object:
    found = DEFAULTS
    for key in path:
        found = found[key]
    return found


class Settings:
    """The files of one project. Reading them again shows what someone changed meanwhile, by hand or here."""

    def __init__(self, folder: Path, load=None):
        """``load`` checks the settings the way a start does."""
        self.folder, self.load = Path(folder), load or complete
        self.loaded = self.mark()

    @property
    def path(self) -> Path:
        return self.folder / "config.json"

    def mark(self) -> str:
        """Names what the files hold."""
        found = hashlib.sha256()
        for path in (self.path, self.folder / ABOUT):
            found.update((path.read_bytes() if path.is_file() else b"") + b"\0")
        return found.hexdigest()[:16]

    def given(self) -> dict:
        try:
            found = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as error:
            raise FactoryError(f"{self.path} can't be read: {error}. Repair it in an editor first.") from None
        if not isinstance(found, dict):
            raise FactoryError(f"{self.path} has to hold one JSON object.")
        return found

    def about(self) -> str:
        path = self.folder / ABOUT
        return path.read_text(encoding="utf-8-sig") if path.is_file() else ""

    def show(self, used: dict) -> dict:
        """Everything the form needs: each setting with what the file says, its default, and what's in use."""
        given = self.given()
        groups = []
        for group in GROUPS:
            settings = []
            for setting in group["settings"]:
                if setting["path"] == [ABOUT]:
                    settings.append({**setting, "value": self.about(), "set": bool(self.about()), "default": ""})
                    continue
                value, there = given, True
                for key in setting["path"]:
                    there = there and isinstance(value, dict) and key in value
                    value = value[key] if there else None
                shown = {**setting, "value": value, "set": there, "default": _default(setting["path"])}
                if setting["path"] in (["name"], ["repo"], ["port"], ["worktree_root"]):
                    shown["used"] = used[setting["path"][0]]
                settings.append(shown)
            groups.append({**group, "settings": settings})
        return {"groups": groups, "mark": self.mark(), "file": str(self.path),
                "surfaces": list(used["surface_reviewers"]),
                "environments": [env["name"] for env in used["deploy"]["environments"]]}

    def save(self, changes: list[dict], mark: str) -> None:
        """Write changes, all or none. Each has a ``path``, and a ``value``, or none to go back to the default."""
        if mark != self.mark():
            raise FactoryError("Someone changed the settings since you opened them. Open them again, then change them.")
        given, about = copy.deepcopy(self.given()), None
        for change in changes:
            path = change.get("path") if isinstance(change, dict) else None
            if not isinstance(path, list) or tuple(path) not in PATHS:
                raise FactoryError(f"There is no setting {path!r}.")
            if path == [ABOUT]:
                about = str(change.get("value") or "").replace("\r\n", "\n")
                continue
            _put(given, path, change)
        self._try(given)
        if about is not None:
            Store.put(self.folder / ABOUT, about.rstrip() + "\n")
        if any(change["path"] != [ABOUT] for change in changes):
            Store.put(self.path, json.dumps(given, indent=2, ensure_ascii=False) + "\n")

    def _try(self, given: dict) -> None:
        """Refuse what the factory couldn't start with. A wrong type can trip a check before it's named."""
        try:
            json.dumps(given, allow_nan=False)
            self.load(copy.deepcopy(given))
        except FactoryError:
            raise
        except (TypeError, ValueError, KeyError, AttributeError) as error:
            raise FactoryError(f"These settings can't be used: {error}") from None


def _put(given: dict, path: list[str], change: dict) -> None:
    *parents, last = path
    if "value" in change:
        for key in parents:
            given = given.setdefault(key, {})
        given[last] = change["value"]
        return
    trail = [given]
    for key in parents:
        if not isinstance(trail[-1].get(key), dict):
            return
        trail.append(trail[-1][key])
    trail[-1].pop(last, None)
    # A section that holds nothing any more says nothing either.
    for index in range(len(parents) - 1, -1, -1):
        if not trail[index + 1]:
            trail[index].pop(parents[index])


def for_project(project: Project) -> Settings:
    """A project's settings, checked the way that a start checks them."""
    from .project import github_repo

    def load(given: dict) -> None:
        config = complete(given, repo=github_repo(project.root), folder=project.main.name)
        if not config["repo"]:
            raise FactoryError("The origin remote isn't on GitHub, so repo needs an owner/name.")
        hve.load(config, project.root)
        roles = {setting["key"].split(".")[0] for setting in Models(config, project.state / "models.json").settings()}
        missing = roles - set(load_briefs(project.folder))
        if missing:
            raise FactoryError(f"No brief for {', '.join(sorted(missing))}. Write factory/agents/<role>.md for each.")
    return Settings(project.folder, load)
