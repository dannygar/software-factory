"""Deployment: what a change ships, where, and running the project's own commands from a clean checkout."""

from __future__ import annotations

import fnmatch
import os
import shutil
from pathlib import Path

from .core import FactoryError, matches
from .project import fill, placeholders
from .tools import Git, Processes, program, venv_python


# Beside each copied azd .env: how it was before the deploy.
BEFORE = ".env.before"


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


class Deployer:
    def __init__(self, processes: Processes, config: dict, git: Git, worktree_root: Path, root: Path, main: Path):
        self.processes, self.config, self.git = processes, config, git
        self.root, self.main = Path(root), Path(main)
        self.folder = Path(worktree_root) / "_deploy"

    def deploy(self, *, job_id: str, env: str, commit: str, targets: list[str], log: Path) -> str:
        """Ship ``targets`` to ``env`` from ``commit``. Returns a one-line result; raises on failure."""
        links = [self.folder / link for link in self.config["deploy"]["links"]]
        # A crash can leave links behind. They must be gone before the checkout is cleaned,
        # or cleaning could reach the folders they point at.
        self._unlink(links)
        self._return_copies()
        left = [str(link) for link in links if link.is_symlink() or link.is_junction()]
        if left:
            raise FactoryError(f"Remove {', '.join(left)} by hand. It links to a folder in your main checkout.")
        self.git.checkout_release(self.folder, commit)
        chosen = [target for target in self.config["deploy"]["targets"] if target["name"] in targets]
        try:
            for name in self.config["deploy"]["links"]:
                self._copy(name) if is_azd(name) else self._link(name)
            # Every check comes before the first deploy, so a refusal can't stop it halfway.
            for target in chosen:
                self._step("before", target, env, commit, job_id, log)
            for target in chosen:
                self._step("run", target, env, commit, job_id, log)
                self._step("after", target, env, commit, job_id, log)
        finally:
            self._unlink(links)
            self._return_copies()
        return f"Deployed {', '.join(target['name'] for target in chosen)}."

    def _step(self, kind: str, target: dict, env: str, commit: str, job_id: str, log: Path) -> None:
        if kind not in target:
            return
        command = target[kind]
        values = {**environment(self.config, env)["vars"], "env": env, "target": target["name"], "commit": commit,
                  "main": self.main}
        if "python" in placeholders(command):
            values["python"] = venv_python(target["python"], self.root, self.main)
        variables = self._variables()
        title = {"before": "Checking", "run": "Deploying", "after": "Verifying"}[kind]
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(f"\n===== {title} {target['name']} in {env} at {commit[:8]}\n")
        result = self.processes.run(
            program(fill(command, values), self.folder, variables), self.folder, job_id=job_id, env=variables, log=log,
            timeout=60 * self.config["deploy"]["timeout_minutes"])
        if result.code != 0:
            raise FactoryError({
                "before": f"The check before deploying {target['name']} refused (exit {result.code}). Nothing shipped.",
                "run": f"{target['name']} failed to deploy (exit {result.code}). Nothing after it ran.",
                "after": f"{target['name']} was deployed, but verifying it failed (exit {result.code}). Check {env}.",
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
