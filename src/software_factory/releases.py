"""What happens to a merged change: it deploys, is watched where it runs, and can go back.

A deploy holds two things while it runs: the checkout that all deploys share, and the base branch, which nothing merges
into meanwhile. Watching can take an hour, so it holds neither. That's why a job that is watched has a stage of its own.
"""

from __future__ import annotations

import json
import threading
import time

from . import deploy as deploying
from .core import FactoryError, Store, matches, now

WATCHED = ("verifying",)
TURN = 0.2  # how often a waiting deploy looks again, in seconds


class Releases:
    def __init__(self, engine):
        self.engine, self.store, self.config = engine, engine.store, engine.config
        self.path = engine.store.root / "live.json"
        self._lock = threading.RLock()
        self._threads: dict[str, threading.Thread] = {}

    # ---- What runs where ---------------------------------------------------

    def threads(self) -> list[threading.Thread]:
        return list(self._threads.values())

    def live(self) -> dict:
        """For each environment and target: what was deployed last, and what passed its check there last."""
        with self._lock:
            return json.loads(self.path.read_text(encoding="utf-8")) if self.path.is_file() else {}

    def _note(self, env: str, targets: list[str], **fields) -> None:
        with self._lock:
            known = self.live()
            for name in targets:
                there = known.setdefault(env, {})
                there[name] = {"deployed": None, "passed": None, "job": None, **there.get(name, {}), **fields}
            Store.put(self.path, json.dumps(known, indent=1))

    # ---- Small things ------------------------------------------------------

    def _targets(self, job: dict, env: str) -> list[dict]:
        names = deploying.plan(self.config, job["deploy"]["files"])["targets"][env]
        return [target for target in self.config["deploy"]["targets"] if target["name"] in names]

    def _watched(self, job: dict, env: str) -> list[dict]:
        return [target for target in self._targets(job, env) if target.get("verify")]

    def _record(self, job_id: str, env: str, **fields) -> None:
        self.store.update(job_id, lambda job: job["deploy"]["results"][env].update(at=now(), **fields))

    def _log(self, job_id: str, env: str, kind: str = "") -> object:
        return self.store.folder(job_id) / "deploy" / f"{env}{f'-{kind}' if kind else ''}.log"

    def _label(self, env: str) -> str:
        return self.engine._label(env)

    def holds_main(self, job: dict) -> bool:
        """Whether nothing may merge now, because a deploy is under way or only partly out."""
        watch = job["deploy"].get("watch") or {}
        partly = watch.get("phase", 0) + 1 < watch.get("phases", 1)
        return job["stage"] == "deploying" or job["stage"] in WATCHED and partly

    def _busy(self, env: str, job_id: str) -> dict | None:
        """Another job whose deploy to this environment is still being watched."""
        return next((job for job in self.store.jobs() if job["id"] != job_id and job["stage"] in WATCHED
                     and (job["deploy"].get("watch") or {}).get("env") == env), None)

    def _start(self, job_id: str, work, *args) -> None:
        # A job's own thread launches its automatic deploy, so this can't reuse the engine's one-thread rule.
        thread = self._threads[job_id] = threading.Thread(target=work, args=(job_id, *args), name=f"deploy-{job_id}",
                                                          daemon=True)
        thread.start()

    # ---- Deploying ---------------------------------------------------------

    def launch(self, job_id: str, envs: list[str], commit: str) -> None:
        def mark(job):
            job["deploy"]["watch"] = None
            for env in envs:
                job["deploy"]["results"][env] = {"status": "queued", "commit": commit, "at": now(), "note": ""}
        # The move comes first: a second click is refused before it can touch the results.
        self.store.advance(job_id, "deploying", ", ".join(self._label(env) for env in envs))
        self.store.update(job_id, mark)
        self.engine.processes.clear_stop(job_id)
        self._start(job_id, self._deploy, envs, commit)

    def _deploy(self, job_id: str, envs: list[str], commit: str, phase: int = 0) -> None:
        """Deploy to one environment after another, up to the first one that has to be watched."""
        engine, env = self.engine, envs[0]
        try:
            while envs:
                env = envs[0]
                with self._turn(job_id, env):
                    phases = self._ship(job_id, env, commit, phase)
                if phases:
                    self._begin_watch(job_id, env, envs[1:], commit, phase, phases)
                    self._watch(job_id)
                    return
                self._passed(job_id, env, commit, checked=False)
                envs, phase = envs[1:], 0
        except Exception as error:  # noqa: BLE001 - a deploy failure must always reach the operator
            self._record(job_id, env, status="failed", note=str(error))
            self.store.advance(job_id, "deploy-failed", engine._label(env),
                               waiting=f"The {self._label(env)} deploy failed. {error}")
            return
        self._settle(job_id)

    def _turn(self, job_id: str, env: str):
        """The lock that a deploy needs, once nobody watches this environment any more."""
        engine = self.engine
        while True:
            if engine.closing:
                raise FactoryError("The factory closed before this deploy started.")
            busy = self._busy(env, job_id)
            if busy:
                self._record(job_id, env, note=f"Waits until #{busy['issue']} has been checked there.")
                time.sleep(TURN)
                continue
            engine._deploy_lock.acquire()
            if not self._busy(env, job_id) and not engine.closing:
                return _Held(engine._deploy_lock)
            engine._deploy_lock.release()

    def _ship(self, job_id: str, env: str, commit: str, phase: int) -> int:
        """Run the commands of one phase. Returns how many phases there are when it has to be watched, or 0."""
        job, engine = self.store.get(job_id), self.engine
        targets, watched = self._targets(job, env), self._watched(job, env)
        phases = max(len(target.get("steps", [0])) for target in targets)
        # A target without steps goes out whole, with everyone's first step.
        chosen = [target for target in targets if phase < len(target.get("steps", [0]))]
        percent = {target["name"]: target["steps"][phase] for target in chosen if target.get("steps")}
        self._record(job_id, env, status="running", note="")
        if watched and phase == 0:
            before = {target["name"]: numbers for target in watched if "metrics" in target["verify"]
                      and (numbers := engine.deployer.measure(job_id=job_id, env=env, commit=commit, target=target,
                                                              log=self._log(job_id, env, "check"))) is not None}
            self._record(job_id, env, before=before)
        names = [target["name"] for target in chosen]
        with engine._doing(job_id, f"deploy {self._label(env)}"):
            more = {"percent": percent} if percent else {}
            note = engine.deployer.deploy(job_id=job_id, env=env, commit=commit, targets=names,
                                          log=self._log(job_id, env), **more)
        self._note(env, names, deployed=commit, job=job_id)
        share = {"share": max(percent.values())} if percent else {}
        self._record(job_id, env, note=note, **share)
        return phases if watched else 0

    def _passed(self, job_id: str, env: str, commit: str, checked: bool) -> None:
        job = self.store.get(job_id)
        result = job["deploy"]["results"][env]
        self._record(job_id, env, status="ok", verified=checked, note=result["note"])
        watched = [target["name"] for target in self._watched(job, env)]
        if checked:
            self._note(env, watched, passed=commit)

        def add(record):
            for item in record["criteria"]:
                item["deployed"].append({"environment": env, "at": now(), "commit": commit, "verified": checked})
        self.engine._prove(job_id, add)

    def _settle(self, job_id: str) -> None:
        """Where a job goes once everything that was asked for is out."""
        job = self.store.get(job_id)
        targets = deploying.plan(self.config, job["deploy"]["files"])["targets"]
        live = [env for env, result in job["deploy"]["results"].items() if result["status"] == "ok"]
        last = [env for env in deploying.names(self.config) if targets[env]][-1]
        wanted = [env for env in deploying.planned(job["deploy"]["choice"]) if targets[env]]
        labels = " and ".join(self._label(env) for env in deploying.names(self.config) if env in live)
        if last in live or (wanted and set(wanted) <= set(live)):
            self.store.advance(job_id, "done", f"Deployed to {labels}.")
        else:
            self.store.advance(job_id, "deploy", waiting=f"Live in {labels}. Deploy it further, or finish here.")

    # ---- Watching ----------------------------------------------------------

    def _begin_watch(self, job_id: str, env: str, then: list[str], commit: str, phase: int, phases: int) -> None:
        job = self.store.get(job_id)
        rules = [target["verify"] for target in self._watched(job, env)]
        watch = {"env": env, "then": then, "commit": commit, "phase": phase, "phases": phases, "bad": {}, "checks": 0,
                 "left": 60 * max(rule["minutes"] for rule in rules), "last": []}
        self.store.update(job_id, lambda saved: saved["deploy"].update(watch=watch))
        self._record(job_id, env, status="verifying")
        self.store.advance(job_id, "verifying", self._label(env))

    def _watch(self, job_id: str) -> None:
        """Check an environment again and again until its time is up, or until it has failed often enough."""
        engine = self.engine
        while not engine.closing:
            job = self.store.get(job_id)
            watch = job["deploy"].get("watch")
            if job["stage"] not in WATCHED or not watch:
                return  # a person ended it
            started, env = time.monotonic(), watch["env"]
            targets = self._watched(job, env)
            wrong = self._check(job, env, watch["commit"], targets)
            if engine.closing:
                return
            for target in targets:
                name = target["name"]
                watch["bad"][name] = watch["bad"].get(name, 0) + 1 if wrong[name] else 0
            failed = [target["name"] for target in targets
                      if watch["bad"][target["name"]] >= target["verify"]["failures"]]
            pause = min(target["verify"]["every_seconds"] for target in targets)
            watch.update(checks=watch["checks"] + 1, last=[text for texts in wrong.values() for text in texts])
            over = watch["left"] <= 0 and not any(watch["bad"].values())
            if not failed and not over:
                end = started + pause
                while time.monotonic() < end and not engine.closing and self.store.get(job_id)["stage"] in WATCHED:
                    time.sleep(min(TURN, max(0.01, end - time.monotonic())))
            watch["left"] = max(0, round(watch["left"] - (time.monotonic() - started), 3))
            if self.store.get(job_id)["stage"] not in WATCHED:
                return
            self.store.update(job_id, lambda saved, watch=watch: saved["deploy"].update(watch=watch))
            if failed:
                self._failed(job_id, env, failed, watch["last"])
                return
            if over:
                self._go_on(job_id, watch)
                return

    def _check(self, job: dict, env: str, commit: str, targets: list[dict]) -> dict[str, list[str]]:
        """What is wrong in an environment now, for each target."""
        before = job["deploy"]["results"][env].get("before", {})
        with self.engine._doing(job["id"], f"check {self._label(env)}"):
            return {target["name"]: self.engine.deployer.check(
                job_id=job["id"], env=env, commit=commit, target=target, before=before.get(target["name"]),
                log=self._log(job["id"], env, "check")) for target in targets}

    def _go_on(self, job_id: str, watch: dict) -> None:
        """After a check that passed: the next step here, the next environment, or the end."""
        env, commit, phase = watch["env"], watch["commit"], watch["phase"] + 1
        self.store.update(job_id, lambda saved: saved["deploy"].update(watch=None))
        if phase < watch["phases"]:
            self.store.advance(job_id, "deploying", self._label(env))
            self._deploy(job_id, [env, *watch["then"]], commit, phase)
            return
        self._passed(job_id, env, commit, checked=True)
        if watch["then"]:
            self.store.advance(job_id, "deploying", ", ".join(map(self._label, watch["then"])))
            self._deploy(job_id, watch["then"], commit)
        else:
            self._settle(job_id)

    def end_watch(self, job_id: str) -> None:
        """A person has seen enough. What's out stays, and nothing goes further by itself."""
        job = self.engine._expect(job_id, *WATCHED)
        env = job["deploy"]["watch"]["env"]
        partly = job["deploy"]["watch"]["phase"] + 1 < job["deploy"]["watch"]["phases"]
        self.store.update(job_id, lambda saved: saved["deploy"].update(watch=None))
        note = "You ended the check." + (" Only a part of the traffic has the new version." if partly else "")
        self._record(job_id, env, status="unknown" if partly else "ok", verified=False, note=note)
        self.store.advance(job_id, "deploy", "You ended the check",
                           waiting=f"{note} It's in {self._label(env)}. Deploy it further, or finish here.")

    def verify(self, job_id: str) -> list[str]:
        """Check once more, now, everywhere that a job is live and has something to check with."""
        job = self.store.get(job_id)
        if job["stage"] in ("deploying", *WATCHED):
            raise FactoryError(f"{job_id} is being deployed or checked now. Its page shows how that goes.")
        said = []
        for env, result in job["deploy"]["results"].items():
            targets = self._watched(job, env)
            if result["status"] not in ("ok", "failed", "rolled-back") or not targets:
                continue
            wrong = [text for texts in self._check(
                job, env, result["commit"] if result["status"] != "rolled-back" else result["went_back"],
                targets).values() for text in texts]
            self.store.update(job_id, lambda saved, env=env, wrong=wrong: saved["deploy"]["results"][env].update(
                rechecked={"at": now(), "wrong": wrong}))
            said.append(f"{self._label(env)}: {'; '.join(wrong) if wrong else 'everything checked is fine'}")
        if not said:
            raise FactoryError("There's nothing to check: it isn't live anywhere, or no target of it has `verify` in "
                               "the settings.")
        return said

    # ---- Going back --------------------------------------------------------

    def _failed(self, job_id: str, env: str, targets: list[str], wrong: list[str]) -> None:
        """A check failed: tell a person, file what to repair, and go back when the rules allow that by themselves."""
        said = "; ".join(wrong) or "it failed"
        job = self.store.get(job_id)
        commit = job["deploy"]["results"][env]["commit"]
        back = self._way_back(job, env, commit)
        self._record(job_id, env, status="failed", verified=False, note=f"The check failed: {said}.", back=back)
        share = job["deploy"]["results"][env].get("share")
        partly = f" {share}% of the traffic has the new version." if share and share < 100 else ""
        self.store.advance(job_id, "deploy-failed", f"The check of {self._label(env)} failed", waiting=(
            f"It was deployed to {self._label(env)}, but doesn't hold up there: {said}.{partly}"))
        self._file_repair(job_id, env, targets, wrong)
        if back and back["auto"] and not back["forbids"]:
            self._go_back(job_id, env, by="by itself")

    def _way_back(self, job: dict, env: str, commit: str) -> dict | None:
        """What rolling back here would mean, and what keeps it from happening without a person."""
        targets = [target for target in self._watched(job, env) if target.get("rollback")]
        if not targets:
            return None
        live = self.live().get(env, {})
        known = {live.get(target["name"], {}).get("passed") for target in targets}
        previous = next(iter(known)) if len(known) == 1 else None
        forbids, touched, others = [], [], []
        if not previous:
            forbids.append("No version is known that passed the check here before.")
        elif previous == commit:
            previous = None
            forbids.append("This version passed the check here before, so going back to it changes nothing.")
        if any(live.get(target["name"], {}).get("deployed") != commit for target in targets):
            forbids.append("Something newer was deployed here since.")
        if previous:
            git = self.engine.git
            touched = [name for name in git.between(previous, commit)
                       if matches(name, self.config["deploy"]["irreversible_paths"])]
            if touched:
                forbids.append(f"It holds changes that can't be undone: {', '.join(touched[:10])}.")
            others = [{"issue": other["issue"], "title": other["title"], "id": other["id"]}
                      for other in self.store.jobs()
                      if other["id"] != job["id"] and (merged := other["deploy"]["merge_commit"])
                      and git.contains(merged, commit) and not git.contains(merged, previous)]
        return {"to": previous, "targets": [target["name"] for target in targets], "others": others, "forbids": forbids,
                "auto": all(target["rollback"]["auto"] for target in targets)}

    def roll_back(self, job_id: str, env: str) -> None:
        """A person wants the version from before. What has changed since the page was drawn is looked at again."""
        job = self.engine._expect(job_id, "deploy-failed")
        result = job["deploy"]["results"].get(env, {})
        if not result.get("back") or result.get("went_back"):
            raise FactoryError(f"There is no way back in {env}, or it was tried already.")
        back = self._way_back(job, env, result["commit"])
        if not back["to"] or any(self.live().get(env, {}).get(name, {}).get("deployed") != result["commit"]
                                 for name in back["targets"]):
            raise FactoryError(" ".join(back["forbids"]) or "There is nothing to go back to.")
        self._record(job_id, env, back=back)
        self._start(job_id, self._go_back, env, "because you asked")

    def _go_back(self, job_id: str, env: str, by: str) -> None:
        """Run the project's rollback once. When that fails, everything stops: trying again could make it worse."""
        engine, job = self.engine, self.store.get(job_id)
        result = job["deploy"]["results"][env]
        back, label = result["back"], self._label(env)
        self.store.advance(job_id, "deploying", f"Going back in {label}, {by}")
        self._record(job_id, env, status="rolling-back", went_back=back["to"], note=f"Going back to {back['to'][:8]}.")
        try:
            with self._turn(job_id, env):
                engine.deployer.roll_back(job_id=job_id, env=env, commit=back["to"], targets=back["targets"],
                                          log=self._log(job_id, env, "rollback"))
            self._note(env, back["targets"], deployed=back["to"])
        except Exception as error:  # noqa: BLE001 - this has to reach a person whatever it was
            self._record(job_id, env, status="failed", note=f"Going back failed: {error}")
            self.store.advance(job_id, "deploy-failed", f"Going back in {label} failed", waiting=(
                f"**Going back in {label} failed, and the factory won't try again.** {error} Look at {label} now."))
            return
        targets = [target for target in self._watched(job, env) if target["name"] in back["targets"]]
        wrong = [text for texts in self._check(job, env, back["to"], targets).values() for text in texts]
        state = f"The check still fails there: {'; '.join(wrong)}." if wrong else "The check passes again."
        self._record(job_id, env, status="rolled-back", note=f"Back at {back['to'][:8]}. {state}")
        self._undo_records([job_id, *(other["id"] for other in back["others"])], env, job)
        issue = self.store.get(job_id)["deploy"]["results"][env].get("issue")
        self.store.advance(job_id, "deploy-failed", f"Went back in {label}", waiting=(
            f"{label} is back at {back['to'][:8]}, {by}. {state} {self.config['base_branch']} still has the change, so "
            f"the next deploy brings it again.{f' #{issue} says what to repair.' if issue else ''}"))

    def _undo_records(self, job_ids: list[str], env: str, cause: dict) -> None:
        def add(record):
            for item in record["criteria"]:
                item["deployed"] = [{**where, "rolled_back": now()} if where["environment"] == env else where
                                    for where in item["deployed"]]
        for job_id in job_ids:
            self.engine._prove(job_id, add)
            if job_id != cause["id"]:
                self.engine._notice(job_id, f"rolled back {env}", f"{self._label(env)} went back to a version without "
                                    f"this change, because #{cause['issue']} didn't hold up there.")

    def leave(self, job_id: str, env: str) -> None:
        """A person decides that what's out stays out, although its check failed."""
        job = self.engine._expect(job_id, "deploy-failed")
        if not job["deploy"]["results"].get(env, {}).get("back"):
            raise FactoryError(f"There is nothing to decide about {env}.")
        self._record(job_id, env, back=None, note="The check failed, and you left it there.")
        self.store.update(job_id, {"waiting": f"You left it in {self._label(env)}, although the check failed. Deploy "
                                              "again, or finish here."})

    def _file_repair(self, job_id: str, env: str, targets: list[str], wrong: list[str]) -> None:
        """One issue that says what to repair. Without the queue's label: what comes next is a person's decision."""
        engine, job = self.engine, self.store.get(job_id)
        commit = job["deploy"]["results"][env]["commit"]
        marker = f"<!-- software-factory: repair {job_id} {env} {commit[:12]} -->"
        lines = [f"#{job['issue']} was deployed to {self._label(env)} and its check failed there.", "",
                 f"- Pull request: #{job['pr']}", f"- Commit: {commit}", f"- Targets: {', '.join(targets)}",
                 *(f"- {text}" for text in wrong), "",
                 f"{self.config['base_branch']} still has the change. The next deploy brings it again until this is "
                 "repaired or reverted. The log of the check is on the machine that deployed it.", "", marker]
        try:
            # A crash may have hidden that it was created already.
            number = engine.github.find_issue(marker) or engine.github.create_issue(
                f"Repair in {self._label(env)}: {job['title']}"[:200], "\n".join(lines), queued=False)
        except FactoryError as error:
            engine._notice(job_id, "repair", f"The issue for the repair could not be created. {error}")
            return
        self._record(job_id, env, issue=number)

    # ---- After a restart ---------------------------------------------------

    def recover(self, job: dict) -> None:
        if job["stage"] == "deploying":
            for result in job["deploy"]["results"].values():
                if result["status"] in ("running", "queued", "rolling-back", "verifying"):
                    result["status"] = "unknown"
            self.store.advance(
                job["id"], "deploy-failed", "interrupted", deploy=job["deploy"],
                waiting="The factory stopped during this deploy. Check the environment before you deploy again.")
        elif job["stage"] in WATCHED:
            # Only looking was interrupted. It goes on with the time and the numbers that were saved.
            self._start(job["id"], self._watch)


class _Held:
    """A lock that is held already, to let go of at the end of a block."""

    def __init__(self, lock):
        self.lock = lock

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.lock.release()


def counts(jobs: list[dict]) -> list[dict]:
    """How deploys ended, for each environment."""
    rows: dict[str, dict] = {}
    for job in jobs:
        for env, result in job["deploy"]["results"].items():
            row = rows.setdefault(env, {"environment": env, **dict.fromkeys(
                ("finished", "failed", "verified", "rolled_back"), 0)})
            row["finished"] += result["status"] == "ok"
            row["failed"] += result["status"] in ("failed", "unknown")
            row["verified"] += bool(result.get("verified"))
            row["rolled_back"] += result["status"] == "rolled-back"
    return list(rows.values())
