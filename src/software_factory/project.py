"""A project's settings: factory/config.json over the built-in defaults, checked before anything runs."""

from __future__ import annotations

import copy
import json
import re
import shlex
import subprocess
import zlib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .core import LEAST_CREDITS, PROFILES, PROOF, RISKS, FactoryError

PACKAGE = Path(__file__).resolve().parent
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

DEFAULTS = {
    "name": "",
    "repo": "",
    "base_branch": "main",
    "port": 0,
    "concurrency": 2,
    "workers": [],
    "repos": {},
    "feature_check": {"run": [], "environment": ""},
    "max_rounds": 3,
    "stall_minutes": 10,
    "worktree_root": "",
    "labels": {"queue": "factory", "needs_info": "factory:needs-info", "needs_human": "factory:needs-human"},
    "models": {
        "intake": "claude-opus-5.6",
        "challenger": "claude-opus-5.6",
        "researcher": "claude-sonnet-5.6",
        "spec": "claude-opus-5.6",
        "critic": "claude-opus-5.6",
        "tester": "claude-sonnet-5.6",
        "diagnoser": "claude-opus-5.6",
        "retrospective": "claude-sonnet-5.6",
        "builder": "claude-opus-5.6",
        "reviewer-code": {"low": "claude-haiku-5.5", "medium": "claude-sonnet-5.6", "high": "claude-opus-5.6"},
        "reviewer-ux": "claude-sonnet-5.6",
        "reviewer-ui": "claude-haiku-5.5",
        "reviewer-security": "claude-opus-5.6",
        "reviewer-rubber-duck": "gpt-6.2-sol",  # not from the builder's family, so it doubts other things
        "refiner": "claude-sonnet-5.6",
        "approver": "claude-opus-5.6",
    },
    "execution": {"profile": "off", "research": "adaptive", "critique": "adaptive", "refine": "adaptive",
                  "express_max_lines": 200, "standard_max_lines": 800},
    "hve": {"rpi": False, "folder": ""},
    "decisions": {"folder": "docs/adr", "write": False},
    "second_opinion": {"risks": []},
    "copilot_review": {"on": False, "effort": "lite", "max_reviews": 3, "timeout_minutes": 20},
    "preview": {"run": "", "cwd": ".", "url": "http://127.0.0.1:{port}", "pages": ["/"], "wait_seconds": 60,
                "capture": ""},
    "surface_reviewers": {"ui": ["ux", "ui"], "security": ["security"]},
    "agent_timeout_minutes": {"default": 30, "builder": 120, "tester": 60},
    "agent_max_credits": {"default": 500, "builder": 3000, "tester": 1500},
    "sandbox": {"builder": False, "read": [], "write": [], "deny": []},
    "evidence": {"require": [], "critical": []},
    "acceptance_tests": {"paths": [], "run": "", "passed": "", "config": [], "cwd": ".", "python": ".venv",
                         "timeout_minutes": 30},
    "knowledge": {"propose": False},
    "recovery": {"on": False, "max_replans": 2},
    "retries": {"times": 0, "wait_seconds": [60, 300]},
    "limits": {"job_credits": 0, "day_credits": 0, "job_minutes": 0, "report_credits": 300},
    "notify": {"command": [], "on": ["question", "decision", "stopped", "quiet", "limit", "deploy", "deploy-failed"]},
    "blocked_commands": ["git push", "gh", "az", "azd", "aws", "gcloud", "kubectl", "terraform", "docker"],
    "allowed_commands": [],
    "hidden_env": ["GH_TOKEN", "GITHUB_TOKEN", "AZURE_*", "AZD_*", "ARM_*", "AWS_*", "GOOGLE_*", "CLOUDSDK_*",
                   "*_TOKEN", "*_SECRET", "*_API_KEY", "*_PASSWORD"],
    "visible_env": [],
    "ci": {"timeout_minutes": 60, "poll_seconds": 20, "grace_seconds": 60},
    "merge": {"auto": False, "admin": False, "method": "merge"},
    "human_required": {"risks": ["high"], "surfaces": ["security"], "max_changed_lines": 1500, "paths": []},
    "setup": [],
    "checks": [],
    "deploy": {"default": "ask", "environments": [], "targets": [], "ignore_paths": ["*.md"], "manual_paths": {},
               "links": [], "unset_env": [], "timeout_minutes": 60, "irreversible_paths": []},
}
# Sections whose keys are fixed, so an unknown one is a typo worth stopping for.
FIXED = ("labels", "ci", "merge", "human_required", "deploy", "hve", "limits", "notify", "sandbox",
         "second_opinion", "preview", "copilot_review", "decisions", "execution",
         "evidence", "acceptance_tests",
         "recovery", "retries", "knowledge", "feature_check")
