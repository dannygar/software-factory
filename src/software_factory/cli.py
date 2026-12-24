"""The ``factory`` command."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from . import __version__, client, evidence, features, hve, lessons, sandbox, settings, specs, stats, workers
from .core import FINISHED, PROFILES, SECOND_OPINION, FactoryError, InstanceLock, Models, Store, matches
from .demo import DEMO, TOUR, DemoWorld, demo_settings, demo_skills, seed_feature, tour
from .deploy import Deployer, scripts
from .engine import Engine
from .preview import Preview, browser
from .project import PACKAGE, Project, deploy_choice, find_root, git_output, load_briefs, placeholders
from .reports import ASKED
from .server import Server
from .setup import NEW_LIMITS
from .setup import init as init_project
from .workers import Worker
from .tools import (Agents, Checks, Git, GitHub, Notifier, Processes, copilot_command, die_with_us, list_models,
                    program, setup_trouble, show, venv_python)

DEMO_PORT = 8699
HELP = """Turn GitHub issues into tested, reviewed, merged and deployed changes.

  factory init              set up the project in this folder
  factory doctor            check this machine and the settings
  factory doctor --sandbox  prove that the builder's sandbox holds here
  factory check             run setup and every check on a fresh checkout
  factory serve             open the dashboard (starts nothing by itself)
  factory serve --demo      try it with pretend work, in any folder
  factory add --issue 53    build an issue, starting the factory if needed
  factory add --spec FILE   build a Spec Kit tasks.md, or break down a BRD or PRD
  factory plan --issue 53   write and criticize a plan, and stop there
  factory build JOB         build a plan that you approved
  factory resume JOB        go on with a job that stopped
  factory verify JOB        check once more that a deployed job works where it runs
  factory learn JOB         have an agent look back at a job for lessons, which you accept or refuse
  factory ask KIND SUBJECT  a report and no change: research, challenge, review, refine, estimate
  factory open              open the dashboard in a browser that can approve
  factory status            list the jobs
  factory stats             what jobs cost, where they fail, and what each reviewer finds
  factory trace FILE        how far each requirement of a document is, and what proves it
  factory tell JOB --text-file FILE
                            tell a stopped job what to do, and try again
  factory stop              stop a factory that runs in the background
  factory guide             print the setup guide, for you or a coding agent
"""


def project() -> Project:
    return Project.load(Path.cwd())


def build(found: Project) -> Engine:
    config, processes = found.config, Processes()
    walls = sandbox.Sandbox(config, found.root, found.main) if config["sandbox"]["builder"] else None
    git, agents = Git(processes, config["base_branch"], found.root), Agents(processes, config, walls)
    return Engine(
        config, Store(found.state), briefs=load_briefs(found.folder), processes=processes, git=git,
        github=GitHub(processes, config, found.root), agents=agents,
        checks=Checks(processes, config, agents.sealed_env, found.root, found.main),
        deployer=Deployer(processes, config, git, found.worktrees, found.root, found.main),
        worktree_root=found.worktrees, skills=hve.load(config, found.root), hve=hve.describe(config, found.root),
        notifier=Notifier(processes, config, found.root),
        preview=Preview(processes, config, agents.sealed_env, found.main),
        workers=[Worker(given, config, git, found.state) for given in config["workers"]],
        settings=settings.for_project(found))


def build_demo() -> tuple[Engine, Path]:
    root = Path(tempfile.mkdtemp(prefix="software-factory-demo-"))
    config = {**DEMO, **TOUR, "concurrency": 1}
    world = DemoWorld(config, delay=2.5)
    other = SimpleNamespace(agents=world, checks=world, preview=world, processes=world.processes)
    tour(world)
    seed_feature(root)
    engine = Engine(config, Store(root), briefs=load_briefs(None), processes=world.processes, git=world, github=world,
                    agents=world, checks=world, deployer=world, worktree_root=root / "worktrees",
                    skills=demo_skills(), hve="demo stand-in", preview=world, demo=True,
                    workers=[workers.Here(other, lambda: 1, "build-1")], settings=demo_settings(root, config))
    engine.poll_seconds = 3.0
    return engine, root


def serve(args) -> int:
    lock = scratch = None
    if args.demo:
        engine, scratch = build_demo()
        port = DEMO_PORT
    else:
        found = project()
        lock = InstanceLock(found.state)
        lock.acquire()
        engine, port = build(found), found.config["port"]
    try:
        server = Server(engine, port if args.port is None else args.port)
    except OSError as error:
        raise FactoryError(f"Could not open the dashboard's port: {error}. Pass --port to use another.") from error
    address = f"http://localhost:{server.port}/"
    print(f"Dashboard: {address}{' (demo)' if args.demo else ''}\nPress Ctrl+C to stop.", flush=True)
    if not args.no_browser:
        webbrowser.open(server.address(10) if server.guarded else address)
    elif server.guarded and sys.stdout.isatty():
        # Only to a person's terminal: a log can be read by the agents that must not have this.
        print(f"To approve in a browser, open this address in it once: {server.address(10)}", flush=True)
    die_with_us()  # after the browser opens, so it isn't one of ours
    try:
        try:
            while True:
                server.show = show
                if not args.demo:
                    server.plan = lambda: _next_port(engine, server, found, args.port)
                loop = threading.Thread(target=engine.loop, name="engine", daemon=True)
                loop.start()
                server.serve_forever()
                if not server.restarting:
                    break
                engine, server, found = _again(engine, server, found, args.port, loop)
        except KeyboardInterrupt:
            pass
        print("Stopping. A deploy in progress finishes first; press Ctrl+C again to abandon it.", flush=True)
        try:
            engine.close()
        except KeyboardInterrupt:
            print("Abandoned the deploy. Check that environment before you deploy again.", flush=True)
            engine.processes.stop_all()
    finally:
        server.server_close()
        if lock:
            lock.release()
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)
    return 0


def _next_port(engine: Engine, server: Server, found: Project, asked: int | None) -> int:
    """Where a restarted factory would listen. Refuses while a restart could do harm or couldn't work."""
    if any(job["stage"] == "deploying" for job in engine.store.jobs()):
        raise FactoryError("A deploy is going on. Restart when it's done.")
    port = Project.load(found.root).config["port"] if asked is None else asked or server.port
    if port != server.port:
        try:
            with socket.create_server(("127.0.0.1", port)):
                pass
        except OSError as error:
            raise FactoryError(f"Port {port} is taken, so choose another in the settings: {error}") from None
    return port


