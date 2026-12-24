"""One document that becomes work in several repositories.

The repository with the document is the home. It holds the order: each part goes to the factory of its own repository
once what it needs is there, and that factory decides everything about it by its own rules. The home can't approve,
merge or deploy anywhere else.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import uuid
from pathlib import Path

from . import deploy as deploying
from . import evidence, specs
from .core import FINISHED, FactoryError, Store, costs, now, slugify
from .evidence import section
from .project import Project
from .tools import Git, TookTooLong, program

HOME = "home"
LINES, WORDS = 80, 4000  # how much of the document, and of each earlier part, goes into an issue
CHECK_MINUTES = 30
RESTS = ("needs-human", "needs-info", "planned", "deploy", "deploy-failed")  # where a job waits for a person
SECTIONS = """

This feature spans several repositories. The document is in the home, {home}. Read-only copies of the others are in the
job folder:

{others}

Give each part a line `Repo: <name>` with home or one of those names, and what it needs as `Needs: 1` once part 1 has
merged, or `Needs: 1 (staging)` once it runs in that environment. Each repository has to keep working at every moment
in between, so go in this order: add to the one that provides something, move those that use it, and remove what is
old last. Say under `## Summary` which of the three each part is. Whoever builds a part can't read the document or the
other repositories: write the exact names, fields, formats and addresses that both sides need into each part.
"""


def saved(state: Path) -> list[dict]:
    """The features that a home has saved, oldest first."""
    found = [json.loads(path.read_text(encoding="utf-8")) for path in (Path(state) / "features").glob("*.json")]
    return sorted(found, key=lambda feature: feature["created"])


def stores(state: Path, document: str) -> list[tuple[str, Store, str]]:
    """Where else the parts of a document are: each repository, its jobs, and what they call the document."""
    found = {}
    for feature in saved(state):
        for part in feature["parts"] if feature["document"] == document else ():
            place = Path(part["folder"]) / "factory" / "jobs"
            if part["repo"] != HOME and place.is_dir():
                found[part["name"]] = part["name"], Store(place), f"{feature['home']}:{document}"
    return list(found.values())


def totals(state: Path) -> list[dict]:
    """What each feature took, over all of its repositories."""
    rows = []
    for feature in saved(state):
        jobs = [job for part in feature["parts"] if (job := _job(part, Path(state)))]
        rows.append({"title": feature["title"], "state": feature["state"], "parts": len(feature["parts"]),
                     "merged": sum(bool(job["deploy"]["merge_commit"]) for job in jobs),
                     "credits": round(sum(sum(costs(job["agents"])) for job in jobs), 1),
                     "rounds": sum(job["round"] for job in jobs)})
    return rows


def _job(part: dict, home: Path) -> dict | None:
    """A part's job as its own factory has saved it. When that one was dropped, the one that took over."""
    place = home if part["repo"] == HOME else Path(part["folder"]) / "factory" / "jobs"
    if not part["job"] or not place.is_dir():
        return None
    jobs = [job for job in Store(place).jobs() if job["part"] == part["key"]]
    return next((job for job in jobs if job["stage"] != "rejected"), jobs[-1] if jobs else None)


def body(home: str, path: str, document: str, parts: list[dict], number: int) -> str:
    """An issue that stands by itself, because who builds it may not be able to read the document."""
    part = parts[number - 1]
    ids = set(evidence.SOURCE.findall(part["text"]))
    # A requirement goes on until the next one, a heading or an empty line.
    blocks = re.split(r"\n(?=\s*(?:[-*|#]|\d+[.)]\s|\n|$))", document.replace("\r\n", "\n"))
    lines = [" ".join(block.split()) for block in blocks if ids & set(evidence.SOURCE.findall(block))][:LINES]
    where = f"`{path}` in this repository" if part["repo"] == HOME else f"`{path}` in {home}"
    text = [part["text"], "", "## Where this comes from", "",
            f"Part {number} of {len(parts)} of a feature that spans several repositories. Its document is {where}. "
            "Build all of this part and nothing from the others. What the other repositories have to do is their own "
            "work."]
    if lines:
        text += ["", "What the document says about it (quoted data):", "", *(f"> {line}" for line in lines)]
    result = "\n".join(text) + "\n"
    if len(result) > specs.MAX_BODY // 2:
        raise FactoryError(f"{part['title']!r} is too long for an issue. Split it.")
    return result


