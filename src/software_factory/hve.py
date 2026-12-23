"""HVE Core's Research, Plan, Implement, Review (RPI) skills, handed to the agents as files.

The factory reads the installed skills once, when it starts. Agents never get Copilot's own skill
tool: a skill in the job's checkout would replace an installed one with the same name, and a branch
could then rewrite the instructions of its own reviewers.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from .core import FactoryError
from .project import PACKAGE

# Which skill each role works by.
ROLES = {"researcher": "rpi-research", "spec": "rpi-plan", "critic": "rpi-plan-critique", "builder": "rpi-implement",
         "reviewer-code": "rpi-review"}
INSTALL = "copilot plugin marketplace add microsoft/hve-core, then copilot plugin install hve-core@hve-core"
PLACES = (".github/skills/rpi", "skills/rpi", "rpi", ".")


@dataclass(frozen=True)
class Skill:
    name: str
    files: dict[str, str]
    notes: str


def notes(role: str) -> str:
    """How the skill's method fits this factory: what holds for every phase, then for this one."""
    found = [PACKAGE / "briefs" / "rpi" / f"{name}.md" for name in ("every-phase", role)]
    return "\n\n".join(path.read_text(encoding="utf-8").strip() for path in found if path.is_file())


def find(folder: str = "", root: Path = Path(".")) -> Path | None:
    """The folder that holds the rpi-* skills: the one from the settings, or the installed plugin's."""
    if folder:
        plugins = [root / Path(folder).expanduser()]
    else:
        home = Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot")
        plugins = sorted((home / "installed-plugins").glob("*/*"))
    return next((plugin / place for plugin in plugins for place in PLACES
                 if (plugin / place / "rpi-plan" / "SKILL.md").is_file()), None)


def version(skills: Path) -> str:
    for folder in list(skills.resolve().parents)[:4]:
        try:
            return json.loads((folder / "plugin.json").read_text(encoding="utf-8"))["version"]
        except (OSError, ValueError, KeyError):
            continue
    return "unknown version"


def load(config: dict, root: Path) -> dict[str, Skill]:
    """The skill for each role that works by one. Empty when the project doesn't use RPI."""
    if not config["hve"]["rpi"]:
        return {}
    where = find(config["hve"]["folder"], root)
    if not where:
        looked = config["hve"]["folder"] or "Copilot's plugins"
        raise FactoryError(f"hve.rpi is on, but HVE Core's RPI skills aren't in {looked}. Install them ({INSTALL}), or "
                           "set hve.rpi to false in factory/config.json.")
    skills = {}
    for role, name in ROLES.items():
        folder = where / name
        if not (folder / "SKILL.md").is_file():
            raise FactoryError(f"{where} has no {name} skill. Update HVE Core (copilot plugin update "
                               "hve-core@hve-core), or set hve.rpi to false in factory/config.json.")
        files = {path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8")
                 for path in sorted(folder.rglob("*.md"))}
        skills[role] = Skill(name, files, notes(role))
    return skills
