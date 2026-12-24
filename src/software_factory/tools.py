"""Everything the factory runs outside its own process: git, gh, Copilot and the checks."""

from __future__ import annotations

import contextlib
import fnmatch
import json
import math
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
import webbrowser
from dataclasses import dataclass
from pathlib import Path

from .core import WRITERS, FactoryError, Passing, Stopped, agent_cap, matches
from .evidence import test_file
from .project import fill, placeholders

MARKER = "<!-- software-factory -->"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
REPORT = re.compile(r"^<<<REPORT[ \t]*\r?\n(.*?)^REPORT>>>", re.S | re.M)
TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
REVIEWER = "copilot-pull-request-reviewer"
THREADS = """
query($owner:String!,$name:String!,$number:Int!,$comments:String,$reviews:String,$reviewThreads:String){
  viewer{login}
  repository(owner:$owner,name:$name){pullRequest(number:$number){
    comments(first:100,after:$comments){pageInfo{hasNextPage endCursor} nodes{id body author{login __typename}}}
    reviews(first:100,after:$reviews){pageInfo{hasNextPage endCursor} nodes{id body state author{login __typename}}}
    reviewThreads(first:100,after:$reviewThreads){pageInfo{hasNextPage endCursor} nodes{
      id isResolved path line comments(last:100){nodes{body author{login __typename}}}}}}}}
"""


@dataclass
class Result:
    code: int
    out: str
    err: str = ""


# What tools say when a connection or a service fails for a while. Nothing else is tried again.
PASSING = re.compile("|".join((
    r"network fetch failed", r"error sending request for url",  # Copilot CLI, before and during a session
    r"\bECONNRESET\b", r"\bETIMEDOUT\b", r"\bEAI_AGAIN\b", r"socket hang up",  # Node.js, so Copilot CLI and npm
    r"error connecting to \S+", r"dial tcp \S+", r"TLS handshake timeout",  # GitHub CLI
    r"HTTP 50[234]\b", r"API rate limit exceeded", r"secondary rate limit",  # GitHub's API, through GitHub CLI
    r"Could not resolve host", r"Failed to connect to \S+", r"requested URL returned error: 50[234]")), re.I)  # git
# All that a checkout may set for itself. Sparse checkouts need these.
OWN_SETTINGS = {"core.sparsecheckout", "core.sparsecheckoutcone", "index.sparse", "core.bare"}
READS = (("issue", "view"), ("issue", "list"), ("pr", "view"), ("pr", "list"), ("pr", "checks"), ("run", "view"))


def failure(text: str, output: str) -> FactoryError:
    """The error for a failed program: a passing one when its output says so."""
    return (Passing if PASSING.search(output) else FactoryError)(text)


class TookTooLong(FactoryError):
    """A program ran past its time limit."""


class Processes:
    """Runs child processes and can stop every one that belongs to a job."""

    def __init__(self):
        self._lock = threading.Lock()
        self._running: dict[str, set[subprocess.Popen]] = {}
        self._stopping: set[str] = set()

    def run(self, args, cwd, *, job_id="", env=None, timeout=None, log: Path | None = None, merge=True) -> Result:
        """Run to completion. Output goes through files, so a chatty child can't block."""
        # uv's python.exe sets PYTHONHOME to its own version, which breaks a venv built on another one.
        env = {key: value for key, value in (os.environ if env is None else env).items()
               if key.upper() != "PYTHONHOME"}
        with tempfile.TemporaryDirectory() as temp:
            out_path = Path(log) if log else Path(temp) / "out"
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with open(out_path, "ab") as out, open(Path(temp) / "err", "wb") as err:
                start = out.tell()
                with self._lock:
                    if job_id and job_id in self._stopping:
                        raise Stopped("Stopped by you.")
                    try:
                        child = subprocess.Popen(
                            [str(arg) for arg in args], cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=out,
                            stderr=subprocess.STDOUT if merge else err, creationflags=NO_WINDOW,
                            start_new_session=os.name != "nt",
                        )
                    except FileNotFoundError as error:
                        raise FactoryError(f"Could not start {args[0]}: {error}") from error
                    self._running.setdefault(job_id, set()).add(child)
                try:
                    child.wait(timeout)
                except subprocess.TimeoutExpired:
                    kill_tree(child)
                    name = Path(str(args[0])).name
                    raise TookTooLong(f"{name} ran past its {int(timeout // 60)} minute limit.") from None
                finally:
                    with self._lock:
                        self._running[job_id].discard(child)
            with open(out_path, "rb") as handle:
                handle.seek(start)
                text = handle.read().decode("utf-8", "replace")
            error_text = (Path(temp) / "err").read_text(encoding="utf-8", errors="replace")
        if job_id and self.stopping(job_id):
            raise Stopped("Stopped by you.")
        return Result(child.returncode, text, error_text)

    @contextlib.contextmanager
    def running(self, args, cwd, *, job_id: str, env: dict, log: Path):
        """Keep a program going for as long as the block takes. It also ends when its job is stopped."""
        env = {key: value for key, value in env.items() if key.upper() != "PYTHONHOME"}
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "ab") as out:
            with self._lock:
                if job_id in self._stopping:
                    raise Stopped("Stopped by you.")
                try:
                    child = subprocess.Popen(
                        [str(arg) for arg in args], cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=out,
                        stderr=subprocess.STDOUT, creationflags=NO_WINDOW, start_new_session=os.name != "nt")
                except OSError as error:
                    raise FactoryError(f"Could not start {args[0]}: {error}") from error
                self._running.setdefault(job_id, set()).add(child)
            try:
                yield child
            finally:
                kill_tree(child)
                with self._lock:
                    self._running[job_id].discard(child)

    def stopping(self, job_id: str) -> bool:
        with self._lock:
            return job_id in self._stopping

    def stop(self, job_id: str) -> None:
        with self._lock:
            self._stopping.add(job_id)
            children = list(self._running.get(job_id, ()))
        for child in children:
            kill_tree(child)

    def clear_stop(self, job_id: str) -> None:
        with self._lock:
            self._stopping.discard(job_id)

    def stop_all(self) -> None:
        with self._lock:
            ids = [job_id for job_id, children in self._running.items() if children]
        for job_id in ids:
            self.stop(job_id)