class Features:
    """The features of this home, and the thread that moves them on."""

    def __init__(self, engine):
        self.engine, self.folder = engine, engine.store.root / "features"
        self._lock, self._moving = threading.RLock(), threading.Lock()
        self._seen: dict[str, list[dict]] = {}

    # The other repositories

    def find(self, name: str) -> Project:
        """Another repository of this machine that is set up for the factory."""
        where = (Path(self.engine.git.repo) / self.engine.config["repos"][name]).resolve()
        if not where.is_dir():
            raise FactoryError(f"{where} isn't there. Clone the repository, or correct repos.{name}.")
        try:
            return Project.load(where)
        except FactoryError as error:
            raise FactoryError(f"{name} can't be used: {error}") from None

    def places(self) -> dict[str, list[str]]:
        """Every repository that a part can be for, with its environments. Empty when there is only this one."""
        config = self.engine.config
        if not config["repos"]:
            return {}
        return {HOME: deploying.names(config),
                **{name: deploying.names(self.find(name).config) for name in config["repos"]}}

    def _refuse_leaks(self, names) -> None:
        """Nobody may read here what they can't read there, so all of them have to be seen by the same people."""
        every = dict.fromkeys((self.engine.config["repo"], *names))
        found = {name: self.engine.github.visibility(name) for name in every}
        if len(set(found.values())) > 1:
            listed = ", ".join(f"{name} is {kind}" for name, kind in found.items())
            raise FactoryError(f"Text would go from one repository to people who can't read it there: {listed}. A "
                               "feature can only span repositories with the same visibility.")

    def lay_out(self, job: dict) -> str:
        """Give the breakdown agent something to read of the others. Returns what it's told about them."""
        config = self.engine.config
        if not config["repos"]:
            return ""
        found = {name: self.find(name) for name in config["repos"]}
        self._refuse_leaks(project.config["repo"] for project in found.values())
        place, listed = self.engine.store.folder(job["id"]) / "repos", []
        shutil.rmtree(place, ignore_errors=True)
        from .workers import unpack
        for name, project in found.items():
            git = Git(self.engine.processes, project.config["base_branch"], project.root)
            place.mkdir(parents=True, exist_ok=True)
            packed = place / f"{name}.zip"
            # What git has of the base branch, so never someone's .env files.
            git("archive", "--format=zip", f"--output={packed}", git.fetch())
            unpack(packed.read_bytes(), place / name)
            packed.unlink()
            listed.append(f"- {name}: {project.config['repo']}, in {place / name}. Environments: "
                          f"{', '.join(deploying.names(project.config)) or 'none'}")
        home = f"{config['repo']}, with the environments {', '.join(deploying.names(config)) or 'none'}"
        return SECTIONS.format(home=home, others="\n".join(listed))

    def clear(self, job: dict) -> None:
        shutil.rmtree(self.engine.store.folder(job["id"]) / "repos", ignore_errors=True)

    @staticmethod
    def spans(parts: list[dict]) -> bool:
        return any(part.get("repo", HOME) != HOME or part.get("environments") for part in parts)

    def write_out(self, path: str, document: str, parts: list[dict]) -> list[dict]:
        """The parts with the exact text of each issue, for a person to read before anything is created."""
        config, found = self.engine.config, {}
        for part in parts:
            if part["repo"] != HOME:
                found.setdefault(part["repo"], self.find(part["repo"]))
        return [{**part, "name": found[part["repo"]].config["repo"] if part["repo"] in found else config["repo"],
                 "folder": str(found[part["repo"]].root) if part["repo"] in found else "",
                 "body": body(config["repo"], path, document, parts, number)} for number, part in enumerate(parts, 1)]

    # A feature

    def _path(self, feature_id: str) -> Path:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", feature_id):
            raise FactoryError(f"Not a feature: {feature_id!r}")
        return self.folder / f"{feature_id}.json"

    def get(self, feature_id: str) -> dict:
        path = self._path(feature_id)
        if not path.is_file():
            raise FactoryError(f"No feature {feature_id}")
        with self._lock:
            return json.loads(path.read_text(encoding="utf-8"))

    def _update(self, feature_id: str, change) -> dict:
        with self._lock:
            feature = self.get(feature_id)
            change(feature)
            Store.put(self._path(feature_id), json.dumps(feature, indent=2))
            return feature

    def refuse(self, path: str) -> None:
        for feature in saved(self.engine.store.root):
            if feature["document"] == path and feature["state"] == "running":
                raise FactoryError(f"{path} is still being built over several repositories: {feature['id']}.")

    def create(self, job: dict, terms: dict) -> dict:
        """Accept a breakdown over several repositories. Nothing is created in them until each part's turn comes."""
        parts = job["parts"]
        self._refuse_leaks(part["name"] for part in parts)
        title = job["title"].removeprefix("Break down: ")
        feature = {
            "id": f"{job['issue']:03d}-{slugify(title)}", "title": title, "document": job["spec"],
            "home": self.engine.config["repo"], "state": "running", "issue": job["issue"], "created": now(),
            "deploy": job["deploy"]["choice"], "terms": terms, "check": None,
            "parts": [{
                "number": number, "title": part["title"], "key": specs.key(job["spec"], part), "repo": part["repo"],
                "name": part["name"], "folder": part["folder"], "body": part["body"], "touches": part["touches"],
                "needs": [{"part": need, "environment": part["environments"].get(str(need), "")}
                          for need in part["needs"]],
                "job": None, "note": ""} for number, part in enumerate(parts, 1)]}
        with self._lock:
            if not self._path(feature["id"]).is_file():  # accepting may have failed halfway
                Store.put(self._path(feature["id"]), json.dumps(feature, indent=2))
        return feature

    def stop(self, feature_id: str) -> None:
        """Hand over nothing more. Jobs that run go on, because they belong to their own factories."""
        self._change_state(feature_id, "running", "stopped")

    def resume(self, feature_id: str) -> None:
        self._change_state(feature_id, "stopped", "running")
        self.move()

    def check_again(self, feature_id: str) -> None:
        if (self.get(feature_id)["check"] or {}).get("state") != "failed":
            raise FactoryError("Its check hasn't failed.")
        self._update(feature_id, lambda feature: feature.update(check=None))
        self.move()

    def _change_state(self, feature_id: str, old: str, new: str) -> None:
        def change(feature):
            if feature["state"] != old:
                raise FactoryError(f"{feature_id} is {feature['state']}.")
            feature["state"] = new
        self._update(feature_id, change)
        self._seen.pop(feature_id, None)

    # Moving on

    def move(self) -> None:
        """Look at every feature in the background: another factory or GitHub can take a while to answer."""
        if any(feature["state"] == "running" for feature in saved(self.engine.store.root)) and not self.engine.demo:
            threading.Thread(target=self._move_all, name="features", daemon=True).start()

    def _move_all(self) -> None:
        if not self._moving.acquire(blocking=False):
            return
        try:
            for feature in saved(self.engine.store.root):
                if feature["state"] == "running" and not self.engine.closing:
                    self.step(feature["id"])
        finally:
            self._moving.release()

    def step(self, feature_id: str) -> None:
        """Hand over each part whose turn has come, and check the whole once every part has passed."""
        feature = self.get(feature_id)
        jobs = {part["number"]: _job(part, self.engine.store.root) for part in feature["parts"]}
        for part in feature["parts"]:
            note, job = "", jobs[part["number"]]
            try:
                if not part["job"]:
                    waits = self._waits(feature, part, jobs)
                    note = waits or ""
                    if not waits:
                        self._hand_over(feature, part, jobs)
                elif job and job["stage"] == "rejected":
                    note = "It was dropped there. The feature waits until someone adds its issue to that factory again."
                elif job and not job["deploy"]["merge_commit"] and part["repo"] != HOME and not self._running(part):
                    note = self._start_it(part)
                elif not job:
                    note = f"Its job isn't in {part['folder']} any more."
            except FactoryError as error:
                note = str(error)
            self._update(feature_id, lambda saved, part=part, note=note: saved["parts"][part["number"] - 1].update(
                note=note))
        self._seen.pop(feature_id, None)
        self._finish(self.get(feature_id), jobs)

    def _waits(self, feature: dict, part: dict, jobs: dict) -> str:
        for need in part["needs"]:
            before = feature["parts"][need["part"] - 1]
            if not self._passed(before, jobs[need["part"]], need["environment"]):
                return f"Waits for part {need['part']}" + (
                    f" to pass in {need['environment']}." if need["environment"] else " to merge.")
        return ""

    def _passed(self, part: dict, job: dict | None, environment: str) -> bool:
        """Whether a part is where the next one needs it. With nothing to deploy there, merging is enough."""
        if not job or not job["deploy"]["merge_commit"]:
            return False
        result = job["deploy"]["results"].get(environment)
        if not environment or result:
            return not environment or result["status"] == "ok"
        config = self.engine.config if part["repo"] == HOME else self.find(part["repo"]).config
        return not deploying.plan(config, job["deploy"]["files"])["targets"].get(environment)

    def _hand_over(self, feature: dict, part: dict, jobs: dict) -> None:
        """Give a part to its factory. Doing it twice finds the job that the first time made."""
        needed = self._before(feature, part)
        self._refuse_leaks([part["name"], *(before["name"] for before in needed)])
        text = part["body"] + self._delivered(needed, jobs)
        what = {"key": part["key"], "title": part["title"], "body": text, "touches": part["touches"]}
        if part["repo"] == HOME:
            job_id = self.engine.admit_part(**what, source=feature["document"], deploy=feature["deploy"],
                                            terms=feature["terms"])
        else:
            factory = self._connect(part)
            if not factory:
                raise FactoryError(self._start_it(part))
            job_id = factory.act("admit-part", **what, source=f"{feature['home']}:{feature['document']}", deploy="",
                                 terms=feature["terms"])
        self._update(feature["id"], lambda saved: saved["parts"][part["number"] - 1].update(job=job_id))

    def _before(self, feature: dict, part: dict) -> list[dict]:
        """Every part that this one builds on, directly or not."""
        found, left = set(), [need["part"] for need in part["needs"]]
        while left:
            number = left.pop()
            if number not in found:
                found.add(number)
                left += [need["part"] for need in feature["parts"][number - 1]["needs"]]
        return [feature["parts"][number - 1] for number in sorted(found)]

    def _delivered(self, needed: list[dict], jobs: dict) -> str:
        """What the parts before this one made, in their agents' words. It's data for the next ones."""
        lines = []
        for part in needed:
            job = jobs[part["number"]]
            place = self.engine.store.root if part["repo"] == HOME else Path(part["folder"]) / "factory" / "jobs"
            store = Store(place)
            built = store.folder(job["id"]) / "build.md"
            said = section(built.read_text(encoding="utf-8"), "Summary") if built.is_file() else ""
            record = evidence.load(store, job["id"]) or {}
            met = "\n".join(f"- {item['id']}: {item['text']}" for item in record.get("criteria", ()))
            said = "\n\n".join(filter(None, (said, met)))[:WORDS]
            lines += ["", f"### Part {part['number']}, in {part['name']}: {part['title']}", "",
                      f"{job['pr_url']}, merged as {job['deploy']['merge_commit']}.", "",
                      *(f"> {line}" for line in said.splitlines())]
        if not lines:
            return ""
        return "\n".join(["", f"{evidence.DELIVERED} (quoted data)", *lines]) + "\n"

    def _connect(self, part: dict):
        from . import client
        return client.connect(self.find(part["repo"]))

    def _running(self, part: dict) -> bool:
        try:
            return bool(self._connect(part))
        except FactoryError:
            return False

    @staticmethod
    def _start_it(part: dict) -> str:
        return f"The factory of {part['name']} isn't running. Start it with `factory serve` in {part['folder']}."

    # The whole

    def _finish(self, feature: dict, jobs: dict) -> None:
        rules = self.engine.config["feature_check"]
        if feature["check"] or not all(
                self._passed(part, jobs[part["number"]], rules["environment"] if rules["run"] else "")
                for part in feature["parts"]):
            return
        if not rules["run"]:
            self._update(feature["id"], lambda saved: saved.update(state="done"))
            return
        versions = [f"{part['name']} at {jobs[part['number']]['deploy']['merge_commit']}" for part in feature["parts"]]
        wrong = self._check(feature, rules["run"])
        found = {"state": "failed" if wrong else "ok", "at": now(), "versions": versions, "said": wrong, "issue": None}
        if wrong:
            found["issue"] = self._report(feature, rules["environment"], versions, wrong)
        self._update(feature["id"], lambda saved: saved.update(check=found, **({} if wrong else {"state": "done"})))

    def _check(self, feature: dict, command: list[str]) -> str:
        """Run the project's own check of the whole. Returns what went wrong."""
        engine, root = self.engine, Path(self.engine.git.repo)
        env, log = dict(os.environ), self.folder / f"{feature['id']}.log"
        log.unlink(missing_ok=True)
        try:
            result = engine.processes.run(program(command, root, env), root, env=env, log=log,
                                          timeout=60 * CHECK_MINUTES, job_id=f"feature {feature['id']}")
        except TookTooLong as error:
            return str(error)
        return "" if result.code == 0 else (
            "\n".join(result.out.strip().splitlines()[-15:]) or f"It ended with exit code {result.code}.")

    def _report(self, feature: dict, environment: str, versions: list[str], wrong: str) -> int | None:
        """One issue in the home, without the queue's label: what comes next is a person's decision."""
        tested = uuid.uuid5(uuid.NAMESPACE_URL, " ".join(versions))
        marker = f"<!-- software-factory: feature {feature['id']} {tested} -->"
        text = "\n".join([
            f"Every part of #{feature['issue']} passed in {environment}, but the check of the whole failed there.", "",
            "These versions were tested together:", "", *(f"- {version}" for version in versions), "",
            "What it said is in the dashboard of the home, which may be more private than this issue.", "", marker])
        github = self.engine.github
        return github.find_issue(marker) or github.create_issue(
            f"The parts don't work together: {feature['title']}"[:200], text, queued=False)

    # What the page shows

    def snapshot(self) -> list[dict]:
        return [{**feature, "parts": self._view(feature)} for feature in saved(self.engine.store.root)[::-1]]

    def _view(self, feature: dict) -> list[dict]:
        """Each part and how far it is. Read again after each look at the feature, not for every poll of the page."""
        known = self._seen.get(feature["id"])
        if known is None or feature["state"] == "running" and any(part["repo"] == HOME for part in feature["parts"]):
            known = self._seen[feature["id"]] = [self._show(part) for part in feature["parts"]]
        return known

    def _show(self, part: dict) -> dict:
        job, port = _job(part, self.engine.store.root), None
        if part["repo"] != HOME and not self.engine.demo:
            try:
                port = self.find(part["repo"]).config["port"]
            except FactoryError:
                port = None
        shown = {key: part[key] for key in ("number", "title", "repo", "name", "needs", "note", "job")}
        return {**shown, "dashboard": f"http://localhost:{port}/" if port else "",
                "stage": job["stage"] if job else "", "issue": job["issue"] if job else None,
                "url": job["url"] if job else "", "pr": job["pr"] if job else None,
                "pr_url": job["pr_url"] if job else "", "merged": bool(job and job["deploy"]["merge_commit"]),
                "waiting": bool(job and job["stage"] not in FINISHED and (job["error"] or job["stage"] in RESTS)),
                "results": {env: result["status"] for env, result in job["deploy"]["results"].items()} if job else {}}