def _again(old: Engine, before: Server, found: Project, asked: int | None, loop) -> tuple[Engine, Server, Project]:
    """Start over in this process with the settings as they are now, or as they were when those don't work."""
    print("Restarting with the new settings.", flush=True)
    running, wanted = old.running, old.at_work()
    old.close()
    loop.join(60)
    old.ended()
    before.server_close()
    try:
        new = Project.load(found.root)
        engine, trouble = build(new), ""
    except Exception as error:  # noqa: BLE001 - a factory that runs as before is better than none
        new, engine = found, build(found)
        trouble = f"The new settings didn't work, so the old ones still count: {error}"
        engine.settings.loaded = ""
    try:
        server = Server(engine, before.port if asked is not None else new.config["port"], before)
    except OSError as error:
        server = Server(engine, before.port, before)
        trouble = trouble or f"The dashboard stays on port {before.port}: {error}"
    engine.take_over(running, wanted)
    engine.trouble = trouble or engine.trouble
    print(f"Dashboard: http://localhost:{server.port}/", flush=True)
    return engine, server, new


def wishes(args) -> dict:
    """What the options ask of a job, for the factory to hold against the project's rules."""
    options = {"profile": "profile", "credits": "max_credits", "minutes": "max_minutes", "ask_before": "ask_before",
               "plan_only": "plan_only"}
    found = {name: value for name, option in options.items()
             if (value := getattr(args, option, None)) is not None and value is not False}
    return {"terms": found} if found else {}


def tell_terms(job: dict) -> None:
    if job["conditions"]:
        print("It waits for you to approve its plan, because you want to be asked before:")
        print("\n".join(f"  - {text}" for text in job["conditions"]))
    limits = [f"{job[key]:,} {what}" for key, what in (("max_credits", "credits"), ("max_minutes", "minutes"))
              if job[key]]
    if limits:
        print(f"At most: {' and '.join(limits)}")
    if job["asked_profile"] and not job["plan_only"]:
        print(f"Worked on as: {job['asked_profile']}, or deeper when the rules say so after intake")
    if job["notices"].get("conditions"):
        print(job["notices"]["conditions"])


def build_plan(args) -> int:
    found = project()
    factory = client.connect(found) or client.start(found)
    try:
        factory.act("build-plan", job_id=args.job)
    except FactoryError as error:
        raise FactoryError(f"{error}\nDashboard: {factory.address}") from None
    print(f"Building {args.job}.\nDashboard: {factory.address}")
    return 0


def resume(args) -> int:
    found = project()
    factory = client.connect(found) or client.start(found)
    factory.act("retry", job_id=args.job)
    print(f"{args.job} goes on where it stopped.\nDashboard: {factory.address}")
    return 0


def verify(args) -> int:
    found = project()
    factory = client.connect(found) or client.start(found)
    print("\n".join(factory.act("verify", job_id=args.job)))
    return 0