EVENTS = (*DEFAULTS["notify"]["on"], "finished")

# What GitHub says a review costs on average, in credits. The real cost can't be read.
REVIEW_CREDITS = {"lite": 25, "balanced": 150, "max": 1000}

STEP = {"cwd": ".", "python": ".venv", "timeout_minutes": 60}
CHECK_NAMES = {"python", "main", "file", "files"}
SETUP_NAMES = {"python", "main"}
TEST_NAMES = {"python", "main", "test"}
DEPLOY_NAMES = {"python", "main", "env", "target", "commit"}


def need(condition, message: str) -> None:
    if not condition:
        raise FactoryError(f"factory/config.json: {message}")


def argv(command, where: str) -> list[str]:
    """A command is a list of arguments, or a string split like a shell would. No shell runs it."""
    if isinstance(command, str):
        try:
            command = shlex.split(command)
        except ValueError as error:
            raise FactoryError(f"factory/config.json: {where}: {error}") from error
    need(isinstance(command, list) and command and all(isinstance(part, str) for part in command),
         f"{where} must be a command: a string, or a list of strings.")
    return command


def placeholders(command: list[str]) -> set[str]:
    return {name for part in command for name in re.findall(r"\{(\w+)\}", part)}


def fill(command: list[str], values: dict) -> list[str]:
    """Replace ``{name}``. A lone ``{files}`` becomes one argument per file."""
    filled = []
    for part in command:
        if part == "{files}":
            filled += values["files"]
        else:
            filled.append(re.sub(r"\{(\w+)\}", lambda found: str(values[found.group(1)]), part))
    return filled


def _strings(value, where: str) -> None:
    need(isinstance(value, list) and all(isinstance(item, str) for item in value),
         f"{where} must be a list of strings.")


def _patterns(value, where: str) -> None:
    """Paths look like ``api/auth/*``. One written any other way would never match, and guard nothing."""
    _strings(value, where)
    for pattern in value:
        need(pattern and not pattern.startswith(("/", "./")) and not pattern.endswith("/") and "\\" not in pattern,
             f"{where}: {pattern!r} can't match anything. Write paths from the repository root with forward slashes, "
             "and end a folder with /*, as in api/auth/*.")


def _keys(entry, where: str, required: set[str], optional: set[str] = frozenset()) -> None:
    need(isinstance(entry, dict), f"{where} must be an object.")
    missing, unknown = required - set(entry), set(entry) - required - optional
    need(not missing, f"{where} needs {', '.join(sorted(missing))}.")
    need(not unknown, f"{where} has an unknown setting: {', '.join(sorted(unknown))}.")


def _known(command: list[str], names: set[str], where: str) -> None:
    unknown = placeholders(command) - names
    need(not unknown, f"{where} uses {{{next(iter(unknown), '')}}}, which means nothing there. "
                      f"It can use {', '.join(f'{{{name}}}' for name in sorted(names))}.")
    need(all(part == "{files}" or "{files}" not in part for part in command),
         f"{where}: {{files}} has to be an argument of its own.")


def _steps(entries, section: str, names: set[str], required: set[str], optional: set[str] = frozenset()) -> list[dict]:
    need(isinstance(entries, list), f"{section} must be a list.")
    steps = []
    for index, entry in enumerate(entries):
        where = f"{section}[{index}]"
        _keys(entry, where, required, set(STEP) | optional)
        if "profiles" in entry:
            _strings(entry["profiles"], f"{where}.profiles")
            unknown = set(entry["profiles"]) - set(PROFILES)
            need(not unknown, f"{where}.profiles has {', '.join(sorted(unknown))}. It can hold {', '.join(PROFILES)}.")
        step = {**STEP, **entry}
        run = [step["run"]] if isinstance(step["run"], str) else step["run"]
        need(isinstance(run, list) and run, f"{where}.run must be a command or a list of commands.")
        step["run"] = [argv(command, f"{where}.run") for command in run]
        for command in step["run"]:
            _known(command, names, f"{where}.run")
        if "paths" in step:
            _patterns(step["paths"], f"{where}.paths")
        steps.append(step)
    return steps


