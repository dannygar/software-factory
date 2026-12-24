"""Where work runs: this machine, or a worker that is reached over SSH.

A machine has four calls: ``start`` a run, ``look`` at it, ``stop`` it and ``collect`` its result. A run is described
without paths, so each machine adds its own. The job's checkout on this machine stays the one that counts: a run gets a
commit and gives back a commit, with whatever wasn't committed. Git, GitHub, merging and deploying stay here.

A worker has the same factory installed. ``factory worker`` answers one request there, and leaves a process of its own
behind for each run, which goes on when the connection drops.
"""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import io
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

from . import __version__
from .core import ACTIVE, FactoryError, InstanceLock, Passing, Stopped, Store, now
from .tools import NO_WINDOW, AgentRun, Agents, Checks, Git, Processes, TookTooLong, copilot_command, list_models

HERE = "here"
SSH = ["ssh"]
OPTIONS = ("-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=10", "-o",
           "ServerAliveCountMax=3")
COMMAND = 'PATH="$HOME/.local/bin:$PATH" factory worker'
MARK = b"factory-worker "  # before a reply, because a login script may print something first
LONG = 25  # seconds that a worker waits for news before it answers
SILENT = 600  # seconds without an answer after which a worker gets no new work
AGAIN = 10  # seconds between two tries to reach a worker
LARGEST = 200_000_000  # bytes that one run may bring back
ERRORS = {kind.__name__: kind for kind in (FactoryError, Passing, Stopped, TookTooLong)}
# What an agent or a check has to know of the settings. The rest, such as how to deploy, stays here.
SETTINGS = ("base_branch", "setup", "checks", "acceptance_tests", "sandbox", "preview", "blocked_commands",
            "hidden_env", "visible_env", "agent_timeout_minutes", "agent_max_credits")
SIGN_INS = {".config/gh/hosts.yml": "GitHub CLI", ".git-credentials": "git", ".azure/msal_token_cache.json": "Azure",
            ".azure/msal_token_cache.bin": "Azure", ".azure/accessTokens.json": "Azure", ".aws/credentials": "AWS",
            ".aws/sso/cache": "AWS", ".config/gcloud/credentials.db": "Google Cloud", ".kube/config": "Kubernetes",
            ".azd/auth": "Azure Developer CLI"}


class Unreachable(Passing):
    """A worker doesn't answer. What it runs may still go on."""


class Woken(FactoryError):
    """Something else came up while a worker was asked."""


class Left(Stopped):
    """This factory ends, and the run goes on where it is."""


def perform(run: dict, tools, folder: Path, checkout: Path):
    """Do what a run describes, with this machine's tools and paths."""
    kind, what, job = run["kind"], dict(run["with"]), run["job"]
    log = folder / what.pop("log")
    if kind == "agent":
        prompt, pictures = folder / what.pop("prompt"), tuple(folder / name for name in what.pop("pictures"))
        return tools.agents.run(job_id=job, prompt_file=prompt, extra_dir=folder, cwd=checkout, log=log,
                                pictures=pictures, **what)
    if kind == "setup":
        return tools.checks.setup(job_id=job, worktree=checkout, log=log)
    if kind == "checks":
        return tools.checks.run(job_id=job, worktree=checkout, log=log, **what)
    if kind == "tests":
        return [tools.checks.test(job_id=job, worktree=checkout, name=name, log=log) for name in what["names"]]
    return tools.preview.take(job_id=job, worktree=checkout, folder=folder / what["folder"], log=log)


class Here:
    """This machine. A run ends with the factory, so nothing is left to pick up after a restart."""

    lasts = False
    trouble, silent = "", None

    def __init__(self, tools, slots, name: str = HERE):
        self.tools, self.name, self._slots = tools, name, slots
        self._runs: dict[str, tuple[threading.Thread, dict]] = {}

    @property
    def slots(self) -> int:
        return self._slots()

    def start(self, run: dict, checkout: Path, folder: Path) -> None:
        found: dict = {}

        def work():
            try:
                found["value"] = perform(run, self.tools, folder, checkout)
            except BaseException as error:  # noqa: BLE001 - whoever collects it gets it
                found["error"] = error
        thread = threading.Thread(target=work, name=run["id"], daemon=True)
        self._runs[run["id"]] = thread, found
        thread.start()

    def look(self, run: dict, wait: float = 0) -> str:
        thread, _ = self._runs[run["id"]]
        thread.join(wait)
        return "running" if thread.is_alive() else "done"

    def stop(self, run: dict) -> None:
        self.tools.processes.stop(run["job"])

    def collect(self, run: dict, checkout: Path, folder: Path):
        _, found = self._runs.pop(run["id"])
        if "error" in found:
            raise found["error"]
        return found["value"]


# ---- What travels ---------------------------------------------------------------------------------------------------


def pack(folder: Path, names) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name in names:
            with contextlib.suppress(FileNotFoundError):  # a log that is being replaced
                bundle.writestr(name, (folder / name).read_bytes())
    return data.getvalue()