def ask(args) -> int:
    found = project()
    factory = client.connect(found) or client.start(found)
    subject = " ".join(args.subject)
    if args.kind in ("challenge", "estimate") and not subject.lstrip("#").isdigit() and "://" not in subject:
        full = (Path.cwd() / subject).resolve()
        if full.is_relative_to(found.root.resolve()):
            subject = full.relative_to(found.root.resolve()).as_posix()
    report_id = factory.act("ask", kind=args.kind, subject=subject, reviewers=args.reviewers or [], post=args.post)
    return follow(factory, report_id)


def learn(args) -> int:
    found = project()
    factory = client.connect(found) or client.start(found)
    done = follow(factory, factory.act("learn", job_id=args.job))
    print("Accept or refuse each lesson in the dashboard, under Questions. Nothing is used before that.")
    return done


def follow(factory, report_id: str) -> int:
    """Wait for an answer and print it."""
    print(f"Asked: {report_id}. An agent takes a few minutes. Closing this doesn't stop it, and the answer is in the "
          f"dashboard too: {factory.address}\n", flush=True)
    while True:
        report = factory.report(report_id)
        if report["state"] != "running":
            break
        time.sleep(2)
    if report["state"] == "failed":
        raise FactoryError(report["error"])
    print(report["text"])
    print(f"{sum(run['credits'] for run in report['agents']):.0f} credits."
          + (f" Posted on #{report['number']}." if report["post"] else ""))
    return 0


def add(args) -> int:
    found = project()
    if args.issue is None and not (args.title and args.body_file):
        raise FactoryError("Give --issue, --spec, or --title with --body-file.")
    if args.issue is not None and (args.title or args.body_file):
        raise FactoryError("Give --issue or a new description, not both.")
    body = args.body_file.read_text(encoding="utf-8-sig") if args.body_file else ""
    deploy = deploy_choice(found.config, args.deploy or found.config["deploy"]["default"])
    factory = client.connect(found) or client.start(found)
    terms = wishes(args)
    if args.issue is not None:
        job_id = factory.act("run-issue", number=args.issue, deploy=deploy, **terms)
    else:
        job_id = factory.act("new-feature", title=args.title, body=body, deploy=deploy, **terms)
    state = factory.state()
    job = next(job for job in state["jobs"] if job["id"] == job_id)
    print(f"Added: {job['title']}\nIssue: {job['url']}\nJob: {job_id}")
    if getattr(args, "plan_only", False):
        print("It gets a plan and stops there. Approve the plan in the dashboard, then run "
              f"`factory build {job_id}` or choose Build now.")
    elif state["environments"]:
        print(f"After the merge: {deploy}")
    tell_terms(job)
    print(f"Dashboard: {factory.address}")
    if job["waits"]:
        print(f"It waits for #{job['waits']['issue']}, which comes first on GitHub. The dashboard can build it anyway.")
        return 0
    ahead = sum(1 for other in state["jobs"] if other["live"] and other["id"] != job_id)
    if ahead >= state["concurrency"] and not job["live"]:
        print(f"It starts when one of the {ahead} running jobs frees a slot.")
    return 0


def add_spec(args) -> int:
    found = project()
    if args.issue is not None or args.title or args.body_file:
        raise FactoryError("Give --spec by itself, or with --deploy.")
    try:
        path = (Path.cwd() / args.spec).resolve().relative_to(found.root.resolve()).as_posix()
    except ValueError:
        raise FactoryError(f"{args.spec} isn't in this repository. The agents can only read files in it.") from None
    deploy = deploy_choice(found.config, args.deploy or found.config["deploy"]["default"])
    factory = client.connect(found) or client.start(found)
    ids = factory.act("add-spec", path=path, deploy=deploy, **wishes(args))
    state = factory.state()
    jobs = [job for job in state["jobs"] if job["id"] in ids]
    jobs.sort(key=lambda job: ids.index(job["id"]))
    for job in jobs:
        print(f"Added: {job['title']}\n  Issue: {job['url']}")
    if jobs[0]["kind"] == "breakdown":
        print("An agent proposes how to cut it into jobs. Nothing is built until you accept that in the dashboard.")
    elif len(jobs) > 1:
        print("They're built in this order, each after the one before it has merged.")
    if state["environments"]:
        print(f"After each merge: {deploy}")
    tell_terms(jobs[0])
    print(f"Dashboard: {factory.address}")
    return 0


def tell(args) -> int:
    found = project()
    text = args.text_file.read_text(encoding="utf-8-sig")
    factory = client.connect(found) or client.start(found)
    print(factory.act("tell", job_id=args.job, text=text, now=args.now))
    print(f"Dashboard: {factory.address}")
    return 0


def open_dashboard(_args) -> int:
    found = project()
    factory = client.connect(found)
    if factory:
        factory.act("open")
    else:
        client.start(found)
    print("Opened the dashboard in your browser. That browser can approve plans, merges and deploys.")
    return 0


