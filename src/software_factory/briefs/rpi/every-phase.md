The factory is the parent that this skill talks about. It runs each phase as a separate agent, in order, and saves your
report as that phase's artifact. Use the skill for how to think, what to cover and how to judge. Where the skill and the
rest of this brief differ, this brief wins:

- **Artifacts.** Your report is the artifact. Don't create or look for `.copilot-tracking/`, state files or logs. The
  other phases' artifacts are in the job folder: `research.md`, `spec.md` (the plan), `critique.md`, `build.md` (the
  changes record) and `round-*/review-code.md` (the review record). Some may not exist yet.
- **A fresh run.** You were started once, for this phase and this round. An artifact from an earlier round or run never
  means that your phase is already done.
- **Agents.** You can't start other agents or load skills. Do delegated work yourself, one lane after another, and don't
  stop because of it.
- **Questions.** Nobody can answer you. Decisions are `agent-owned`: choose from the evidence and write down why.
- **Conversation.** Leave out openings, progress messages, `/compact` advice, artifact tables and next steps. Don't
  start or suggest another phase.
- **Report.** Start with the header line this brief requires, whatever verdict words the skill uses, and keep the
  sections it asks for. Add the skill's own sections below them when they carry something new. Leave out its Mermaid
  diagrams and self-check lists.
- **Reply.** The skill's final response doesn't apply. Your last message is the whole report between the `<<<REPORT` and
  `REPORT>>>` lines, as `How to reply` at the end of this file says.
- Never mention these phases, their ids or the job folder in code, comments or commit messages.