def _workers(entries) -> list[dict]:
    need(isinstance(entries, list), "workers must be a list.")
    workers = []
    for index, entry in enumerate(entries):
        where = f"workers[{index}]"
        _keys(entry, where, {"name", "ssh"}, {"root", "slots"})
        worker = {"root": "factory-worker", "slots": 1, **entry}
        need(all(isinstance(worker[key], str) for key in ("name", "ssh", "root")), f"{where} has something that isn't "
             "text.")
        need(re.fullmatch(r"[a-z][a-z0-9-]*", worker["name"]) and worker["name"] != "here",
             f"{where}.name must be lowercase letters, digits and dashes, and not here.")
        # Both become arguments of a program, so nothing in them may look like an option or another command.
        need(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._@-]*", worker["ssh"]),
             f"{where}.ssh must be a host, as in factory@build-1. Put a port or a key in your SSH settings.")
        need(re.fullmatch(r"/?[A-Za-z0-9_][A-Za-z0-9._-]*(/[A-Za-z0-9_][A-Za-z0-9._-]*)*", worker["root"]),
             f"{where}.root must be a folder there, from the home folder or from /.")
        need(type(worker["slots"]) is int and worker["slots"] >= 1, f"{where}.slots must be a whole number, 1 or more.")
        workers.append(worker)
    need(len({worker["name"] for worker in workers}) == len(workers), "workers has the same name twice.")
    return workers


def _release(target: dict, where: str, rules: dict) -> list[tuple[str, list[str], set[str]]]:
    """Check how a target is watched, promoted and rolled back. Returns its commands: name, command, extra values."""
    commands = []
    if "verify" in target:
        name = f"{where}.verify"
        _keys(target["verify"], name, set(), {"run", "metrics", "minutes", "every_seconds", "failures", "limits"})
        verify = target["verify"] = {"minutes": 15, "every_seconds": 60, "failures": 2, "limits": {},
                                     **target["verify"]}
        need("run" in verify or "metrics" in verify, f"{name} needs run or metrics.")
        for key, most in (("minutes", 24 * 60), ("every_seconds", 3600), ("failures", 100)):
            need(type(verify[key]) is int and 1 <= verify[key] <= most,
                 f"{name}.{key} must be a whole number, 1 to {most}.")
        need(isinstance(verify["limits"], dict), f"{name}.limits must be an object.")
        need(("metrics" in verify) == bool(verify["limits"]), f"{name}: metrics and limits need each other.")
        for metric, limit in verify["limits"].items():
            _keys(limit, f"{name}.limits.{metric}", set(), {"max", "min", "max_increase"})
            need(limit and all(type(value) in (int, float) for value in limit.values()),
                 f"{name}.limits.{metric} needs max, min or max_increase, each a number.")
        for key in ("run", "metrics"):
            if key in verify:
                verify[key] = argv(verify[key], f"{name}.{key}")
                commands.append((f"{name}.{key}", verify[key], set()))
    if "steps" in target:
        steps = target["steps"]
        need("verify" in target, f"{where}.steps needs verify, or nothing would look between them.")
        need(isinstance(steps, list) and len(steps) > 1 and all(type(step) is int for step in steps)
             and steps == sorted(set(steps)) and steps[0] > 0 and steps[-1] == 100,
             f"{where}.steps must be percentages that grow and end with 100, as in [10, 50, 100].")
    if "rollback" in target:
        name = f"{where}.rollback"
        _keys(target["rollback"], name, {"run"}, {"auto"})
        back = target["rollback"] = {"auto": False, **target["rollback"]}
        need("verify" in target, f"{name} needs verify, which says what went wrong and whether going back helped.")
        need(type(back["auto"]) is bool, f"{name}.auto must be true or false.")
        need(not back["auto"] or rules["irreversible_paths"], f"{name}.auto needs deploy.irreversible_paths: the files "
             "whose changes can't be undone, such as migrations/*.")
        back["run"] = argv(back["run"], f"{name}.run")
        need("previous" in placeholders(back["run"]), f"{name}.run needs {{previous}}, the version to go back to.")
        commands.append((f"{name}.run", back["run"], {"previous"}))
    return commands