def stop(_args) -> int:
    factory = client.connect(project())
    if not factory:
        print(client.NOT_RUNNING)
        return 0
    factory.act("quit")
    print("Stopping. Jobs keep their progress; a deploy in progress finishes first.")
    return 0


def status(_args) -> int:
    found = project()
    factory = client.connect(found)
    print(f"Dashboard: {factory.address}" if factory else client.NOT_RUNNING)
    jobs = {job["id"]: job for job in Store(found.state).jobs()}
    for job in jobs.values():
        before = Engine.waits_for(job, jobs)
        credits = sum(run["credits"] for run in job["agents"])
        first = before["issue"] if before else job["blocked_by"][0]["number"] if Engine.blocked(job) else None
        going = "" if job["stage"] in FINISHED else f"starts after #{first}" if first else "in progress"
        note = job["error"] or job["waiting"] or ("waits for today's credits" if job["hold"] else going)
        line = f"{job['id']:<46} {job['stage']:<14} round {job['round']}  {credits:7.1f} credits  {note}"
        print(line.splitlines()[0])
    return 0


def show_stats(args) -> int:
    if args.days is not None and args.days < 1:
        raise FactoryError("--days needs a whole number, 1 or more.")
    found = stats.collect(Store(project().state), args.days)
    print(json.dumps(found, indent=2) if args.json else stats.report(found))
    return 0


def trace(args) -> int:
    found = project()
    store = Store(found.state)
    job = next((job for job in store.jobs() if job["id"] == args.what), None)
    if job and not job["spec"]:
        raise FactoryError(f"{args.what} didn't come from a document. The dashboard shows what proves it.")
    path = job["spec"] if job else args.what
    if not job:
        full = (Path.cwd() / path).resolve()
        if full.is_relative_to(found.root.resolve()):
            path = full.relative_to(found.root.resolve()).as_posix()
    path = specs.clean_path(path)
    result = evidence.trace(store, path, Git(Processes(), found.config["base_branch"], found.root).base_file(path),
                            features.stores(found.state, path))
    print(json.dumps(result, indent=2) if args.json else evidence.report(result))
    return 0


def init(_args) -> int:
    print("\n".join(init_project(find_root(Path.cwd()))))
    print("\nNext:\n  1. Describe the project in factory/project.md. Every agent reads it.\n"
          "  2. Review checks and human_required in factory/config.json. `factory guide` explains every setting.\n"
          "  3. Run `factory doctor`, then `factory check`. The builder works in a sandbox, and not\n"
          "     every machine can run one, so run `factory doctor --sandbox` too.\n"
          "  4. Commit the new files. In Copilot chat, type /factory and what you want built.")
    return 0


def guide(_args) -> int:
    print((PACKAGE / "guide.md").read_text(encoding="utf-8"))
    return 0


def worker(args) -> int:
    """The other end of a connection from another machine's factory. No person types this."""
    if args.go:
        workers.go(args.go)
        return 0
    sys.stdout.buffer.write(workers.answer(sys.stdin.buffer.read()))
    return 0


def _worker(found: Project, name: str, git: Git) -> Worker:
    given = next((given for given in found.config["workers"] if given["name"] == name), None)
    if not given:
        raise FactoryError(f"There is no worker {name} in factory/config.json.")
    return Worker(given, found.config, git, found.state)


def check(args) -> int:
    """Prove that a fresh checkout of the base branch passes, before any agent is judged by it."""
    found = project()
    processes = Processes()
    git, agents = Git(processes, found.config["base_branch"], found.root), Agents(processes, found.config)
    checks = Checks(processes, found.config, agents.sealed_env, found.root, found.main)
    folder, log = found.worktrees / "_check", found.state / "check.log"
    commit = git.fetch()
    git("worktree", "remove", "--force", str(folder), check=False)
    git("worktree", "prune")
    folder.parent.mkdir(parents=True, exist_ok=True)
    git("worktree", "add", "--detach", str(folder), commit)
    print(f"Checking {git.upstream} at {commit[:8]} in a fresh checkout"
          f"{f' on {args.worker}' if args.worker else ''}. Output: {log}", flush=True)
    log.unlink(missing_ok=True)
    try:
        files = [name for name in git("ls-files", "-z", cwd=folder).split("\0") if name]
        if args.worker:
            results = workers.check(_worker(found, args.worker, git), folder, log, files)
        else:
            checks.setup(job_id="check", worktree=folder, log=log)
            results = checks.run(job_id="check", worktree=folder, files=files, log=log)
        dirty = git.dirty(folder)
    finally:
        git("worktree", "remove", "--force", str(folder), check=False)
    for result in results:
        print(f"{'ok  ' if result['ok'] else 'FAIL'}  {result['name']} ({result['seconds']}s)")
        if not result["ok"]:
            print("\n".join(f"      {line}" for line in result["tail"].splitlines()[-15:]))
    if dirty:
        print(f"FAIL  The checks changed or left files. Fix the command, or ignore them in git:\n{dirty[:600]}")
    if not results:
        print("There are no checks. Without them only CI and the reviewers judge the work.")
    return 1 if dirty or not all(result["ok"] for result in results) else 0


