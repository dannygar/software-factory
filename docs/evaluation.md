# Does the factory build better software?

On small tasks, no. We gave six small tasks to Copilot alone, to HVE Core's RPI, and to the factory. Copilot alone got every one
right, for the fewest credits. The factory cost 5 to 10 times as much, and in the first measurement it was wrong or unfinished more
often.

That showed two faults in the factory. Both are fixed, and the same tasks then came out right every time.

What this can't tell you is how they compare on large or risky work. These tasks were too easy to show a difference there.

## What we compared

| Arm | What gets the request |
|-----|-----------------------|
| Copilot | One Copilot CLI session |
| HVE Core RPI | One Copilot CLI session that starts with `/rpi` in automatic mode |
| Factory | The factory with nothing turned on: intake, plan, build, checks, reviews, decision |
| Factory with HVE Core | The same, and its agents work by HVE Core's RPI skills |
| Factory, everything on | The same as the factory, with profiles, evidence, independent tests and recovery |

Every arm got the same starting commit, request, model for every agent, and limits: 600 credits and 90 minutes. A script scored the
result with hidden tests. [evals/README.md](../evals/README.md) describes the tasks, and what wasn't the same for everyone.

## First measurement

90 runs: five arms, six tasks, three times each. 6,312 credits.

| Arm | All right and finished | Criteria met | Said done, but wrong | Not finished | Credits, median (range) | Minutes, median (range) | Questions and decisions for a person |
|---|--:|--:|--:|--:|--:|--:|--:|
| Copilot | 18 of 18 | 123 of 123 | 0 | 0 | 12 (9 to 17) | 1 (1 to 1) | 0 |
| HVE Core RPI | 18 of 18 | 123 of 123 | 0 | 0 | 53 (38 to 68) | 3 (2 to 5) | 0 |
| Factory | 16 of 18 | 121 of 123 | 2 | 0 | 61 (36 to 81) | 3 (2 to 4) | 9 |
| Factory with HVE Core | 17 of 18 | 122 of 123 | 0 | 1 | 118 (80 to 199) | 5 (4 to 8) | 11 |
| Factory, everything on | 9 of 18 | 119 of 123 | 1 | 8 | 98 (27 to 158) | 6 (2 to 9) | 24 |

"All right and finished" for each task, out of 3:

| Task | Copilot | HVE Core RPI | Factory | Factory with HVE Core | Factory, everything on |
|---|--:|--:|--:|--:|--:|
| Fix rounding | 3 | 3 | 3 | 3 | 1 |
| Fix paging | 3 | 3 | 3 | 3 | 3 |
| Add coupons | 3 | 3 | 3 | 3 | 1 |
| Add an export | 3 | 3 | 3 | 3 | 2 |
| Cancel orders, across every part | 3 | 3 | 1 | 2 | 1 |
| A cache, where the suggested design is wrong | 3 | 3 | 3 | 3 | 1 |

### What went wrong

- **Plans that overruled the request.** Five of the seven missed criteria are the same one. The request to cancel orders said what
  should happen to an unread message. The plan decided otherwise, and everyone after it followed the plan.
- **Criteria that no program can prove.** With evidence required, all eight unfinished runs waited for a person because of a criterion
  such as "the README describes it". The code was right in most of them.
- **Steps that found nothing here.** The critic passed all 30 plans it read. The refiner passed all 12 changes. The challenger asked one
  question in 12 tries.
- **Page reviewers for a program without pages.** Intake marked a command line as a user interface.

One thing worked as intended: every acceptance test by the independent tester failed without the change, so none proved nothing.

## What we changed

- The plan has to do what the request says outright. Intake no longer reopens rules that the request states.
- Acceptance criteria are about behavior that can be checked, not about the README or code style.
- Only pages and screens get page reviewers.
- New projects start without the refiner.

## Second measurement

21 runs with factory 0.3.0, 1,709 credits: the arm with everything on for all six tasks, and the plain factory for the task it had got
wrong. The other arms didn't change, so they didn't run again.

| Arm | Tasks | All right and finished | Criteria met | Credits, median (range) | Minutes, median (range) |
|---|---|--:|--:|--:|--:|
| Factory, everything on | All six | 18 of 18, was 9 | 123 of 123, was 119 | 82 (24 to 127), was 98 | 5 (2 to 8), was 6 |
| Factory | Cancel orders | 3 of 3, was 1 | 27 of 27, was 25 | 61 (58 to 67), was 81 | 3 (3 to 4), was 4 |

**These are the tasks that we found the faults with.** So this shows that those faults are gone. It doesn't show that the factory does
better on tasks it hasn't seen.

## When to use which

- **A small change that you'll read yourself:** use Copilot alone. It's as good and costs far less.
- **A change where you want research and a plan, and stay with it:** use HVE Core's RPI.
- **Work that goes on without you and has to leave a trail:** that's what the factory is for. It adds limits, checks that agents can't
  talk past, reviews by someone other than the builder, your approval, a merge pinned to the tested commit, and deployment.
  This evaluation didn't measure what those are worth. It did measure what they cost.

## How far to trust this

- Three runs of each task are few. A difference of one or two runs means nothing. The costs differ enough to be believed.
- The tasks are small, in one Python program of our own. We also wrote the tests and the factory.
- Nearly everything met every criterion, so the tasks can't tell good from better.
- One model did all the work. The factory's second opinion normally comes from another family, and here it didn't.
- Plans were approved without anyone reading them. A person might have caught the overruled request.
- The first measurement ran from a working folder in which later work went on. The files it used didn't change in that time.

| | First | Second |
|---|---|---|
| Date | December 23 and 24, 2026 | December 24, 2026 |
| Factory | 0.2.12 | 0.3.0 |
| Model | claude-sonnet-5.6 | claude-sonnet-5.6 |
| Copilot CLI | 1.0.130-4 | 1.0.130-4 |
| HVE Core | 3.2.2 | Not used |

## What to measure next

- Tasks large enough that Copilot alone sometimes fails. Only then can the critic, the challenger and the refiner show their worth.
- Tasks that nobody has tuned anything on.
- A repository that others wrote, in another language.

To measure again, see [evals/README.md](../evals/README.md).
