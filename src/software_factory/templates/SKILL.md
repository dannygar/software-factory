---
name: factory
description: Hands work to this project's software factory, which specs, builds, tests, reviews and merges it with Copilot agents. Use when the user types /factory with a feature, a bug, a GitHub issue number or a spec file such as tasks.md, a BRD or a PRD.
argument-hint: "<what to build or fix, an issue number, or a spec file>"
disable-model-invocation: true
---

# Factory

The user's text after `/factory` is a request for this project's software factory, the `factory` command. Hand it over
and report back. Don't build it, edit code or write a spec yourself: the factory's own agents do that in a separate
checkout.

Typing `/factory` with a request is permission to create the GitHub issue and start the build. Don't ask for it again.

## 1. Work out what they want

- **An issue number, `#53` or an issue link:** use `--issue 53`.
- **They mean an existing issue but give no number:** find it with `gh issue list --search "<words>"`. If more than one
  fits, ask which.
- **A spec file in this repository**, such as a Spec Kit `tasks.md`, a BRD or a PRD: use `--spec <file>`. Name the
  `tasks.md` when they point at a Spec Kit feature folder that has one. Don't split it yourself.
- **Something that ends in a code change:** it becomes a new issue.
- **More for a job that is still running, or instructions for one that stopped:** don't add it as new work. Find the job
  with `factory status`, write their words to a UTF-8 file in the system temp folder, run
  `factory tell <job> --text-file "<file>"`, then delete the file. A stopped job tries again with them. A running one
  gets them as a follow-up. Add `--now` only when they want to interrupt the running agent. Show what the command says.
- **Several unrelated requests:** add each one separately.
- **A question about jobs:** run `factory status` and answer from it. Use `factory trace <file>` when it's about a
  document's requirements, and `factory stats` when it's about cost, time or reviewers. Each job's reports are in `factory/jobs/<job>/`.
- **Research, analysis, or anything that needs live systems or production data:** the factory can't do it. Its agents
  only change code and have no access to live services. Say so, and offer to do it here instead.
- **Nothing after `/factory`:** ask what to build.

Otherwise don't ask questions. The factory's intake asks on the issue when something is unclear.

## 2. Choose what happens after the merge

Leave `--deploy` out when they said nothing about deploying; the dashboard asks them. Otherwise use `--deploy` with
`none`, `all`, or names from `deploy.environments` in `factory/config.json`, separated by commas.

An environment with a `confirm` word always waits for them in the dashboard, whatever they choose here.

## 3. Add it

Run from anywhere in the repository. For an existing issue:

```
factory add --issue 53
```

For a spec file. It has to be on the main branch; if the command says it isn't, tell them to merge it first:

```
factory add --spec specs/001-wishlist/tasks.md
```

For new work, write the description to a UTF-8 file in the system temp folder, run this, then delete the file:

```
factory add --title "<short imperative title>" --body-file "<file>"
```

The description starts with the user's own words, unchanged. The agents can't see this chat, so add a `## Context`
section when the request leans on it: file paths, error text, or decisions made here. Add only facts you have, not a
design. Never include secrets, `.env` contents or personal data, even from a selection or attachment.

The command starts the factory in the background if it isn't running. If it fails, show its message and stop. Don't
run it again after a timeout until `factory status` shows that the job isn't there, or the work is built twice.

## 4. Report

In two or three lines: the title with a link to the issue, what happens after the merge, and the dashboard link. For a
spec, say how many jobs it became, or that they have to accept the breakdown in the dashboard first. Then
stop. Don't wait for the job or poll it.

## Limits

Approving, accepting a breakdown, merging, dropping, deploying and choosing models are the user's decisions, made in the dashboard. If they
ask for one here, give them the dashboard link. Never call the dashboard's API or edit `factory/jobs/` to do it for
them.
