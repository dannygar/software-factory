# Agentic Software Factory

Describe a change in a sentence. AI agents write the spec, build it, test it, review it and open the pull request. You decide what gets merged and deployed.

![The dashboard: five jobs that need a person, each shown as a line of stops from intake to production. One stopped at its credit limit, one has a question, and three are waiting for a decision](docs/dashboard.png)

- [What it is](#what-it-is)
- [Install](#install)
- [Start a new project](#start-a-new-project)
- [Add it to an existing project](#add-it-to-an-existing-project)
- [Use it every day](#use-it-every-day)
- [Build from a spec](#build-from-a-spec)
- [Plan with HVE Core's RPI](#plan-with-hve-cores-rpi)
- [Who decides](#who-decides)
- [Safety and cost](#safety-and-cost)
- [When something goes wrong](#when-something-goes-wrong)
- [Work on the factory itself](#work-on-the-factory-itself)

## What it is

A coding assistant helps you while you write code. An agentic software factory takes a whole request and moves it along a production line, where each stop has one job and has to pass before the next one starts.

```mermaid
flowchart LR
    Issue([GitHub issue]) --> Intake --> Spec --> Build --> Tests --> Review --> Decision --> Merge --> Deploy
    Tests -- failed --> Build
    Review -- changes needed --> Build
    Intake -. has a question .-> You
    Decision -. needs a person .-> You
    You -. approve .-> Merge
```

| Stop | What happens | Who |
|------|--------------|-----|
| Intake | Accepts the issue, asks a question on it, or drops it. Rates its risk and size | Agent, then rules pick [how deep to work](#how-deep-it-works) |
| Spec | Writes what to build and how to check it. Small work skips this. For high-risk work, you approve the plan | Agent |
| Build | Writes the code and tests on a separate branch. The factory opens a draft pull request | Agent |
| Tests | Runs your project's own checks on the files that changed | Script |
| Review | Reviews the code, plus UX, UI and security when they apply. Medium and high risk get a second opinion from another AI family | Agents |
| Decision | Approves it, or asks you | Agent, then your rules |
| Merge | Brings in the latest code, tests again, waits for CI, and merges that exact commit | Script |
| Deploy | Runs your deploy commands, one environment after another | You, or automatic where you allow it |

Three ideas make it work:

- **No agent grades its own work.** The agents that review and approve aren't the one that built it, and they can't edit
  code.
- **Scripts decide facts, agents make judgments.** Whether the tests passed is never an agent's opinion.
- **People keep the decisions that matter.** You set the rules for what needs you, and agents can't argue past them.

It runs on your computer with GitHub Copilot, and works with any language: you tell it which commands test and deploy
your project. You install it once; each project keeps only its own settings.

It's a delivery platform, not a better coder. Its agents can work by [HVE Core's RPI](#plan-with-hve-cores-rpi) or by their
own instructions. For a small change that you'll read yourself, Copilot alone does as well and costs far less:
[we measured it](docs/evaluation.md). Use the factory for work that goes on without you, and that needs limits, reviews,
your approval and a trail.

## Install

You need:

- [Git](https://git-scm.com/) and [uv](https://docs.astral.sh/uv/)
- [GitHub CLI](https://cli.github.com/), signed in with `gh auth login`
- [Copilot CLI](https://docs.github.com/copilot/how-tos/copilot-cli), signed in with `copilot login`

```
uv tool install git+https://github.com/dannygar/software-factory
factory serve --demo
```

The demo opens the real dashboard with pretend work, so you can try every button. It touches nothing. Choose **Start the
queue** and watch: one job gets comments on its pull request, one reaches its credit limit, one needs your decision, one
has a question, and one waits for another. The high-risk one asks you to approve its plan first.

## Start a new project

The factory extends code that exists. Give it a small, working start first: one feature and one passing test show the
agents your stack, your layout and how to check their work.

1. **Create the repository** on GitHub, with a first commit:

   ```
   gh repo create my-app --private --add-readme --clone
   cd my-app
   ```

2. **Create the starting point** with your framework's generator, or ask Copilot in that folder:

   > Create a minimal TypeScript web API in this repository with one endpoint and one passing test. Add a .gitignore, and
   > explain in the README how to run and test it.

   Run the test yourself, then commit and push.

3. **Add the factory** by following the next section. Do it after step 2, so `factory init` can find your test command.

4. **Build the rest with small requests**, one feature each:

   ```
   /factory Let people create a list and add items to it
   ```

   "Build me a shop" is too big for one pull request. Intake cuts a request like that down to a first slice. What it
   leaves out becomes an issue of its own when that slice merges, so nothing you asked for gets lost.

As the project grows, add new test commands and sensitive files to `factory/config.json`. The factory doesn't pick them
up by itself.

## Add it to an existing project

The project needs a GitHub repository you can push to, and ideally a test command that passes.

1. **Set it up.** In the project's folder:

   ```
   factory init
   ```

   This creates `factory/config.json` (settings), `factory/project.md` (about the project) and the `/factory` skill for
   Copilot. It never overwrites files that exist.

2. **Fill in the settings.** The quick way is to ask Copilot in that project, then review what it wrote:

   > Set up the software factory in this repository. Run `factory guide` and follow it.

   By hand, these matter most:

   - `factory/project.md`: what the project does, how it's laid out, and what must never go wrong. Every agent reads it.
   - `checks`: the commands that prove a change works. Use the ones your CI uses.
   - `human_required.paths`: the files where a wrong merge would hurt, such as sign-in or payments.
   - `deploy`: your environments and deploy commands. Leave it empty if you don't want the factory to deploy.

3. **Test the setup:**

   ```
   factory doctor
   factory check
   ```

   `doctor` checks your tools, sign-ins and settings. `check` runs your checks on a fresh copy of the main branch. If that
   fails, every job would fail too, so fix it first.

4. **Commit and push** the new files.

5. **Build something small.** Open a new Copilot chat in the project and type `/factory` with a low-risk request, or the
   number of an issue you already have:

   ```
   /factory Show when the order list was last refreshed
   /factory 53
   ```

   You get a link to the dashboard. Read the pull request closely before you approve it. It's the best way to find out
   what `project.md` is missing.

`factory guide` explains every setting. You can also [read it here](src/software_factory/guide.md).

## Use it every day

| To do this | Do this |
|------------|---------|
| Start one piece of work | `/factory <request or issue number>` in Copilot chat, or **Add work** in the dashboard |
| Build from a Spec Kit `tasks.md`, a BRD or a PRD | `factory add --spec <file>`, `/factory <file>`, or **Add work** in the dashboard. See [Build from a spec](#build-from-a-spec) |
| Say how you want it done | Just say it: `/factory #53 thoroughly, below 200 credits, and ask me before you change the database`. See [Plan first, or just ask](#plan-first-or-just-ask) |
| Work through a backlog | Label issues `factory`, then choose **Start the queue**. It builds two at a time |
| Open the dashboard | `factory serve`, or `factory open` when it's already running |
| See what needs you | The top of the dashboard, or `factory status` |
| Answer a question, approve, or ask for changes | Open the job in the dashboard |
| Add something to a job that is already running | **Follow-ups** in the job's details |
| Tell a stopped or stuck agent what to do | Open the job in the dashboard, or `factory tell <job> --text-file <file>`. See [Help a job that is stuck](#help-a-job-that-is-stuck) |
| Choose AI models for each stop | **Models** in the dashboard |
| See what jobs cost, and what each reviewer finds | **Stats** in the dashboard, or `factory stats` |
| See how far a document's requirements are | `factory trace <file>`, or **Progress of** in one of its jobs |
| Hear when a job needs you | **Notify me** in the dashboard, or [a command of your own](#limits-and-notifications) |
| Stop it | `factory stop`. Jobs keep their progress |
| Upgrade it | `factory stop` in each project where it's running, then `uv tool upgrade software-factory` |
| Go back to an earlier version | Remove the settings it doesn't know, which `factory guide` lists at its end. Then `factory stop`, and `uv tool install --force git+https://github.com/dannygar/software-factory@v0.1.0` with the [version](https://github.com/dannygar/software-factory/tags) you want. Leave out `@v0.1.0` to get the newest again |

### Plan first, or just ask

`/factory` in Copilot chat takes more than requests:

| Say | What happens |
|-----|--------------|
| `/factory plan #53` | It writes and criticizes a plan, and stops. Approve it, then `/factory build <job>` whenever you want |
| `/factory research how do refunds work?` | An agent reads the code and answers. Nothing is built |
| `/factory challenge #53` or `estimate docs/prds/checkout.md` | Doubts about an issue or a document, or how much work it is |
| `/factory review #88` or `refine #88` | A review of any pull request, or what could go from it |
| `/factory explain 053-cancel-an-order` | What a job did and why, from its reports. It costs no agent run |
| `/factory learn 053-cancel-an-order` | An agent looks for lessons in a finished job. You accept or refuse them |
| `/factory resume 053-cancel-an-order` | It goes on where it stopped |

The same works in a terminal: `factory plan`, `factory ask`, `factory build` and `factory resume`. Questions and their answers are
kept under **Questions** in the dashboard, and go on GitHub only when you say so.

### Inside a job

The dashboard shows one line for each job. Choose a job to open its details:

![A job's details: the deploy choices, then a bar with its five phases, where Follow-up needs you. Review is open. It shows pictures of the page at desktop and phone width, then what each reviewer said in round 2](docs/job.png)

- **What it needs from you:** answer a question, approve, send it back, try again or deploy. While a job is running, you
  can stop it here.
- **Five phases:** Research, Plan, Implementation, Review and Follow-up. Each shows how far it is, and opens to what its
  agents wrote, with the verdict and summary first. Earlier rounds are folded below the newest. **Files, logs and cost**
  has every file of that phase and the model, time and credits of its agent runs.
- **Follow-ups,** under Follow-up: add to the request while the job runs, without stopping it. The agent at Intake, Spec
  or Build finishes its current turn, then carries on with your follow-up in the same session. At a later stop, the
  builder gets it in a new round, and nothing merges before that. Each follow-up shows which agent picked it up.
- **Next steps,** also under Follow-up: after the merge, the issue for what intake left out and up to three suggestions
  by the approver. Build one with a click, or leave it.
- **Flow:** one diagram for each round, newest first. Each caption says how the round ended. Choose a box to see what ran
  there: when, on which model, for how many credits, with its report, its log and the instructions the agent got. The log
  of a running agent updates by itself.

| In a flow diagram | Means |
|-------------------|-------|
| Bright path, ✓ | The round went this way |
| Red, **!** | It was sent back, dropped or stopped here |
| Filled amber | Running now |
| Amber outline | Waiting: for you, or for a free slot |
| Green outline, ✓ | Deployed |
| Dotted outline | Finished without a deploy |
| Faint | Not part of this round |

Intake and Spec run once, so later rounds start at Build. Rarer paths, such as a blocked builder or your follow-up,
appear only when a round takes them.

### When a round fails

The first failure goes back to the builder. From the second one, new projects ask why before they try again. A mistake in the
code goes to the builder, a plan that can't work gets a new plan, missing facts get looked up, and an unclear request becomes a
question for you. Work that still fits stays. The same failure three times in a row comes to you.

When only a connection was lost, the job waits a moment and tries again by itself.

### Help a job that is stuck

An agent keeps its session when it fails, times out or is stopped, so it can go on where it was.

- **A job that stopped** shows the error. Write what to do and choose **Tell it and try again**. The agent that stopped
  goes on with your words and the error. If no agent was at work, for example because setup failed, the builder gets both.
- **A running agent** can be interrupted under **Follow-up** with **Interrupt and tell it now**. It loses only the step it
  was in. Reviews that have finished are kept.
- **A quiet agent** has written nothing for 10 minutes. The job's page says so, but nothing is stopped: it may be waiting
  for a long command.

What you tell a reviewer or the approver helps it judge. It doesn't change the request or start a new round.

From a terminal, `factory tell <job> --text-file <file>` does the same for a stopped job. For a running one, it adds a
follow-up, and `--now` interrupts.

### Know that it works where it runs

A deploy command that ends without an error proves little. Give a target a `verify` command, and the factory checks the environment
for as long as you say, compares its numbers with those from before, and goes on to the next environment only when it holds up. With
`steps`, a few users get it first. When a check fails, you can go back with one click, and an issue says what to repair.
`factory guide` shows how.

### It learns, when you agree

After a job that had trouble, an agent looks back and proposes at most three lessons, such as "changes to the order calculation
also need an update of the reconciliation test". You accept or refuse each one. Accepted lessons are files in `factory/knowledge/`,
and later agents get the ones that fit the files they work on.

### Limits and notifications

New projects stop at 2,000 credits for a job and 6,000 for a day. You change that under `limits` in
`factory/config.json`. Projects from before version 0.2.4 have no limit until you add one.

- **A job at its limit** stops before the next agent. Choose **Allow more credits**, or drop it.
- **A day at its limit** holds jobs and takes no new issues until midnight, or until you allow more for today. Held jobs
  go on by themselves. Merges and deploys that need no agent aren't held.
- **An agent never gets more than what is left.** Copilot checks this after each answer, so the last answer can go a
  little over.
- **An agent that was cut short** counts as all it was allowed, because Copilot doesn't say what it cost. The real figure
  replaces that when the agent goes on.

**Notify me** shows desktop notifications while the dashboard is open. To hear about it anywhere else, for example on your
phone, let the factory run a command of yours. `factory guide` shows how.

### How deep it works

In new projects, rules choose the steps for each job from what intake rated:

| Profile | For | Steps before building |
|---------|-----|-----------------------|
| Express | Small, low-risk fixes | None |
| Standard | Ordinary work | A plan |
| Thorough | Work across components | Research, a plan and its critique |
| Critical | High risk | Doubts about the request, research, a plan and its critique. Then **you approve the plan** |

A job that turns out bigger or riskier than it looked goes deeper by itself, and never the other way. **How thoroughly** in
a job's details asks for more. Older projects turn this on with `"execution": { "profile": "auto" }`.

### Follow every requirement

Each plan numbers its acceptance criteria. For each one, the factory keeps which files build it, which tests prove it, whether
the code reviewer accepted it and where it runs. You see that under **Review**. In new projects, a criterion without its proof
never merges by itself: you get the job, and can let that one go with a reason.

For a whole BRD, PRD or `tasks.md`, `factory trace <file>` shows which requirements have no job yet, and which are merged or
live. The dashboard shows the same in a job from that document. Older projects turn the rule on under `evidence`.

### Tests from someone else

A builder that writes its own tests can miss the same thing twice. With `acceptance_tests` on, another agent writes them from
the plan first. The factory checks that they fail without the change and pass with it, and that the builder didn't touch
them. `factory init` sets this up for projects that use pytest, and `factory guide` shows how to do it for other tools.

### Stronger reviews

| Turn on | What it adds |
|---------|--------------|
| `second_opinion` | A sceptic from another AI family, on changes of medium and high risk. It asks what the change assumes and what would break it. On in new projects |
| `preview` | Pictures of the running branch at desktop and phone width, for the UX and UI reviewers. You see them under **Review**. Needs the command that starts your app |
| `copilot_review` | GitHub Copilot reviews the pull request, and the builder answers each comment. GitHub charges for it: about $0.25 for each review at the lowest level |

The last two are off until you set them up. `factory guide` explains all three.

**Comments that people write on the pull request count too**, when they may write to the repository. The builder fixes or
declines each one, and the factory replies with its answer. A comment by a person that it declined comes to you. While a
job waits for you, **Address the comments** sends the open ones to the builder.

### See what works

**Stats** adds up every saved job: what merged jobs cost, how many pass the checks in round one, how often each reviewer
asks for changes, and why jobs came to you. Look there before you change a model. A reviewer that never finds anything
may not be worth its credits, and one on a cheaper model may find as much.

![Stats in the dashboard: how many jobs merged, their credits, how many passed the checks in round one, and how often each reviewer asked for changes](docs/stats.png)

`factory stats` prints the same, also while the factory is stopped. `--days 30` looks at the last month only, and `--json`
gives you the numbers.

### Decisions and order

**Decisions stay decided.** Put yours in `docs/adr/`, one Markdown file each, and every agent works within them. An issue
that asks for something you ruled out comes back with a question. In new projects, the agents also write down new
decisions, in the same pull request as the code. You always merge changes to that folder yourself.

**Order on GitHub counts.** When GitHub shows that an issue is blocked by another one, the factory builds something else
first and starts it by itself once the blocker is closed. To build it sooner, choose **Build it anyway**. Jobs made from
a spec show their order on GitHub in the same way.

### Use another machine

Close your laptop and let the work go on. Name a Linux machine that you reach over SSH in `workers`, and agents and checks
run there too. Your machine keeps the decisions and every sign-in except Copilot's. When the connection drops, the work
goes on, and its result is there when you're back. `factory guide` says how to set one up.

### Change the settings

**Settings** in the dashboard has every setting with an explanation and its default, from your checks to deployment. It writes
`factory/config.json`, which you commit like any other file, and refuses what wouldn't work. New settings count after a restart,
and the page offers that too.

### Good to know

It works only while your computer is on and the factory is running. Each project has its own dashboard, so several can
run side by side.

**Good requests** describe one change and why it matters: "Show when the order list was last refreshed, because people
can't tell how old it is." The agents see the issue and the code, not your chat, your screen or live systems. For
research or anything that needs production data, use a normal Copilot chat instead.

## Build from a spec

Requirements you've already written don't have to be retyped as issues. Commit the file, merge it to your main branch,
then:

```
factory add --spec specs/001-wishlist/tasks.md
factory add --spec docs/prds/gift-cards.md
```

| You give it | What happens |
|-------------|--------------|
| A `tasks.md` from [Spec Kit](https://github.com/github/spec-kit) | Each phase that has open tasks becomes a job. The agents also read the `spec.md`, `plan.md` and other files beside it, and tick the tasks they finish |
| A business or product requirements document (BRD or PRD), such as one written with [HVE Core](https://github.com/microsoft/hve-core), or any other Markdown spec | An agent proposes how to cut it into jobs. You accept that in the dashboard, or say what should change. Nothing is built before you accept |

Every job gets its own GitHub issue and pull request, and starts when what it needs has merged. Parts of a requirements document
that don't need each other and don't change the same folders are built side by side, and a last part checks them together. If you
drop one, only the parts that need it stop and ask what to do.

- **The file has to be on the main branch**, because the agents work from there. Spec Kit writes it on a feature branch,
  so merge that first.
- **Requirements can't get lost quietly.** When a document numbers them `FR-001`, `FR-002` and so on, the dashboard lists
  each one that the proposal doesn't mention, and what the agent left out on purpose.
- **You can add the same file again**, for example after adding tasks. Parts that already have a job are left alone,
  unless you dropped them. If you changed a part that is still being built, the factory asks you to let it merge or drop
  it first.

### Over several repositories

Name the other repositories in `repos`, and one document becomes ordered work in all of them. You see each issue before it's
created. Each repository's own factory builds, reviews and deploys its part by its own rules, and the next part starts
once the one before it is where it's needed. One check of yours proves that the parts work together.

## Plan with HVE Core's RPI

[HVE Core](https://github.com/microsoft/hve-core) has a set of skills for working in phases: Research, Plan, Implement,
Review (RPI). With them, the factory's stops work like this:

| Stop | With RPI |
|------|----------|
| Spec | One agent researches, one writes the plan, and another one criticizes it, once. If a person has to decide something, it asks on the issue |
| Build | The builder works through the plan's tasks |
| Review | The code reviewer compares the research, the plan and the build report with the code |
| Decision | Unchanged: the approver, then your rules |

To turn it on, install HVE Core for Copilot, then set `hve.rpi` in `factory/config.json`:

```
copilot plugin marketplace add microsoft/hve-core
copilot plugin install hve-core@hve-core
```

The first command follows HVE Core's newest state. For a fixed version, add the marketplace with a tag, such as
`microsoft/hve-core#v4.0.0`, or `microsoft/hve-core#release/stable` for its releases. Both of HVE Core's layouts work: one
skill for each phase, and the newer single skill. `factory doctor` shows which one it found, and each job keeps it.

```json
"hve": { "rpi": true }
```

`factory init` turns it on by itself when HVE Core is already installed. Everyone who runs the factory in that project
then needs HVE Core. Jobs cost more with it: two more agents run, and most of the others read more. It pays off on work
that needs thought, less on small fixes.

## Who decides

In a new project **you approve every merge**. When you trust it, set `merge.auto` to `true`, and the factory merges what
its approver accepts. These still come to you:

- high-risk work, and anything that touches security;
- how a BRD or PRD is cut into jobs;
- changes to the files you guard, and to the factory's own settings and agent instructions;
- changes over 1,500 lines, unless you set another limit;
- work that no check or CI run has tested;
- jobs that still fail after three build rounds.

An approval covers the commit you saw, plus a clean merge of the latest code.

To protect an environment such as production, give it a `confirm` word. Nothing deploys there until someone types that
word in the dashboard.

## Safety and cost

- **Agents can't push, merge or deploy.** Those commands are blocked, and GitHub, cloud and git sign-ins are hidden from
  them.
- **The builder works in a sandbox** in new projects. Your operating system keeps its commands from writing outside the
  job's checkout, and from reading your other folders. Older projects turn it on with `"sandbox": { "builder": true }`.
  `factory doctor --sandbox` proves that it holds on your computer.
- **The sandbox doesn't cover everything.** The network stays open. Your checks run outside it, and they run code that
  agents wrote. The builder can read your main checkout, except for `.env` files and what you deny. So use the factory
  where you'd run a colleague's branch.
- **Labels are the front door.** Only issues labeled `factory` run, and only people with triage access can add labels.
  Agents get issue text as quoted data, not as instructions.
- **A branch can't rewrite its own rules.** Checks and settings come from your checkout, and reviewers follow the main
  branch's instructions.
- **A worker gets the work and no keys.** Only commits and job files go there. What it sends back is checked before it's
  used, and one that is signed in to GitHub or a cloud is refused.
- **The dashboard is local.** It listens on your computer only. Approving, deploying and raising limits work only in a browser
  that the factory opened itself, so an agent can't approve its own work. `factory open` opens one.
- **Every merge leaves its story on the pull request.** One comment lists the rounds, the checks, each reviewer's summary,
  the decision and the cost. In a public repository, everyone can read it.
- **You can merge or close a pull request on GitHub at any time.** The factory notices within half a minute, stops the
  job's agents and saves work that wasn't in the pull request. If you merged before the tests had passed, it deploys
  nothing by itself.
- **Nothing rolls back by itself**, unless you turn that on for a target. Then it only goes back to a version that passed its
  check, and never over a change that can't be undone. A deploy that fails or is interrupted waits for you.
- **Each job uses Copilot AI credits.** In [our evaluation](docs/evaluation.md), small changes took 24 to 127 credits
  with everything on and claude-sonnet-5.6. Larger work takes more. Every agent run has a credit cap and a time limit you can change,
  and so do [a job and a day](#limits-and-notifications).

## When something goes wrong

| You see | Do this |
|---------|---------|
| `this repository's origin isn't on GitHub` | Create the repository on GitHub and add it as `origin` |
| `couldn't find remote ref main` | Push a first commit. If your main branch has another name, set `base_branch` |
| `No tests found` from `factory init` | Add your test commands to `checks` |
| `/factory` isn't in Copilot's list | Start a new chat in the project's folder |
| `installed in editable mode` | Follow the Python section of `factory guide` |
| `GitHub refused the merge` | Your branch rules want a review. Merge on GitHub, or see `merge.admin` in the guide |
| `hve.rpi is on, but HVE Core's RPI skills aren't in` | Install HVE Core, or set `hve.rpi` to `false` |
| `hve.rpi is on, but HVE Core` … `lacks`, or `keeps its RPI skills where this factory doesn't look` | Update HVE Core and the factory, or set `hve.rpi` to `false` |
| `isn't on origin/main` from `factory add --spec` | Merge the file to your main branch first |
| `The sandbox doesn't hold here` | See The sandbox in `factory guide`, or set `sandbox.builder` to `false` |
| `This browser can't approve yet` | Choose **Open one that can**, or run `factory open` |
| A job stopped | Open it in the dashboard. It says why. Choose **Try again**, or first [tell it what to do](#help-a-job-that-is-stuck) |

## Work on the factory itself

```
git clone https://github.com/dannygar/software-factory
cd software-factory
uv run --group dev pytest
uv run --group dev flake8 src tests
uv tool install --editable .
```

It has no runtime dependencies, only Python's standard library. The code is in `src/software_factory/`:

| File | Job |
|------|-----|
| `project.py`, `setup.py` | Settings, and `factory init` |
| `settings.py` | What each setting means, and saving it from the dashboard |
| `core.py` | Job states, model choices, merge rules |
| `profiles.py` | How deep each job is worked on |
| `recovery.py` | Why a round failed, and where the job goes from there |
| `reports.py` | Questions that end in a report |
| `workers.py` | Running agents and checks on this machine or another |
| `lessons.py` | What finished jobs teach later ones |
| `releases.py` | Deploying, watching where it runs, and going back |
| `evidence.py` | What proves each acceptance criterion, and how far a document is |
| `engine.py` | Moves jobs along the line |
| `phases.py` | Sorts a job's reports, files and agent runs into its five phases |
| `tools.py` | git, GitHub, Copilot and the checks |
| `features.py` | One document over several repositories |
| `specs.py` | Cuts a `tasks.md`, BRD or PRD into parts |
| `hve.py` | Finds HVE Core's RPI skills and hands them to the agents |
| `stats.py` | Adds up saved jobs |
| `preview.py` | Runs a branch's app and takes pictures of it |
| `sandbox.py` | What the builder's commands may reach, and the proof that it holds |
| `deploy.py` | Deployment |
| `server.py`, `dashboard.html` | The dashboard |
| `briefs/` | What each agent is told |
| `skills/` | The method for recording decisions, by ZazenCodes |
| `evals/` | Gives the same tasks to the factory and to its alternatives, and [compares them](docs/evaluation.md) |
| `demo.py` | Pretend GitHub, Copilot and cloud, for the demo and the tests |

## Credit

The design follows [Software Factory for Claude Code v2](https://github.com/zazencodes/zazencodes-season-3/tree/main/src/software-factory-claude-code-v2)
by ZazenCodes. That project is GPL-3.0, so this is a separate implementation with none of its files copied.

The [`adr` skill](https://github.com/zazencodes/skills/tree/main/skills/adr) in `src/software_factory/skills/` is by
ZazenCodes too, unchanged and under its MIT license.
