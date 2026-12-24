"""Configuration, the job state machine and its files."""

from __future__ import annotations

import copy
import fnmatch
import json
import os
import re
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path

# Stages where the factory itself is working, so the job holds a slot.
ACTIVE = ("intake", "spec", "build", "gate", "review", "approve", "merging")
FINISHED = ("done", "rejected")

TRANSITIONS = {
    "intake": {"spec", "build", "needs-info", "planned", "rejected"},
    "needs-info": {"intake", "spec", "deploy", "rejected"},
    "planned": {"intake", "spec", "build", "done", "deploy", "rejected"},
    "spec": {"intake", "build", "needs-info", "planned", "deploy", "rejected"},
    # From build on, a person can merge the PR on GitHub at any moment.
    "build": {"gate", "spec", "needs-info", "needs-human", "deploy", "rejected"},
    "gate": {"review", "build", "spec", "needs-info", "needs-human", "deploy", "rejected"},
    "review": {"approve", "build", "spec", "needs-info", "needs-human", "deploy", "rejected"},
    "approve": {"merging", "build", "needs-human", "deploy", "rejected"},
    "merging": {"deploy", "build", "spec", "needs-human", "rejected"},
    "needs-human": {"build", "merging", "deploy", "rejected"},
    "deploy": {"deploying", "done"},
    "deploying": {"verifying", "deploy", "deploy-failed", "done"},
    "verifying": {"deploying", "deploy", "deploy-failed", "done"},
    "deploy-failed": {"deploying", "done"},
    "done": set(),
    "rejected": set(),
}

RISKS = ("low", "medium", "high")
WRITERS = ("builder", "tester")  # the agents that change files, in the sandbox when that's on
PROOF = ("built", "tested", "reviewed")  # what a criterion can need before a merge
PROFILES = ("express", "standard", "thorough", "critical")  # how deep a job is worked on, least first

# Fields that came later, so jobs saved before them still load.
# kind: "change", or "breakdown" for a document that becomes other jobs. spec: the file it came from.
# part: names the piece of that file. needs: the jobs that have to merge first. touches: where in the repository it
# will change something, or nothing when nobody said. parts: what a breakdown
# proposes. steps: what the Spec stop has finished. follow_ups: what the operator added while it ran, and
# which agent has taken each. landed: the factory merged it, not a person. notices: what the operator should
# know about it, by topic. left_out: what intake cut from the issue, and left_issue the issue that keeps it.
# suggestions: what the approver would do next, each with its issue once someone wants it. evidence: the PR has
# the comment that says how it was checked. hve: each HVE Core that its agents worked by, oldest first.
# resume: the error that the job goes on from, the agents it matters to, and how many runs there were by then.
# more_credits and more_minutes: what a person allowed beyond the job limits, and at_limit: it stopped at one, "time"
# or credits. worked: the seconds that checks and setup took, beside the agents'. hold: the session that
# waits for credits, when today's are used up. notified: what the operator was told about its state now.
# talk: the comments on the PR. requests counts Copilot's reviews and rounds the rounds for comments, both since a
# person last asked for a round. reviewed is the commit that Copilot saw last, asked what the builder has to answer,
# answers what it said, and old what was answered before. open_comments: how many wait while a person decides.
# blocked_by: the open issues that GitHub says come first, and anyway: a person had it built regardless.
# profile: how deep it's worked on, or none when the project doesn't use profiles, profile_why the reason, and
# asked_profile what a person wants at least. plan: names the plan that waits for a person, and plan_approved the one
# that got a yes. replan: why the plan is written again. idle_round: a round in which the builder may commit nothing.
# conditions: what the person who added it wants to be asked about, in their words. max_credits and max_minutes: their
# own limits, when stricter than the project's. plan_only: it stops at its plan until someone has it built.
# planned_on: the commit that the plan was written for.
# lessons: which ones each agent got. learned: whether it was looked back at, or none for a job from before that.
# machine: where its agents and checks run, or none until it starts. remote: what runs on a worker now, by step.
# failures: why each round failed, and where the job went. failing: names how the checks failed last. replans: how
# often a failure led to a new plan since a person last asked for a round. tries: how often it tried again by itself.
ADDED = {"kind": "change", "spec": None, "part": None, "needs": [], "touches": [], "parts": [], "steps": {},
         "follow_ups": [], "landed": False, "notices": {}, "left_out": "", "left_issue": None,
         "suggestions": [], "evidence": False, "hve": [], "resume": None, "more_credits": 0,
         "at_limit": False, "hold": None, "notified": None,
         "talk": {"requests": 0, "rounds": 0, "reviewed": None, "asked": [], "answers": {}, "old": []},
         "open_comments": 0, "blocked_by": [], "anyway": False, "profile": None, "profile_why": "",
         "asked_profile": None, "plan": None, "plan_approved": None, "replan": None, "idle_round": 0,
         "more_minutes": 0, "worked": 0, "failures": [], "failing": "", "replans": 0, "tries": None,
         "conditions": [], "max_credits": 0, "max_minutes": 0, "plan_only": False, "planned_on": None,
         "conditions_broken": False, "lessons": {}, "learned": None, "machine": "here", "remote": {}}

