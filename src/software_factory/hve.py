"""HVE Core's Research, Plan, Implement, Review (RPI) skills, handed to the agents as files.

The factory reads the installed skills once, when it starts. Agents never get Copilot's own skill
tool: a skill in the job's checkout would replace an installed one with the same name, and a branch
could then rewrite the instructions of its own reviewers.

HVE Core has published the skills in two shapes: one skill for each phase, and a single one that reads
other files for each phase. Its version numbers don't tell which, so the files have to.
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
         "reviewer-code": "rpi-review", "challenger": "rpi-challenger", "refiner": "rpi-refine"}
# The single skill's name for each role's phase, and the files that phase reads.
PHASES = {
    "researcher": ("research", ("references/research.md", "references/research-waves.md", "templates/research.md")),
    "spec": ("plan", ("references/plan.md", "references/plan-decisions-and-critique.md",
                      "templates/implementation-plan.md")),
    "critic": ("critique", ("references/plan-critique.md", "templates/plan-critique.md")),
    "builder": ("implement", ("references/implement.md", "templates/changes-log.md")),
    "reviewer-code": ("review", ("references/review.md", "references/business-alignment.md",
                                 "templates/review-log.md")),
    "challenger": ("challenge", ("references/challenge.md", "templates/challenge-session.md")),
    "refiner": ("refine", ("references/refine.md", "templates/refinement-log.md")),
}
# Copies from before these skills existed still work. The roles then go by their own briefs.
LATER = ("challenger", "refiner")
INSTALL = "copilot plugin marketplace add microsoft/hve-core, then copilot plugin install hve-core@hve-core"
SEPARATE = (".github/plugins/base/skills/rpi", ".github/skills/rpi", "skills/rpi", "rpi", ".")
SINGLE = ("plugins/base/skills/rpi", "skills/rpi", "rpi", ".")
# HVE Core's plugins that bring the RPI skills. Its others don't have them.
PLUGINS = ("hve-core", "hve-core-all", "hve-base")


@dataclass(frozen=True)
class Skill:
    name: str
    files: dict[str, str]
    notes: str


@dataclass(frozen=True)
class Source:
    """Where the skills are: a folder of rpi-* skills, or the folder of the single one."""
    folder: Path
    single: bool

    def files(self, role: str) -> dict[str, Path]:
        """What a role reads, by the name it has inside its skill."""
        if self.single:
            return {name: self.folder / name for name in ("SKILL.md", *PHASES[role][1])}
        skill = self.folder / ROLES[role]
        return {"SKILL.md": skill / "SKILL.md",
                **{path.relative_to(skill).as_posix(): path for path in sorted(skill.rglob("*.md"))}}

    @property
    def missing(self) -> list[str]:
        return sorted({path.relative_to(self.folder).as_posix() for role in ROLES if role not in LATER
                       for path in self.files(role).values() if not path.is_file()})

    def __str__(self) -> str:
        return f"{version(self.folder)}, {'a single skill' if self.single else 'one skill for each phase'}"


def notes(role: str, single: bool = False) -> str:
    """How the skill's method fits this factory: what holds for every phase, then for this one."""
    found = [PACKAGE / "briefs" / "rpi" / f"{name}.md"
             for name in ("every-phase", *(["single-skill"] if single else []), role)]
    text = "\n\n".join(path.read_text(encoding="utf-8").strip() for path in found if path.is_file())
    return text.replace("{phase}", PHASES[role][0])


def find(folder: str = "", root: Path = Path(".")) -> Source | None:
    """The skills in the folder from the settings, or else in the installed plugin that suits best."""
    if folder:
        return _look(root / Path(folder).expanduser())
    # A copy outside every marketplace can be left over from an earlier install, so it comes last.
    found = [(source, plugin) for plugin in _installed() if (source := _look(plugin))]
    found.sort(key=lambda pair: (bool(pair[0].missing), pair[1].parent.name == "_direct", pair[1].as_posix()))
    return found[0][0] if found else None


def _installed() -> list[Path]:
    home = Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot")
    return sorted((home / "installed-plugins").glob("*/*"))


def _look(plugin: Path) -> Source | None:
    # The separate skills first: they come with a coordinator that is called rpi, like the single skill.
    for place in SEPARATE:
        if any((plugin / place / name / "SKILL.md").is_file() for name in ROLES.values()):
            return Source(plugin / place, single=False)
    for place in SINGLE:
        names = {name for _, files in PHASES.values() for name in files}
        if (plugin / place / "SKILL.md").is_file() and any((plugin / place / name).is_file() for name in names):
            return Source(plugin / place, single=True)
    return None


def version(skills: Path) -> str:
    for folder in list(skills.resolve().parents)[:5]:
        try:
            return json.loads((folder / "plugin.json").read_text(encoding="utf-8"))["version"]
        except (OSError, ValueError, KeyError):
            continue
    return "unknown version"


def problem(folder: str = "", root: Path = Path(".")) -> str:
    """Why an HVE Core that is there can't be used. Empty when it can, or when there is none."""
    source = find(folder, root)
    if source:
        return (f"HVE Core {version(source.folder)} in {source.folder} lacks {', '.join(source.missing)}"
                if source.missing else "")
    for plugin in [root / Path(folder).expanduser()] if folder else _installed():
        try:
            about = json.loads((plugin / "plugin.json").read_text(encoding="utf-8"))
            if about["name"] in PLUGINS:
                return (f"HVE Core {about.get('version', 'unknown version')} in {plugin} keeps its RPI skills where "
                        "this factory doesn't look")
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return ""


def load(config: dict, root: Path) -> dict[str, Skill]:
    """The skill for each role that works by one. Empty when the project doesn't use RPI."""
    if not config["hve"]["rpi"]:
        return {}
    folder = config["hve"]["folder"]
    trouble, source = problem(folder, root), find(folder, root)
    if trouble:
        raise FactoryError(f"hve.rpi is on, but {trouble}. Update HVE Core (copilot plugin update hve-core@hve-core) "
                           "and the factory (uv tool upgrade software-factory), or set hve.rpi to false in "
                           "factory/config.json.")
    if not source:
        raise FactoryError(f"hve.rpi is on, but HVE Core's RPI skills aren't in {folder or 'Copilot\'s plugins'}. "
                           f"Install them ({INSTALL}), or set hve.rpi to false in factory/config.json.")
    return {role: Skill(name, {file: path.read_text(encoding="utf-8") for file, path in source.files(role).items()},
                        notes(role, source.single))
            for role, name in ROLES.items() if all(path.is_file() for path in source.files(role).values())}


def describe(config: dict, root: Path) -> str:
    """The version and shape of the skills that jobs work by. Empty when the project doesn't use RPI."""
    return str(find(config["hve"]["folder"], root)) if config["hve"]["rpi"] else ""
