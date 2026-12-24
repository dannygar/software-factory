"""The evaluation itself, with pretend agents. Nothing here uses Copilot."""

import json
import os
import shutil
import sys
from argparse import Namespace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import run as evals  # noqa: E402

# Stands in for Copilot in every arm. It notes what it can see, and its builder knows the reference solution.
PRETEND = r'''
import json, os, pathlib, re, shutil, subprocess, sys

def after(name):
    return sys.argv[sys.argv.index(name) + 1]

here, asked, notes = pathlib.Path(after("-C")), after("-p"), pathlib.Path(os.environ["EVAL_NOTES"])
with open(notes, "a", encoding="utf-8") as handle:
    handle.write(json.dumps({"asked": asked, "secrets": [key for key in os.environ if key in ("GH_TOKEN", "AWS_X")],
                             "gh": os.environ.get("GH_CONFIG_DIR", ""),
                             "denied": "shell(git push)" in sys.argv or "shell" in sys.argv,
                             "files": [str(path) for path in here.parent.rglob("test_*.py")]}) + "\n")
pathlib.Path(after("--usage-output-file")).write_text('{"totalNanoAiu": 2000000000}', encoding="utf-8")

def build():
    shutil.copytree(os.environ["EVAL_REFERENCE"], here, dirs_exist_ok=True)
    subprocess.run(["git", "add", "-A"], cwd=here, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "Build it"], cwd=here, check=True)

prompt = re.search(r"Read the file (.+?) in full", asked)
if not prompt:
    if "decide the rest" in asked:
        build()
        print("Built it.\nDONE")
    else:
        print("Which rule should I follow?")
    sys.exit()
role = pathlib.Path(prompt[1]).name
if role.startswith("builder"):
    build()
print("<<<REPORT\n" + {
    "intake": "DECISION: ACCEPT\nRISK: low\nSURFACES: none\nSIZE: normal\nRESCOPED: no\n\n## Scope\nAll of it.",
    "spec": "SPEC: READY\n\n## Summary\n- Fix it.\n\n## Acceptance criteria\n- AC-01: It's right.",
    "builde": "STATUS: READY\n\n## Summary\n- Fixed.\n\n## Acceptance criteria\n- AC-01: met; files: shop/invoice.py",
    "review": "VERDICT: PASS\n\n## Summary\n- Right.\n\n## Acceptance criteria\n- AC-01: accepted",
    "approv": "DECISION: APPROVE\n\n## Summary\n- Good."}[re.match(r"[a-z]{1,6}", role)[0]] + "\nREPORT>>>")
'''


@pytest.fixture
def work(tmp_path, monkeypatch):
    """A place to run in, with the pretend Copilot and a sign-in that no arm may see."""
    fake = tmp_path / "copilot.py"
    fake.write_text(PRETEND, encoding="utf-8")
    monkeypatch.setattr(evals.tools, "copilot_command", lambda: [sys.executable, str(fake)])
    (tmp_path / "gitconfig").write_text("[user]\n\tname = E\n\temail = e@example.com\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("PATH", os.pathsep.join([str(Path(sys.executable).parent), os.environ["PATH"]]))
    monkeypatch.setenv("EVAL_NOTES", str(tmp_path / "notes.jsonl"))
    monkeypatch.setenv("EVAL_REFERENCE", str(evals.HERE / "cases" / "fix-rounding" / "reference"))
    monkeypatch.setenv("GH_TOKEN", "a sign-in")
    return tmp_path


@pytest.mark.parametrize("name", evals.cases())
def test_the_hidden_tests_tell_the_start_from_the_reference(work, name):
    case = evals.cases()[name]
    repo, _ = evals.lay_out(case, work / "run")
    before = evals.score(case, repo, work / "run")
    shutil.copytree(case["folder"] / "reference", repo, dirs_exist_ok=True)
    evals.git("add", "-A", cwd=repo)
    evals.git("commit", "-qm", "Reference", cwd=repo)
    after = evals.score(case, repo, work / "run")
    assert before["met"] < before["of"] and before["broken"] == 0 and before["lines"] == 0
    assert after["missed"] == [] and after["broken"] == 0 and after["extra_lines"] == 0


@pytest.mark.parametrize(("arm", "questions"), [("copilot", 1), ("factory", 0)])
def test_an_arm_sees_neither_the_hidden_tests_nor_a_sign_in(work, arm, questions):
    options = Namespace(work=work, model="pretend", run_credits=600, minutes=5)
    row = evals.one(arm, "fix-rounding", 1, options, {"plain": str(work), "hve": str(work)})
    assert "broken_run" not in row, row
    assert evals.right(row) and row["questions"] == questions and row["credits"] >= 2 and row["error"] == ""
    seen = [json.loads(line) for line in (work / "notes.jsonl").read_text(encoding="utf-8").splitlines()]
    assert all(not note["secrets"] and "no-credentials" in note["gh"] and note["denied"] for note in seen)
    assert not any("fix_rounding" in name for note in seen for name in note["files"])
    assert any("Accounting found" in note["asked"] for note in seen) == (arm == "copilot")


def test_no_run_starts_that_could_pass_the_limit():
    budget = evals.Budget(1000, 100, 400)
    assert budget.take() and budget.take()
    budget.give(300)
    budget.give(50)
    assert budget.spent == 450 and budget.take()
    budget.give(400)
    assert not budget.take()


def test_the_report_counts_what_was_said_to_be_done_but_was_wrong():
    row = {"arm": "copilot", "case": "fix-paging", "repeat": 1, "met": 5, "of": 5, "missed": [], "broken": 0,
           "finished": True, "rounds": 1, "credits": 10, "seconds": 60, "questions": 0, "decisions": 0,
           "extra_lines": 3, "causes": [], "model": "m", "factory": "1"}
    text = evals.report([row, {**row, "repeat": 2, "met": 4, "missed": ["x"], "credits": 30}])
    assert "| copilot | 2 | 1 | 9 of 10 | 1 | 1 | 0 | 20 (10 to 30) | 1 (1 to 1) |" in text