# Whoever changes these changes what the factory or its agents may do, so a person always merges them.
# Lowercase, and compared that way: on Windows, agents.md is read as AGENTS.md.
ALWAYS_GUARDED = ("factory/*", ".github/*", ".claude/*", ".agents/*", "*agents.md", "*claude.md", "*gemini.md",
                  "review.md", "*/review.md")


class FactoryError(Exception):
    """Something the operator should read: a refused action or a failed step."""

    credits: float | None = None  # what an agent's session had used when its run failed, if Copilot said so


# Copilot takes no lower cap, so an agent can't start with less than this.
LEAST_CREDITS = 30


class LimitReached(FactoryError):
    """No agent may start: this job is at a limit, or ``session`` waits for tomorrow's credits."""

    def __init__(self, message: str, session: str | None = None, need: int = 0, time: bool = False):
        super().__init__(message)
        self.session, self.need, self.time = session, need or LEAST_CREDITS, time


class Passing(FactoryError):
    """A connection or a service failed. The same step may well work a little later."""


class Stopped(FactoryError):
    """The operator stopped the job."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def agent_cap(config: dict, role: str) -> int:
    limits = config["agent_max_credits"]
    return limits.get(role, limits["default"])


def costs(runs: list[dict], going_on: str | None = None) -> list[float]:
    """What each agent run counts toward the limits.

    A run that still goes, or whose cost Copilot never said, counts as all it was allowed. A later run in the same
    session covers it, because Copilot counts and caps whole sessions. ``going_on`` is a session about to have one.
    """
    counted, covered = [], {going_on}
    for run in reversed(runs):
        session = run.get("session")
        if run.get("outcome", "ok") is None or run.get("cost_unknown"):
            counted.append(0 if session in covered else run.get("cap", 0))
        else:
            counted.append(run["credits"])
        covered.add(session)
    return counted[::-1]


def ran_on(run: dict, day: date) -> bool:
    """Whether a run ended on this day here, or still goes. Runs from before 0.2.3 don't say."""
    if run.get("outcome", "ok") is None:
        return True
    return bool(run.get("ended")) and datetime.fromisoformat(run["ended"]).astimezone().date() == day


def matches(path: str, patterns) -> bool:
    """fnmatch, where ``*`` also crosses folders. Case-sensitive on every OS."""
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def overlap(ours, theirs) -> list[str]:
    """Which of our paths or patterns could mean the same files as theirs. Only the part before a ``*`` is certain."""
    starts = [pattern.split("*")[0] for pattern in theirs]
    return [pattern for pattern in ours if any(
        start.startswith(fixed) or fixed.startswith(start) for fixed in [pattern.split("*")[0]] for start in starts)]