def _deploy(rules: dict) -> dict:
    environments, targets = [], []
    for index, entry in enumerate(rules["environments"]):
        where = f"deploy.environments[{index}]"
        _keys(entry, where, {"name"}, {"label", "confirm", "note", "vars"})
        need(isinstance(entry["name"], str) and re.fullmatch(r"[a-z][a-z0-9-]*", entry["name"])
             and entry["name"] not in ("ask", "none", "all"),
             f"{where}.name must be lowercase letters, digits and dashes, and not ask, none or all.")
        need(isinstance(entry.get("vars", {}), dict), f"{where}.vars must be an object.")
        for key in ("label", "confirm", "note"):
            text = entry.get(key, "")
            need(isinstance(text, str) and text == text.strip(),
                 f"{where}.{key} must be text without spaces around it.")
        need("confirm" not in entry or entry["confirm"],
             f"{where}.confirm is empty. Give it a word to type, or leave it out to deploy without asking.")
        environments.append({"label": entry["name"].capitalize(), "confirm": "", "note": "", "vars": {}, **entry})
    names = [env["name"] for env in environments]
    need(len(set(names)) == len(names), "deploy.environments has the same name twice.")
    for index, entry in enumerate(rules["targets"]):
        where = f"deploy.targets[{index}]"
        _keys(entry, where, {"name", "paths", "run"}, {"environments", "before", "after", "python", "verify", "steps",
                                                       "rollback"})
        target = {"environments": names, "python": ".venv", **entry}
        _patterns(target["paths"], f"{where}.paths")
        _strings(target["environments"], f"{where}.environments")
        unknown = set(target["environments"]) - set(names)
        need(not unknown, f"{where} names an environment that isn't defined: {', '.join(sorted(unknown))}.")
        commands = _release(target, where, rules)
        for key in ("before", "run", "after"):
            if key in target:
                target[key] = argv(target[key], f"{where}.{key}")
                more = {"percent"} if key == "run" and "steps" in target else set()
                commands.append((f"{where}.{key}", target[key], more))
        need("steps" not in target or "percent" in placeholders(target["run"]),
             f"{where}.steps needs {{percent}} in run, so your command knows how much traffic to send.")
        for name, command, more in commands:
            for env in environments:
                if env["name"] in target["environments"]:
                    _known(command, DEPLOY_NAMES | more | set(env["vars"]), f"{name} for {env['name']}")
        targets.append(target)
    need(len({target["name"] for target in targets}) == len(targets), "deploy.targets has the same name twice.")
    for key in ("ignore_paths", "links", "unset_env"):
        _strings(rules[key], f"deploy.{key}")
    need(isinstance(rules["manual_paths"], dict), "deploy.manual_paths must map a path pattern to an instruction.")
    _strings(rules["irreversible_paths"], "deploy.irreversible_paths")
    _patterns(rules["irreversible_paths"], "deploy.irreversible_paths")
    _patterns(rules["ignore_paths"], "deploy.ignore_paths")
    _patterns(list(rules["manual_paths"]), "deploy.manual_paths")
    need(all(not Path(link).is_absolute() and ".." not in Path(link).parts for link in rules["links"]),
         "deploy.links must be folders inside the repository.")
    result = {**rules, "environments": environments, "targets": targets}
    result["default"] = deploy_choice({"deploy": result}, rules["default"])
    return result


def deploy_choice(config: dict, text: str) -> str:
    """``ask``, ``none``, or environments in deploy order: ``staging,production``. ``all`` means every one."""
    names = [env["name"] for env in config["deploy"]["environments"]]
    if text in ("ask", "none"):
        return text
    chosen = names if text == "all" else [part.strip() for part in text.split(",")]
    if not chosen or set(chosen) - set(names):
        raise FactoryError(f"Can't deploy to {text!r}. Use ask, none"
                           + (f", all, or any of: {', '.join(names)}." if names else ". No environments are defined."))
    return ",".join(name for name in names if name in chosen)


