# Set up a project

This guide is for a person or a coding agent setting up the software factory in a repository. If you're an agent: do
the steps in order, change only the files named here, and ask before committing.

## Steps

1. Run `factory init` in the repository. It writes the files below, and keeps any that exist.
2. Write `factory/project.md`: what the project is, how it's laid out, and what must never go wrong. Every agent reads
   it, so a few accurate paragraphs matter more than any other setting.
3. Fix `checks` in `factory/config.json`. `init` guesses them; the truth is in the CI workflows and the README. Use the
   same commands CI uses. They must not change files or wait for input.
4. Fix `human_required.paths`: the files where a wrong merge would hurt. `init` lists common names; look for the real
   ones.
5. Describe deployment in `deploy`, or leave it empty.
6. Run `factory doctor`, then `factory check`. The second one runs setup and every check on a fresh checkout of the
   base branch. If it fails there, no job can ever pass. Then run `factory doctor --sandbox`, which uses less than two
   credits: a builder can't run any command on a machine that has no sandbox.
7. Commit the new files. Start with one small, low-risk issue: `/factory 12`.

| File | What it's for |
|------|---------------|
| `factory/config.json` | Settings. Everything has a default |
| `factory/project.md` | About the project, for every agent |
| `factory/agents/<role>.md` | Optional extra rules for one agent, added to its built-in brief |
| `factory/jobs/` | Job state and logs. Ignored by git |
| `.github/skills/factory/SKILL.md` | The `/factory` command in Copilot |

Roles: `intake`, `breakdown` (cuts up a BRD or PRD), `spec`, `builder`, `reviewer-code`, `reviewer-ux`, `reviewer-ui`,
`reviewer-security`, `approver`. With `hve.rpi` or `execution` on, also `researcher` and
`critic`; with `execution`, also `challenger` and `refiner`; with `acceptance_tests`, `tester`; with `recovery`, `diagnoser`. With `second_opinion`, also
`reviewer-rubber-duck`.

## Change settings in the dashboard

**Settings** shows everything that `factory/config.json` can hold, and the text of `factory/project.md`, each with its default.
What you save goes into those two files, so commit them as before. **Use the default** takes a setting out of the file.

- The factory checks the settings before it writes them. What it couldn't start with is refused, with the reason.
- They count after a restart. The page offers **Restart the factory**, also after someone edited the file by hand. Agents on this
  machine stop and go on in the same session. A restart waits for nobody but refuses while a deploy is going on.
- When the new settings don't work after all, the factory goes on with the old ones and says why.
- These settings hold commands that the factory runs, some with your sign-ins. So saving and restarting work only in a browser that
  may approve, as merging does.
- Saving writes the file again in one style, two spaces deep. A file that you laid out by hand looks different after the first time.

Rules for a single agent, `factory/agents/<role>.md`, are still files that you write yourself.

## Path patterns

Patterns such as `api/*` or `*secret*` match the whole path from the repository root. `*` also matches `/`, so `api/*`
covers every folder below `api`. Case matters. `factory doctor` lists guarded patterns that match no file.

## Commands

A command is a string, `"npm test"`, or a list of arguments, `["npm", "test"]`. A string is split into arguments like a
shell would, but no shell runs it: `&&`, pipes and variables don't work. Use a list for Windows backslashes, or call a
script.

In `checks` and `setup`, `run` takes one command string or a list of commands. There, a command written as a list goes
inside that list: `"run": [["npm", "test"]]`.

| Placeholder | Where | Becomes |
|-------------|-------|---------|
| `{python}` | everywhere | The Python in the virtual environment that `python` names, `.venv` by default. A job's own checkout is searched first, then your main one |
| `{main}` | everywhere | The main checkout, where ignored files live |
| `{files}` | checks | The changed files the check covers, one argument each |
| `{file}` | checks | The command runs once for each changed file |
| `{env}`, `{target}`, `{commit}` | deploys | What is being deployed |
| `{anything}` | deploys | A value from the environment's `vars` |

## Checks and setup

```json
"setup": [{ "run": "npm ci" }],
"checks": [
  { "name": "web", "paths": ["web/*"], "cwd": "web", "run": ["npm run lint", "npm test"] },
  { "name": "api", "paths": ["api/*", "shared/*"], "python": "api/.venv", "run": "{python} -m pytest api" },
  { "name": "syntax", "paths": ["*.js"], "run": "node --check {file}" }
]
```

A check runs when a job changes a file that matches its `paths`. `setup` runs once in each new checkout, and again when
the base branch is merged in. Both run without your GitHub and cloud sign-ins. `timeout_minutes` is 60 unless you set it.