def slugify(title: str) -> str:
    words = re.findall(r"[a-z0-9]+", title.lower())
    return "-".join(words[:5])[:40].strip("-") or "job"


def human_reasons(config: dict, job: dict, files: list[str], changed_lines: int) -> list[str]:
    """Why a person has to merge this job. Empty means the factory may merge it.

    These are rules, not opinions: an approver's APPROVE can't override them.
    """
    rules = config["human_required"]
    reasons = [] if config["merge"]["auto"] else ["You approve every merge in this project."]
    if job.get("risk") in rules["risks"]:
        reasons.append(f"Intake rated it {job['risk']} risk.")
    for surface in job.get("surfaces", []):
        if surface in rules["surfaces"]:
            reasons.append(f"It touches the {surface} surface.")
    # A decision steers every later agent.
    always = [*ALWAYS_GUARDED, f"{config['decisions']['folder'].lower()}/*"]
    skills = config["hve"]["folder"]
    if skills and not Path(skills).expanduser().is_absolute():
        # Reviewers follow what's in there. The folder itself can change too, when it's a submodule.
        always += [Path(skills).as_posix().lower(), (Path(skills) / "*").as_posix().lower()]
    guarded = [path for path in files if matches(path.lower(), always) or matches(path, rules["paths"])]
    if guarded:
        shown = ", ".join(guarded[:5]) + (f" and {len(guarded) - 5} more" if len(guarded) > 5 else "")
        reasons.append(f"It changes guarded files: {shown}.")
    if changed_lines > rules["max_changed_lines"]:
        reasons.append(f"It changes {changed_lines} lines, over the {rules['max_changed_lines']} limit.")
    return reasons


SECOND_OPINION = "rubber-duck"


def route(config: dict, surfaces: list[str], risk: str) -> list[str]:
    """The reviewers a job gets: code always, others by surface, and a second opinion by risk."""
    return ["code", *(name for surface in surfaces for name in config["surface_reviewers"][surface]),
            *([SECOND_OPINION] if risk in config["second_opinion"]["risks"] else [])]