def unpack(data: bytes, folder: Path, allowed=("*",)) -> None:
    """Write files that another machine sent, and only where they may be."""
    try:
        bundle = zipfile.ZipFile(io.BytesIO(data))
        entries = bundle.infolist()
    except zipfile.BadZipFile:
        raise FactoryError("What the other machine sent isn't complete.") from None
    if sum(entry.file_size for entry in entries) > LARGEST:
        raise FactoryError("The other machine sent more than a run may bring back.")
    for entry in entries:
        if entry.is_dir():
            continue  # each file brings its own folders
        name = entry.filename
        parts = PurePosixPath(name).parts
        if (not parts or name.startswith("/") or ".." in parts or re.search(r'[\\:\x00-\x1f]', name)
                or not any(fnmatch.fnmatchcase(name, pattern) for pattern in allowed)):
            raise FactoryError(f"The other machine sent a file that it may not write: {name!r}.")
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(bundle.read(entry))


def needed(folder: Path, prompt: str) -> list[str]:
    """The files of a job that its agents read. Its own state, old prompts and agents' logs stay here."""
    found = [path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()]
    return [name for name in found if name == prompt or not (
        name.split("/")[0] in ("logs", "prompts") or name == "job.json" or name.endswith(".tmp"))]


def home_paths(text: str, places: dict[str, str]) -> str:
    """A prompt with another machine's folders in place of the ones it was written with."""
    for old, new in sorted(places.items(), key=lambda pair: -len(pair[0])):
        for spelled in dict.fromkeys((old, old.replace("\\", "/"))):
            text = re.sub(re.escape(spelled) + r"([\\/][^\s`\"')\]]*)?",
                          lambda found: new + (found[1] or "").replace("\\", "/"), text)
    return text


# ---- On this side of the connection ---------------------------------------------------------------------------------


