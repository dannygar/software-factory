"""``factory init``: writes a project's settings, guessing its checks from the files it finds."""

from __future__ import annotations

import json
from pathlib import Path

from . import hve
from .core import FactoryError
from .project import PACKAGE, git_output, github_repo

SCRIPTS = ("lint", "typecheck", "type-check", "test", "build")
# A starting point for files that a person should always merge. The project knows better.
SENSITIVE = ["*auth*", "*secret*", "*credential*", "*payment*", "*billing*", "*migrations/*", "*Dockerfile*",
             "*.tf", "*.bicep"]
# Small jobs took 27 to 220 credits, so these stop only what has gone wrong.
NEW_LIMITS = {"job_credits": 2000, "day_credits": 6000, "job_minutes": 480}
NEW_RECOVERY = {"on": True, "max_replans": 2}
NEW_RETRIES = {"times": 2, "wait_seconds": [60, 300]}
NEW_EVIDENCE = {"require": ["built", "reviewed"], "critical": ["built", "tested", "reviewed"]}
NEW_EXECUTION = {"profile": "auto", "research": "adaptive", "critique": "adaptive", "refine": "never"}
SKIP = {"node_modules", "vendor", "dist", "build", "target", "bin", "obj", "factory"}


def detect(root: Path) -> tuple[list[dict], list[dict]]:
    """Checks and setup steps for the project root and each folder directly inside it."""
    checks, setup = [], []
    folders = [root, *sorted(path for path in root.iterdir()
                             if path.is_dir() and not path.name.startswith(".") and path.name not in SKIP)]
    for folder in folders:
        top = folder == root
        where = {} if top else {"cwd": folder.name}
        base = {"paths": ["*"] if top else [f"{folder.name}/*"], **where}
        prefix = "" if top else f"{folder.name} "
        if (folder / "package.json").is_file():
            install, commands = _node(folder)
            if commands:
                setup.append({"run": install, **where})
                checks.append({"name": f"{prefix}node", **base, "run": commands})
        if _has_pytest(folder) and (top or _is_python_project(folder)):
            run = "uv run pytest -q" if (folder / "uv.lock").is_file() else "{python} -m pytest -q"
            venv = {} if top or "{python}" not in run else {"python": f"{folder.name}/.venv"}
            checks.append({"name": f"{prefix}python", **base, **venv, "run": [run]})
        if (folder / "go.mod").is_file():
            checks.append({"name": f"{prefix}go", **base, "run": ["go vet ./...", "go test ./..."]})
        if (folder / "Cargo.toml").is_file():
            checks.append({"name": f"{prefix}rust", **base, "run": ["cargo test"]})
        if any(folder.glob("*.sln")) or any(folder.glob("*.slnx")) or any(folder.glob("*.csproj")):
            checks.append({"name": f"{prefix}dotnet", **base, "run": ["dotnet test"]})
    return checks, setup


def acceptance(root: Path, checks: list[dict]) -> dict | None:
    """Settings for tests by someone other than the builder. Only for pytest, whose answer is sure to be read right."""
    found = [check for check in checks if "pytest" in check["run"][0]]
    if len(found) != 1 or not (root / found[0].get("cwd", ".") / "tests").is_dir():
        return None
    check, where = found[0], {key: found[0][key] for key in ("cwd", "python") if key in found[0]}
    folder = f"{check['cwd']}/" if "cwd" in check else ""
    return {"paths": [f"{folder}tests/*"], "run": f"{check['run'][0]} {{test}}", "passed": "[1-9][0-9]* passed",
            "config": ["*conftest.py", "*pyproject.toml", "*pytest.ini", "*tox.ini", "*setup.cfg"], **where}


