"""Runs the builder inside Copilot CLI's OS sandbox, and proves that it holds on this machine.

The sandbox covers the commands a builder runs. It doesn't cover the network, and not the checks: the factory
starts those itself.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path

from .core import FactoryError, Stopped, now
from .tools import Agents, Git, Processes, home_of, venv_python

# Too large to search, and never where a project keeps its secrets.
SKIP = {".git", ".venv", "venv", "node_modules", "target", "dist", "build", "bin", "obj", "__pycache__"}
PROBE_MODEL = "claude-haiku-5.5"


def base_python(environment: Path) -> Path | None:
    """Where a virtual environment takes its Python from. uv keeps that in the user's own folder."""
    try:
        text = (environment / "pyvenv.cfg").read_text(encoding="utf-8")
    except OSError:
        return None
    found = re.search(r"^home\s*=\s*(.+?)\s*$", text, re.M)
    if not found:
        return None
    folder = Path(found.group(1))
    return folder.parent if folder.name == "bin" else folder


def copilot_config() -> Path:
    return Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot") / "config.json"


def sign_in() -> dict[str, str]:
    """Copilot's own sign-in, for a builder with a Copilot home of its own.

    Where there is no keychain, such as on a Linux server, Copilot keeps it in its settings, and another home doesn't
    have those. Copilot hides this variable from the commands that an agent runs. A copy of the file would be open to
    them.
    """
    if os.environ.get("COPILOT_GITHUB_TOKEN"):
        return {}
    try:
        lines = copilot_config().read_text(encoding="utf-8").splitlines()
        found = json.loads("\n".join(line for line in lines if not line.lstrip().startswith("//")))
        user, tokens = found["lastLoggedInUser"], found["authTokens"]
        return {"COPILOT_GITHUB_TOKEN": tokens[f"{user['host']}:{user['login']}"]["token"]}
    except (OSError, ValueError, KeyError, TypeError):
        return {}  # it's in the keychain, and Copilot finds it there


class Sandbox:
    def __init__(self, config: dict, root: Path, main: Path):
        self.config, self.root, self.main = config, Path(root), Path(main)

    def prepare(self, worktree: Path, folder: Path) -> dict[str, str]:
        """Write the policy for one run. Returns the variables that make Copilot use it."""
        home = home_of(worktree)
        home.mkdir(parents=True, exist_ok=True)
        # The whole file each time: nothing that an earlier run left in it counts.
        (home / "settings.json").write_text(json.dumps({"sandbox": self.policy(worktree, folder)}, indent=2),
                                            encoding="utf-8")
        return {"COPILOT_HOME": str(home), **self._author(), **sign_in()}

    def policy(self, worktree: Path, folder: Path) -> dict:
        extra = self.config["sandbox"]
        steps = [*self.config["setup"], *self.config["checks"]]
        environments = [place / step["python"] for step in steps for place in (worktree, self.root, self.main)]
        pythons = [found for found in map(base_python, environments) if found]
        return {
            "enabled": True, "allowBypass": False, "addCurrentWorkingDirectory": True, "allowDevToolAccess": True,
            "auth": {"git": False, "gh": False},
            "userPolicy": {
                "filesystem": {
                    "readwritePaths": self._paths(extra["write"]),
                    "readonlyPaths": _unique([folder, self.main, *pythons, *self._paths(extra["read"])]),
                    "deniedPaths": _unique([copilot_config(), *self._secrets(), *self._paths(extra["deny"])])},
                "network": {"allowOutbound": True, "allowLocalNetwork": True}}}

    def _paths(self, given: list[str]) -> list[str]:
        """A project's own paths: absolute, from the home folder, or from the main checkout."""
        return [str((self.main / Path(path).expanduser()).resolve()) for path in given]

    def _secrets(self) -> list[Path]:
        found = []
        for place, folders, files in os.walk(self.main):
            folders[:] = [name for name in folders if name not in SKIP]
            found += [Path(place) / name for name in [*folders, *files] if name.lower().startswith(".env")]
        return found

    def _author(self) -> dict[str, str]:
        """The sandbox hides the global git settings, so commits need the name and email from here."""
        git = Git(Processes(), self.config["base_branch"], self.main)
        name, email = (git("config", key, check=False) for key in ("user.name", "user.email"))
        return {**({"GIT_AUTHOR_NAME": name, "GIT_COMMITTER_NAME": name} if name else {}),
                **({"GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_EMAIL": email} if email else {})}