def kill_tree(child: subprocess.Popen) -> None:
    if child.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(child.pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
    else:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        child.wait(10)
    except subprocess.TimeoutExpired:
        child.kill()


def show(address: str) -> None:
    """Open an address in the person's browser, also after :func:`die_with_us`.

    A browser that starts as our child would end with us, so on Windows the desktop starts it.
    """
    if os.name == "nt":
        subprocess.run(f'explorer.exe "{address}"', creationflags=NO_WINDOW)  # it returns 1 even when it worked
    else:
        webbrowser.open(address)


def die_with_us() -> None:
    """Windows: end every child when this process ends, even if its window is just closed.

    An orphaned builder or deploy would keep changing files that a restarted factory reuses.
    """
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("IoInfo", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    limits = Extended()
    limits.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    # The handle stays open on purpose: Windows closes it when we exit, and that ends the children.
    handle = kernel.CreateJobObjectW(None, None)
    if not (handle and kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            and kernel.AssignProcessToJobObject(handle, kernel.GetCurrentProcess())):
        raise FactoryError(f"Windows refused to group the factory's processes (error {ctypes.get_last_error()}).")


def venv_python(folder: str, *roots: Path) -> Path:
    """The Python of a virtual environment, looked up in each root in turn."""
    for root in dict.fromkeys(roots):
        for tail in ("Scripts/python.exe", "bin/python"):
            if (root / folder / tail).is_file():
                return root / folder / tail
    raise FactoryError(f"No Python at {folder}. Create that virtual environment, or set python in the settings.")


def refuse_editable(python: Path, root: Path) -> None:
    """Stop when an environment outside the job's checkout imports the project from there.

    Its checks would run against that copy of the code and pass whatever the branch holds.
    """
    environment = python.parent.parent
    for folder in (environment / "Lib" / "site-packages", *environment.glob("lib/python*/site-packages")):
        for record in folder.glob("*.dist-info/direct_url.json"):
            try:
                found = json.loads(record.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            url = urllib.parse.urlsplit(found.get("url", ""))
            if not found.get("dir_info", {}).get("editable") or url.scheme != "file":
                continue
            if Path(urllib.request.url2pathname(url.path)).resolve().is_relative_to(Path(root).resolve()):
                name = record.parent.name.split("-")[0]
                raise FactoryError(
                    f"{environment} has {name} installed in editable mode, so checks would test {root} instead of the "
                    "job's branch. Create an environment in each checkout with `setup`, or run the check with "
                    "`uv run`. See Python in `factory guide`.")


def program(args: list[str], cwd: Path, env: dict[str, str] | None) -> list[str]:
    """Find the program the way a shell would. Windows needs this for npm and other .cmd files."""
    first = args[0]
    if "/" in first or "\\" in first:
        found = str(first if Path(first).is_absolute() else Path(cwd) / first)
        found = shutil.which(found) or found
    else:
        found = shutil.which(first, path=(env or os.environ).get("PATH")) or first
    return [found, *args[1:]]


def home_of(worktree: Path) -> Path:
    """The Copilot home folder of a sandboxed builder. It holds its sessions, so it lasts as long as the job."""
    return Path(worktree).parent / "_copilot" / Path(worktree).name


def setup_trouble(command: list[str]) -> str:
    """Why a ``setup`` command that changes git's settings can't stay, or nothing."""
    if Path(command[0]).stem.lower() != "git" or "config" not in command:
        return ""
    given = command[command.index("config") + 1:]
    words = [part for part in given if not part.startswith("-")]
    if words[:1] == ["set"]:
        words = words[1:]
    if len(words) < 2 or "." not in words[0]:
        return ""  # it reads or removes a setting
    name, value = words[:2]
    if "--worktree" in given and name.lower() not in OWN_SETTINGS:
        return (f"`setup` sets {name} for a job's own checkout. The factory's git refuses a checkout with such "
                "settings, so every job would stop. Take that command out.")
    outside = value.startswith(("{main}", "/", "~")) or Path(value).is_absolute()
    if name.lower() == "core.hookspath" and not outside:
        return (f"`setup` points {name} at {value}, in the job's checkout. An agent can change the hooks there, and "
                "the factory's own git would run them. Take that command out, and run what the hooks do in `checks`.")
    return ""


class Git:
    def __init__(self, processes: Processes, base: str, repo: Path):
        self.processes, self.repo, self.base = processes, Path(repo), base
        self._common: Path | None = None
        self._own_settings = False
        self._folders: dict[str, dict[str, str]] = {}

    def __call__(self, *args, cwd=None, check=True, timeout=600) -> str:
        result = self._run(args, cwd, timeout)
        if check and result.code != 0:
            said = (result.err or result.out).strip()[-600:]
            # A push can have arrived. Fetching twice does no harm.
            raise failure(f"git {' '.join(args[:3])} failed: {said}", said if args[0] == "fetch" else "")
        return result.out.strip()

    def _run(self, args, cwd=None, timeout=600) -> Result:
        if cwd and Path(cwd).is_dir() and Path(cwd).resolve() != self.repo.resolve():
            self._check_link(Path(cwd))
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true"}
        return self.processes.run(
            ["git", "-c", "core.longpaths=true", *args], cwd or self.repo, env=env, timeout=timeout, merge=False)

    def _check_link(self, worktree: Path) -> None:
        """Refuse a checkout that points at another repository.

        A builder writes in its checkout, and git runs programs that a repository's settings name. A changed link would
        make our git, which no sandbox holds, run what a builder chose.
        """
        if not self._common:
            self._common = Path(self("rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
            self._own_settings = self("config", "--bool", "extensions.worktreeConfig", check=False) == "true"
        link = worktree / ".git"
        try:
            data = (worktree / link.read_text(encoding="utf-8").strip().removeprefix("gitdir:").strip()).resolve()
            ours = (not link.is_symlink() and data.parent == self._common / "worktrees"
                    and (data / (data / "commondir").read_text(encoding="utf-8").strip()).resolve() == self._common
                    and (data / (data / "gitdir").read_text(encoding="utf-8").strip()).resolve() == link.resolve())
        except OSError:
            ours = False
        if not ours:
            raise FactoryError(f"{worktree} isn't a checkout of this repository any more: its .git file is missing or "
                               "was changed. Look at it before you delete it.")
        if self._own_settings and (data / "config.worktree").is_file():
            # Copilot's sandbox lets a builder write this one.
            names = self("config", "--file", str(data / "config.worktree"), "--name-only", "--list", check=False)
            other = set(names.lower().split()) - OWN_SETTINGS
            if other:
                raise FactoryError(f"Something set {', '.join(sorted(other))} in {data / 'config.worktree'}, which git "
                                   "would follow. Look at it before you go on.")

    @property
    def upstream(self) -> str:
        return f"origin/{self.base}"

    def fetch(self) -> str:
        self("fetch", "origin", self.base, "--quiet")
        return self("rev-parse", self.upstream)

    def base_commit(self, worktree) -> str:
        """The newest commit of the base branch that this checkout contains."""
        return self("merge-base", "HEAD", self.upstream, cwd=worktree)

    def base_file(self, name: str) -> str:
        """A file as it is on the base branch, or nothing."""
        return self("show", f"{self.upstream}:{name}", check=False)

    def base_folder(self, folder: str) -> dict[str, str]:
        """The Markdown files in a folder as they are on the base branch, by their name in it."""
        tree = self("rev-parse", "--verify", "--quiet", f"{self.upstream}:{folder}", check=False)
        if not tree:
            return {}
        if tree not in self._folders:
            names = [name for name in self("ls-tree", "-r", "--name-only", "-z", tree).split("\0")
                     if name.lower().endswith(".md")]
            # The tree's id changes with anything in it, so this is read again only then.
            self._folders[tree] = {name: self("show", f"{tree}:{name}") for name in names}
        return dict(self._folders[tree])

    def lost(self, names: list[str]) -> list[str]:
        """Which files a checkout of the base branch lacks. Ignored ones don't count: a build or a link brings them."""
        fold = str.lower if os.name == "nt" else str
        there = set(map(fold, self("ls-tree", "-r", "--name-only", "-z", self.upstream).split("\0")))
        missing = [name for name in names if fold(name) not in there]
        ignored = self("check-ignore", "--", *missing, check=False).splitlines() if missing else []
        return [name for name in missing if name not in ignored]

    def documents(self) -> list[str]:
        """The Markdown files on the base branch."""
        names = self("ls-tree", "-r", "--name-only", "-z", self.upstream).split("\0")
        return [name for name in names if name.lower().endswith(".md")]

    def spec(self, name: str) -> str:
        """A spec as the agents will see it, which has to be how the operator sees it too."""
        def plain(text):
            return text.lstrip("\ufeff").replace("\r\n", "\n").strip()

        self.fetch()
        text, local = plain(self.base_file(name)), self.repo / name
        if not text:
            raise FactoryError(f"{name} isn't on {self.upstream}. The agents work from there, so commit it, push it "
                               "and merge it first.")
        if local.is_file() and plain(local.read_text(encoding="utf-8", errors="replace")) != text:
            raise FactoryError(f"Your {name} differs from the one on {self.upstream}. The agents work from there, so "
                               "bring the two together first.")
        return text

    def setup_marker(self, worktree) -> Path:
        """Lives with the worktree's own git data, so it goes when the worktree does."""
        return Path(self("rev-parse", "--path-format=absolute", "--git-path", "factory-setup", cwd=worktree))

    def add_worktree(self, job: dict) -> None:
        """Give a job its checkout. Only called when any uncommitted files in it are worthless."""
        path = Path(job["worktree"])
        self.fetch()
        if path.exists():
            if self("branch", "--show-current", cwd=path, check=False) != job["branch"]:
                raise FactoryError(f"{path} already exists and isn't this job's worktree.")
            lock = Path(self("rev-parse", "--path-format=absolute", "--git-path", "index.lock", cwd=path))
            if not lock.exists() and not self.dirty(path):
                return
            # A checkout that was cut short looks like this job's, with files missing.
            lock.unlink(missing_ok=True)
            self("worktree", "remove", "--force", str(path))
        path.parent.mkdir(parents=True, exist_ok=True)
        self("worktree", "prune")
        if self("branch", "--list", job["branch"]):
            self("worktree", "add", str(path), job["branch"])
        else:
            self("worktree", "add", "-b", job["branch"], str(path), self.upstream)

    def save_leftovers(self, worktree, heads: list[str], target: Path) -> bool:
        """Write what a checkout holds beyond a PR as a patch. Only for one that is about to be removed.

        ``heads`` are the commits to compare with, best one first: someone may have updated the PR on GitHub, and
        then its last commit isn't here.
        """
        if not Path(worktree).exists():
            return False
        # An agent that was stopped halfway through a git command leaves its lock behind.
        lock = self("rev-parse", "--path-format=absolute", "--git-path", "index.lock", cwd=worktree)
        Path(lock).unlink(missing_ok=True)
        self("add", "-A", cwd=worktree)
        base = next((head for head in heads if self._run(["cat-file", "-e", f"{head}^{{commit}}"], worktree).code == 0),
                    self.upstream)
        self("diff", "--cached", "--binary", "--no-ext-diff", f"--output={target}", base, cwd=worktree)
        if target.stat().st_size:
            return True
        target.unlink()
        return False

    def remove_worktree(self, job: dict) -> None:
        """Best effort: the work is merged or dropped, so leftovers only cost disk."""
        self("worktree", "remove", "--force", job["worktree"], check=False)
        self("worktree", "prune", check=False)
        self("branch", "-D", job["branch"], check=False)
        shutil.rmtree(home_of(job["worktree"]), ignore_errors=True)

    def delete_remote_branch(self, job: dict) -> None:
        self("push", "origin", "--delete", job["branch"], check=False)

    def head(self, worktree) -> str:
        return self("rev-parse", "HEAD", cwd=worktree)

    def dirty(self, worktree) -> str:
        return self("status", "--porcelain", cwd=worktree)

    def state(self, worktree) -> tuple[str, str]:
        """What a checkout holds: its commit, and a commit on top with everything that isn't committed.

        Without changes both are the same. The same files always give the same names.
        """
        head = self.head(worktree)
        if not self.dirty(worktree):
            return head, head
        self("add", "-A", cwd=worktree)
        tree = self("write-tree", cwd=worktree)
        self("reset", "--quiet", cwd=worktree)
        who = {f"GIT_{kind}_{key}": value for kind in ("AUTHOR", "COMMITTER") for key, value in (
            ("NAME", "factory"), ("EMAIL", "factory@localhost"), ("DATE", "2000-01-01T00:00:00Z"))}
        made = self.processes.run(["git", "commit-tree", tree, "-p", head, "-m", "Not committed yet"], worktree,
                                  env={**os.environ, **who}, merge=False)
        if made.code != 0:
            raise FactoryError(f"git commit-tree failed: {made.err.strip()[-600:]}")
        return head, made.out.strip()

    def take_state(self, worktree, head: str, state: str) -> None:
        """Make a checkout hold what :meth:`state` described, on this machine or another. Ignored files stay."""
        lock = Path(self("rev-parse", "--path-format=absolute", "--git-path", "index.lock", cwd=worktree))
        lock.unlink(missing_ok=True)
        self("reset", "--hard", "--quiet", state, cwd=worktree)
        self("clean", "-fd", "--quiet", cwd=worktree)
        if state != head:
            self("reset", "--quiet", head, cwd=worktree)

    def ignored(self, worktree) -> set[str]:
        listed = self("ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z", cwd=worktree)
        return {name for name in listed.split("\0") if name}

    def restore(self, worktree, head: str, ignored: set[str]) -> str:
        """Put a checkout back to a commit, with the ignored files it had. Returns what was changed or left there."""
        left = self.dirty(worktree)
        self("reset", "--hard", "--quiet", head, cwd=worktree)
        self("clean", "-fd", "--quiet", cwd=worktree)
        new = sorted(self.ignored(worktree) - ignored)
        if new:
            self("clean", "-fdx", "--quiet", "--", *(f":(literal){name}" for name in new), cwd=worktree)
        return "\n".join(filter(None, (left, *(f"!! {name}" for name in new))))

    def ahead(self, worktree) -> int:
        return int(self("rev-list", "--count", f"{self.upstream}..HEAD", cwd=worktree))

    def changed(self, worktree) -> tuple[list[str], int]:
        """Files and line count against main. Renames count as both paths."""
        spread = f"{self.upstream}...HEAD"
        names = self("diff", "--name-only", "--no-renames", "-z", spread, cwd=worktree)
        stat = self("diff", "--shortstat", "--no-renames", spread, cwd=worktree)
        lines = sum(int(count) for count in re.findall(r"(\d+) (?:insertion|deletion)", stat))
        return [name for name in names.split("\0") if name], lines

    @staticmethod
    def has(worktree, name: str) -> bool:
        """Whether a checkout holds a file. A name that leads out of it doesn't count."""
        root = Path(worktree).resolve()
        path = (root / name).resolve()
        return path.is_relative_to(root) and path.is_file()

    def kinds(self, worktree, commit: str) -> dict[str, str]:
        """What happened to each file since a commit: ``A`` it's new, ``M`` it changed, ``D`` it's gone."""
        parts = self("diff", "--name-status", "--no-renames", "-z", commit, "HEAD", cwd=worktree).split("\0")
        return dict(zip(parts[1::2], parts[::2]))

    def blobs(self, worktree, names) -> dict[str, str]:
        """Git's name for the content of each file, as it is committed. A file that's gone is left out."""
        listed = self("ls-tree", "-r", "-z", "HEAD", "--", *names, cwd=worktree) if names else ""
        return {line.split("\t", 1)[1]: line.split()[2] for line in listed.split("\0") if line}

    def lay_out(self, folder: Path, commit: str, source: str, names) -> None:
        """A throwaway checkout of one commit, with some files as another one has them."""
        self.drop(folder)
        self("worktree", "add", "--detach", str(folder), commit)
        if names:
            self("checkout", source, "--", *(f":(literal){name}" for name in names), cwd=folder)

    def pull_head(self, number: int) -> str:
        """The last commit of a pull request on GitHub, also of one from a fork."""
        name = f"refs/factory/pull-{number}"
        self("fetch", "origin", f"+refs/pull/{number}/head:{name}", "--quiet")
        return self("rev-parse", name)

    def diff_of(self, commit: str) -> str:
        return self("diff", f"{self.upstream}...{commit}")

    def drop(self, folder: Path) -> None:
        self("worktree", "remove", "--force", str(folder), check=False)
        shutil.rmtree(folder, ignore_errors=True)
        self("worktree", "prune", check=False)

    def touched(self, worktree, commit: str) -> list[str]:
        """The files that changed in a checkout since a commit."""
        names = self("diff", "--name-only", "--no-renames", "-z", commit, "HEAD", cwd=worktree)
        return [name for name in names.split("\0") if name]

    def diff(self, worktree) -> str:
        return self("diff", f"{self.upstream}...HEAD", cwd=worktree)

    def push(self, job: dict) -> None:
        self("push", "origin", f"HEAD:refs/heads/{job['branch']}", cwd=job["worktree"])

    def sync(self, worktree) -> str:
        """Merge main into the branch: ``current``, ``merged`` or ``conflict``."""
        self.fetch()
        if self.contains(self.upstream, "HEAD", cwd=worktree):
            return "current"
        merged = self._run(["merge", self.upstream, "--no-edit"], worktree)
        if merged.code == 0:
            return "merged"
        conflicted = self("diff", "--name-only", "--diff-filter=U", cwd=worktree)
        self("merge", "--abort", cwd=worktree, check=False)
        if conflicted:
            return "conflict"
        raise FactoryError(f"git merge {self.upstream} failed: {(merged.err or merged.out).strip()[-600:]}")

    def contains(self, ancestor: str, commit: str, cwd=None) -> bool:
        return self._run(["merge-base", "--is-ancestor", ancestor, commit], cwd).code == 0

    def merged_files(self, commit: str) -> list[str]:
        """What a merge or squash commit brought to main."""
        names = self("diff", "--name-only", "--no-renames", "-z", f"{commit}^1", commit)
        return [name for name in names.split("\0") if name]

    def between(self, old: str, new: str) -> list[str]:
        """The files that differ between two commits."""
        return [name for name in self("diff", "--name-only", "--no-renames", "-z", old, new).split("\0") if name]

    def merges_between(self, old: str, new: str) -> list[str]:
        return self("log", "--first-parent", "--format=%h %s", f"{old}..{new}").splitlines()

    def checkout_release(self, folder: Path, commit: str) -> None:
        """A clean, detached checkout of ``commit`` that deploys run from."""
        if not folder.exists():
            folder.parent.mkdir(parents=True, exist_ok=True)
            self("worktree", "prune")
            self("worktree", "add", "--detach", str(folder), commit)
            return
        # Only deploys use this folder, and their leftovers must not reach the next one.
        self("reset", "--hard", "--quiet", cwd=folder)
        self("clean", "-ffdxq", cwd=folder)
        self("checkout", "--detach", "--quiet", commit, cwd=folder)


class GitHub:
    def __init__(self, processes: Processes, config: dict, root: Path):
        self.processes, self.config, self.repo, self.root = processes, config, config["repo"], Path(root)
        self._writers: dict[str, bool] = {}
        self.knows_order = True  # until this GitHub CLI turns out to be too old to say what blocks an issue

    def _gh(self, *args, check=True, body: str | None = None) -> Result:
        with tempfile.TemporaryDirectory() as temp:
            args = list(args)
            if body is not None:
                path = Path(temp) / "body.md"
                path.write_text(body, encoding="utf-8")
                args += ["--body-file", str(path)]
            result = self.processes.run(["gh", *args], self.root, timeout=180, merge=False)
        if check and result.code != 0:
            said = (result.err or result.out).strip()[-600:]
            # Creating or merging something twice could do harm, so only what reads is tried again.
            raise failure(f"gh {' '.join(args[:2])} failed: {said}", said if tuple(args[:2]) in READS else "")
        return result

    def _json(self, *args):
        return json.loads(self._gh(*args).out)

    def ensure_labels(self) -> None:
        for key, color, text in (
            ("queue", "F5C11E", "Build this with the software factory"),
            ("needs_info", "FBCA04", "The factory asked a question on this issue"),
            ("needs_human", "D93F0B", "The factory needs a person to decide"),
        ):
            self._gh("label", "create", self.config["labels"][key], "-R", self.repo, "--color", color,
                     "--description", text, "--force")

    def _issues(self, *args, fields: str):
        """Read issues, with the open ones that block each where this GitHub CLI can tell."""
        found = None
        if self.knows_order:
            said = self._gh(*args, "-R", self.repo, "--json", f"{fields},blockedBy", check=False)
            if said.code == 0:
                found = json.loads(said.out)
            elif "Unknown JSON field" in said.err:
                self.knows_order = False
            else:
                raise FactoryError(f"gh {' '.join(args[:2])} failed: {(said.err or said.out).strip()[-600:]}")
        if found is None:
            found = self._json(*args, "-R", self.repo, "--json", fields)
        for issue in found if isinstance(found, list) else [found]:
            nodes = (issue.pop("blockedBy", None) or {}).get("nodes", [])
            issue["blocked_by"] = [{"number": node["number"], "title": node["title"], "url": node["url"]}
                                   for node in nodes if node["state"] == "OPEN"]
        return found

    def queue(self) -> list[dict]:
        return self._issues("issue", "list", "--label", self.config["labels"]["queue"], "--state", "open", "--limit",
                            "100", fields="number,title,url,createdAt")

    def show_order(self, number: int, before: int) -> None:
        """Let GitHub show which issue comes first. The factory's own order doesn't depend on it."""
        self._gh("issue", "edit", str(number), "-R", self.repo, "--add-blocked-by", str(before), check=False)

    def issue(self, number: int) -> dict:
        issue = self._issues("issue", "view", str(number), fields="number,title,url,body,state,labels,author,comments")
        issue["labels"] = [label["name"] for label in issue["labels"]]
        issue["author"] = (issue["author"] or {}).get("login", "ghost")
        issue["comments"] = [
            {"author": (c["author"] or {}).get("login", "ghost"), "body": c["body"], "at": c["createdAt"],
             "factory": MARKER in c["body"]}
            for c in issue["comments"]
            if c.get("authorAssociation") in TRUSTED or (c["author"] or {}).get("login") == issue["author"]
        ]
        return issue

    def visibility(self, repo: str) -> str:
        """Who can see a repository: ``public``, ``internal`` or ``private``."""
        return self._gh("api", f"repos/{repo}", "--jq", ".visibility").out.strip()

    def create_issue(self, title: str, body: str, queued: bool = True) -> int:
        label = ["--label", self.config["labels"]["queue"]] if queued else []
        url = self._gh("issue", "create", "-R", self.repo, "--title", title, *label, body=body).out.strip()
        return int(url.rsplit("/", 1)[1])

    def find_issue(self, marker: str) -> int | None:
        """The issue whose text holds ``marker``, among the newest ones. Search would lag behind."""
        found = self._json("issue", "list", "-R", self.repo, "--state", "all", "--limit", "100", "--json",
                           "number,body")
        return next((issue["number"] for issue in found if marker in issue["body"]), None)

    def add_queue_label(self, number: int) -> None:
        self._gh("issue", "edit", str(number), "-R", self.repo, "--add-label", self.config["labels"]["queue"])

    def comment(self, number: int, text: str) -> None:
        self._gh("issue", "comment", str(number), "-R", self.repo, body=f"{MARKER}\n{text}")

    def answer(self, number: int, text: str) -> None:
        """The operator's own words, so without the factory marker."""
        self._gh("issue", "comment", str(number), "-R", self.repo, body=text)

    def label(self, number: int, add: str | None = None, remove: tuple[str, ...] = ()) -> None:
        labels = self.config["labels"]
        for key in remove:
            self._gh("issue", "edit", str(number), "-R", self.repo, "--remove-label", labels[key], check=False)
        if add:
            self._gh("issue", "edit", str(number), "-R", self.repo, "--add-label", labels[add])

    def open_pr(self, job: dict, body: str) -> tuple[int, str]:
        existing = self._json("pr", "list", "-R", self.repo, "--head", job["branch"], "--state", "open",
                              "--json", "number,url")
        if existing:
            return existing[0]["number"], existing[0]["url"]
        url = self._gh("pr", "create", "-R", self.repo, "--draft", "--base", self.config["base_branch"], "--head",
                       job["branch"], "--title", job["title"], body=body).out.strip().splitlines()[-1]
        return int(url.rsplit("/", 1)[1]), url

    def pr(self, number: int) -> dict:
        found = self._json("pr", "view", str(number), "-R", self.repo, "--json",
                           "state,headRefOid,mergeCommit,isDraft,files")
        return {"state": found["state"], "head": found["headRefOid"], "draft": found["isDraft"],
                "merge_commit": (found["mergeCommit"] or {}).get("oid"),
                "files": [entry["path"] for entry in found["files"]]}

    def pull_text(self, number: int) -> dict:
        """What the author of a pull request wrote."""
        found = self._json("pr", "view", str(number), "-R", self.repo, "--json", "title,body,author,url")
        return {**found, "author": (found["author"] or {}).get("login", "ghost")}

    def ready(self, number: int) -> None:
        self._gh("pr", "ready", str(number), "-R", self.repo)

    def close_pr(self, number: int) -> None:
        self._gh("pr", "close", str(number), "-R", self.repo, check=False)

    def ci(self, number: int) -> list[dict]:
        """CI checks on the PR's head: name and bucket (pass, fail, pending, skipping, cancel)."""
        result = self._gh("pr", "checks", str(number), "-R", self.repo, "--json", "name,bucket,link", check=False)
        if result.out.strip().startswith("["):
            return json.loads(result.out)
        if "no checks" in result.err.lower():
            return []
        raise FactoryError(f"gh pr checks failed: {result.err.strip()[-400:]}")

    def ci_not_started(self, check: dict) -> str:
        """GitHub's reason when it never ran the job, such as a billing problem. Empty when it ran."""
        job = re.search(r"/job/(\d+)", check.get("link") or "")
        if not job:
            return ""
        notes = self._gh("api", f"repos/{self.repo}/check-runs/{job.group(1)}/annotations", "--jq", ".[].message",
                         check=False).out
        return next((line.strip() for line in notes.splitlines() if "was not started" in line), "")

    def ci_log(self, check: dict) -> str:
        """The failed steps' log for a check, or its link when GitHub has none."""
        run = re.search(r"/runs/(\d+)", check.get("link") or "")
        title = f"{check['name']} ({check.get('link') or 'no link'})"
        if not run:
            return title
        log = self._gh("run", "view", run.group(1), "-R", self.repo, "--log-failed", check=False).out
        return title + "\n" + "\n".join(log.splitlines()[-200:])

    def _graphql(self, query: str, **variables) -> dict:
        """The question goes into a file, so nobody's text ever reaches a command line."""
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "query.json"
            path.write_text(json.dumps({"query": query, "variables": variables}), encoding="utf-8")
            return self._json("api", "graphql", "--input", str(path))["data"]

    def ask_copilot(self, number: int, effort: str) -> tuple[str, bool]:
        """Ask GitHub Copilot for a review. Returns why it can't, if so, and whether trying again could help."""
        said = self._gh("api", "-X", "POST", f"repos/{self.repo}/pulls/{number}/copilot-code-review", "-f",
                        f"review_effort={effort}", check=False)
        if said.code == 0 or "HTTP 409" in said.err:  # 409: one is already on its way
            return "", False
        try:
            answer = json.loads(said.out)
        except ValueError:
            answer = {}
        reason = " ".join(filter(None, (answer.get("message"), answer.get("failure_reason")))) or said.err.strip()
        return reason[-300:], any(f"HTTP {code}" in said.err for code in (429, 503))

    def copilot_reviewed(self, number: int, head: str) -> bool:
        reviews = self._json("api", f"repos/{self.repo}/pulls/{number}/reviews?per_page=100", "--paginate", "--slurp")
        return any(review["commit_id"] == head and (review["user"] or {}).get("login") == f"{REVIEWER}[bot]"
                   for page in reviews for review in page)

    def comments(self, number: int) -> list[dict]:
        """The open comments on a PR by Copilot and by people who may write to the repository.

        ``answered`` says that the factory replied after the last of them. Nobody else's text is returned.
        """
        owner, name = self.repo.split("/")
        self._writers = {}  # someone may have lost access since the last time
        # Three lists, each with pages of its own. A list that is done keeps answering with an empty page.
        lists: dict[str, list[dict]] = {"comments": [], "reviews": [], "reviewThreads": []}
        after, more = dict.fromkeys(lists), True
        while more:
            data = self._graphql(THREADS, owner=owner, name=name, number=number, **after)
            pr, me, more = data["repository"]["pullRequest"], data["viewer"]["login"], False
            for key, nodes in lists.items():
                nodes += pr[key]["nodes"]
                after[key] = pr[key]["pageInfo"]["endCursor"] or after[key]
                more = more or pr[key]["pageInfo"]["hasNextPage"]

        def ours(comment):
            # The marker alone proves nothing: anyone can write it.
            return MARKER in comment["body"] and (comment["author"] or {}).get("login") == me

        def counts(comment):
            author = comment["author"] or {}
            return not ours(comment) and bool(comment["body"].strip()) and (
                self._is_copilot(author) or self._can_write(author.get("login")))
        found = []
        for thread in lists["reviewThreads"]:
            said = thread["comments"]["nodes"]
            heard = [index for index, comment in enumerate(said) if counts(comment)]
            if thread["isResolved"] or not heard:
                continue
            found.append({
                "id": thread["id"], "thread": True, "path": thread["path"], "line": thread["line"],
                "author": said[heard[0]]["author"]["login"],
                # Once a person joined in, it's theirs to close.
                "copilot": all(self._is_copilot(said[index]["author"]) for index in heard),
                "text": "\n\n".join(said[index]["body"] for index in heard),
                "answered": any(ours(comment) for comment in said[heard[-1] + 1:])})
        # An approval with a kind word isn't a request.
        loose = [*lists["comments"], *(one for one in lists["reviews"] if one["state"] != "APPROVED")]
        answers = "\n".join(comment["body"] for comment in loose if ours(comment))
        # Copilot's own summary only repeats its threads.
        found += [{"id": comment["id"], "thread": False, "path": "", "line": None, "author": comment["author"]["login"],
                   "copilot": False, "text": comment["body"], "answered": f"answers {comment['id']} " in answers}
                  for comment in loose if counts(comment) and not self._is_copilot(comment["author"])]
        return found

    @staticmethod
    def _is_copilot(author: dict) -> bool:
        return author.get("login") == REVIEWER and author.get("__typename") == "Bot"

    def _can_write(self, login: str | None) -> bool:
        """Asked from GitHub: a member or a collaborator may still only be allowed to read."""
        if not login:
            return False
        if login not in self._writers:
            said = self._gh("api", f"repos/{self.repo}/collaborators/{urllib.parse.quote(login)}/permission", "--jq",
                            ".permission", check=False)
            self._writers[login] = said.code == 0 and said.out.strip() in ("admin", "write")
        return self._writers[login]

    def answer_comment(self, number: int, comment: dict, text: str) -> None:
        """Reply where the comment is. Copilot's own threads are closed with it; a person closes theirs."""
        if not comment["thread"]:
            self.comment(number, f"<!-- answers {comment['id']} -->\n{text}")
            return
        self._graphql("mutation($id:ID!,$body:String!){addPullRequestReviewThreadReply(input:{"
                      "pullRequestReviewThreadId:$id,body:$body}){comment{id}}}",
                      id=comment["id"], body=f"{MARKER}\n{text}")
        if comment["copilot"]:
            self._graphql("mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{id}}}", id=comment["id"])

    def merge(self, number: int, head: str) -> None:
        """Merge, pinned to the commit that was tested and reviewed."""
        rules = self.config["merge"]
        result = self._gh("pr", "merge", str(number), "-R", self.repo, f"--{rules['method']}",
                          *(["--admin"] if rules["admin"] else []), "--match-head-commit", head, check=False)
        if result.code != 0:
            hint = "" if rules["admin"] else (
                " If the branch needs a review, approve or merge the PR on GitHub, then try again.")
            raise FactoryError(f"GitHub refused the merge: {(result.err or result.out).strip()[-600:]}{hint}")


@dataclass
class AgentRun:
    text: str
    credits: float | None  # of the whole session so far, because that is what Copilot counts. None: it didn't say
    session: str


class Agents:
    """Runs one role as a headless Copilot CLI session."""

    READ_TOOLS = ("view", "grep", "glob")
    WRITE_TOOLS = (*READ_TOOLS, "create", "edit", "apply_patch", "powershell", "read_powershell", "write_powershell",
                   "stop_powershell", "list_powershell", "bash", "read_bash", "write_bash", "stop_bash", "list_bash")
    # Where each tool keeps its sign-in. Agents get empty ones.
    SEALED_FOLDERS = {"GH_CONFIG_DIR": "gh", "AZURE_CONFIG_DIR": "az", "AZD_CONFIG_DIR": "azd",
                      "CLOUDSDK_CONFIG": "gcloud"}
    SEALED_FILES = ("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE", "KUBECONFIG")
    REMINDER = ("Your last message has no report that the factory can read. Do no more work. Send the whole report "
                "again in one message: a line that is exactly <<<REPORT, the report, then a line that is exactly "
                "REPORT>>>.")

    def __init__(self, processes: Processes, config: dict, sandbox=None):
        self.processes, self.config, self.sandbox = processes, config, sandbox
        self._models: list[dict] = []
        self._models_read = 0.0
        self._models_lock = threading.Lock()
        self._sealed = Path(tempfile.gettempdir()) / "software-factory-no-credentials"

    def run(self, *, job_id: str, role: str, model: str, prompt_file: Path, extra_dir: Path, cwd: Path, log: Path,
            writes: bool = False, session: str | None = None, judge: bool = False,
            credits: int | None = None, pictures: tuple[Path, ...] = (), minutes: int | None = None) -> AgentRun:
        """``credits`` caps the whole session, with what it used before: Copilot counts that too.

        ``minutes`` is what the job has left. The role's own time limit holds when that's shorter.
        """
        session = session or str(uuid.uuid4())
        usage = log.with_suffix(".usage.json")
        args = [
            *copilot_command(), "-C", cwd, "--add-dir", extra_dir, "--session-id", session,
            "--model", model, "-s", "--no-ask-user", "--no-color", "--no-auto-update", "--disable-builtin-mcps",
            # Copilot itself may sign in with this; the commands an agent runs must not see it.
            "--secret-env-vars=COPILOT_GITHUB_TOKEN",
            "--max-ai-credits", credits or agent_cap(self.config, role), "--usage-output-file", usage,
        ]
        if writes:
            denied = [f"shell({name})" if " " in name else f"shell({name}:*)"
                      for name in self.config["blocked_commands"]]
            args += ["--allow-all-tools", *(["--deny-tool", *denied] if denied else []),
                     "--available-tools", *self.WRITE_TOOLS]
        else:
            args += ["--deny-tool", "shell", "write", "--available-tools", *self.READ_TOOLS]
        if judge:
            # Otherwise Copilot follows instruction files in the checkout, which the branch may have rewritten.
            args.append("--no-custom-instructions")
        for picture in pictures:
            args += ["--attachment", picture]
        env = self.sealed_env()
        if self.sandbox and role in WRITERS:
            # Copilot never runs a command outside the sandbox after this, not even when it can't start one.
            args.append("--sandbox")
            env.update(self.sandbox.prepare(Path(cwd), Path(extra_dir)))
        usual, spent = self.config["agent_timeout_minutes"], None
        limit = min(usual.get(role, usual["default"]), minutes or math.inf)
        # The work is done by the time a report turns out to be missing, so ask for it before giving up.
        for ask in (f"Read the file {prompt_file} in full and do exactly what it says.", self.REMINDER):
            usage.unlink(missing_ok=True)
            try:
                try:
                    result = self.processes.run(
                        [*args, "-p", ask], cwd, job_id=job_id, env=env, log=log, merge=False,
                        timeout=60 * limit)
                finally:
                    known = read_credits(usage)
                    spent = spent if known is None else known
                if result.code != 0:
                    detail = (result.err or result.out).strip()[-600:]
                    raise failure(f"The {role} agent failed (exit {result.code}): {detail}", detail)
                if REPORT.search(result.out) or ask == self.REMINDER:
                    return AgentRun(extract_report(result.out, role), spent, session)
            except FactoryError as error:
                error.credits = spent
                raise

    def home(self, role: str, worktree: Path) -> Path:
        """Where Copilot keeps an agent's sessions."""
        if self.sandbox and role in WRITERS:
            return home_of(worktree)
        return Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot")

    def last_sign(self, session: str, log: Path, role: str, worktree: Path) -> float | None:
        """When a running agent last wrote something. None when nobody can tell."""
        try:
            # The log stays empty until Copilot replies, but it keeps notes of every step here.
            times = [path.stat().st_mtime for path in (self.home(role, worktree) / "session-state" / session).iterdir()]
            return max([*times, log.stat().st_mtime])
        except OSError:
            return None

    def models(self) -> list[dict]:
        """The models this account can use, asked from Copilot at most once an hour."""
        with self._models_lock:
            if not self._models or time.monotonic() - self._models_read > 3600:
                self._models = list_models()
                self._models_read = time.monotonic()
            return self._models

    def sealed_env(self) -> dict[str, str]:
        """No signed-in gh, cloud or git credentials for the commands an agent or a check runs.

        The factory pushes, merges and deploys; agents never need to.
        """
        def named(key, patterns):
            return any(fnmatch.fnmatchcase(key.upper(), pattern.upper()) for pattern in patterns)

        shown = ("COPILOT_*", *self.config["visible_env"])
        hidden = self.config["hidden_env"]
        env = {key: value for key, value in os.environ.items()
               if key.upper() not in ("COPILOT_ALLOW_ALL", "SSH_AUTH_SOCK")
               and (named(key, shown) or not named(key, hidden))}
        for variable, name in self.SEALED_FOLDERS.items():
            (self._sealed / name).mkdir(parents=True, exist_ok=True)
            env[variable] = str(self._sealed / name)
        env.update({variable: str(self._sealed / "missing") for variable in self.SEALED_FILES})
        env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", GIT_CONFIG_COUNT="1",
                   GIT_CONFIG_KEY_0="credential.helper", GIT_CONFIG_VALUE_0="", GIT_SSH_COMMAND="false", PYTHONUTF8="1",
                   PYTHONIOENCODING="utf-8")
        return env


class Notifier:
    """Runs the project's own command when a job needs someone."""

    def __init__(self, processes: Processes, config: dict, root: Path):
        self.processes, self.config, self.root = processes, config, root

    def send(self, event: dict) -> None:
        command = self.config["notify"]["command"]
        if not command or event["event"] not in self.config["notify"]["on"]:
            return
        with tempfile.TemporaryDirectory(prefix="software-factory-") as folder:
            # A title is someone else's text, and a .cmd file would parse it again. So it goes into a file.
            path = Path(folder) / "event.json"
            path.write_text(json.dumps(event, indent=2), encoding="utf-8")
            env = dict(os.environ)
            result = self.processes.run([*program(command, self.root, env), path], self.root, env=env, timeout=60)
        if result.code != 0:
            raise FactoryError(f"{command[0]} failed (exit {result.code}): {result.out.strip()[-300:]}")


def copilot_command() -> list[str]:
    found = shutil.which("copilot")
    if not found:
        raise FactoryError("Copilot CLI isn't on PATH. Install it, then run `copilot login`.")
    # The npm shim is a .cmd file, and cmd.exe would re-parse the prompt.
    loader = Path(found).parent / "node_modules" / "@github" / "copilot" / "npm-loader.js"
    if os.name == "nt" and not found.lower().endswith(".exe") and loader.is_file():
        return [shutil.which("node") or "node", str(loader)]
    return [found]


def list_models(timeout: float = 30) -> list[dict]:
    """Ask Copilot over the JSON-RPC interface that its SDK uses. It costs no credits."""
    child = subprocess.Popen(
        [*copilot_command(), "--headless", "--no-auto-update", "--stdio"], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW, start_new_session=os.name != "nt")
    timer = threading.Timer(timeout, kill_tree, [child])
    timer.start()
    try:
        ask = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "models.list", "params": {}}).encode()
        child.stdin.write(b"Content-Length: %d\r\n\r\n%b" % (len(ask), ask))
        child.stdin.flush()
        reply: dict = {}
        while reply.get("id") != 1:  # skip any notification that comes first
            size = 0
            while (line := child.stdout.readline()).strip():
                name, _, value = line.partition(b":")
                if name.lower() == b"content-length":
                    size = int(value)
            if not size:
                raise FactoryError("Copilot didn't list its models.")
            reply = json.loads(child.stdout.read(size))
        if "result" not in reply:
            raise FactoryError(f"Copilot didn't list its models: {reply.get('error', {}).get('message', 'no reason')}")
        return [{"id": model["id"], "name": model.get("name") or model["id"],
                 "price": model.get("modelPickerPriceCategory") or ""}
                for model in reply["result"]["models"] if (model.get("policy") or {}).get("state") != "disabled"]
    except (OSError, ValueError, KeyError) as error:
        raise FactoryError(f"Copilot didn't list its models: {error}") from error
    finally:
        timer.cancel()
        kill_tree(child)
        child.stdin.close()
        child.stdout.close()


def read_credits(path: Path) -> float | None:
    """None when Copilot left no figure, as it does when it's stopped."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))["totalNanoAiu"] / 1e9
    except (OSError, ValueError, KeyError, TypeError):
        return None


def extract_report(output: str, role: str) -> str:
    """The text between the report markers; the last pair wins."""
    reports = REPORT.findall(output)
    if not reports:
        raise FactoryError(f"The {role} agent finished without a report. See its log.")
    return reports[-1].strip() + "\n"


class Checks:
    """The test gate. The settings of the checkout the factory runs from decide what runs, never the branch's."""

    def __init__(self, processes: Processes, config: dict, sealed_env, root: Path, main: Path):
        self.processes, self.config, self.sealed_env = processes, config, sealed_env
        self.root, self.main = Path(root), Path(main)

    def setup(self, *, job_id: str, worktree: Path, log: Path) -> None:
        """Prepare a fresh checkout, for example by installing packages."""
        for step in self.config["setup"]:
            for command in step["run"]:
                values = self._values(step, command, worktree)
                result = self._run("setup", fill(command, values), step, worktree, job_id, log)
                if not result["ok"]:
                    raise FactoryError(f"Setup failed: {' '.join(command)}\n{result['tail'][-600:]}")

    def run(self, *, job_id: str, worktree: Path, files: list[str], log: Path,
            profile: str | None = None) -> list[dict]:
        """``profile`` leaves out the checks that are only for others. Without one, every check runs."""
        log.unlink(missing_ok=True)
        return [self._run(check["name"], command, check, worktree, job_id, log)
                for check, command in self.plan(worktree, files, profile)]

    def plan(self, worktree: Path, files: list[str], profile: str | None = None) -> list[tuple[dict, list[str]]]:
        steps = []
        for check in self.config["checks"]:
            if profile and profile not in check.get("profiles", (profile,)):
                continue
            hits = [name for name in files if matches(name, check["paths"])]
            if not hits:
                continue
            present = [self._relative(name, check["cwd"]) for name in hits if (worktree / name).is_file()]
            for command in check["run"]:
                values = self._values(check, command, worktree)
                if "files" in placeholders(command):
                    # Windows caps a command line, so pass long lists in parts.
                    steps += [(check, fill(command, {**values, "files": present[start:start + 100]}))
                              for start in range(0, len(present), 100)]
                elif "file" in placeholders(command):
                    steps += [(check, fill(command, {**values, "file": name})) for name in present]
                else:
                    steps.append((check, fill(command, values)))
        return steps

    def test(self, *, job_id: str, worktree: Path, name: str, log: Path) -> dict:
        """Run one acceptance test by itself. It counts only when the output says that it ran and passed."""
        step = self.config["acceptance_tests"]
        file = test_file(name)
        values = {**self._values(step, step["run"], worktree),
                  "test": self._relative(file, step["cwd"]) + name[len(file):]}
        try:
            return self._run(name, fill(step["run"], values), step, worktree, job_id, log, step["passed"])
        except TookTooLong as error:
            return {"name": name, "ok": False, "seconds": 60 * step["timeout_minutes"], "tail": str(error)}

    def _values(self, step: dict, command: list[str], worktree: Path) -> dict:
        values = {"main": self.main}
        if "python" in placeholders(command):
            values["python"] = venv_python(step["python"], worktree, self.root, self.main)
            if not values["python"].is_relative_to(worktree):
                for root in {self.root, self.main}:
                    refuse_editable(values["python"], root)
        return values

    @staticmethod
    def _relative(name: str, cwd: str) -> str:
        relative = os.path.relpath(name, cwd).replace(os.sep, "/")
        return f"./{relative}" if relative.startswith("-") else relative  # never let a file name pass as an option

    def _run(self, name: str, command: list[str], step: dict, worktree: Path, job_id: str, log: Path,
             passed: str = "") -> dict:
        cwd = worktree / step["cwd"]
        if not cwd.is_dir():
            return {"name": name, "ok": False, "seconds": 0, "tail": f"The folder {step['cwd']} doesn't exist."}
        # CI turns off watch modes and prompts in most tools.
        env = {**self.sealed_env(), "CI": "true"}
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(f"\n===== {name}: {' '.join(command)}\n")
        started = time.monotonic()
        result = self.processes.run(program(command, cwd, env), cwd, job_id=job_id, env=env, log=log,
                                    timeout=60 * step["timeout_minutes"])
        ok = result.code == 0 and bool(re.search(passed, result.out))
        return {"name": name, "ok": ok, "seconds": int(time.monotonic() - started),
                "tail": "\n".join(result.out.rstrip().splitlines()[-40:])}