class Worker:
    """A machine that is reached over SSH. Its runs go on without us."""

    lasts = True

    def __init__(self, given: dict, config: dict, git: Git, state: Path):
        self.name, self.host, self.root, self.slots = (given[key] for key in ("name", "ssh", "root", "slots"))
        self.config, self.git = {key: config[key] for key in SETTINGS}, git
        # Two factories for one repository can have the same job names, and mustn't share them.
        mark = hashlib.sha256(f"{socket.gethostname()} {Path(state).resolve()}".encode()).hexdigest()[:8]
        self.project = f"{re.sub(r'[^A-Za-z0-9]+', '-', config['repo']).strip('-').lower()}-{mark}"
        self.trouble = "Nobody has reached it yet."
        self.silent: float | None = None  # since when it hasn't answered
        self.signs: dict[str, float] = {}

    def ask(self, verb: str, body: bytes = b"", *, wait: float = 60, until=None, **header) -> tuple[dict, bytes]:
        """One request. ``until`` ends the wait early, for example when the job is stopped."""
        header = {"verb": verb, "version": __version__, "root": self.root, "project": self.project, **header}
        with tempfile.TemporaryDirectory(prefix="software-factory-", ignore_cleanup_errors=True) as temp:
            ways = [Path(temp) / name for name in ("in", "out", "err")]
            ways[0].write_bytes(json.dumps(header).encode() + b"\n" + body)
            with open(ways[0], "rb") as given, open(ways[1], "wb") as out, open(ways[2], "wb") as err:
                try:
                    child = subprocess.Popen([*SSH, *OPTIONS, self.host, COMMAND], stdin=given, stdout=out, stderr=err,
                                             creationflags=NO_WINDOW)
                except OSError as error:
                    raise FactoryError(f"Could not start {SSH[0]}: {error}") from error
                end = time.monotonic() + wait
                while child.poll() is None:
                    woken = until and until()
                    if woken or time.monotonic() > end:
                        child.kill()
                        child.wait()
                        if woken:
                            raise Woken("Something else came up.")
                        break
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        child.wait(0.3)
            reply, said = ways[1].read_bytes(), ways[2].read_text(encoding="utf-8", errors="replace").strip()[-400:]
        start = reply.find(MARK)
        if start < 0:
            if child.returncode in (0, 126, 127):
                raise FactoryError(f"{self.name} has no factory that answers. Install the same version there: "
                                   f"{said or 'it said nothing'}")
            raise Unreachable(f"{self.name} can't be reached. {said}".strip())
        line, _, rest = reply[start + len(MARK):].partition(b"\n")
        try:
            answer = json.loads(line)
        except ValueError:
            raise Unreachable(f"{self.name} stopped in the middle of an answer.") from None
        if answer.get("error"):
            raise ERRORS.get(answer.get("kind"), FactoryError)(f"{self.name}: {answer['error']}")
        return answer, rest

    def hello(self, deep: bool = False) -> dict:
        """See whether it answers and can take work. What is wrong with it is kept in ``trouble``."""
        found, _ = self.ask("hello", deep=deep)
        wrong = []
        if found["version"] != __version__:
            wrong.append(f"it has factory {found['version']}, and this is {__version__}. Install the same one there")
        if found["system"] != "Linux":
            wrong.append(f"it runs {found['system']}, and a worker has to run Linux")
        if not found["copilot"]:
            wrong.append("it has no Copilot CLI on its PATH")
        if found["signed_in"]:
            wrong.append(f"it is signed in to {', '.join(found['signed_in'])}, and may only be to Copilot")
        if deep and found.get("models_error"):
            wrong.append(f"Copilot doesn't work there: {found['models_error']}")
        self.trouble, self.silent = "; ".join(wrong), None
        return found

    def _carry(self, *args) -> str:
        """Move commits. Git uses the same SSH."""
        command = " ".join(f'"{part}"' for part in [*(part.replace("\\", "/") for part in SSH), *OPTIONS[1:]])
        try:
            return self.git("-c", f"core.sshCommand={command}", "-c", "transfer.fsckObjects=true", *args)
        except FactoryError:
            self.hello()  # it says so when the connection is what failed
            raise

    @property
    def _store(self) -> str:
        return f"{self.host}:{self.root}/{self.project}/main/.git"

    def start(self, run: dict, checkout: Path, folder: Path) -> None:
        """Send everything that a run needs, and start it. Doing it twice starts it once."""
        self.hello()
        if self.trouble:
            raise FactoryError(f"{self.name} can't take work: {self.trouble}.")
        head, state = self.git.state(checkout)
        run.update(commit=head, state=state, place=Path(checkout).name,
                   branch=self.git("branch", "--show-current", cwd=checkout))
        self._carry("push", "--quiet", "--force", self._store, f"{state}:refs/factory/in/{run['id']}",
                    f"{self.git.upstream}:refs/remotes/{self.git.upstream}")
        prompt = run["with"].get("prompt", "")
        self.ask("start", pack(folder, needed(folder, prompt)), wait=600, run=run, config=self.config,
                 author=[self.git("config", key, check=False) for key in ("user.name", "user.email")],
                 written_for={"folder": str(folder), "checkout": str(checkout)})

    def look(self, run: dict, wait: float = 0, until=None) -> str:
        """``running``, ``done``, ``lost`` when it ended without a result, or ``unknown`` when it never started."""
        found, _ = self.ask("look", wait=wait + 60, until=until, job=run["job"], id=run["id"], seconds=wait)
        self.silent = None
        if found.get("quiet") is not None:
            self.signs[run["id"]] = time.time() - float(found["quiet"])
        return found["state"]

    def stop(self, run: dict) -> None:
        self.ask("stop", job=run["job"], id=run["id"])

    def outcome(self, run: dict) -> tuple[dict, bytes]:
        return self.ask("collect", wait=600, job=run["job"], id=run["id"])

    def collect(self, run: dict, checkout: Path, folder: Path):
        """Bring a run's files and commits home, also when it failed. Everything it says is data."""
        found, files = self.outcome(run)
        unpack(files, folder, run["brings"])
        if run["changes"]:
            self._bring(run, found, Path(checkout))
        self.signs.pop(run["id"], None)
        if "failed" in found:
            error = ERRORS.get(found.get("kind"), FactoryError)(str(found["failed"]))
            error.credits = _number(found.get("credits"))
            raise error
        return _value(run, found.get("value"))

    def _bring(self, run: dict, found: dict, checkout: Path) -> None:
        head, state = str(found.get("head")), str(found.get("state"))
        if (head, state) == (run["commit"], run["state"]):
            return
        ref = f"refs/factory/from/{run['id']}"
        self._carry("fetch", "--quiet", "--no-tags", self._store, f"+refs/factory/out/{run['id']}:{ref}")
        try:
            if self.git("rev-parse", ref) != state or state != head and self.git("rev-parse", f"{ref}^") != head:
                raise FactoryError(f"{self.name} sent other commits than it said.")
            if not self.git.contains(run["commit"], head):
                raise FactoryError(f"What {self.name} sent isn't based on the commit that it was given.")
            if run["changes"] == "files" and head != run["commit"]:
                raise FactoryError(f"{self.name} committed something in a run that may not.")
            self.git.take_state(checkout, head, state)
        finally:
            self.git("update-ref", "-d", ref, check=False)

    def drop(self, job_id: str) -> None:
        self.ask("drop", wait=120, job=job_id)

    def probe(self, upstream: str) -> list[tuple[str, str]]:
        """Prove that the builder's sandbox holds there. It takes a small agent."""
        self.hello()
        self._carry("push", "--quiet", "--force", self._store, f"{upstream}:refs/remotes/{self.git.upstream}")
        author = [self.git("config", key, check=False) for key in ("user.name", "user.email")]
        found, _ = self.ask("probe", wait=900, config=self.config, author=author)
        return [(str(name), str(trouble)) for name, trouble in found["points"]]


def _number(value) -> float | None:
    return float(value) if type(value) in (int, float) and 0 <= value < 1e6 else None