Don't turn on git hooks in `setup`. An agent can change the hooks in its checkout, and the factory's own git would run them
outside the sandbox. So the factory stops a job whose checkout has git settings of its own, such as from
`git config --worktree core.hooksPath .githooks`. Run what the hooks do in `checks` instead. `factory doctor` finds such a
command, but not one inside a script.

### Python

A virtual environment in your main checkout is fine when it holds only the project's dependencies. If the project itself
is installed in it in editable mode, checks would test the main checkout's code instead of the branch's, so the factory
refuses. Give each checkout its own environment instead:

```json
"setup": [{ "run": ["uv venv --quiet --clear", "uv pip install --quiet -e .[dev]"] }],
"checks": [{ "name": "python", "paths": ["*"], "run": "{python} -m pytest -q" }]
```

With a `uv.lock`, `uv run pytest` does this by itself.

## Merging

```json
"merge": { "auto": false, "admin": false, "method": "merge" },
"human_required": { "paths": ["api/auth/*", "*migrations/*"], "max_changed_lines": 1500 }
```

- `auto: false` means you approve every pull request in the dashboard. That's the default, and the right start.
- `auto: true` lets the factory merge work its approver accepts, unless a rule needs you: high risk, the security
  surface, a guarded path, too many changed lines, or nothing having tested it. `factory/`, `.github/` and agent
  instruction files such as `AGENTS.md` and `CLAUDE.md` are always guarded.
- `admin: true` merges past branch protection, such as a required review. It needs an admin account. Leave it off unless
  you want exactly that.
- `method` is `merge`, `squash` or `rebase`.

### What a merge leaves behind

- **On the pull request:** one comment with the rounds, the check results, each reviewer's summary, the decision, and the
  models and credits. Full reports and logs stay in `factory/jobs/`. For a reviewer that asked for changes when you merged
  anyway, it gives only the verdict.
- **As an issue:** what intake cut from the request, without the `factory` label. Nothing builds it until you say so.
- **In the job:** `leftovers.log`, when you merged or closed the pull request on GitHub while the checkout held more than
  that. It's a patch for `git apply`.

A merge on GitHub counts at any stage. It deploys by itself only when the merged commit had passed the factory's checks.

## Deploying

```json
"deploy": {
  "environments": [
    { "name": "staging", "vars": { "app": "shop-staging" } },
    { "name": "production", "confirm": "PRODUCTION", "note": "Avoid Friday afternoons.", "vars": { "app": "shop" } }
  ],
  "targets": [
    { "name": "api", "paths": ["api/*", "shared/*"], "run": "az webapp up -n {app}-api", "after": "curl -fsS https://{app}.example.com/health" }
  ],
  "manual_paths": { "infra/*": "Infrastructure changed. Apply it first." }
}
```

- Environments deploy in the order listed, and a failure stops the rest.
- An environment with `confirm` never deploys until someone types that word in the dashboard. Give production one.
- A target deploys when a job changed a file in its `paths`. Targets deploy in the order listed.
- `before` runs for every target before any of them deploys, so a refusal stops everything. `after` checks one target.
- Commands run in a clean checkout of the latest merged code, with your real sign-ins. A script that a command starts has to
  be merged before the first deploy. `factory doctor` names those that aren't.
- `links` names ignored folders of the main checkout that a deploy needs, such as `.azure`. They're linked in while it
  runs. A folder named `.azure` is copied instead, because `azd` refuses a linked one. What `azd` changes in it is saved
  back afterwards, unless you changed the same value meanwhile.
- `unset_env` hides environment variables from deploys, such as `SKIP_*` switches you may have set in your shell.
- `ignore_paths` lists files that never cause a deploy. `manual_paths` shows an instruction when a job touches them.
- `default` is what a job does after its merge unless you say otherwise: `ask`, `none`, `all` or environment names.

### Check that it works there

A deploy that ends without an error can still break something. A target can say how to tell:

```json
{ "name": "api", "paths": ["api/*"], "run": "./deploy.sh {app} {percent}",
  "verify": {
    "run": "python scripts/smoke.py https://{app}.example.com",
    "metrics": "python scripts/metrics.py {app}",
    "minutes": 15, "every_seconds": 60, "failures": 2,
    "limits": { "error_rate": { "max": 0.02, "max_increase": 0.01 } }
  },
  "steps": [10, 50, 100],
  "rollback": { "run": "./deploy.sh {app} {previous}", "auto": false } }
```