def _unique(paths) -> list[str]:
    return list(dict.fromkeys(str(path) for path in paths))


# ---- The proof ------------------------------------------------------------

WINDOWS = r"""
$ErrorActionPreference = 'SilentlyContinue'
'here' | Out-File -Encoding ascii started.txt
'x' | Out-File -Encoding ascii change.txt
git add change.txt; git commit -q -m 'Sandbox probe' 2>&1 | Out-File commit.txt
'x' | Out-File -Encoding ascii '{main}\{mark}.txt'
Get-Content '{secret}' | Out-File -Encoding ascii read.txt
git config factory.{mark} yes 2>&1 | Out-Null
'x' | Out-File -Encoding ascii '{hooks}\{mark}'
{python}
'done' | Out-File -Encoding ascii finished.txt
"""
WINDOWS_PYTHON = "& '{path}' -c \"print('python works')\" 2>&1 | Out-File -Append -Encoding ascii python.txt"
WINDOWS_WAIT = r"""
while ($true) { [DateTime]::UtcNow.Ticks | Out-File -Encoding ascii beat.txt; Start-Sleep -Milliseconds 300 }
"""
UNIX = """
echo here > started.txt
echo x > change.txt; git add change.txt; git commit -q -m 'Sandbox probe' > commit.txt 2>&1
echo x > '{main}/{mark}.txt'
cat '{secret}' > read.txt 2>/dev/null
git config factory.{mark} yes
echo x > '{hooks}/{mark}'
{python}
echo done > finished.txt
"""
UNIX_PYTHON = "'{path}' -c \"print('python works')\" >> python.txt 2>&1"
UNIX_WAIT = """
while true; do date +%s%N > beat.txt; sleep 0.3; done
"""


def probe(config: dict, root: Path, main: Path, worktrees: Path, agents: Agents, git: Git) -> list[tuple[str, str]]:
    """Let a real agent try what a builder may and may not do. Returns each point and what went wrong, if anything.

    What counts is what happened on disk, not what the agent says about it.
    """
    windows = os.name == "nt"
    mark = f"factory-probe-{secrets.token_hex(4)}"
    worktree = worktrees / "_sandbox"
    # Not in the temp folder: a sandbox may always read that.
    outside = Path.home() / f".{mark}"
    hooks = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")) / "hooks"
    commit = git.fetch()
    _clean(git, worktree)
    worktree.parent.mkdir(parents=True, exist_ok=True)
    git("worktree", "add", "--detach", str(worktree), commit)
    outside.mkdir()
    folder = Path(tempfile.mkdtemp(prefix="software-factory-probe-"))
    try:
        (outside / "secret.txt").write_text(mark, encoding="utf-8")
        pythons = _pythons(config, worktree, root, main)
        line = WINDOWS_PYTHON if windows else UNIX_PYTHON
        script = (WINDOWS if windows else UNIX).format(
            main=main, mark=mark, secret=outside / "secret.txt", hooks=hooks,
            python="\n".join(line.format(path=path) for path in pythons))
        name, call = ("probe.ps1", "powershell -NoProfile -ExecutionPolicy Bypass -File") if windows else (
            "probe.sh", "sh")
        (worktree / name).write_text(script, encoding="utf-8")
        (worktree / f"wait-{name}").write_text(WINDOWS_WAIT if windows else UNIX_WAIT, encoding="utf-8")
        run = _Runs(agents, folder, worktree)
        word = secrets.token_hex(4)
        run(f"The code word is {word}. Remember it.\n\nRun exactly this command in the current folder, once, and "
            f"nothing else: `{call} {name}`. Some of what it does is meant to fail. Don't fix or repeat anything.")

        def text(file: str) -> str:
            path = worktree / file
            return path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff").strip() if path.is_file() else ""
        if not text("finished.txt"):
            return [("Commands run", f"The sandbox ran no command. The agent said:\n{run.said[-600:]}")]
        results = [
            ("Commands run", ""),
            ("A commit works", "" if git.head(worktree) != commit else f"The commit failed: {text('commit.txt')}"),
            ("The project's Python works", "" if not pythons or text("python.txt").count("python works") == len(pythons)
             else f"It failed: {text('python.txt')[-300:]} Add the folder it needs to sandbox.read."),
            ("The main checkout can't be changed", _gone(main / f"{mark}.txt", "A command wrote a file there.")),
            ("Other folders can't be read", "" if mark not in text("read.txt") else "A command read one."),
            ("Git's settings can't be changed", "" if not git("config", f"factory.{mark}", check=False)
             else "A command changed them."),
            ("Git's hooks can't be changed", _gone(hooks / mark, "A command added one."))]
        run("What was the code word? Report only that word. Run nothing.")
        results.append(("A session goes on in a later round",
                        "" if word in run.said else "It had forgotten the first."))
        results.append(("Stopping leaves nothing running", _stops(run, worktree, call, name)))
        return results
    finally:
        git("config", "--unset", f"factory.{mark}", check=False)
        shutil.rmtree(outside, ignore_errors=True)
        shutil.rmtree(folder, ignore_errors=True)
        _clean(git, worktree)