def _value(run: dict, value):
    """A result in the shape that this side works with, whatever arrived."""
    kind = run["kind"]
    try:
        if kind == "agent":
            return AgentRun(str(value["text"]), _number(value["credits"]), run["with"]["session"])
        if kind in ("checks", "tests"):
            return [{"name": str(one["name"]), "ok": one["ok"] is True, "seconds": int(one["seconds"]),
                     "tail": str(one["tail"])} for one in value]
        return [str(line) for line in value] if kind == "preview" else None
    except (KeyError, TypeError, ValueError):
        raise FactoryError("The worker sent a result that nobody can read.") from None


class Crew:
    """The machines, which job is on which, and what is left to do where nobody answered."""

    def __init__(self, engine, workers=()):
        self.engine = engine
        self.here = Here(engine, lambda: engine.config["concurrency"])
        self.machines = {machine.name: machine for machine in (self.here, *workers)}
        self.path = engine.store.root / "workers.json"
        self._lock = threading.RLock()
        self._tidying = threading.Lock()

    # Which machine

    def _room(self) -> tuple[dict[str, int], int]:
        """The free slots of each machine that takes work, and how many running jobs have no machine yet."""
        engine = self.engine
        free = {name: machine.slots for name, machine in self.machines.items()
                if not machine.trouble and not (machine.silent and time.time() - machine.silent > SILENT)}
        busy = [job["machine"] for job in engine.store.jobs() if job["stage"] in ACTIVE and engine.live(job["id"])]
        for name in busy:
            if name in free:
                free[name] -= 1
        return free, sum(name not in self.machines for name in busy)

    def free_slots(self) -> int:
        free, unplaced = self._room()
        return sum(max(0, slots) for slots in free.values()) - unplaced

    def can_take(self, job: dict) -> bool:
        """Whether a job can run now. One that has begun stays on its machine, because its sessions are there."""
        if job["machine"] in self.machines:
            return self._room()[0].get(job["machine"], 0) > 0 or bool(job["remote"])
        return self.free_slots() > 0

    def settle(self, job_id: str) -> None:
        """Give a job its machine, the one with the most room."""
        with self._lock:
            job = self.engine.store.get(job_id)
            if job["machine"] in self.machines:
                return
            free, _ = self._room()
            name = max(free, key=lambda name: free[name], default=HERE)
            self.engine.store.update(job_id, {"machine": name})

    def of(self, job: dict):
        return self.machines.get(job["machine"], self.here)

    # A run

    def waiting(self, job_id: str, key: str, checkout: Path) -> dict | None:
        """A run that this step left on a worker before the factory ended. One that no longer fits is given up."""
        job = self.engine.store.get(job_id)
        left = job["remote"].get(key)
        if not left:
            return None
        if left["machine"] == job["machine"] and self.engine.git.state(checkout) == (left["commit"], left["state"]):
            return left
        self.give_up(job_id, key)
        return None

    def do(self, job_id: str, kind: str, checkout: Path, *, log: Path, key: str = "", changes: str = "files",
           brings=(), **what):
        """Have the job's machine do something, and wait for it. ``changes``: what may come back in the checkout.

        That's ``commits``, ``files`` or nothing.
        """
        engine, store = self.engine, self.engine.store
        job, folder = store.get(job_id), store.folder(job_id)
        machine, name = self.of(job), log.relative_to(folder).as_posix()
        if not machine.lasts:
            return self._do_here(machine, {"id": uuid.uuid4().hex, "job": job_id, "kind": kind,
                                           "with": {"log": name, **what}}, checkout, folder)
        key = key or f"{len(job['history'])} {kind} {name}"
        run = self.waiting(job_id, key, checkout)
        if not run:
            head, state = engine.git.state(checkout)
            run = {"id": uuid.uuid4().hex, "job": job_id, "machine": machine.name, "kind": kind, "commit": head,
                   "state": state, "session": what.get("session"), "changes": changes, "started": now(),
                   "ready": engine.git.setup_marker(checkout).is_file(),
                   "brings": [name, *([f"{name.removesuffix('.log')}.usage.json"] if kind == "agent" else []), *brings],
                   "with": {"log": name, **what}}
            # Saved first: whatever happens to this factory, the run can be found again.
            store.update(job_id, lambda saved: saved["remote"].update({key: run}))
        stopping, sent = False, None

        def interrupted() -> bool:
            return engine.closing or not stopping and engine.processes.stopping(job_id)
        while True:
            try:
                if engine.closing:
                    raise Left("The factory ended. The run goes on, and is picked up when it starts again.")
                if engine.processes.stopping(job_id) and not stopping:
                    machine.stop(run)
                    stopping = True
                state = machine.look(run, 0 if sent is None else LONG, interrupted)
                if state == "unknown" and stopping:
                    raise Stopped("Stopped by you.")
                if state == "unknown":
                    if sent:
                        raise FactoryError(f"{machine.name} lost everything about this run.")
                    machine.start(run, checkout, folder)
                    sent = True
                elif state == "lost":
                    raise Passing(f"{machine.name} ended this before it was done. It may have restarted.")
                elif state == "done":
                    value = machine.collect(run, checkout, folder)
                    self._over(job_id, key)
                    self._heard(job_id, machine)
                    return value
                else:
                    sent = True
                self._heard(job_id, machine)
            except (Woken, Left) as error:
                if isinstance(error, Left):
                    raise
            except Unreachable as error:
                if engine.processes.stopping(job_id) and not engine.closing:
                    self.give_up(job_id, key)
                    self._heard(job_id, machine)
                    raise Stopped(f"Stopped by you. {machine.name} can't be reached, so what it runs may go on there "
                                  "until it can.") from None
                if engine.closing:
                    continue
                machine.silent = machine.silent or time.time()
                engine._notice(job_id, "worker", f"{error} Its run may still go on there. This job waits for it, or "
                                                 "you can move it to another machine.")
                end = time.monotonic() + AGAIN
                while time.monotonic() < end and not interrupted():
                    time.sleep(0.2)
            except FactoryError:
                self._over(job_id, key)
                raise

    @staticmethod
    def _do_here(machine: Here, run: dict, checkout: Path, folder: Path):
        machine.start(run, checkout, folder)
        while machine.look(run, 60) == "running":
            pass
        return machine.collect(run, checkout, folder)

    def _heard(self, job_id: str, machine) -> None:
        machine.silent = None
        if "worker" in self.engine.store.get(job_id)["notices"]:
            self.engine._notice(job_id, "worker", "")

    def _over(self, job_id: str, key: str) -> None:
        self.engine.store.update(job_id, lambda saved: saved["remote"].pop(key, None))

    # What nobody waits for any more

    def _books(self, change=None) -> dict:
        with self._lock:
            books = json.loads(self.path.read_text(encoding="utf-8")) if self.path.is_file() else {
                "left": [], "drop": []}
            if change:
                change(books)
                Store.put(self.path, json.dumps(books, indent=2))
            return books

    def give_up(self, job_id: str, key: str) -> None:
        """Forget a run on a worker. It's stopped there when the worker answers, and only its credits still count."""
        found = {}

        def change(job):
            found.update(job["remote"].pop(key, {}))
            for run in job["agents"]:
                if found and run.get("session") == found["session"] and run["outcome"] is None:
                    run.update(outcome="stopped", cost_unknown=True, ended=now(), error="Nobody waited for it.")
        self.engine.store.update(job_id, change)
        if found:
            self._books(lambda books: books["left"].append(
                {name: found[name] for name in ("id", "job", "machine", "session")}))

    def forget(self, job_id: str, machine: str) -> None:
        """Remove what a worker has of a job, now or when it can be reached."""
        if machine in self.machines and self.machines[machine].lasts:
            self._books(lambda books: [machine, job_id] in books["drop"] or books["drop"].append([machine, job_id]))
            self.tidy()

    def end(self, job: dict) -> None:
        for key in job["remote"]:
            self.give_up(job["id"], key)
        self.forget(job["id"], job["machine"])

    def tidy(self) -> None:
        """See how the workers are, and finish what is left there. In the background: it can take a while."""
        if any(machine.lasts for machine in self.machines.values()):
            threading.Thread(target=self._tidy, name="workers", daemon=True).start()

    def _tidy(self) -> None:
        if not self._tidying.acquire(blocking=False):
            return
        try:
            for machine in self.machines.values():
                if machine.lasts:
                    try:
                        machine.hello()
                        self._finish(machine)
                    except Unreachable:
                        machine.silent = machine.silent or time.time()
                    except FactoryError as error:
                        machine.trouble = str(error)
        finally:
            self._tidying.release()
            self.engine._wake.set()

    def _finish(self, machine: Worker) -> None:
        for run in [run for run in self._books()["left"] if run["machine"] == machine.name]:
            state = machine.look(run)
            if state == "running":
                machine.stop(run)
                continue  # the next time it has ended
            if state == "done":
                self._count(run, _number(machine.outcome(run)[0].get("credits")))
            self._books(lambda books: books["left"].remove(run))
        for name, job_id in self._books()["drop"]:
            busy = any(run["job"] == job_id and run["machine"] == name for run in self._books()["left"])
            if name != machine.name or busy or self._works_there(job_id, name):
                continue
            machine.drop(job_id)
            self._books(lambda books: books["drop"].remove([name, job_id]))

    def _works_there(self, job_id: str, name: str) -> bool:
        try:
            job = self.engine.store.get(job_id)
        except FactoryError:
            return False
        return job["machine"] == name and job["stage"] not in ("done", "rejected") and not job["deploy"]["merge_commit"]

    def _count(self, left: dict, credits: float | None) -> None:
        """Book what a run cost that nobody waited for."""
        def change(job):
            runs = [run for run in job["agents"] if run.get("session") == left["session"]]
            if runs and runs[-1]["cost_unknown"]:
                runs[-1].update(credits=round(max(0, credits - sum(run["credits"] for run in runs[:-1])), 3),
                                cost_unknown=False)
        if credits is not None and left["session"]:
            with contextlib.suppress(FactoryError):
                self.engine.store.update(left["job"], change)

    def sign(self, job: dict, session: str) -> float | None:
        """When an agent on a worker last wrote something."""
        run = next((run for run in job["remote"].values() if run["session"] == session), None)
        return self.machines[run["machine"]].signs.get(run["id"]) if run and run["machine"] in self.machines else None

    def snapshot(self) -> list[dict]:
        free, _ = self._room()
        return [{"name": name, "slots": machine.slots, "busy": max(0, machine.slots - free.get(name, machine.slots)),
                 "trouble": machine.trouble, "silent": round((time.time() - machine.silent) / 60) if machine.silent
                 else None} for name, machine in self.machines.items()] if len(self.machines) > 1 else []


