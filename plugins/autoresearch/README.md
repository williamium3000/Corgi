# AutoResearch

Collaborate on AI research with GitHub as the shared record. The four skills help a research group design a study, hand off a group of runs, recover evidence on another machine and independently review a claim. A collaborator can reply in plain language without installing this plugin.

## Start

Open the research checkout in Claude Code or Codex with this plugin enabled. Select the research skill and give it the goal, constraints and ownership. For example, “Continue the ablation in #37. Another team owns every training job. Check recent replies before proposing a next step.”

In Claude Code use `/autoresearch:research`, `/autoresearch:experiment`, `/autoresearch:memory` or `/autoresearch:verify`. In an initialized repository Claude Code also loads the SessionStart and Stop hooks. These are read-only reminders. Codex shares the skills and uses AGENTS.md.

| Skill | Use it to |
|---|---|
| research | Plan and pursue the next evidence-backed question |
| experiment | Design a study, prepare a handoff or import results |
| memory | Refresh the archive, search records or recover after a restart |
| verify | Check a claim, its comparisons and evaluator evidence |

See [OPERATIONS.md](OPERATIONS.md) for the complete local tool contract. Python 3.10+ and Git on Linux or macOS are required for the helpers. GitHub sync uses an authenticated gh CLI. OpenSSL is optional for detached signatures. The tools never schedule a job or write to a remote. Active sessions can use other host tools with the user's authorization.

The default setup is guided with an external executor. Review any generated archive for private material. Use an independently controlled runner for untrusted code or hidden tests.