def _node(folder: Path) -> tuple[str, list[str]]:
    try:
        scripts = json.loads((folder / "package.json").read_text(encoding="utf-8-sig")).get("scripts") or {}
    except (ValueError, AttributeError):
        scripts = {}
    for lock, tool, install in (("pnpm-lock.yaml", "pnpm", "pnpm install --frozen-lockfile"),
                                ("yarn.lock", "yarn", "yarn install --frozen-lockfile"),
                                ("bun.lock", "bun", "bun install --frozen-lockfile"),
                                ("package-lock.json", "npm", "npm ci")):
        if (folder / lock).is_file():
            break
    else:
        tool, install = "npm", "npm install --no-package-lock"
    return install, [f"{tool} run {name}" for name in SCRIPTS
                     if name in scripts and "no test specified" not in scripts[name]]


def _is_python_project(folder: Path) -> bool:
    """A folder of tests alone belongs to the project above it."""
    return any((folder / name).is_file() for name in ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt"))


def _has_pytest(folder: Path) -> bool:
    if (folder / "pytest.ini").is_file() or (folder / "conftest.py").is_file():
        return True
    project = folder / "pyproject.toml"
    if project.is_file() and "pytest" in project.read_text(encoding="utf-8", errors="replace"):
        return True
    return any((folder / "tests").glob("test_*.py"))


def init(root: Path) -> list[str]:
    """Create what's missing and leave what exists. Returns what happened, one line each."""
    if not github_repo(root):
        raise FactoryError("The factory works through GitHub issues, and this repository's origin isn't on GitHub.")
    base = git_output(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").removeprefix("origin/") or "main"
    checks, setup = detect(root)
    trouble, tests = hve.problem(), acceptance(root, checks)
    config = {"base_branch": base, "merge": {"auto": False}, **({"setup": setup} if setup else {}), "checks": checks,
              **({"hve": {"rpi": True}} if hve.find() and not trouble else {}),
              "human_required": {"paths": SENSITIVE}, "limits": NEW_LIMITS, "sandbox": {"builder": True},
              "second_opinion": {"risks": ["medium", "high"]}, "decisions": {"write": True},
              "execution": NEW_EXECUTION, "evidence": NEW_EVIDENCE,
              "recovery": NEW_RECOVERY, "retries": NEW_RETRIES, "knowledge": {"propose": True},
              **({"acceptance_tests": tests} if tests else {}),
              "deploy": {"environments": [], "targets": [], "irreversible_paths": ["*migrations/*"]}}
    files = {
        "factory/config.json": json.dumps(config, indent=2) + "\n",
        "factory/project.md": (PACKAGE / "templates" / "project.md").read_text(encoding="utf-8"),
        ".github/skills/factory/SKILL.md": (PACKAGE / "templates" / "SKILL.md").read_text(encoding="utf-8"),
    }
    done, fresh = [], not (root / "factory" / "config.json").exists()
    for name, text in files.items():
        path = root / name
        if path.exists():
            done.append(f"kept     {name}")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        done.append(f"created  {name}")
    ignore = root / ".gitignore"
    known = ignore.read_text(encoding="utf-8") if ignore.is_file() else ""
    if "/factory/jobs/" not in known.splitlines():
        with open(ignore, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(("" if not known or known.endswith("\n") else "\n") + "/factory/jobs/\n")
        done.append("updated  .gitignore")
    found = ", ".join(check["name"] for check in checks)
    done.append(f"\nChecks found: {found}." if found else "\nNo tests found. Add your commands to `checks`.")
    if fresh and not tests:
        done.append("\nThe builder writes the tests that judge its own work here. With `acceptance_tests`, another "
                    "agent writes them first. `factory guide` says how to set it up.")
    if fresh and "hve" in config:
        done.append("\nHVE Core is installed, so jobs use its RPI skills. Whoever runs the factory here needs it "
                    "too. To do without, set hve.rpi to false in factory/config.json.")
    elif fresh and trouble:
        done.append(f"\n{trouble}, so jobs won't use its RPI skills. Update it and the factory, then set hve.rpi to "
                    "true in factory/config.json.")
    return done