def check(machine: Worker, checkout: Path, log: Path, files: list[str]) -> list[dict]:
    """Run the setup and every check on a worker, for `factory check`. No job is involved."""
    folder = Path(tempfile.mkdtemp(prefix="software-factory-"))
    try:
        for kind, what in (("setup", {}), ("checks", {"files": files})):
            head, state = machine.git.state(checkout)
            run = {"id": uuid.uuid4().hex, "job": "_check", "kind": kind, "commit": head, "state": state,
                   "session": None, "changes": "files", "brings": ["check.log"], "with": {"log": "check.log", **what}}
            machine.start(run, checkout, folder)
            while (state := machine.look(run, LONG)) == "running":
                pass
            if state != "done":
                raise FactoryError(f"{machine.name} ended this before it was done.")
            try:
                found = machine.collect(run, checkout, folder)
            finally:
                if (folder / "check.log").is_file():
                    with open(log, "ab") as out:
                        out.write((folder / "check.log").read_bytes())
        return found
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        machine.drop("_check")


# ---- On the worker --------------------------------------------------------------------------------------------------


@contextlib.contextmanager
def hold(folder: Path, seconds: float = 300):
    """Be the only one in a folder for a moment."""
    lock, end = InstanceLock(folder), time.monotonic() + seconds
    while True:
        try:
            lock.acquire()
            break
        except FactoryError:
            if time.monotonic() > end:
                raise FactoryError(f"{folder} is in use.") from None
            time.sleep(0.1)
    try:
        yield
    finally:
        lock.release()


