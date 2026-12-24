"""Gives the same tasks to the factory and to its alternatives, and scores what comes out in the same way.

    python evals/run.py --arms all --cases all --repeat 3 --max-credits 12000
    python evals/run.py --report results.jsonl

Every run costs Copilot credits, so nothing starts without --max-credits. See evals/README.md.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "src"), str(HERE)]

from pretend import PretendGitHub  # noqa: E402
from software_factory import __version__, hve, tools  # noqa: E402
from software_factory.core import ACTIVE, FactoryError, Store, now  # noqa: E402
from software_factory.engine import Engine  # noqa: E402
from software_factory.project import DEFAULTS, complete, load_briefs  # noqa: E402
from software_factory.setup import NEW_EVIDENCE, NEW_EXECUTION, NEW_RECOVERY, NEW_RETRIES  # noqa: E402
from software_factory.tools import Agents, Checks, Git, Processes, read_credits  # noqa: E402

# Each arm of the factory, and what it turns on beyond the least it can do.
FACTORY = {
    "factory": {},
    "factory-hve": {"hve": {"rpi": True}},
    "factory-full": {
        "execution": NEW_EXECUTION, "evidence": NEW_EVIDENCE, "recovery": NEW_RECOVERY,
        "acceptance_tests": {"paths": ["tests/*"], "run": "python -m pytest -q {test}", "passed": "[1-9][0-9]* passed",
                             "config": ["*conftest.py", "*pyproject.toml", "*pytest.ini"]}},
}
DIRECT = {
    "copilot": "{request}",
    "hve-rpi": "/rpi mode=automatic {request}\n\nHandle it end to end: make every decision yourself, in every phase.",
}
ARMS = (*DIRECT, *FACTORY)
ASK = ("\n\nWork in this repository. Add or update tests, and commit your work. Nobody can answer questions along the "
       "way, so decide for yourself. When everything is finished, end your last message with a line that says only "
       "DONE.")
REPLIES = 4  # how often a run that isn't finished hears the case's answer
NOT_CODE = ("tests/", ".copilot-tracking/", "docs/")


def cases() -> dict[str, dict]:
    return {path.parent.name: {**json.loads(path.read_text(encoding="utf-8")), "folder": path.parent}
            for path in sorted((HERE / "cases").glob("*/case.json"))}


def git(*args, cwd) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    if done.returncode:
        raise RuntimeError(f"git {' '.join(map(str, args))}: {done.stderr.strip()[-400:]}")
    return done.stdout.strip()


# ---- The place where a run happens ---------------------------------------


def lay_out(case: dict, place: Path) -> tuple[Path, Path]:
    """The case's starting point as a repository, and the folder that it takes for its remote."""
    shutil.rmtree(place, ignore_errors=True)
    repo, origin = place / "shop", place / "origin.git"
    shutil.copytree(HERE / "project", repo, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    if (case["folder"] / "start").is_dir():
        shutil.copytree(case["folder"] / "start", repo, dirs_exist_ok=True)
    git("init", "-q", "-b", "main", cwd=repo)
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", "Start", cwd=repo)
    git("clone", "-q", "--bare", str(repo), str(origin), cwd=place)
    git("remote", "add", "origin", str(origin), cwd=repo)
    git("fetch", "-q", "origin", cwd=repo)
    return repo, origin


def prepare(work: Path, arms) -> dict[str, str]:
    """What every run shares: a Python with pytest, a name for commits, and a Copilot without plugins or settings."""
    work.mkdir(parents=True, exist_ok=True)
    python = work / "python"
    if not python.is_dir():
        subprocess.run(["uv", "venv", "-q", str(python)], check=True)
        subprocess.run(["uv", "pip", "install", "-q", "pytest==8.4.2", "--python", str(python)], check=True)
    (work / "gitconfig").write_text("[user]\n\tname = Eval\n\temail = eval@example.com\n[core]\n\tautocrlf = false\n",
                                    encoding="utf-8")
    homes = {"plain": work / "home", "hve": work / "home-hve"}
    for home in homes.values():
        home.mkdir(exist_ok=True)
    programs = python / ("Scripts" if os.name == "nt" else "bin")
    os.environ.update(GIT_CONFIG_GLOBAL=str(work / "gitconfig"), GIT_CONFIG_NOSYSTEM="1", VIRTUAL_ENV=str(python),
                      COPILOT_HOME=str(homes["plain"]), PYTHONDONTWRITEBYTECODE="1",
                      PATH=os.pathsep.join([str(programs), os.environ["PATH"]]))
    if {"hve-rpi", "factory-hve"} & set(arms) and not hve_folder(work).is_dir():
        env = {**os.environ, "COPILOT_HOME": str(homes["hve"])}
        for command in (("marketplace", "add", "microsoft/hve-core"), ("install", "hve-core@hve-core")):
            subprocess.run([*tools.copilot_command(), "plugin", *command], env=env, check=True)
    return {name: str(home) for name, home in homes.items()}


def hve_folder(work: Path) -> Path:
    return work / "home-hve" / "installed-plugins" / "hve-core" / "hve-core"


# ---- The arms -------------------------------------------------------------


def direct(arm: str, case: dict, place: Path, options, homes: dict[str, str]) -> dict:
    """One Copilot session that gets the request. With HVE Core's skills, or without."""
    repo, _ = lay_out(case, place)
    config = complete({}, repo="eval/shop")
    env = {**Agents(Processes(), config).sealed_env(), "COPILOT_HOME": homes["hve" if arm == "hve-rpi" else "plain"]}
    session, usage, log = str(uuid.uuid4()), place / "usage.json", place / "session.log"
    denied = [f"shell({name})" if " " in name else f"shell({name}:*)" for name in config["blocked_commands"]]
    request = f"{case['title']}\n\n{case['request']}"
    say, spent, replies, questions, done, error = DIRECT[arm].format(request=request) + ASK, 0.0, 0, 0, False, ""
    deadline = time.monotonic() + 60 * options.minutes
    while True:
        try:
            result = Processes().run(
                [*tools.copilot_command(), "-C", repo, "--session-id", session, "--model", options.model, "-s",
                 "--no-ask-user", "--no-color", "--no-auto-update", "--disable-builtin-mcps",
                 "--secret-env-vars=COPILOT_GITHUB_TOKEN", "--max-ai-credits", options.run_credits,
                 "--usage-output-file", usage, "--allow-all-tools", "--deny-tool", *denied, "-p", say],
                repo, env=env, log=log, merge=False, timeout=max(1, deadline - time.monotonic()))
        except FactoryError as problem:  # it ran out of time
            error = str(problem)
        spent = read_credits(usage) or spent
        if error or result.code:
            error = error or (result.err or result.out).strip()[-400:]
            break
        last = result.out.strip().splitlines()[-1:] or [""]
        done = last[0].strip(" *`.") == "DONE"
        if done or replies >= REPLIES:
            break
        replies, questions = replies + 1, questions + ("?" in result.out)
        say = f"{case['answer']} Go on, decide the rest for yourself, and end with DONE when everything is finished."
    if git("status", "--porcelain", cwd=repo):
        git("add", "-A", cwd=repo)
        git("commit", "-q", "-m", "What was left", cwd=repo)
    return {"checkout": str(repo), "credits": spent, "questions": questions, "decisions": 0, "finished": done,
            "rounds": 1 + replies, "causes": [], "error": error}


def factory(arm: str, case: dict, place: Path, options, homes: dict[str, str]) -> dict:
    """The factory's real engine, with real agents, git and checks. Only GitHub is pretend."""
    repo, origin = lay_out(case, place)
    models = {role: options.model for role in DEFAULTS["models"]}
    extra = dict(FACTORY[arm])
    if "hve" in extra:
        extra["hve"] = {**extra["hve"], "folder": str(hve_folder(options.work))}
    config = complete({
        "models": models, "checks": [{"name": "tests", "paths": ["*"], "run": "python -m pytest -q"}],
        "limits": {"job_credits": options.run_credits, "day_credits": 0, "job_minutes": options.minutes},
        "agent_max_credits": dict.fromkeys(("default", "builder", "tester"), options.run_credits),
        "retries": NEW_RETRIES, **extra}, repo="eval/shop", folder="shop")
    processes = Processes()
    ours, agents = Git(processes, "main", repo), Agents(processes, config)
    github = PretendGitHub(place, origin, config["labels"])
    engine = Engine(
        config, Store(place / "jobs"), briefs=load_briefs(None), processes=processes, git=ours, github=github,
        agents=agents, checks=Checks(processes, config, agents.sealed_env, repo, repo), deployer=None,
        worktree_root=place / "work", skills=hve.load(config, repo), hve=hve.describe(config, repo))
    engine.poll_seconds = 5
    job_id = engine.run_issue(github.create_issue(case["title"], case["request"]), "none")
    questions = decisions = 0
    while True:
        engine.tick()
        time.sleep(0.2)
        job = engine.store.get(job_id)
        if engine.live(job_id) or job["hold"] or job["stage"] in ACTIVE and not job["error"]:
            continue
        if job["stage"] == "planned":
            decisions += 1
            engine.approve_plan(job_id, job["plan"])
        elif job["stage"] == "needs-info" and questions < REPLIES:
            questions += 1
            engine.answer(job_id, case["answer"])
        else:
            break
    job = engine.store.get(job_id)
    before = [step["stage"] for step in job["history"]][-2:-1]
    # Tests and reviewers passed it, and only a person's yes to the merge is missing. Every project here asks for that
    # one, so it counts as a decision only when the approver had a question of its own.
    finished = job["stage"] == "needs-human" and before == ["approve"] and not engine._gaps(job)
    asked = finished and "ESCALATE" in engine.store.read_file(job_id, "decision.md").split("\n")[0]
    decisions += asked or job["stage"] == "needs-human" and not finished
    causes = [found["cause"] for found in job["failures"]] or [
        step["note"] for step in job["history"] if step["stage"] == "build" and step["note"]]
    return {"checkout": job["worktree"] if Path(job["worktree"]).is_dir() else str(repo),
            "credits": round(sum(run["credits"] for run in job["agents"]), 2), "questions": questions,
            "decisions": decisions, "finished": finished, "rounds": max(1, job["round"]), "causes": causes,
            "profile": job["profile"], "roles": [run["role"] for run in job["agents"]],
            "error": job["error"] or ("" if finished else (job["waiting"] or "")[:400])}


# ---- The score ------------------------------------------------------------


def score(case: dict, checkout: Path, place: Path) -> dict:
    """What the hidden tests say about a commit, in a copy that no agent has seen or will see."""
    folder = place / "score"
    shutil.rmtree(folder, ignore_errors=True)
    git("clone", "-q", "--no-hardlinks", str(checkout), str(folder), cwd=place)
    start = git("rev-list", "--max-parents=0", "HEAD", cwd=folder).splitlines()[-1]
    lines = {}
    for row in git("diff", "--numstat", "--no-renames", start, "HEAD", cwd=folder).splitlines():
        added, gone, name = row.split("\t")
        if name.endswith(".py") and not name.startswith(NOT_CODE):
            lines[name] = int(added) + int(gone)
    # The project's own tests as they were, so nothing passes because someone weakened them.
    shutil.copytree(HERE / "project" / "tests", folder / "tests", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    own = _outcomes(folder, *(f"tests/{path.name}" for path in (HERE / "project" / "tests").glob("test_*.py")))
    hidden = next((case["folder"] / "hidden").glob("test_*.py"))
    shutil.copy(hidden, folder / "tests" / hidden.name)
    found = _outcomes(folder, f"tests/{hidden.name}")
    met = {text: bool(found.get(name)) and all(found[name]) for text, name in case["criteria"].items()}
    return {"met": sum(met.values()), "of": len(met), "missed": [text for text, ok in met.items() if not ok],
            "broken": sum(not all(results) for results in own.values()) if own else 1,
            "lines": sum(lines.values()), "extra_lines": max(0, sum(lines.values()) - reference_lines(case))}


def _outcomes(folder: Path, *tests: str) -> dict[str, list[bool]]:
    """Whether each test function passed, for every set of values that it ran with. Empty when nothing could run."""
    report = folder / "outcome.xml"
    report.unlink(missing_ok=True)
    env = {**os.environ, "PYTHONPATH": str(folder)}
    try:
        # By its full path: Windows would look beside this program's own Python first.
        subprocess.run([shutil.which("python"), "-m", "pytest", "-q", "-p", "no:cacheprovider",
                        f"--junitxml={report}", *tests],
                       cwd=folder, env=env, capture_output=True, timeout=300)
        found: dict[str, list[bool]] = {}
        for test in ET.parse(report).iter("testcase"):
            passed = not any(test.find(kind) is not None for kind in ("failure", "error", "skipped"))
            found.setdefault(test.get("name").split("[")[0], []).append(passed)
        return found
    except (subprocess.TimeoutExpired, OSError, ET.ParseError):
        return {}


def reference_lines(case: dict) -> int:
    """How many lines of code the reference solution changes."""
    count = 0
    for path in (case["folder"] / "reference").rglob("*.py"):
        name = path.relative_to(case["folder"] / "reference")
        old = next((place / name for place in (case["folder"] / "start", HERE / "project")
                    if (place / name).is_file()), None)
        rows = subprocess.run(["git", "diff", "--no-index", "--numstat", str(old or os.devnull), str(path)],
                              capture_output=True, text=True).stdout.split("\t")
        count += int(rows[0]) + int(rows[1]) if len(rows) > 2 else 0
    return count


# ---- All of it ------------------------------------------------------------


class Budget:
    """Lets a run start only when it can't take the total over the limit, whatever it uses."""

    def __init__(self, most: float, spent: float, each: int):
        self.most, self.spent, self.each, self.running = most, spent, each, 0
        self._changed = threading.Condition()

    def take(self) -> bool:
        with self._changed:
            while self.spent + (self.running + 1) * self.each > self.most:
                if not self.running:
                    return False
                self._changed.wait()
            self.running += 1
            return True

    def give(self, used: float) -> None:
        with self._changed:
            self.running -= 1
            self.spent += used
            self._changed.notify_all()


def one(arm: str, name: str, number: int, options, homes) -> dict:
    case, place = cases()[name], options.work / "runs" / f"{arm}--{name}--{number}"
    place.mkdir(parents=True, exist_ok=True)
    started, found = time.monotonic(), {"credits": 0.0}
    try:
        found = (direct if arm in DIRECT else factory)(arm, case, place, options, homes)
        found.update(score(case, Path(found.pop("checkout")), place))
    except Exception as error:  # noqa: BLE001 - one broken run must not end the others
        (place / "crash.log").write_text(traceback.format_exc(), encoding="utf-8")
        found["broken_run"] = f"{type(error).__name__}: {error}"[:400]
    return {"arm": arm, "case": name, "repeat": number, "seconds": round(time.monotonic() - started), "at": now(),
            "model": options.model, "factory": __version__, **found}


def run(options) -> int:
    known, arms = cases(), ARMS if options.arms == ["all"] else options.arms
    names = list(known) if options.cases == ["all"] else options.cases
    if set(arms) - set(ARMS) or set(names) - set(known):
        print(f"The arms are {', '.join(ARMS)}.\nThe cases are {', '.join(known)}.")
        return 2
    options.work = options.work.resolve()
    homes = prepare(options.work, arms)
    results = options.work / "results.jsonl"
    before = read(results)
    done = {(row["arm"], row["case"], row["repeat"]) for row in before if "broken_run" not in row}
    # Side by side, so that whatever changes during the hours changes for every arm.
    todo = [(arm, name, number) for number in range(1, options.repeat + 1) for name in names for arm in arms
            if (arm, name, number) not in done]
    spent = sum(row["credits"] + row.get("lost_credits", 0) for row in before)
    budget, lock = Budget(options.max_credits, spent, options.run_credits), threading.Lock()
    print(f"{len(todo)} runs to do, {len(done)} done before. {spent:.0f} of {options.max_credits} credits used. "
          f"Results: {results}", flush=True)

    def work(what) -> None:
        if not budget.take():
            print(f"not started, the credits don't reach: {' '.join(map(str, what))}", flush=True)
            return
        row = {"credits": 0.0}
        try:
            row = one(*what, options, homes)
        finally:
            budget.give(row["credits"])
        with lock:
            with open(results, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(row) + "\n")
            print(f"{row['arm']:<13} {row['case']:<16} {row['repeat']}  {row.get('met', '-')}/{row.get('of', '-')} "
                  f"met, {'finished' if row.get('finished') else 'not finished'}, {row['credits']:.0f} credits, "
                  f"{row['seconds'] / 60:.0f} min  {row.get('broken_run', '')}  [{budget.spent:.0f} in all]",
                  flush=True)

    with ThreadPoolExecutor(options.parallel) as pool:
        list(pool.map(work, todo))
    print("\n" + report(read(results)))
    return 0


def read(path: Path) -> list[dict]:
    """The last result of each run. One that broke and was done again counts once, but its credits were spent."""
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []
    last = {(row["arm"], row["case"], row["repeat"]): row for row in rows}
    lost = sum(row["credits"] for row in rows if last[row["arm"], row["case"], row["repeat"]] is not row)
    found = list(last.values())
    if lost and found:
        found[0] = {**found[0], "lost_credits": lost}
    return found


def spread(values: list[float], digits: int = 0) -> str:
    """The middle one, and the least and the most."""
    if not values:
        return "none"
    return f"{statistics.median(values):.{digits}f} ({min(values):.{digits}f} to {max(values):.{digits}f})"


def right(row: dict) -> bool:
    return row["finished"] and row["met"] == row["of"] and not row["broken"]


def table(rows: list[dict], key: str, names) -> list[str]:
    lines = [f"| {key.capitalize()} | Runs | All right | Criteria met | Right in one round | Said done, but wrong | "
             "Not finished | Credits | Minutes | Questions | Decisions | Extra lines |",
             "|---|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|"]
    for name in names:
        ours = [row for row in rows if row[key] == name]
        if ours:
            lines.append("| " + " | ".join(map(str, (
                name, len(ours), sum(map(right, ours)),
                f"{sum(row['met'] for row in ours)} of {sum(row['of'] for row in ours)}",
                sum(right(row) and row["rounds"] == 1 for row in ours),
                sum(row["finished"] and not right(row) for row in ours), sum(not row["finished"] for row in ours),
                spread([row["credits"] for row in ours]), spread([row["seconds"] / 60 for row in ours]),
                sum(row["questions"] for row in ours), sum(row["decisions"] for row in ours),
                spread([row["extra_lines"] for row in ours])))) + " |")
    return lines


def report(rows: list[dict]) -> str:
    """The results as Markdown tables: for each arm, then for each case."""
    broken = [row for row in rows if "broken_run" in row]
    rows = [row for row in rows if "broken_run" not in row]
    if not rows:
        return "No results yet."
    lines = ["## Each arm", "", *table(rows, "arm", ARMS)]
    for name in cases():
        ours = [row for row in rows if row["case"] == name]
        if ours:
            lines += ["", f"## {name}", "", *table(ours, "arm", ARMS)]
    lines += ["", "## Failed rounds", ""]
    for arm in FACTORY:
        ours = [row for row in rows if row["arm"] == arm]
        back = [row for row in ours if row["rounds"] > 1]
        first = [row["causes"][0].split(". ")[0] for row in ours if row["causes"]]
        said = ", ".join(f"{cause} ({first.count(cause)})" for cause in dict.fromkeys(first)) or "none"
        ended = sum(map(right, back))
        lines.append(f"- {arm}: {len(back)} of {len(ours)} runs needed more than one round, and {ended} of those "
                     f"ended right. What failed first: {said}.")
    missed: dict[tuple, int] = {}
    for row in rows:
        for text in row["missed"]:
            missed[row["arm"], row["case"], text] = missed.get((row["arm"], row["case"], text), 0) + 1
    lines += ["", "## What was missed", "", *(f"- {arm}, {case}: {text} ({count})"
                                              for (arm, case, text), count in sorted(missed.items()))]
    if broken:
        lines += ["", f"{len(broken)} runs broke and don't count: "
                  + "; ".join(f"{row['arm']} {row['case']} {row['repeat']}: {row['broken_run']}" for row in broken)]
    total = sum(row["credits"] + row.get("lost_credits", 0) for row in [*rows, *broken])
    models, versions = ({row[key] for row in rows} for key in ("model", "factory"))
    lines += ["", f"{len(rows)} runs, {total:,.0f} credits. Models: {', '.join(sorted(models))}. "
              f"Factory: {', '.join(sorted(versions))}."]
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--arms", type=lambda text: text.split(","), default=["all"], help=f"all, or {','.join(ARMS)}")
    parser.add_argument("--cases", type=lambda text: text.split(","), default=["all"])
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--max-credits", type=int, help="what all runs may cost together, with those done before")
    parser.add_argument("--run-credits", type=int, default=600, help="what one run may cost")
    parser.add_argument("--minutes", type=int, default=90, help="how long one run may take")
    parser.add_argument("--parallel", type=int, default=4)
    parser.add_argument("--model", default="claude-sonnet-5.6", help="the same for every agent of every arm")
    parser.add_argument("--work", type=Path, default=Path(tempfile.gettempdir()) / "software-factory-evals")
    parser.add_argument("--report", type=Path, help="only show the results in this file")
    options = parser.parse_args(argv)
    if options.report:
        print(report(read(options.report)))
        return 0
    if not options.max_credits:
        parser.error("say what it may cost with --max-credits. Every run uses Copilot.")
    if min(options.repeat, options.parallel, options.minutes) < 1 or not math.isfinite(options.run_credits):
        parser.error("--repeat, --parallel and --minutes need 1 or more.")
    return run(options)


if __name__ == "__main__":
    raise SystemExit(main())