class Models:
    """Which model runs each stage.

    The settings hold the shared defaults: one model per stage, or one per risk level. The dashboard's
    choices are kept beside the jobs, on this machine only, and hold just what differs. A setting's key
    is the stage, plus the risk level when it has one: ``builder``, ``reviewer-code.high``.
    """

    def __init__(self, config: dict, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        deep = config["execution"]["profile"] != "off"
        # A failure can need facts, also where no job starts with research.
        planners = config["hve"]["rpi"] or deep
        recovers = config["recovery"]["on"]
        # These run before intake has rated the risk, so they can't have a model for each.
        unrated = ["intake", "breakdown"]
        roles = [*unrated, *(["challenger"] if deep else []), *(["researcher"] if planners or recovers else []),
                 "spec", *(["critic"] if planners else []), *(["tester"] if config["acceptance_tests"]["run"] else []),
                 "builder", *(["diagnoser"] if recovers else []),
                 *(f"reviewer-{name}" for name in route(config, list(config["surface_reviewers"]),
                                                        next(iter(config["second_opinion"]["risks"]), ""))),
                 *(["refiner"] if deep else []), "approver",
                 *(["retrospective"] if config["knowledge"]["propose"] else [])]
        self.defaults: dict[str, str] = {}
        for role in roles:
            value = config["models"].get(role)
            if isinstance(value, dict) and role not in unrated and set(value) == set(RISKS):
                self.defaults.update({f"{role}.{risk}": value[risk] for risk in RISKS})
            elif isinstance(value, str):
                self.defaults[role] = value
            else:
                kinds = "a model" if role in unrated else f"a model, or one for each of {', '.join(RISKS)}"
                raise FactoryError(f"factory/config.json: models.{role} needs {kinds}.")
        for key, model in self.defaults.items():
            self._check(key, model)
        self._chosen = self._load()

    def _load(self) -> dict[str, str]:
        if not self.path.is_file():
            return {}
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            # config.json may have changed shape since; a choice for a setting that's gone means nothing.
            chosen = {key: model for key, model in saved.items() if key in self.defaults}
            for key, model in chosen.items():
                self._check(key, model)
        except (ValueError, AttributeError, FactoryError) as error:
            raise FactoryError(f"{self.path} isn't valid: {error}. Fix it or delete it.") from error
        return chosen

    @staticmethod
    def _check(key: str, model) -> None:
        # The name becomes a command-line argument, so it must never look like an option.
        if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][\w./:-]*", model):
            raise FactoryError(f"{key}: {model!r} isn't a model name")

    def _usual(self, key: str, chosen: dict[str, str]) -> str:
        """The model without a choice of its own. The breakdown goes along with intake, as in the settings."""
        if key == "breakdown" and self.defaults[key] == self.defaults["intake"]:
            return chosen.get("intake", self.defaults[key])
        return self.defaults[key]

    def pick(self, role: str, risk: str | None) -> str:
        key = role if role in self.defaults else f"{role}.{risk}"
        with self._lock:
            return self._chosen.get(key, self._usual(key, self._chosen))

    def settings(self) -> list[dict]:
        with self._lock:
            return [{"key": key, "model": self._chosen.get(key, self._usual(key, self._chosen)), "default": default}
                    for key, default in self.defaults.items()]

    def save(self, chosen: dict[str, str], available: set[str]) -> None:
        """Replace the choices. ``available`` is empty when Copilot couldn't say what it offers."""
        current = {setting["key"]: setting["model"] for setting in self.settings()}
        for key, model in chosen.items():
            if key not in self.defaults:
                raise FactoryError(f"There is no model setting called {key}.")
            self._check(key, model)
            if available and model not in available and model not in (current[key], self.defaults[key]):
                raise FactoryError(f"Copilot doesn't offer {model} to this account.")
        with self._lock:
            differs = {key: model for key, model in chosen.items() if model != self._usual(key, chosen)}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_name(self.path.name + ".tmp")
            temp.write_text(json.dumps(differs, indent=2) + "\n", encoding="utf-8", newline="\n")
            _replace(temp, self.path)
            self._chosen = differs