def doctor_sandbox() -> int:
    found = project()
    config, processes = found.config, Processes()
    git = Git(processes, config["base_branch"], found.root)
    agents = Agents(processes, config, sandbox.Sandbox(config, found.root, found.main))
    print("A small agent now tries what a builder may and may not do here. That takes about a minute and less than two "
          "credits.", flush=True)
    failed = 0

    def show(points, where=""):
        wrong = 0
        for name, trouble in points:
            print(f"{'FAIL' if trouble else 'ok  '}  {where}{name}{f': {trouble}' if trouble else ''}", flush=True)
            wrong += bool(trouble)
        return wrong
    if config["concurrency"]:
        failed += show(sandbox.probe(config, found.root, found.main, found.worktrees, agents, git))
    upstream = git.fetch() if config["workers"] else ""
    for given in config["workers"]:
        machine = Worker(given, config, git, found.state)
        wrong = show(machine.probe(upstream), f"{given['name']}: ")
        if not wrong:
            sandbox.remember(found.state / "workers" / given["name"], machine.hello(deep=True).get("copilot_version"))
        failed += wrong
    if failed:
        print("\nThe sandbox doesn't hold here, or a builder couldn't work in it. `factory guide` says what it needs. "
              "To go without it, set sandbox.builder to false.")
        return 1
    sandbox.remember(found.state, _copilot_version())
    print("\nThe sandbox works here. It doesn't cover the network, and your checks run outside it."
          + ("" if config["sandbox"]["builder"] else " Turn it on with \"sandbox\": { \"builder\": true }."))
    return 0


def _copilot_version() -> str:
    said = subprocess.run([*copilot_command(), "--version"], capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL)
    return (said.stdout.strip().splitlines() or ["unknown"])[0]