def complete(given: dict, *, repo: str = "", folder: str = "") -> dict:
    """The project's settings over the defaults, checked. Raises with the setting to fix."""
    _keys(given, "The file", set(), set(DEFAULTS) | {"$schema"})
    config = copy.deepcopy(DEFAULTS)
    for key, value in given.items():
        if isinstance(DEFAULTS.get(key), dict):
            need(isinstance(value, dict), f"{key} must be an object.")
            if key in FIXED:
                _keys(value, key, set(), set(DEFAULTS[key]))
            config[key].update(value)
        elif key in ("hidden_env", "blocked_commands"):
            _strings(value, key)
            config[key] += value  # a project adds to these; taking one away has to be said out loud
        else:
            config[key] = value
    # Both read before anything is rated, so a project that chose a model for one has chosen for the other.
    config["models"].setdefault("breakdown", config["models"]["intake"])
    config["workers"] = _workers(config["workers"])
    need(all(re.fullmatch(r"[a-z][a-z0-9-]*", name) and name != "home" for name in config["repos"]),
         "repos: each name must be lowercase letters, digits and dashes, and not home.")
    need(all(isinstance(path, str) and path.strip() for path in config["repos"].values()),
         "repos must map a name to the folder of its clone, as in \"api\": \"../orders-api\".")
    whole = config["feature_check"]
    whole["run"] = argv(whole["run"], "feature_check.run") if whole["run"] else []
    need(isinstance(whole["environment"], str) and bool(whole["run"]) == bool(whole["environment"]),
         "feature_check needs both run and environment.")
    for key in ("max_rounds", "stall_minutes"):
        need(type(config[key]) is int and config[key] >= 1, f"{key} must be a whole number, 1 or more.")
    slots = config["concurrency"]
    need(type(slots) is int and slots >= (0 if config["workers"] else 1),
         "concurrency must be a whole number, 1 or more. With workers, it can be 0.")
    for key, value in config["limits"].items():
        least = 1 if key == "job_minutes" else LEAST_CREDITS
        need(type(value) is int and (value == 0 or value >= least),
             f"limits.{key} must be a whole number, {least} or more, or 0 for no limit.")
    need(config["limits"]["report_credits"], "limits.report_credits can't be 0. Every question needs a limit.")
    for key, kinds in config["evidence"].items():
        _strings(kinds, f"evidence.{key}")
        need(set(kinds) <= set(PROOF), f"evidence.{key} can hold {', '.join(PROOF)}.")
    tests = config["acceptance_tests"]
    for key in ("paths", "config"):
        _patterns(tests[key], f"acceptance_tests.{key}")
    for key in ("passed", "cwd", "python"):
        need(isinstance(tests[key], str), f"acceptance_tests.{key} must be text.")
    need(type(tests["timeout_minutes"]) is int and tests["timeout_minutes"] >= 1,
         "acceptance_tests.timeout_minutes must be a whole number, 1 or more.")
    tests["run"] = argv(tests["run"], "acceptance_tests.run") if tests["run"] else []
    if tests["run"]:
        _known(tests["run"], TEST_NAMES, "acceptance_tests.run")
        need("test" in placeholders(tests["run"]), "acceptance_tests.run needs {test}, for the test to run.")
        need(tests["paths"], "acceptance_tests.paths must say where new tests go, as in tests/*.")
        try:
            need(tests["passed"] and re.compile(tests["passed"]),
                 "acceptance_tests.passed must match what your test tool prints when a test ran and passed.")
        except re.error as error:
            raise FactoryError(f"factory/config.json: acceptance_tests.passed: {error}.") from None
    need(type(config["knowledge"]["propose"]) is bool, "knowledge.propose must be true or false.")
    recovery, retries = config["recovery"], config["retries"]
    need(type(recovery["on"]) is bool, "recovery.on must be true or false.")
    for where, value in (("recovery.max_replans", recovery["max_replans"]), ("retries.times", retries["times"])):
        need(type(value) is int and 0 <= value <= 10, f"{where} must be a whole number from 0 to 10.")
    waits = retries["wait_seconds"]
    need(isinstance(waits, list) and waits and all(type(wait) is int and 1 <= wait <= 3600 for wait in waits),
         "retries.wait_seconds must be a list of whole numbers from 1 to 3600.")
    depth = config["execution"]
    known = ("off", "auto", *PROFILES)
    need(depth["profile"] in known, f"execution.profile must be {', '.join(known)}.")
    for key in ("research", "critique", "refine"):
        need(depth[key] in ("adaptive", "always", "never"), f"execution.{key} must be adaptive, always or never.")
    for key in ("express_max_lines", "standard_max_lines"):
        need(type(depth[key]) is int and depth[key] >= 1, f"execution.{key} must be a whole number, 1 or more.")
    need(type(config["sandbox"]["builder"]) is bool, "sandbox.builder must be true or false.")
    for key in ("read", "write", "deny"):
        _strings(config["sandbox"][key], f"sandbox.{key}")
    notify = config["notify"]
    notify["command"] = argv(notify["command"], "notify.command") if notify["command"] else []
    _strings(notify["on"], "notify.on")
    unknown = set(notify["on"]) - set(EVENTS)
    need(not unknown, f"notify.on has {', '.join(sorted(unknown))}. It can hold {', '.join(EVENTS)}.")
    for key in ("auto", "admin"):
        need(type(config["merge"][key]) is bool, f"merge.{key} must be true or false.")
    need(type(config["hve"]["rpi"]) is bool, "hve.rpi must be true or false.")
    need(isinstance(config["hve"]["folder"], str), "hve.folder must be text.")
    need(config["merge"]["method"] in ("merge", "squash", "rebase"), "merge.method must be merge, squash or rebase.")
    decisions = config["decisions"]
    need(type(decisions["write"]) is bool, "decisions.write must be true or false.")
    _patterns([f"{decisions['folder']}/*"], "decisions.folder")
    need(".." not in Path(decisions["folder"]).parts, "decisions.folder must be inside the repository.")
    review = config["copilot_review"]
    need(type(review["on"]) is bool, "copilot_review.on must be true or false.")
    need(review["effort"] in REVIEW_CREDITS, f"copilot_review.effort must be {', '.join(REVIEW_CREDITS)}.")
    for key in ("max_reviews", "timeout_minutes"):
        need(type(review[key]) is int and review[key] >= 1, f"copilot_review.{key} must be a whole number, 1 or more.")
    preview = config["preview"]
    for key, names in (("run", {"port", "main"}), ("capture", {"port", "main", "url", "folder"})):
        preview[key] = argv(preview[key], f"preview.{key}") if preview[key] else []
        _known(preview[key], names, f"preview.{key}")
    _known([preview["url"]], {"port"}, "preview.url")
    at = urlsplit(preview["url"].replace("{port}", "1"))
    need(at.scheme == "http" and at.hostname in ("127.0.0.1", "localhost") and "@" not in at.netloc,
         "preview.url must be on this computer, as in http://127.0.0.1:{port}.")
    _strings(preview["pages"], "preview.pages")
    need(type(preview["wait_seconds"]) is int and preview["wait_seconds"] > 0,
         "preview.wait_seconds must be a whole number, 1 or more.")
    _strings(config["second_opinion"]["risks"], "second_opinion.risks")
    unknown = set(config["second_opinion"]["risks"]) - set(RISKS)
    need(not unknown, f"second_opinion.risks has {', '.join(sorted(unknown))}. It can hold {', '.join(RISKS)}.")
    rules = config["human_required"]
    for key, known in (("risks", RISKS), ("surfaces", config["surface_reviewers"])):
        _strings(rules[key], f"human_required.{key}")
        unknown = set(rules[key]) - set(known)
        need(not unknown, f"human_required.{key} has {', '.join(sorted(unknown))}. It can hold {', '.join(known)}.")
    _patterns(rules["paths"], "human_required.paths")
    need(type(rules["max_changed_lines"]) is int and rules["max_changed_lines"] > 0,
         "human_required.max_changed_lines must be a whole number, 1 or more.")
    for key in ("allowed_commands", "visible_env"):
        _strings(config[key], key)
    unknown = set(config["allowed_commands"]) - set(config["blocked_commands"])
    need(not unknown, f"allowed_commands has {', '.join(sorted(unknown))}, which isn't blocked.")
    config["blocked_commands"] = [name for name in config["blocked_commands"]
                                  if name not in config["allowed_commands"]]
    config["setup"] = _steps(config["setup"], "setup", SETUP_NAMES, {"run"})
    config["checks"] = _steps(config["checks"], "checks", CHECK_NAMES, {"name", "paths", "run"}, {"profiles"})
    config["deploy"] = _deploy(config["deploy"])
    config["repo"] = config["repo"] or repo
    config["name"] = config["name"] or config["repo"].rsplit("/", 1)[-1]
    config["worktree_root"] = config["worktree_root"] or f"../{folder or config['name']}-factory"
    # A steady port per project, so two projects can run side by side.
    config["port"] = config["port"] or 8700 + zlib.crc32(config["repo"].lower().encode()) % 1000
    return config