class WorkerGit(Git):
    """Git on a worker. It gets everything from the factory that sends the work, and has nowhere to fetch from."""

    def fetch(self) -> str:
        return self("rev-parse", self.upstream)


class Yard:
    """One project's folder on a worker."""

    def __init__(self, header: dict):
        for name in (header["project"], *(header[key] for key in ("job", "id") if key in header)):
            if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]*", name):
                raise FactoryError(f"Not a name: {name!r}")
        self.header, self.folder = header, Path.home() / header["root"] / header["project"]
        self.main = self.folder / "main"  # the repository that jobs' checkouts hang from, at the base branch

    def job(self) -> Path:
        return self.folder / "jobs" / self.header["job"]

    def run(self) -> Path:
        return self.job() / "runs" / self.header["id"]


def answer(data: bytes) -> bytes:
    """What ``factory worker`` does with one request."""
    line, _, body = data.partition(b"\n")
    header = json.loads(line)
    try:
        if header["verb"] != "hello" and header["version"] != __version__:
            raise FactoryError(f"it has factory {__version__}, and {header['version']} asked. Install the same one.")
        reply = VERBS[header["verb"]](Yard(header), header, body)
        found, rest = reply if isinstance(reply, tuple) else (reply, b"")
    except FactoryError as error:
        found, rest = {"error": str(error), "kind": type(error).__name__}, b""
    return MARK + json.dumps(found).encode() + b"\n" + rest


def _hello(yard: Yard, header: dict, _body: bytes) -> dict:
    yard.folder.mkdir(parents=True, exist_ok=True)
    if not (yard.main / ".git").exists():
        with hold(yard.folder):
            Git(Processes(), "main", yard.folder)("init", "--quiet", str(yard.main))
    jobs = yard.folder / "jobs"
    found = {"version": __version__, "system": platform.system(), "copilot": bool(shutil.which("copilot")),
             "signed_in": signed_in(Path.home()),
             "jobs": sorted(path.name for path in jobs.iterdir()) if jobs.is_dir() else []}
    if header.get("deep") and found["copilot"]:
        try:
            said = subprocess.run([*copilot_command(), "--version"], capture_output=True, text=True, timeout=60,
                                  stdin=subprocess.DEVNULL)
            found["copilot_version"] = said.stdout.strip().splitlines()[0] if said.stdout.strip() else ""
            found["models"] = [model["id"] for model in list_models()]
        except (FactoryError, OSError, subprocess.SubprocessError) as error:
            found["models_error"] = str(error)
    return found