def doctor(args) -> int:
    if args.sandbox:
        return doctor_sandbox()

    def version(*command, whole=False):
        done = subprocess.run([shutil.which(command[0]) or command[0], *command[1:]], capture_output=True, text=True,
                              timeout=60, stdin=subprocess.DEVNULL)
        if done.returncode != 0:
            raise FactoryError(((done.stderr or done.stdout).strip().splitlines() or ["it failed"])[0])
        said = (done.stdout or done.stderr).strip()
        return said if whole else said.splitlines()[0]

    failed = _report([
        ("Copilot CLI", lambda: version(*copilot_command(), "--version")),
        ("GitHub CLI", lambda: version("gh", "--version")), ("git", lambda: version("git", "--version"))])
    try:
        found = project()
    except FactoryError as error:
        print(f"FAIL  Settings: {error}")
        return 1
    config = found.config

    def access():
        permissions = json.loads(version("gh", "api", f"repos/{config['repo']}", "--jq", ".permissions"))
        if not permissions["push"]:
            raise FactoryError(f"The signed-in gh account can't push to {config['repo']}.")
        if config["merge"]["admin"] and not permissions["admin"]:
            raise FactoryError("merge.admin is on, but the signed-in gh account isn't an admin.")
        return f"{config['repo']}, {'admin' if permissions['admin'] else 'write'}"

    def base():
        done = subprocess.run(["git", "ls-remote", "--exit-code", "--heads", "origin", config["base_branch"]],
                              cwd=found.root, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        if done.returncode != 0:
            raise FactoryError(f"origin has no branch {config['base_branch']}. Set base_branch.")
        return config["base_branch"]

    def rpi():
        hve.load(config, found.root)
        source = hve.find(config["hve"]["folder"], found.root)
        return f"{source}, {source.folder}"

    def models():
        offered = {model["id"] for model in list_models()}
        settings = Models(config, found.state / "models.json").settings()
        # Jobs go on without a second opinion, so its model can't fail the check.
        optional = f"reviewer-{SECOND_OPINION}"
        extra = {setting["model"] for setting in settings if setting["key"].startswith(optional)}
        used = {setting["model"] for setting in settings if not setting["key"].startswith(optional)}
        if used - offered:
            raise FactoryError(f"Copilot doesn't offer {', '.join(sorted(used - offered))} to this account.")
        lost = ", ".join(sorted(extra - offered))
        return ", ".join(sorted(used | extra)) + (
            f". But not {lost}, so there's no second opinion. Choose another model for reviewer-{SECOND_OPINION}."
            if lost else "")

    def notify():
        path = program(config["notify"]["command"], found.root, None)[0]
        if not Path(path).is_file():
            raise FactoryError(f"{path} wasn't found.")
        return path

    def locate(first, cwd, python):
        if first == "{python}":
            return venv_python(python, found.root, found.main)
        if placeholders([first]):
            return "can't tell until it runs"
        path = program([first], found.root / cwd, None)[0]
        if not Path(path).is_file():
            raise FactoryError("not found on PATH")
        return path

    def folder(path):
        if not path.is_dir():
            raise FactoryError(f"{path} isn't a folder.")
        return path

    settings = [("Settings", lambda: found.folder / "config.json"), ("GitHub access", access), ("Base branch", base),
                ("Models", models), *([("HVE Core RPI", rpi)] if config["hve"]["rpi"] else []),
                *([("Notifications", notify)] if config["notify"]["command"] else []),
                *([("Browser for pictures", browser)] if config["preview"]["run"] and not config["preview"]["capture"]
                  else [])]
    steps = [(step["run"], step["cwd"], step["python"]) for step in config["setup"] + config["checks"]]
    apart = config["acceptance_tests"]
    steps += [([apart["run"]], apart["cwd"], apart["python"])] if apart["run"] else []
    steps += [([target[key] for key in ("before", "run", "after") if key in target], ".", target["python"])
              for target in config["deploy"]["targets"]]
    programs = {}
    for runs, cwd, python in steps:
        for command in runs:
            first = command[0]
            name = f"Python in {python}" if first == "{python}" else first
            programs[name] = lambda first=first, cwd=cwd, python=python: locate(first, cwd, python)
    settings += programs.items()

    def there(given):
        machine = Worker(given, config, git, found.state)
        said = machine.hello(deep=True)
        if machine.trouble:
            raise FactoryError(f"{machine.trouble}.")
        missing = {setting["model"] for setting in Models(config, found.state / "models.json").settings()} - set(
            said.get("models", ()))
        if missing:
            raise FactoryError(f"Copilot doesn't offer {', '.join(sorted(missing))} to the account there.")
        going = {job["id"] for job in Store(found.state).jobs() if job["machine"] == given["name"]
                 and job["stage"] not in FINISHED and not job["deploy"]["merge_commit"]}
        left = ", ".join(sorted(set(said["jobs"]) - going))
        kept = sandbox.remembered(found.state / "workers" / given["name"])
        fresh = kept and kept["copilot"] == said.get("copilot_version")
        proven = "" if fresh or not config["sandbox"]["builder"] else (
            ". Its sandbox wasn't tested with this Copilot, so run `factory doctor --sandbox`")
        return (f"{said.get('copilot_version')}, {given['slots']} at once{proven}"
                f"{f'. Left there: {left}. A running factory removes that' if left else ''}")

    def other(name):
        place = (found.root / config["repos"][name]).resolve()
        if not place.is_dir():
            raise FactoryError(f"{place} isn't there. Clone the repository, or correct the path.")
        repo = Project.load(place).config["repo"]
        ask = "{visibility, push: .permissions.push}"
        ours, theirs = (json.loads(version("gh", "api", f"repos/{one}", "--jq", ask))
                        for one in (config["repo"], repo))
        if not theirs["push"]:
            raise FactoryError(f"The signed-in gh account can't push to {repo}.")
        if ours["visibility"] != theirs["visibility"]:
            raise FactoryError(f"{repo} is {theirs['visibility']} and {config['repo']} is {ours['visibility']}. A "
                               "feature can only span repositories with the same visibility.")
        return f"{repo}, {theirs['visibility']}, {place}"
    settings += [(f"Repository {name}", lambda name=name: other(name)) for name in config["repos"]]
    git = Git(Processes(), config["base_branch"], found.root)

    def setup():
        commands = [command for step in config["setup"] for command in step["run"]]
        trouble = next(filter(None, map(setup_trouble, commands)), "")
        if trouble:
            raise FactoryError(trouble)
        return f"{len(commands)} command{'s' if len(commands) > 1 else ''}"

    def shipped():
        git.fetch()
        lost = git.lost(scripts(config))
        if lost:
            raise FactoryError(f"{', '.join(lost)} {'is' if len(lost) == 1 else 'are'} not on {git.upstream}, and "
                               "deploys run from there. Commit, push and merge first.")
        return ", ".join(scripts(config))
    settings += [("Setup", setup)] if config["setup"] else []
    settings += [("Deploy scripts", shipped)] if scripts(config) else []
    settings += [(f"Worker {given['name']}", lambda given=given: there(given)) for given in config["workers"]]
    settings += [(f"Linked folder {link}", lambda link=link: folder(found.main / link))
                 for link in config["deploy"]["links"]]
    failed += _report(settings)
    about = found.folder / "project.md"
    if not about.is_file() or "Replace this" in about.read_text(encoding="utf-8"):
        print("todo  factory/project.md doesn't describe the project yet. Agents judge the work by it.")
    tracked = git_output(found.root, "ls-files", "-z").split("\0")
    idle = [pattern for pattern in config["human_required"]["paths"]
            if not any(matches(name, [pattern]) for name in tracked)]
    if idle:
        print(f"note  No file matches these guarded paths yet: {', '.join(idle)}. Check them for typos.")
    if not config["hve"]["rpi"] and hve.problem():
        print(f"note  {hve.problem()}, so hve.rpi can't be turned on.")
    elif not config["hve"]["rpi"] and hve.find():
        print("note  HVE Core is installed. Set hve.rpi to true to plan, build and review with its RPI skills.")
    if "blockedBy" not in version("gh", "issue", "list", "--help", whole=True):
        print("note  This GitHub CLI is too old to say which issues block others. The factory works, but can't wait "
              "for them.")
    known = [lesson for path in sorted((found.root / lessons.FOLDER).glob("*.md"))
             if (lesson := lessons.read(path.name, path.read_text(encoding="utf-8")))]
    lost, old = lessons.stale(known, tracked, date.today())
    if lost:
        print(f"note  These lessons match no file any more: {', '.join(lost)}. Change or delete them in "
              f"{lessons.FOLDER}/.")
    if old:
        print(f"note  Nobody has confirmed these lessons for {lessons.OLD} days: {', '.join(old)}. When one still "
              "holds, set its `verified` date.")
    skill = found.root / ".github" / "skills" / "factory" / "SKILL.md"
    if skill.is_file() and skill_version(skill) < skill_version(PACKAGE / "templates" / "SKILL.md"):
        print("note  The /factory skill of this project is older than this factory. Delete "
              ".github/skills/factory/SKILL.md and run `factory init` to get the new one. Then add your own "
              "changes again.")
    if not config["checks"]:
        print("todo  There are no checks. Add your lint and test commands.")
    if not apart["run"]:
        print("note  Independent tests are off, so the builder writes the tests that judge its own work. "
              "`acceptance_tests` in the settings turns them on.")
    tested = sandbox.remembered(found.state)
    if not config["sandbox"]["builder"]:
        print("note  The builder's commands run without a sandbox. `factory doctor --sandbox` checks whether this "
              "machine can run one.")
    elif not tested:
        print("todo  The sandbox is on, but was never tested on this machine. Run `factory doctor --sandbox`.")
    elif tested["copilot"] != _copilot_version():
        print(f"note  The sandbox was tested with {tested['copilot']}. Run `factory doctor --sandbox` again.")
    rules = {"job_credits": "credit limit for a job", "day_credits": "credit limit for a day",
             "job_minutes": "time limit for a job"}
    open_ended = [what for key, what in rules.items() if not config["limits"][key]]
    if open_ended:
        print(f"todo  There is no {' and no '.join(open_ended)}. New projects start with \"limits\": "
              f"{json.dumps(NEW_LIMITS)}.")
    if config["merge"]["auto"] and not config["human_required"]["paths"]:
        print("todo  merge.auto is on, but no files are guarded in human_required.paths.")
    print(f"\nMerging: {'automatic unless a rule needs you' if config['merge']['auto'] else 'you approve every PR'}. "
          f"Dashboard port: {config['port']}. Jobs: {found.state}")
    return 1 if failed else 0


def skill_version(path: Path) -> int:
    found = re.search(r"<!-- factory skill (\d+) -->", path.read_text(encoding="utf-8", errors="replace"))
    return int(found[1]) if found else 0


def _report(checks) -> int:
    failed = 0
    for name, look in checks:
        try:
            print(f"ok    {name}: {look()}")
        except (FactoryError, OSError, subprocess.TimeoutExpired) as error:
            failed += 1
            print(f"FAIL  {name}: {error}")
    return failed


def main() -> int:
    parser = argparse.ArgumentParser(prog="factory", description=HELP,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"software-factory {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    server = commands.add_parser("serve", help="open the dashboard")
    server.add_argument("--demo", action="store_true", help="pretend work; touches nothing outside a temp folder")
    server.add_argument("--port", type=int)
    server.add_argument("--no-browser", action="store_true")
    server.set_defaults(run=serve)
    adder = commands.add_parser("add", help="build an issue or a new feature")
    adder.add_argument("--issue", type=int, help="an existing GitHub issue")
    adder.add_argument("--spec", type=Path, metavar="FILE",
                       help="a Spec Kit tasks.md, BRD, PRD or other Markdown spec in this repository")
    adder.add_argument("--title", help="title for a new issue")
    adder.add_argument("--body-file", type=Path, help="UTF-8 file that describes the new issue")
    planner = commands.add_parser("plan", help="write and criticize a plan, and stop there")
    planner.add_argument("--issue", type=int, help="an existing GitHub issue")
    for parser_of, later in ((adder, False), (planner, True)):
        if later:
            parser_of.add_argument("--spec", type=Path, metavar="FILE", help=argparse.SUPPRESS)
            parser_of.add_argument("--title", help="title for a new issue")
            parser_of.add_argument("--body-file", type=Path, help="UTF-8 file that describes the new issue")
        parser_of.add_argument("--deploy", help="ask, none, all, or environment names separated by commas")
        parser_of.add_argument("--profile", choices=PROFILES, help="how deep to work on it, at least")
        parser_of.add_argument("--max-credits", type=int, help="stop it at so many credits")
        parser_of.add_argument("--max-minutes", type=int, help="stop it after so many minutes of work")
        parser_of.add_argument("--ask-before", action="append", metavar="TEXT",
                               help="what must not happen without you, such as \"changing the database\". "
                                    "Can be repeated")
        parser_of.set_defaults(run=lambda args: add_spec(args) if args.spec else add(args), plan_only=later)
    builder = commands.add_parser("build", help="build a plan that you approved")
    builder.add_argument("job", help="the job's name, as `factory status` shows it")
    builder.set_defaults(run=build_plan)
    resumer = commands.add_parser("resume", help="go on with a job that stopped")
    resumer.add_argument("job", help="the job's name, as `factory status` shows it")
    resumer.set_defaults(run=resume)
    verifier = commands.add_parser("verify", help="check once more that a deployed job works where it runs")
    verifier.add_argument("job", help="the job's name, as `factory status` shows it")
    verifier.set_defaults(run=verify)
    learner = commands.add_parser("learn", help="have an agent look back at a job for lessons")
    learner.add_argument("job", help="the job's name, as `factory status` shows it")
    learner.set_defaults(run=learn)
    asker = commands.add_parser("ask", help="a report from one agent that changes nothing")
    asker.add_argument("kind", choices=ASKED)
    asker.add_argument("subject", nargs="+", help="a question for research, a pull request's number for review and "
                                                  "refine, an issue's number or a file for challenge and estimate")
    asker.add_argument("--as", dest="reviewers", action="append", metavar="REVIEWER",
                       help="who reviews: code, ux, ui, security or rubber-duck. Can be repeated")
    asker.add_argument("--post", action="store_true", help="post the report on the issue or pull request")
    asker.set_defaults(run=ask)
    counter = commands.add_parser("stats", help="what jobs cost, and where they fail")
    counter.add_argument("--days", type=int, help="only jobs that began in the last so many days")
    counter.add_argument("--json", action="store_true", help="the numbers as JSON")
    counter.set_defaults(run=show_stats)
    tracer = commands.add_parser("trace", help="how far each requirement of a document is, and what proves it")
    tracer.add_argument("what", metavar="FILE", help="a document in this repository, or a job that came from one")
    tracer.add_argument("--json", action="store_true", help="the same as JSON")
    tracer.set_defaults(run=trace)
    teller = commands.add_parser("tell", help="tell a job's agent what to do")
    teller.add_argument("job", help="the job's name, as `factory status` shows it")
    teller.add_argument("--text-file", type=Path, required=True, help="UTF-8 file with your instructions")
    teller.add_argument("--now", action="store_true", help="interrupt a running agent instead of waiting for its turn")
    teller.set_defaults(run=tell)
    checker = commands.add_parser("doctor", help="check this machine")
    checker.add_argument("--sandbox", action="store_true", help="try the builder's sandbox with a real, small agent")
    checker.set_defaults(run=doctor)
    prover = commands.add_parser("check", help="run every check on a fresh checkout")
    prover.add_argument("--worker", metavar="NAME", help="run them on this worker")
    prover.set_defaults(run=check)
    # What a factory on another machine calls here over SSH. Not in the help: no person types it.
    remote = commands.add_parser("worker")
    remote.add_argument("--go", type=Path, help=argparse.SUPPRESS)
    remote.set_defaults(run=worker)
    for name, run, text in (("init", init, "set up this project"),
                            ("status", status, "list the jobs"),
                            ("open", open_dashboard, "open the dashboard in a browser that can approve"),
                            ("stop", stop, "stop a background factory"), ("guide", guide, "print the setup guide")):
        commands.add_parser(name, help=text).set_defaults(run=run)
    # Windows consoles and pipes may not be UTF-8, and issue titles can hold anything.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    args = parser.parse_args()
    try:
        return args.run(args)
    except FactoryError as error:
        print(f"factory: {error}", file=sys.stderr)
        return 1
