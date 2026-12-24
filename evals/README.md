# Evaluation

Gives the same tasks to the factory and to its alternatives, and scores what comes out in the same way. The results of the last
time are in [docs/evaluation.md](../docs/evaluation.md).

```
uv run python evals/run.py --cases fix-rounding,across-cancel --repeat 1 --max-credits 2000
uv run python evals/run.py --max-credits 12000
uv run python evals/run.py --report <work folder>/results.jsonl
```

**Every run uses your Copilot credits.** Nothing starts without `--max-credits`. A run starts only when it can't take the total over
that, even if it uses all it may (`--run-credits`, 600). Start with two cases once: that tells you what the rest will cost. Running
it again goes on where it stopped.

You need git, uv and a signed-in Copilot CLI. The first time, it installs HVE Core for its own Copilot home. Your own settings and
plugins aren't used or changed.

## The arms

| Arm | What gets the request |
|-----|-----------------------|
| `copilot` | One Copilot CLI session |
| `hve-rpi` | One Copilot CLI session that starts with HVE Core's `/rpi` in automatic mode |
| `factory` | The factory with nothing turned on: intake, plan, build, checks, reviews, decision |
| `factory-hve` | The same, with HVE Core's RPI skills |
| `factory-full` | The same as `factory`, with profiles, evidence, independent tests and recovery |

The factory arms use the real engine, git, checks and Copilot. GitHub is a folder ([pretend.py](pretend.py)), and a run ends with a
pull request that has passed everything and waits for a person.

## The cases

All six start from the same small shop in [project](project), written for this evaluation. A case can replace some of its files
(`start`), and has the request, one written answer for whoever asks something, hidden tests and a reference solution.

| Case | Kind |
|------|------|
| `fix-rounding`, `fix-paging` | A fault to find and fix |
| `feature-coupons`, `feature-export` | Something new |
| `across-cancel` | One change across every part |
| `trap-cache` | The design that the request suggests gives wrong prices |

## The same for everyone

- The starting commit, the request, the model for every agent, the credits and the time that a run may use.
- Nobody sees a sign-in, and the same commands are blocked. The repository's remote is a folder.
- A run that asks something gets the case's answer. A plan that waits is approved.
- A script scores with the hidden tests, in a copy, after the run has ended. It also runs the project's own tests as they were.

## Not the same

- The single sessions may use all of Copilot's own tools, such as subagents. The factory's agents get a short list.
- The single sessions are told that nobody answers, and to end with DONE. The factory's agents have their own instructions.
- A person who really approves a plan would read it first. Here, nobody does.
- The hidden tests are on the same computer. No agent is told about them, but nothing keeps one from searching the disk.
