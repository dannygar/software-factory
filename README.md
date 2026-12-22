# Software factory

Turn GitHub issues into tested, reviewed and merged pull requests with GitHub Copilot agents, then deploy them. You
watch and steer it from a dashboard on your own machine.

Install it once, and use it in any number of projects. Each project keeps only its own settings.

## Install

You need Python 3.12+, [uv](https://docs.astral.sh/uv/), Git, [GitHub CLI](https://cli.github.com/) (signed in) and
[Copilot CLI](https://docs.github.com/copilot/how-tos/copilot-cli) (signed in).

```
uv tool install git+https://github.com/dannygar/software-factory
factory serve --demo
```

The demo is the real dashboard with pretend work. It touches nothing.

To upgrade, run `factory stop` in each project where it's running, then `uv tool upgrade software-factory`.

## Use it in a project

```
cd my-project
factory init
```

This writes `factory/config.json`, `factory/project.md` and the `/factory` skill. Then either follow `factory guide`, or
ask Copilot in that project:

> Set up the software factory in this repository. Run `factory guide` and follow it.

After that, in Copilot chat:

```
/factory Show when the order list was last refreshed
/factory 53
```

Or run `factory serve` and choose **Start the queue** to take every open issue labeled `factory`.

## What happens to an issue

| Stop | What happens | Who |
|------|--------------|-----|
| Intake | Accepts, asks a question on the issue, or drops it. Rates risk and surfaces | Agent |
| Spec | Writes what to build and how to check it | Agent |
| Build | Commits on its own branch in its own checkout. The factory opens a draft PR | Agent |
| Tests | Runs your checks for the changed files. Failures go back to Build | Script |
| Review | Code always; UX, UI and security when they apply | Agents |
| Decision | Approves, or asks you | Agent, then your rules |
| Merge | Merges the base branch in, tests again, waits for CI, merges that exact commit | Script |
| Your environments | Runs your deploy commands, in order | You, or automatic where you allow it |

A job gets three build rounds, then it comes to you.

## Who decides

In a new project **you approve every merge**. When you trust it, set `merge.auto` and it merges what its approver
accepts. High-risk, security, guarded and oversized changes, and anything nothing tested, still come to you. These are
rules in the settings, so an agent can't talk its way past them. An approval covers the commit you saw, plus a clean
merge of the base branch.

## Safety

- Only issues with the `factory` label run, and only people with triage access can add it. Issue text reaches agents as
  quoted data.
- Agents can't push, merge or deploy: those commands are blocked, and GitHub, cloud and git sign-ins are hidden from
  them. The builder still runs shell commands as you and can read your files, so this is a guardrail, not a sandbox.
- Reviewers and the approver follow the base branch's instructions, never a copy the branch may have changed.
- Checks run code the agents wrote. Use it on repositories where you'd run a colleague's branch.
- The dashboard listens on this machine only, and every change needs a token from the page.
- Each agent run has a credit cap and a time limit. One small fix took about 220 AI
  credits with the default models, and others 27 to 55 with Claude Sonnet 5.6 in the main roles.
- A deploy that fails or is interrupted never retries by itself, and nothing rolls back automatically.

## Work on it

```
uv run --group dev pytest
uv run --group dev flake8 src tests
uv tool install --editable .
```

| File | Job |
|------|-----|
| `project.py` | Settings: defaults, validation, briefs |
| `core.py` | Job state machine, model choices, merge rules |
| `engine.py` | Moves jobs along the line |
| `tools.py` | git, gh, Copilot and the checks |
| `deploy.py` | Deployment |
| `server.py`, `dashboard.html` | The dashboard |
| `demo.py` | Pretend GitHub, Copilot and cloud, for the demo and the tests |

No runtime dependencies: the standard library only.

## Credit

The design follows [Software Factory for Claude Code v2](https://github.com/zazencodes/zazencodes-season-3/tree/main/src/software-factory-claude-code-v2)
by ZazenCodes. That project is GPL-3.0, so this is a separate implementation with none of its files copied.
