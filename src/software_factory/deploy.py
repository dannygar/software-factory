"""Deployment: what a change ships, where, and running the project's own commands from a clean checkout."""

from __future__ import annotations

import fnmatch
import json
import os
import posixpath
import re
import shutil
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath

from .core import FactoryError, matches
from .project import fill, placeholders
from .tools import Git, Processes, program, venv_python


# Beside each copied azd .env: how it was before the deploy.
BEFORE = ".env.before"
# Programs that are given a script to run, and how those scripts end.
RUNNERS = re.compile(r"python[\d.]*|pwsh|powershell|node|bash|sh|zsh|ruby|perl", re.I)
SCRIPTS = (".ps1", ".py", ".sh", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl")


def is_azd(name: str) -> bool:
    """azd refuses a .azure folder that is a link, so a deploy works on a copy of it."""
    return Path(name).name == ".azure"


def env_lines(path: Path) -> dict[str, str]:
    """An azd .env file's lines by key. azd writes each value on one line."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return {line.split("=", 1)[0]: line for line in lines if "=" in line}


def names(config: dict) -> list[str]:
    return [env["name"] for env in config["deploy"]["environments"]]


def environment(config: dict, name: str) -> dict:
    for env in config["deploy"]["environments"]:
        if env["name"] == name:
            return env
    raise FactoryError(f"There is no environment called {name} in the settings.")


def planned(choice: str) -> list[str]:
    return [] if choice in ("ask", "none") else choice.split(",")


def plan(config: dict, files: list[str]) -> dict:
    """Which targets a change needs in each environment, and what a person must do by hand."""
    rules = config["deploy"]
    shipped = [path for path in files if not matches(path, rules["ignore_paths"])]
    result = {"targets": {env: [] for env in names(config)}, "skipped": {env: [] for env in names(config)}}
    for target in rules["targets"]:
        if any(matches(path, target["paths"]) for path in shipped):
            for env in names(config):
                result["targets" if env in target["environments"] else "skipped"][env].append(target["name"])
    result["manual"] = [text for pattern, text in rules["manual_paths"].items()
                        if any(matches(path, [pattern]) for path in shipped)]
    return result


def over_limits(target: str, limits: dict, found: dict | None, before: dict | None) -> list[str]:
    """Which limits the numbers of a target break. Numbers that aren't there break them too."""
    if found is None:
        return [f"{target} gave no numbers"]
    wrong = []
    for name, limit in limits.items():
        if name not in found:
            wrong.append(f"{target} doesn't say {name}")
            continue
        value, old = found[name], (before or {}).get(name)
        if "max" in limit and value > limit["max"]:
            wrong.append(f"{name} of {target} is {value:g}, over {limit['max']:g}")
        if "min" in limit and value < limit["min"]:
            wrong.append(f"{name} of {target} is {value:g}, under {limit['min']:g}")
        # Without a number from before there is nothing to compare with, as at the very first deploy.
        if "max_increase" in limit and old is not None and value - old > limit["max_increase"]:
            wrong.append(f"{name} of {target} went from {old:g} to {value:g}, up by more than "
                         f"{limit['max_increase']:g}")
    return wrong


def scripts(config: dict) -> list[str]:
    """The project's files that the deploy commands run, as far as the commands name them outright."""
    found = set()
    for target in config["deploy"]["targets"]:
        verify, back = target.get("verify", {}), target.get("rollback", {})
        for command in (*map(target.get, ("before", "run", "after")), verify.get("run"), verify.get("metrics"),
                        back.get("run")):
            name = _script(command) if command else ""
            path = posixpath.normpath(name.replace("\\", "/"))
            if name and "{" not in name and not path.startswith(("/", "~", "../")) and not PureWindowsPath(name).drive:
                found.add(path)
    return sorted(found)


def _script(command: list[str]) -> str:
    """The script that a command starts, or nothing when it runs a program or code of its own."""
    first, *rest = command
    if first != "{python}" and not RUNNERS.fullmatch(PureWindowsPath(first).stem):
        return first if "/" in first or "\\" in first else ""
    for part in rest:
        if part.lower() in ("-c", "-m", "-command"):
            return ""
        if part.lower().endswith(SCRIPTS):
            return part
    return ""


class Deployer:
    def __init__(self, processes: Processes, config: dict, git: Git, worktree_root: Path, root: Path, main: Path):
        self.processes, self.config, self.git = processes, config, git
        self.root, self.main = Path(root), Path(main)
        self.folder = Path(worktree_root) / "_deploy"

    @contextmanager
    def _checkout(self, commit: str):
        """A clean checkout of a commit, with the project's linked folders in it."""
        links = [self.folder / link for link in self.config["deploy"]["links"]]
        # A crash can leave links behind. They must be gone before the checkout is cleaned,
        # or cleaning could reach the folders they point at.
        self._unlink(links)
        self._return_copies()
        left = [str(link) for link in links if link.is_symlink() or link.is_junction()]
        if left:
            raise FactoryError(f"Remove {', '.join(left)} by hand. It links to a folder in your main checkout.")
        self.git.checkout_release(self.folder, commit)
        try:
            for name in self.config["deploy"]["links"]:
                self._copy(name) if is_azd(name) else self._link(name)
            yield
        finally:
            self._unlink(links)
            self._return_copies()

    def deploy(self, *, job_id: str, env: str, commit: str, targets: list[str], log: Path,
               percent: dict[str, int] | None = None) -> str:
        """Ship ``targets`` to ``env`` from ``commit``. Returns a one-line result; raises on failure.

        ``percent`` says how much traffic a target gets that is promoted in steps.
        """
        percent = percent or {}
        chosen = [target for target in self.config["deploy"]["targets"] if target["name"] in targets]
        with self._checkout(commit):
            # Every check comes before the first deploy, so a refusal can't stop it halfway.
            for target in chosen:
                self._step("before", target, env, commit, job_id, log)
            for target in chosen:
                self._step("run", target, env, commit, job_id, log, {"percent": percent.get(target["name"], 100)})
                self._step("after", target, env, commit, job_id, log)
        return "Deployed " + ", ".join(
            target["name"] + (f" for {percent[target['name']]}%" if target["name"] in percent else "")
            for target in chosen) + "."

    def roll_back(self, *, job_id: str, env: str, commit: str, targets: list[str], log: Path) -> None:
        """Run each target's own way back, from a clean checkout of the version to go back to."""
        with self._checkout(commit):
            for target in self.config["deploy"]["targets"]:
                if target["name"] in targets:
                    self._step("rollback", {**target, "rollback": target["rollback"]["run"]}, env, commit, job_id, log,
                               {"previous": commit})

    def _watcher(self, env: str) -> Deployer:
        """The same, in a checkout of its own: a deploy elsewhere resets the shared one at any moment."""
        found = Deployer(self.processes, self.config, self.git, self.folder.parent, self.root, self.main)
        found.folder = self.folder.with_name(f"_watch-{env}")
        return found

    def check(self, *, job_id: str, env: str, commit: str, target: dict, before: dict | None, log: Path) -> list[str]:
        """What is wrong with a target where it runs. A check that can't run says so, which is just as bad."""
        rules, wrong, watcher = target["verify"], [], self._watcher(env)
        try:
            with watcher._checkout(commit):
                if "run" in rules:
                    result = watcher._run(rules["run"], target, env, commit, job_id, log)
                    if result.code:
                        wrong.append(f"the check of {target['name']} failed (exit {result.code})")
                if "metrics" in rules:
                    found = watcher._numbers(target, env, commit, job_id, log)
                    wrong += over_limits(target["name"], rules["limits"], found, before)
        except FactoryError as error:
            wrong.append(f"the check of {target['name']} couldn't run: {str(error)[:200]}")
        return wrong

    def measure(self, *, job_id: str, env: str, commit: str, target: dict, log: Path) -> dict | None:
        """The numbers before a deploy, to compare with. None when there are none, as before the very first one."""
        watcher = self._watcher(env)
        try:
            with watcher._checkout(commit):
                return watcher._numbers(target, env, commit, job_id, log)
        except FactoryError:
            return None

    def _numbers(self, target: dict, env: str, commit: str, job_id: str, log: Path) -> dict[str, float] | None:
        """What a target's metrics command prints: one JSON object of numbers. None for anything else."""
        result = self._run(target["verify"]["metrics"], target, env, commit, job_id, log)
        try:
            found = json.loads(result.out[result.out.index("{"):])
        except ValueError:
            return None
        numbers = isinstance(found, dict) and all(type(value) in (int, float) for value in found.values())
        return found if numbers and not result.code else None

    def _run(self, command: list[str], target: dict, env: str, commit: str, job_id: str, log: Path,
             more: dict | None = None):
        values = {**environment(self.config, env)["vars"], "env": env, "target": target["name"], "commit": commit,
                  "main": self.main, **(more or {})}
        if "python" in placeholders(command):
            values["python"] = venv_python(target["python"], self.root, self.main)
        variables = self._variables()
        return self.processes.run(
            program(fill(command, values), self.folder, variables), self.folder, job_id=job_id, env=variables, log=log,
            timeout=60 * self.config["deploy"]["timeout_minutes"])

    def _step(self, kind: str, target: dict, env: str, commit: str, job_id: str, log: Path,
              more: dict | None = None) -> None:
        if kind not in target:
            return
        title = {"before": "Checking", "run": "Deploying", "after": "Verifying", "rollback": "Rolling back"}[kind]
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(f"\n===== {title} {target['name']} in {env} at {commit[:8]}\n")
        result = self._run(target[kind], target, env, commit, job_id, log, more)
        if result.code != 0:
            raise FactoryError({
                "before": f"The check before deploying {target['name']} refused (exit {result.code}). Nothing shipped.",
                "run": f"{target['name']} failed to deploy (exit {result.code}). Nothing after it ran.",
                "after": f"{target['name']} was deployed, but verifying it failed (exit {result.code}). Check {env}.",
                "rollback": f"{target['name']} failed to roll back (exit {result.code}).",
            }[kind])

    def _variables(self) -> dict[str, str]:
        hidden = self.config["deploy"]["unset_env"]
        return {key: value for key, value in os.environ.items()
                if not any(fnmatch.fnmatchcase(key.upper(), pattern.upper()) for pattern in hidden)}

    def _copy(self, name: str) -> None:
        source, copy = self.main / name, self.folder / name
        if not source.is_dir():
            raise FactoryError(f"deploy.links names {name}, but {source} isn't a folder.")
        if copy.exists():
            raise FactoryError(f"{copy} already exists, so {name} can't be copied there.")
        copy.mkdir(parents=True)
        # First, because it also marks the copy as the factory's own.
        for env in source.glob("*/.env"):
            (copy / env.parent.name).mkdir()
            shutil.copy2(env, copy / env.parent.name / BEFORE)
        shutil.copytree(source, copy, dirs_exist_ok=True)

    def _return_copies(self) -> None:
        """Save what azd changed to the main checkout, then remove the copies: they hold secrets.

        Also runs before a deploy, for a copy that a crash left behind.
        """
        for name in filter(is_azd, self.config["deploy"]["links"]):
            copy = self.folder / name
            ours = copy.is_dir() and (any(copy.glob(f"*/{BEFORE}")) or not any(copy.iterdir()))
            if not ours:
                continue
            for before in copy.glob(f"*/{BEFORE}"):
                target = self.main / name / before.parent.name / ".env"
                old, new, current = env_lines(before), env_lines(before.with_name(".env")), env_lines(target)
                # Someone may have changed a value in the main checkout meanwhile. Theirs stays.
                changed = {key: line for key, line in new.items()
                           if line != old.get(key) and current.get(key) == old.get(key)}
                if changed:
                    temp = target.with_name(".env.factory-tmp")
                    temp.write_text("\n".join({**current, **changed}.values()) + "\n", encoding="utf-8", newline="\n")
                    os.replace(temp, target)
            shutil.rmtree(copy)

    def _link(self, name: str) -> None:
        """Make an ignored folder of the main checkout, such as cloud settings, appear in this one."""
        source, link = self.main / name, self.folder / name
        if not source.is_dir():
            raise FactoryError(f"deploy.links names {name}, but {source} isn't a folder.")
        if link.exists():
            raise FactoryError(f"{link} already exists, so {name} can't be linked there.")
        link.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(source), str(link))
            return
        # An ignore rule that ends in a slash doesn't cover a symlink.
        exclude = Path(self.git("rev-parse", "--path-format=absolute", "--git-path", "info/exclude"))
        exclude.parent.mkdir(parents=True, exist_ok=True)
        known = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
        if f"/{name}\n" not in known:
            exclude.write_text(f"{known.rstrip()}\n/{name}\n".lstrip(), encoding="utf-8")
        link.symlink_to(source, target_is_directory=True)

    @staticmethod
    def _unlink(links: list[Path]) -> None:
        for link in links:
            if link.is_symlink():
                link.unlink()
            elif link.is_junction():
                os.rmdir(link)  # removes the junction and never touches what it points at