def git_output(root: Path, *args: str) -> str:
    found = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, creationflags=NO_WINDOW)
    return found.stdout.strip() if found.returncode == 0 else ""


def github_repo(root: Path) -> str:
    url = git_output(root, "remote", "get-url", "origin")
    found = re.search(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$", url)
    return found.group(1) if found else ""


def find_root(start: Path) -> Path:
    top = git_output(start, "rev-parse", "--show-toplevel")
    if not top:
        raise FactoryError("Run this inside a git repository.")
    return Path(top)


def main_checkout(root: Path) -> Path:
    """The clone's first worktree, where virtual environments and other ignored folders live."""
    first = git_output(root, "worktree", "list", "--porcelain").splitlines()[:1]
    return Path(first[0].removeprefix("worktree ")) if first else root


@dataclass(frozen=True)
class Project:
    root: Path
    main: Path
    config: dict

    @property
    def folder(self) -> Path:
        return self.root / "factory"

    @property
    def state(self) -> Path:
        return self.folder / "jobs"

    @property
    def worktrees(self) -> Path:
        return (self.main / self.config["worktree_root"]).resolve()

    @classmethod
    def load(cls, start: Path) -> Project:
        root = find_root(start)
        path = root / "factory" / "config.json"
        if not path.is_file():
            raise FactoryError("This project isn't set up. Run `factory init` first.")
        try:
            given = json.loads(path.read_text(encoding="utf-8-sig"))
        except ValueError as error:
            raise FactoryError(f"factory/config.json isn't valid JSON: {error}") from error
        main = main_checkout(root)
        config = complete(given, repo=github_repo(root), folder=main.name)
        skills = Path(config["hve"]["folder"])
        if skills.is_absolute() and skills.resolve().is_relative_to(root.resolve()):
            config["hve"]["folder"] = skills.resolve().relative_to(root.resolve()).as_posix()  # so it gets guarded
        need(config["repo"], "the origin remote isn't on GitHub. Set repo to owner/name.")
        return cls(root, main, config)


def load_briefs(folder: Path | None) -> dict[str, str]:
    """What each agent is told: the built-in brief, then the project's own words.

    ``factory/project.md`` goes to every agent, ``factory/agents/<role>.md`` to one. They add to the
    built-in briefs instead of replacing them, so upgrades still reach every project.
    """
    briefs = {path.stem: path.read_text(encoding="utf-8").rstrip() for path in (PACKAGE / "briefs").glob("*.md")}
    if folder is None:
        return briefs
    for path in (folder / "agents").glob("*.md"):
        notes = path.read_text(encoding="utf-8").strip()
        built_in = briefs.get(path.stem)
        briefs[path.stem] = f"{built_in}\n\n## This project's rules for you\n\n{notes}" if built_in else notes
    about = folder / "project.md"
    if about.is_file():
        text = about.read_text(encoding="utf-8").strip()
        briefs = {role: f"{brief}\n\n## About this project\n\n{text}" for role, brief in briefs.items()}
    return briefs