class Store:
    """Jobs on disk. Every change of stage goes through :meth:`advance`."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def folder(self, job_id: str) -> Path:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", job_id):
            raise FactoryError(f"Not a job id: {job_id!r}")
        return self.root / job_id

    def jobs(self) -> list[dict]:
        with self._lock:
            found = [self._read(path.parent.name) for path in self.root.glob("*/job.json")]
        return sorted(found, key=lambda job: (job["created"], job["issue"]))

    def get(self, job_id: str) -> dict:
        with self._lock:
            if not (self.folder(job_id) / "job.json").is_file():
                raise FactoryError(f"No job {job_id}")
            return self._read(job_id)

    def _read(self, job_id: str) -> dict:
        saved = json.loads((self.folder(job_id) / "job.json").read_text(encoding="utf-8"))
        after = saved.pop("after", None)  # before 0.3.2, a job could wait for one other at most
        return {**copy.deepcopy(ADDED), **({"needs": [after]} if after else {}), **saved}

    def _write(self, job: dict) -> None:
        job["updated"] = now()
        self.write(job["id"], "job.json", json.dumps(job, indent=2))

    def create(self, issue: dict, deploy: str, worktree_root: Path, **fields) -> dict:
        with self._lock:
            for job in self.jobs():
                if job["issue"] == issue["number"] and job["stage"] not in FINISHED:
                    raise FactoryError(f"Issue #{issue['number']} already has a job: {job['id']}")
            base = f"{issue['number']:03d}-{slugify(issue['title'])}"
            job_id, attempt = base, 1
            while self.folder(job_id).exists():
                attempt += 1
                job_id = f"{base}-{attempt}"
            self.folder(job_id).mkdir()
            stamp = now()
            job = {
                "id": job_id, "issue": issue["number"], "title": issue["title"], "url": issue["url"],
                "stage": "intake", "round": 0, "last_round": 0, "risk": None, "surfaces": [],
                "reviewers": [], "reviews": {}, "gates": {}, "branch": f"factory/{job_id}",
                "worktree": str(Path(worktree_root) / job_id), "pr": None, "pr_url": None, "head": None,
                "waiting": None, "error": None, "approved": None, "tested_head": None, "checks_run": 0, "changed": [],
                "asked_at": None, "feedback": 0,
                "build_reason": "", "builder_session": None, "agents": [],
                "deploy": {"choice": deploy, "merge_commit": None, "files": [], "results": {}},
                "history": [{"stage": "intake", "at": stamp, "note": ""}],
                "created": stamp, "updated": stamp, **copy.deepcopy(ADDED), "notified": [], "learned": False,
                "machine": None, **fields,
            }
            self._write(job)
            return job

    def update(self, job_id: str, change) -> dict:
        """Apply ``change`` (a dict, or a function of the job) and save."""
        with self._lock:
            job = self.get(job_id)
            if callable(change):
                change(job)
            else:
                job.update(change)
            self._write(job)
            return job

    def advance(self, job_id: str, stage: str, note: str = "", reasons: list[str] | None = None, **fields) -> dict:
        with self._lock:
            job = self.get(job_id)
            if stage not in TRANSITIONS[job["stage"]]:
                raise FactoryError(f"{job_id} can't go from {job['stage']} to {stage}.")
            job["waiting"] = None
            job["error"] = None
            job["resume"] = None
            job.update({"at_limit": False, "hold": None, "open_comments": 0, **fields})
            job["stage"] = stage
            step = {"stage": stage, "at": now(), "note": note}
            job["history"].append({**step, "reasons": reasons} if reasons else step)
            self._write(job)
            return job

    def write(self, job_id: str, name: str, text: str) -> Path:
        path = self.folder(job_id) / name
        with self._lock:
            self.put(path, text)
        return path

    @staticmethod
    def put(path: Path, text: str) -> None:
        """Write a file as a whole, so nobody reads half of it."""
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(text, encoding="utf-8", newline="\n")
        _replace(temp, path)

    def files(self, job_id: str) -> list[dict]:
        folder = self.folder(job_id)
        # skills/, decisions/ and repos/ hold what an agent was told to read, not what the job wrote.
        found = [p for p in folder.rglob("*") if p.is_file() and p.suffix in (".md", ".log", ".png")
                 and p.relative_to(folder).parts[0] not in ("skills", "decisions", "repos")]
        found.sort(key=lambda p: p.stat().st_mtime)
        return [{"name": p.relative_to(folder).as_posix(), "size": p.stat().st_size} for p in found]

    def read_file(self, job_id: str, name: str) -> str:
        return self._known(job_id, name, name.endswith(".png")).read_text(encoding="utf-8", errors="replace")

    def read_picture(self, job_id: str, name: str) -> bytes:
        return self._known(job_id, name, not name.endswith(".png")).read_bytes()

    def _known(self, job_id: str, name: str, wrong_kind: bool) -> Path:
        """A file that a job lists, so a name can't lead out of its folder."""
        if wrong_kind or name not in {entry["name"] for entry in self.files(job_id)}:
            raise FactoryError(f"{job_id} has no file {name}")
        return self.folder(job_id) / name


def _replace(source: Path, target: Path) -> None:
    # Windows refuses to replace a file another process has open for a moment.
    for attempt in range(20):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)


class InstanceLock:
    """One factory per state folder; two would run the same job twice."""

    def __init__(self, root: Path):
        self.path = Path(root) / ".lock"
        self._file = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file = open(self.path, "a+")
        self._file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._file.close()
            self._file = None
            raise FactoryError("Another factory is already running from this folder.") from None

    def release(self) -> None:
        if self._file:
            self._file.close()
            self._file = None