def signed_in(home: Path) -> list[str]:
    """What this account is signed in to, apart from Copilot. A worker shouldn't be signed in to anything."""
    found = [name for path, name in SIGN_INS.items() if (home / path).exists()]
    names = {"GH_TOKEN": "GitHub", "GITHUB_TOKEN": "GitHub", "AWS_ACCESS_KEY_ID": "AWS", "AZURE_CLIENT_SECRET": "Azure",
             "ARM_CLIENT_SECRET": "Azure", "GOOGLE_APPLICATION_CREDENTIALS": "Google Cloud"}
    return list(dict.fromkeys([*found, *(name for key, name in names.items() if os.environ.get(key))]))


def _start(yard: Yard, header: dict, body: bytes) -> dict:
    place = Yard({**header, "job": header["run"]["job"], "id": header["run"]["id"]}).run()
    if place.exists():
        return {"state": "running"}  # this request came twice
    new = place.with_name(f"{place.name}-{uuid.uuid4().hex[:8]}")
    unpack(body, new / "folder")
    Store.put(new / "order.json", json.dumps(header))
    try:
        new.rename(place)  # all of it or nothing
    except OSError:
        shutil.rmtree(new, ignore_errors=True)
        return {"state": "running"}
    alone = {"start_new_session": True} if os.name != "nt" else {
        "creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
    with open(place / "runner.log", "wb") as out:
        child = subprocess.Popen([sys.executable, "-P", "-m", "software_factory", "worker", "--go", str(place)],
                                 cwd=place, stdin=subprocess.DEVNULL, stdout=out, stderr=out, **alone)
    end = time.monotonic() + 30
    while not (place / "started").exists() and child.poll() is None and time.monotonic() < end:
        time.sleep(0.05)
    return {"state": "running"}


def _busy(place: Path) -> bool:
    """Whether a run's process is there. It holds a lock from before it says that it started until it ends."""
    if not (place / "started").exists():
        return time.time() - (place / "order.json").stat().st_mtime < 60
    lock = InstanceLock(place)
    try:
        lock.acquire()
    except FactoryError:
        return True
    lock.release()
    return False


def _look(yard: Yard, header: dict, _body: bytes) -> dict:
    place, end = yard.run(), time.monotonic() + min(60, header["seconds"])
    if not (place / "order.json").is_file():
        return {"state": "unknown"}
    while not (place / "result.json").is_file():
        if not _busy(place):
            if (place / "result.json").is_file():
                break
            return {"state": "lost"}
        if time.monotonic() >= end:
            return {"state": "running", "quiet": _quiet(yard, place)}
        time.sleep(0.2)
    return {"state": "done"}


def _quiet(yard: Yard, place: Path) -> float | None:
    """How long ago the agent of a run wrote something."""
    order = json.loads((place / "order.json").read_text(encoding="utf-8"))
    run, checkout = order["run"], yard.job() / "checkouts" / order["run"]["place"]
    if run["kind"] != "agent":
        return None
    what = run["with"]
    sign = _tools(yard, order, Processes()).agents.last_sign(
        what["session"], place / "folder" / what["log"], what["role"], checkout)
    return None if sign is None else max(0, time.time() - sign)


def _stop(yard: Yard, _header: dict, _body: bytes) -> dict:
    if yard.run().is_dir():
        (yard.run() / "stop").touch()
    return {}


def _collect(yard: Yard, _header: dict, _body: bytes) -> tuple[dict, bytes]:
    place = yard.run()
    run = json.loads((place / "order.json").read_text(encoding="utf-8"))["run"]
    folder = place / "folder"
    names = [path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()]
    return (json.loads((place / "result.json").read_text(encoding="utf-8")),
            pack(folder, [name for name in names if any(fnmatch.fnmatchcase(name, want) for want in run["brings"])]))


def _drop(yard: Yard, _header: dict, _body: bytes) -> dict:
    """Remove everything about a job. What still runs is stopped first."""
    job = yard.job()
    if not job.is_dir():
        return {}
    runs = [path.parent for path in (job / "runs").glob("*/order.json")]
    for run in runs:
        (run / "stop").touch()
    end = time.monotonic() + 60
    while any(map(_busy, runs)):
        if time.monotonic() > end:
            raise FactoryError(f"{job.name} is still running.")
        time.sleep(0.2)
    git, branches = Git(Processes(), "main", yard.main), set()
    for run in runs:
        with contextlib.suppress(OSError, ValueError):
            branches.add(json.loads((run / "order.json").read_text(encoding="utf-8"))["run"]["branch"])
    with hold(yard.folder):
        for path in (job / "checkouts").glob("*"):
            if path.name != "_copilot":
                git("worktree", "remove", "--force", str(path), check=False)
        shutil.rmtree(job, ignore_errors=True)
        git("worktree", "prune", check=False)
        for branch in filter(None, branches):
            git("branch", "-D", branch, check=False)
        for run in runs:
            for way in ("in", "out"):
                git("update-ref", "-d", f"refs/factory/{way}/{run.name}", check=False)
        git("gc", "--auto", "--quiet", check=False)
    if job.exists():
        raise FactoryError(f"Some files of {job.name} couldn't be removed.")
    return {}


def _tools(yard: Yard, order: dict, processes: Processes):
    """The agents and checks of this machine, with the project's settings."""
    from .preview import Preview
    from .sandbox import Sandbox
    config = order["config"]
    walls = Sandbox(config, yard.main, yard.main) if config["sandbox"]["builder"] else None
    agents = Agents(processes, config, walls)
    return SimpleNamespace(
        processes=processes, agents=agents, checks=Checks(processes, config, agents.sealed_env, yard.main, yard.main),
        preview=Preview(processes, config, agents.sealed_env, yard.main))


def _main_checkout(yard: Yard, git: Git, author: list[str]) -> None:
    """The base branch, for ``{main}`` and the sandbox. It has no files that git ignores."""
    for key, value in zip(("user.name", "user.email"), author):
        if value:
            git("config", key, value)
    upstream = git.fetch()
    if git("rev-parse", "--verify", "--quiet", "HEAD", check=False) != upstream:
        git("checkout", "--quiet", "--force", "--detach", upstream)


def _probe(yard: Yard, header: dict, _body: bytes) -> dict:
    from .sandbox import Sandbox, probe
    processes, config = Processes(), header["config"]
    git = WorkerGit(processes, config["base_branch"], yard.main)
    with hold(yard.folder):
        _main_checkout(yard, git, header["author"])
    agents = Agents(processes, config, Sandbox(config, yard.main, yard.main))
    return {"points": probe(config, yard.main, yard.main, yard.folder / "probe", agents, git)}


VERBS = {"hello": _hello, "start": _start, "look": _look, "stop": _stop, "collect": _collect, "drop": _drop,
         "probe": _probe}


def go(place: Path) -> None:
    """Do one run on the worker, in a process of its own. How it went is in result.json, whatever happens."""
    lock = InstanceLock(place)
    lock.acquire()
    order = json.loads((place / "order.json").read_text(encoding="utf-8"))
    (place / "started").touch()
    run, processes, result, over = order["run"], Processes(), {}, threading.Event()
    yard = Yard({**order, "job": run["job"], "id": run["id"]})
    git = WorkerGit(processes, order["config"]["base_branch"], yard.main)
    folder, checkout = place / "folder", yard.job() / "checkouts" / run["place"]

    def watch():
        while not over.wait(0.3):
            if (place / "stop").exists():
                processes.stop(run["job"])
                return
    threading.Thread(target=watch, daemon=True).start()
    try:
        new = _lay_out(yard, git, order, checkout)
        tools = _tools(yard, order, processes)
        if new and run.get("ready"):
            # This checkout was set up before, and is gone since.
            tools.checks.setup(job_id=run["job"], worktree=checkout, log=folder / "logs" / "setup.log")
        if "prompt" in run["with"]:
            prompt, written = folder / run["with"]["prompt"], order["written_for"]
            text = home_paths(prompt.read_text(encoding="utf-8"), {
                written["folder"]: str(folder), written["checkout"]: str(checkout)})
            Store.put(prompt, text)
        value = perform(run, tools, folder, checkout)
        result = {"value": {"text": value.text, "credits": value.credits} if run["kind"] == "agent" else value,
                  "credits": value.credits if run["kind"] == "agent" else None}
    except FactoryError as error:
        kind = next((name for name, one in ERRORS.items() if type(error) is one), "FactoryError")
        result = {"failed": str(error), "kind": kind, "credits": error.credits}
    except Exception as error:  # noqa: BLE001 - the other side has to hear it
        traceback.print_exc()
        result = {"failed": f"{type(error).__name__}: {error}"}
    over.set()
    try:
        if run["changes"] and (checkout / ".git").exists():
            with hold(yard.folder):
                head, state = git.state(checkout)
                git("update-ref", f"refs/factory/out/{run['id']}", state)
            result.update(head=head, state=state)
        else:
            result.update(head=run["commit"], state=run["state"])
    except FactoryError as error:
        result = {"failed": str(error), "credits": result.get("credits"), "head": run["commit"], "state": run["state"]}
    Store.put(place / "result.json", json.dumps(result))
    lock.release()


def _lay_out(yard: Yard, git: Git, order: dict, checkout: Path) -> bool:
    """Bring a job's checkout to the state that was sent. Returns whether it's a new one."""
    run = order["run"]
    with hold(yard.folder):
        _main_checkout(yard, git, order["author"])
        new = not (checkout / ".git").exists()
        if new:
            shutil.rmtree(checkout, ignore_errors=True)
            checkout.parent.mkdir(parents=True, exist_ok=True)
            git("worktree", "prune")
            git("worktree", "add", "--quiet", *(["-B", run["branch"]] if run["branch"] else ["--detach"]),
                str(checkout), run["commit"])
        # Reviewers read side by side, so what is right already stays untouched.
        if git.state(checkout) != (run["commit"], run["state"]):
            git.take_state(checkout, run["commit"], run["state"])
    return new and run["kind"] != "setup"
