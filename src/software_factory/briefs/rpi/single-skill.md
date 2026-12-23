**One skill, one phase.** This skill covers every phase and picks one by its options. Yours are
`phase={phase} subagents=none`. Follow its route for that phase only.

- Never start `full`, another phase or the skill's orchestration, and never look for a session to resume.
- The factory chose `subagents=none` on purpose. You already run in a fresh context, apart from whoever wrote the work,
  so doing this phase yourself is complete. It's neither a fallback nor a reason to report `Blocked` or `Partial`.
- The skill's folder holds the files for your phase. Any other file that the skill names belongs to another phase. Do
  without it.