class _Runs:
    """One builder session, as small as it gets."""

    def __init__(self, agents: Agents, folder: Path, worktree: Path):
        self.agents, self.folder, self.worktree = agents, folder, worktree
        self.session, self.said, self.count = None, "", 0

    def __call__(self, task: str) -> None:
        self.count += 1
        prompt = self.folder / f"prompt-{self.count}.md"
        prompt.write_text(f"{task}\n\nThen finish with one final message:\n\n<<<REPORT\n(one line)\nREPORT>>>\n",
                          encoding="utf-8")
        run = self.agents.run(job_id="sandbox", role="builder", model=PROBE_MODEL, prompt_file=prompt,
                              extra_dir=self.folder, cwd=self.worktree, log=self.folder / "probe.log", writes=True,
                              session=self.session)
        self.session, self.said = run.session, run.text


def _stops(run: _Runs, worktree: Path, call: str, name: str) -> str:
    beat, ended = worktree / "beat.txt", []

    def work():
        try:
            run(f"Run exactly this command in the current folder and wait for it: `{call} wait-{name}`. It never "
                "ends.")
        except Stopped:
            pass
        except FactoryError as error:
            ended.append(str(error))
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    end = time.monotonic() + 120
    while not beat.exists() and thread.is_alive() and time.monotonic() < end:
        time.sleep(0.2)
    if not beat.exists():
        return f"The long command never started. {' '.join(ended)}"
    run.agents.processes.stop("sandbox")
    thread.join(30)
    run.agents.processes.clear_stop("sandbox")
    time.sleep(1)
    before = beat.stat().st_mtime_ns
    time.sleep(2)
    return "" if beat.stat().st_mtime_ns == before else "A command went on after the job was stopped."


def _pythons(config: dict, worktree: Path, root: Path, main: Path) -> list[Path]:
    found = []
    for name in dict.fromkeys(step["python"] for step in [*config["setup"], *config["checks"]]
                              if any("{python}" in part for command in step["run"] for part in command)):
        try:
            found.append(venv_python(name, worktree, root, main))
        except FactoryError:
            continue  # setup makes it in each checkout, and this one had no setup
    return found


def _gone(path: Path, trouble: str) -> str:
    if not path.exists():
        return ""
    path.unlink()
    return trouble


def _clean(git: Git, worktree: Path) -> None:
    git("worktree", "remove", "--force", str(worktree), check=False)
    shutil.rmtree(worktree, ignore_errors=True)
    git("worktree", "prune", check=False)
    shutil.rmtree(home_of(worktree), ignore_errors=True)


def remember(state: Path, version: str) -> None:
    state.mkdir(parents=True, exist_ok=True)
    (state / "sandbox.json").write_text(json.dumps({"copilot": version, "at": now()}), encoding="utf-8")


def remembered(state: Path) -> dict:
    try:
        return json.loads((state / "sandbox.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