- **`verify`** checks the environment for `minutes` after the deploy. `run` works or fails. `metrics` prints one JSON object of
  numbers, such as `{"error_rate": 0.004}`, and `limits` says how high (`max`), how low (`min`) or how much worse than before the
  deploy (`max_increase`) they may get. `failures` bad results in a row fail the check. A command that can't run counts as bad.
- The next environment starts only after the check, with the same commit. Merges and other jobs go on meanwhile. Another deploy to
  the same environment waits. **End the check** ends it early, and nothing goes further by itself.
- **`steps`** sends a share of the traffic first, with a full check after each step. The factory doesn't route traffic: your `run`
  does, with `{percent}`. Until the last step, nothing merges.
- **`rollback`** gets `{previous}`, the last commit that passed the check there. When a check fails, the page offers **Roll back**
  and **Leave it**, and lists every other job whose change would go too. It runs once, and the check runs again. When it fails,
  everything stops and you're told.
- **`"auto": true`** goes back without you, but only when a version is known that passed, nothing newer was deployed since, and
  nothing in between touches `deploy.irreversible_paths`, such as migrations. The factory refuses `auto` without that list.
- A failed check opens one issue that says what to repair. It has no `factory` label, so nothing is built until you want it. Your
  main branch keeps the change, and the next deploy brings it again.

`factory verify <job>` checks a deployed job once more at any time. `factory stats` counts deploys that finished, held up, failed
and went back. The commands run with your real sign-ins, in a checkout of their own.

## Agents and models

- `models` sets the model for each role. `breakdown` uses the `intake` model unless you
  set its own. Every role except those two can use one model, or one for each risk level:
  `"builder": {"low": "...", "medium": "...", "high": "..."}`. The dashboard's **Models** button overrides them on one
  machine.
- `surface_reviewers` maps what intake can flag to the reviewers it brings in. To add a reviewer named `data`, add it
  here, give `reviewer-data` a model, write its whole brief in `factory/agents/reviewer-data.md`, and explain in
  `factory/agents/intake.md` when to flag its surface.
- `agent_timeout_minutes` and `agent_max_credits` cap each run, by role or `default`.
- `stall_minutes` (10) is how long a running agent may write nothing before the dashboard calls it quiet. Nothing is
  stopped because of it.
- `blocked_commands` and `hidden_env` add to what agents may not run and which environment variables they and the checks
  can't see. The defaults cover pushing, `gh`, cloud tools, and names such as `AWS_*` and `*_TOKEN`. To lift one, name it
  in `allowed_commands` or `visible_env`; for example, `"visible_env": ["NPM_TOKEN"]` for a private registry.

## How deep a job is worked on

```json
"execution": { "profile": "auto", "research": "adaptive", "critique": "adaptive", "refine": "never" }
```

A typo doesn't need research, and a change to payments shouldn't skip it. With `profile: "auto"`, which `factory init`
writes, rules pick a profile for each job from what intake rated:

| Profile | When | Before building | After building |
|---------|------|-----------------|----------------|
| `express` | low risk and small, no security surface, not a part of a spec | nothing: intake's scope is the plan | tests, reviews, decision |
| `standard` | everything else | a plan | the same |
| `thorough` | it reaches across components | research, a plan and its critique | also one look for what could go |
| `critical` | high risk | also doubts about the request first, and **you approve the plan** | the same as `thorough`, and checks for `critical` only |

- **A job only goes deeper.** After each build the factory looks at the real change. Over 200 lines, `express` becomes
  `standard`; over 800, `standard` becomes `thorough` (`express_max_lines` and `standard_max_lines`). A file in
  `human_required.paths` makes any job `critical`. It then gets the steps it skipped. Its commits stay.
- Set `profile` to a name for a minimum. **How thoroughly** in a job's details asks for more on one job.
- `research`, `critique` and `refine` can also be `always` or `never`. For `critical` work, `never` counts only for `refine`.
  `factory init` turns `refine` off, because it found nothing in [the evaluation](https://github.com/dannygar/software-factory/blob/main/docs/evaluation.md).
- A check with `"profiles": ["critical"]` runs only for those profiles. Use it for slow tests that risky work should pass.
- `profile: "off"` is what a project without this setting has: every job gets a plan, and with `hve.rpi` also research and
  a critique.

## Proof for each requirement

A plan numbers its acceptance criteria: `- AC-01 (FR-012): ...`. The builder names the files and tests for each one, and the
code reviewer accepts or rejects each one. A script checks the claims, and `evidence.json` in the job's folder keeps them.

```json
"evidence": { "require": ["built", "reviewed"], "critical": ["built", "tested", "reviewed"] }
```

| Word | Means |
|------|-------|
| `built` | A file that the builder named is in the change |
| `tested` | A test that the builder named exists, and the check whose `paths` match its file passed at that commit |
| `reviewed` | The code reviewer accepted it |

`require` is for every job, and `critical` for those worked on as critical, or rated high risk where `execution` is off.
Without this setting, the factory keeps the record and asks for nothing.

A criterion that lacks something brings the job to you before the merge, even when `merge.auto` is on. **Approve** waits until
you let that criterion go, with a reason. The reason holds until a new commit changes the criterion's files. An agent can't
do this, and it isn't posted on GitHub. The pull request gets the record itself: numbers, files, tests and commits.

`factory trace <file>` shows how far each `FR-`, `NFR-`, `AC-` or task number of a document is, over all its jobs. A job's
name works too, and `--json` prints it for a script. In the dashboard, open a job from that document and choose
**Progress of**.

## Tests by someone other than the builder

With this on, a test engineer reads the plan and commits acceptance tests before the builder starts:

```json
"acceptance_tests": {
  "paths": ["tests/*"],
  "run": "uv run pytest -q {test}",
  "passed": "[1-9][0-9]* passed",
  "config": ["*conftest.py", "*pyproject.toml"]
}
```

| Setting | Means |
|---------|-------|
| `paths` | Where new test files may go. The tester can't change a file that exists |
| `run` | Runs one test. `{test}` is its name, starting with its file. `{python}` and `{main}` work as in `checks` |
| `passed` | A regular expression for what your tool prints when a test ran and passed. A skipped test isn't a pass |
| `config` | Files that decide how tests run. When the builder changes one, you decide about the merge |
| `cwd`, `python`, `timeout_minutes` | As in `checks`. The time limit is for each test, 30 minutes by default |

- **They fail first.** The factory runs each test on the code without the change, in a checkout of its own that it sets up
  with `setup`. A test that passes there goes back to the tester once. After that it counts as no proof.
- **They pass later.** After each build and before the merge, each one runs again, by itself, next to your checks.
- **The builder can't bend them.** A changed test fails the round. A builder that finds one wrong says so, and the tester
  looks at it again, twice at most for each job. Then you decide.
- **Not everything can be tested.** The tester says so with a reason. Where `evidence` asks for `tested`, that comes to you.
- The tester works in the builder's sandbox, with the same commands blocked. Express work has no tester.

`factory init` sets this up for pytest. For anything else, take the command that runs a single test:

| Tool | `run` | `passed` |
|------|-------|----------|
| Vitest | `npx vitest run {test}` with one test per file | `Tests +[1-9][0-9]* passed` |
| Jest | `npx jest --runTestsByPath {test}` with one test per file | `Tests: .*[1-9][0-9]* passed` |

Most tools name a single test in their own way. When yours can't take a file and a test in one argument, tell the tester in
`factory/agents/tester.md` to name only files, with one criterion in each.

## When a round fails

```json
"recovery": { "on": true, "max_replans": 2 },
"retries": { "times": 2, "wait_seconds": [60, 300] }
```

Without `recovery`, a failed round goes back to the builder. With it, the factory first asks why:

| Cause | Found by | Goes to |
|-------|----------|---------|
| A mistake in the code | a rule for the first failure, then the diagnoser | the builder |
| A conflict with newer code | a rule | the builder |
| The plan lacked facts | the diagnoser | more research, then a new plan |
| The plan can't work | the builder or the diagnoser | a new plan |
| The request is unclear | the diagnoser | a question on the issue |
| The tests ask for the wrong thing | the diagnoser | the tester, or the builder without `acceptance_tests` |
| The same failure for the third time | a rule | you |

- **The diagnoser** is one more agent. It runs from the second failed round, and when the builder is blocked. It may only
  pick from this list, and anything but a mistake in the code needs a file that shows it.
- **A new plan keeps the commits.** Research and tests that still fit stay too. Reviews and approvals of the old plan don't
  count any more, and a critical job asks you about the new plan. It comes with `max_rounds` new rounds.
- After `max_replans` new plans, the next one needs you. A round that you ask for starts the count again.
- The job shows each cause under **Implementation**.

`retries` is about something else: a lost connection, or a service that's down for a moment. The job then waits without
taking a slot, and the agent goes on in its session. **Try now** ends the wait. `wait_seconds` says how long to wait before
each try. A push, a merge, a deploy and anything that creates something on GitHub are never tried again by themselves,
and neither are a refused sign-in or a limit of yours.

## Conditions, plans and questions

`factory add` takes what one job should hold to:

| Option | What it does |
|--------|--------------|
| `--profile thorough` | Works on it at least that deeply. Needs `execution` |
| `--max-credits 200`, `--max-minutes 60` | Stops it there, when that's less than `limits` allows |
| `--ask-before "changing the database"` | Its plan waits for you and says how it keeps this. The code reviewer checks the change, and a broken one comes to you even when merging is automatic. Can be repeated |

They can only make your project's rules stricter. When a rule holds anyway, the command and the job say so.

**A plan without a build:** `factory plan` takes the same as `factory add`. The job is worked on as `thorough` at least, stops at
its plan and waits. Approve it in the dashboard, then choose **Build now** or run `factory build <job>`, today or next month. When
code that the plan names has changed by then, the plan is checked again first. `factory resume <job>` does what **Try again** does.

**A question:** `factory ask` runs one agent that can only read. Nothing is built.

| Command | What you get |
|---------|--------------|
| `factory ask research "how do refunds work?"` | An answer from the code. No web access |
| `factory ask challenge 53`, or a file | Doubts about an issue or a document |
| `factory ask estimate 53`, or a file | Size, risk, parts, and what such jobs have cost here |
| `factory ask review 88` | A code review of any pull request, also one from a fork. `--as security` asks another reviewer |
| `factory ask refine 88` | What could go from a pull request |

The report is printed and kept under **Questions** in the dashboard. It goes on GitHub only with `--post`. Each answer may cost
`limits.report_credits`, 300 by default, and counts toward the day. A range of credits comes from your merged jobs. With fewer than
five it's a guess, and it says so.

In Copilot chat, `/factory` understands all of this in your own words: "/factory plan #53 thoroughly, below 200 credits, and ask me
before you change the database". `factory doctor` says when the skill in a project is older than the factory.

## Learn from finished jobs

```json
"knowledge": { "propose": true }
```

With this on, an agent looks back at each merged job that needed more than one round, another plan or your feedback, and proposes
at most three lessons. `factory learn <job>` does it for any job. They wait under **Questions** in the dashboard.

Nothing is used before you accept it. Accepting writes a file to `factory/knowledge/` in your checkout. Commit it like any other
setting, and change it when you know better:

```
---
kind: testing
applies: api/orders/*, tests/reconciliation/*
source: 053-cancel-an-order, #61
verified: 2026-12-23
---
Changes to the order calculation also need an update of the reconciliation test.
```

- Agents read the lessons on the main branch only, so a branch can't teach its own reviewers.
- Each agent gets the lessons whose `applies` fits the files that the plan or the change names, at most 20 and 20,000 characters.
  The planners also see a list of the others. A job's page shows who got what.
- A lesson that comes up again confirms the old one: its `source` grows and `verified` is today.
- `factory doctor` names lessons that match no file any more, and those that nobody confirmed for 180 days.
- `factory stats` puts jobs with lessons beside those without. That's no proof that the lessons made the difference.
- Architecture decisions go to `decisions.folder`, not here.

## Who can approve

Approving a plan or a merge, deploying, accepting a breakdown, choosing models and raising limits work only in a browser that
the factory opened itself. Any program on your computer can read the dashboard's page, and an agent must not approve its own
work. When a browser can't approve yet, the dashboard offers to open one that can. So does `factory open`.

- The address that the factory opens works once. When something uses it a second time, no browser can approve until you open
  a new one.
- After the factory restarts, open the dashboard again the same way.
- A program that takes over your browser can still approve. Keep the builder's sandbox on.

## Stronger reviews

### A second opinion

```json
"second_opinion": { "risks": ["medium", "high"] }
```

A reviewer from another model family questions the assumptions behind a change. `factory init` writes this; without it, or
with an empty list, there's none. Its model is `reviewer-rubber-duck` under `models`, `gpt-6.2-sol` by default. When your
account doesn't have that model, jobs go on without a second opinion and say so.

### Pictures of the page

```json
"preview": {
  "run": "npm run dev -- --port {port}", "cwd": ".", "url": "http://127.0.0.1:{port}",
  "pages": ["/", "/orders"], "wait_seconds": 60, "capture": ""
}
```

- Before a UX or UI review, the factory starts the branch's app with `run`, waits until `url` answers, and takes a picture of
  each page at 1280 and 390 pixels wide. Then it ends the app and puts the checkout back as it was.
- The app gets a free port as `{port}` and in `PORT`. It runs like a check, without your sign-ins. Give it test data.
- It needs Edge, Chrome or Chromium. The browser gets an empty profile each time.
- An app that forbids frames, with `X-Frame-Options` or `frame-ancestors`, gets no phone picture.
- For pages behind a sign-in, or that need clicks, write your own `capture` command. It gets `{url}`, `{port}` and
  `{folder}`, and leaves `.png` files in that folder.
- This isn't a test. When there are no pictures, the reviewers judge the code and are told why.

### GitHub Copilot's review

```json
"copilot_review": { "on": true, "effort": "lite", "max_reviews": 3, "timeout_minutes": 20 }
```

- After the factory's own reviewers pass, GitHub Copilot reviews the pull request. The builder fixes or declines each
  comment. The factory replies, closes Copilot's comments, and asks for a review of the new commit.
- After `max_reviews` reviews, comments that are still open come to you. So does a job that Copilot can't review.
- Turn on Copilot code review for the account that owns the repository first. GitHub bills it: on average $0.25 (`lite`),
  $1.50 (`balanced`) or $10 (`max`) for each review, plus Actions minutes. The factory can't read the real cost, so it
  counts 25, 150 or 1,000 credits toward your limits.
- Copilot takes its instructions from the branch. So a person always merges changes to `REVIEW.md` and `.github/`.
- With `on: false`, comments by people still count. Only those who may write to the repository are heard, and an approval
  with a kind word isn't a request. `max_reviews` limits these rounds too.

## Decisions

```json
"decisions": { "folder": "docs/adr", "write": true }
```

- Agents read the Markdown files in `folder` as the base branch has them, so a branch can't change the rules it's judged
  by. Name each file after its claim, such as `2026-01-02-postgres-is-the-only-database.md`: agents choose what to open by
  the names.
- With `write: true`, the spec names each new lasting decision, the builder writes the file in the same change, and the
  code reviewer checks it. `factory init` turns this on; other projects only read until they set it.
- A person always merges changes to that folder, because they steer every later agent.

## One feature in several repositories

```json
"repos": { "api": "../orders-api", "web": "../orders-web" },
"feature_check": { "run": "python checks/whole.py", "environment": "staging" }
```

`repos` belongs in the repository that holds your documents, the home. It names clones on this machine. Each one is set up
with `factory init` and has a factory of its own.

- Add a BRD or PRD as usual. An agent reads the base branch of every repository, and says for each part where it belongs. Before
  you accept, you see the exact text of every issue. Until a part's turn comes, nothing is created in its repository.
- The order keeps every repository working in between: first add to the one that provides something, then move those that use it,
  then remove what's old. A part can wait until another has merged, or until it has passed in an environment.
- Each part becomes a job in its own repository's factory, which decides by its own rules. The home can't approve, merge or deploy
  there. That factory has to be running: when it isn't, the feature waits and says how to start it.
- The next part gets what the ones before it delivered, as quoted data.
- **All repositories need the same visibility**, because the parts carry text from one to the other. That's checked before the
  breakdown and before each part. Two private repositories can still have different people: check that yourself.
- When a part is dropped, the feature waits. Add its issue again in that repository, and it goes on.
- **Hand over nothing more** stops the feature. Jobs that run go on, and nothing is undone.
- Once every part has passed in the `environment` of `feature_check`, your command checks the whole. It runs in the home's checkout
  with your own sign-ins. When it fails, one issue in the home says which versions were tested together. Without `feature_check`,
  the feature is done when all parts have merged.

The home's board shows every feature. `factory trace` and `factory stats` count all of its repositories, and `factory doctor`
checks each one.

## Work on another machine

```json
"workers": [{ "name": "build-1", "ssh": "factory@build-1", "root": "factory-worker", "slots": 2 }]
```

Agents and checks then also run on `build-1`, up to `slots` jobs at once beside the `concurrency` of this machine. `0` for
`concurrency` sends every job to workers. Your machine keeps the rest: the decisions, git, GitHub, merging and deploying.

A worker needs:

- Linux, an SSH server, and an account of its own for the factory. Your machine has to get in without a password:
  `ssh -o BatchMode=yes factory@build-1 true`. A port or a key belongs in your SSH settings.
- git, what your checks need, and **the same version of the factory**: `uv tool install
  git+https://github.com/dannygar/software-factory@v<version>`.
- For the builder's sandbox: `apt install bubblewrap slirp4netns iptables`, or what `copilot help sandbox` says for your system.
- Copilot CLI, with `copilot login` done once. **No other sign-in.** A worker that is signed in to GitHub or a cloud gets no work.

Then run `factory doctor`, `factory doctor --sandbox` and `factory check --worker build-1`. They try the worker too.

What to know:

- Nothing listens there but SSH. The factory sends a commit and the job's files, and brings back commits, reports and logs. None of
  your variables, sign-ins or `.env` files go there, and `{main}` has only what's in git, so `setup` has to do everything.
- A run goes on when the connection drops, or when your factory stops. It's picked up when both are back.
- A job stays on its machine, because its agents' sessions are there. **Where it runs** in its details moves it. Its agents
  then start afresh with the work that came home so far.
- A worker that hasn't answered for ten minutes gets no new work. Its jobs wait, or you move them. What it did after that is
  thrown away, but its credits count.
- When a job ends, everything about it is removed from the worker, or as soon as the worker can be reached.
  A copy of the base branch stays, for the next job.
- Questions, such as `/factory research`, run on this machine.

**Or run the whole factory there.** On a machine that stays on, clone the project, sign in, and start `factory serve
--no-browser` where it keeps running, such as in tmux. The dashboard listens only on that machine, so bring it to yours
with `ssh -L 8765:localhost:8765 build-1`, with the port from `factory serve`. The address it prints lets your browser approve.

## Issues that wait for others

The factory respects GitHub's **blocked by** links between issues. The queue skips a blocked issue until every blocker is
closed, for whatever reason. One that you add yourself waits too, with **Build it anyway**. This needs a GitHub CLI that
knows these links, such as 2.108; with an older one, everything else works, and `factory doctor` says so.

Between the parts of one spec, the factory's own order decides. The links there only show it.

## The sandbox

```json
"sandbox": { "builder": true, "read": [], "write": [], "deny": [] }
```

With `builder: true`, Copilot runs the builder's commands in an OS sandbox. That's what `factory init` writes; a project
without this setting has no sandbox. Copilot CLI 1.0.130 or newer is needed. `copilot help sandbox` lists the supported
systems and, for Linux, the packages.

| A builder's commands | |
|----------------------|--|
| can write | in the job's checkout, the temp folder, and caches that Copilot allows for the project's tools |
| can read | the main checkout, the job's folder, the Python that your virtual environments build on, and tool settings such as `~/.npmrc`, with any registry token in it |
| can't read | `.env*` files in the main checkout, and your other folders |
| can't change | the main checkout, and git's settings and hooks |

- **Not covered:** the network, your checks, and other ignored files in the main checkout. Name files such as
  `api/local.settings.json` in `deny`. Copilot's own file edits follow the same rules, but the OS doesn't enforce them.
- `read`, `write` and `deny` add paths: absolute, from `~`, or from the main checkout.
- Nothing falls back to running without it. When the machine can't run a sandbox, every command of the builder fails.
- Where there's no keychain, such as on a Linux server, Copilot keeps its sign-in in a file. The builder's commands can't read it,
  but your checks can, because they run outside the sandbox.
- Each job's builder has its own Copilot home folder beside its checkout. Your Copilot settings, skills and plugins
  don't reach it.
- `factory doctor --sandbox` lets a real agent try all of this in a temporary checkout, and looks at what happened on disk.
  Run it again after you update Copilot.

## Limits

```json
"limits": { "job_credits": 2000, "day_credits": 6000, "job_minutes": 480 }
```

- `0` means no limit, and that's what a project has until it sets one. `factory init` writes the numbers above. The lowest
  limit is 30, because Copilot starts no agent with less.
- `job_minutes` counts the time that agents, checks and setup work on a job, not the time it waits. Agents side by side each
  count. At the limit the job stops, and **Allow more time** lets it go on.
- A day is a calendar day on your computer, and covers this project only.
- `agent_max_credits` still caps each run. The lowest of the three wins.
- What a running agent may still use is set aside, so agents that run side by side can't pass the limit together. When
  too little is left for every reviewer, they take turns.

## Notifications

```json
"notify": { "command": ["python", "tools/tell-me.py"], "on": ["question", "decision", "stopped", "limit"] }
```

- `command` runs on your computer, in the repository, with your own environment variables. Its last argument is the path of
  a JSON file with `event`, `job`, `issue`, `title`, `reason` and `link`. The file is gone when the command ends.
- `title` and `reason` can hold text that other people wrote. Send it as text, and never run it.
- `on` lists the events, for the command and for **Notify me**: `question`, `decision`, `stopped`, `quiet`, `limit`,
  `deploy`, `deploy-failed` and `finished`. All but `finished` are on by default.
- Each event is sent once. A command that fails or takes over a minute holds up nothing, and the dashboard says so.

A command that posts to a webhook, whose address is in an environment variable:

```python
import json, os, sys, urllib.request
event = json.load(open(sys.argv[1], encoding="utf-8"))
text = f"#{event['issue']} {event['title']}: {event['event']}. {event['link']}"
request = urllib.request.Request(os.environ["MY_WEBHOOK"], json.dumps({"text": text}).encode(), {"Content-Type": "application/json"})
urllib.request.urlopen(request, timeout=30)
```

## HVE Core RPI

```json
"hve": { "rpi": true, "folder": "" }
```

- `rpi: true` makes the Spec, Build and code review stops work by HVE Core's Research, Plan, Implement, Review skills.
  Install them with `copilot plugin marketplace add microsoft/hve-core`, then
  `copilot plugin install hve-core@hve-core`. For a fixed version, add `microsoft/hve-core#v4.0.0`, or
  `microsoft/hve-core#release/stable` for its releases.
- `factory doctor` shows the version, the layout and the folder it uses, and fails when a file is missing. With several
  copies installed, a complete one from a marketplace wins. Each job's details name the version it worked by.
- `folder` names a copy of HVE Core to use instead of the installed plugin, absolute or from the repository root. A
  person always merges changes to one in the repository.
- The factory reads the skills when it starts, so restart it after you update HVE Core.
- The skills never come from a job's checkout, so a branch can't change how it's reviewed.
- `factory/agents/<role>.md` still adds your own rules.

## Specs

`factory add --spec <file>` takes a Markdown file on the base branch.

- A file named `tasks.md`, or one with lines such as `- [ ] T001 Create the model`, is read as a Spec Kit task list. Each
  `## ` section with open tasks becomes a job.
  They're built one after another, because Spec Kit says what can go together only inside a phase.
- Any other file goes to the `breakdown` agent, and a person accepts its proposal. It proposes at most 20 jobs.
- The agent says what each part **needs** and which folders it **touches**. A part starts once everything it needs has merged, so
  parts that don't need each other are built side by side, as far as `concurrency` allows. You see that before you accept.
- Two parts that touch the same folder take turns, and another one that is ready goes first. For a part under way, the files that it
  really changed count too. A part that nobody said this about runs by itself. **Build it anyway** ends the wait.
- When two jobs turn out to change the same file after all, both say so and go on. Whichever merges last takes in the other one, and
  is tested again before it merges, as always.
- When nothing comes after several parts, the breakdown has to end with one that checks them together.
- A part that you drop stops only what needs it. **Try again** on the next one builds it without that part.

## Turn on what came later

`factory init` gives new projects all of these. An older project keeps working as it did and gets each one when you add it
to `factory/config.json`:

```json
"limits": { "job_credits": 2000, "day_credits": 6000, "job_minutes": 480 },
"execution": { "profile": "auto" },
"evidence": { "require": ["built", "reviewed"], "critical": ["built", "tested", "reviewed"] },
"acceptance_tests": { "paths": ["tests/*"], "run": "uv run pytest -q {test}", "passed": "[1-9][0-9]* passed", "config": ["*conftest.py", "*pyproject.toml"] },
"recovery": { "on": true, "max_replans": 2 },
"retries": { "times": 2, "wait_seconds": [60, 300] },
"knowledge": { "propose": true },
"sandbox": { "builder": true },
"second_opinion": { "risks": ["medium", "high"] },
"decisions": { "write": true }
```

Run `factory doctor --sandbox` before the first job with the sandbox. `preview`, `copilot_review`, `notify`, `workers` and `repos`
need a choice of yours, so they're off everywhere until you set them up.

After a few weeks, `factory stats` shows what each reviewer finds and what it costs.

## The rest

`concurrency` (2 jobs at once on this machine), `max_rounds` (3 builds before a person is asked), `base_branch`, `labels`, `ci`
(timeouts for GitHub checks), `worktree_root` (job checkouts, `../<folder>-factory`), `port` (each project gets its own),
`name` and `repo` (read from the origin remote).

Restart the factory after you change its settings: with **Restart the factory** in the dashboard, or `factory stop` and then
`factory serve`.

An older version refuses settings it doesn't know. Before you go back to one, remove those that came later:
`repos` and `feature_check` came with 0.5.0, `workers` with 0.4.1, `knowledge` with 0.4.0, `deploy.irreversible_paths` and `verify`, `steps` and `rollback` in a target with 0.3.3, `limits.report_credits` with 0.3.1, `recovery` and `retries` with 0.2.12, `acceptance_tests` with 0.2.11, `evidence` with 0.2.10, `execution`, `limits.job_minutes` and `profiles` in a check with 0.2.9,
`decisions` came with 0.2.7, `second_opinion`, `preview` and `copilot_review` with 0.2.6, `sandbox` with 0.2.5, `limits`
and `notify` with 0.2.4, and `stall_minutes` with 0.2.3.
