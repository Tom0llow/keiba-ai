---
name: cc-task
description: Run a GitHub Issue, a feature, or a non-trivial bug fix from requirement to a merge-ready App-authored PR in one go - check the direction with the human once, then plan, implement, verify, review, commit, push, open the PR, and drive CI without further input. Use whenever the user asks to work on an Issue or to implement or fix something non-trivial; do not use for questions, analysis, or plan-only requests.
---

# Task Lifecycle

Take one task from requirement to a merge-ready PR. Roles, handoff files, stop
reasons, and loop limits are defined in `docs/rules/agent-collaboration.md`; Git
and PR rules are in `docs/rules/git-workflow.md`. Read both before starting.

```text
Issue or requirement
 -> cc-design     investigate                     [HUMAN: direction check, once]
                  plan.md
 -> cc-implement  implement in the worktree (Codex if available, else Claude), verify
 -> cc-review     reviewer subagent + Codex (or a second subagent), adjudicate
      (valid P0-P2 -> cc-implement fix round, max 2, then re-review)
 -> cc-ship       commit, App push, App PR, CI (failures -> fix round, max 2)
 -> READY report                                  [HUMAN: PR review + merge on GitHub]
 -> cleanup after the merge
```

Go from one phase to the next in the same turn. Invoke the phase skills
yourself; never end a turn by asking the human to type a phase command, to
approve the plan, or to confirm a commit, a push, or the PR.

## Command form

The allow rules in `.claude/settings.json` match the command text, so a
different form stops the lifecycle with a permission prompt:

- use the Bash tool, not PowerShell; the rules cover only Bash;
- run every command from the main checkout root and do not `cd` into the
  worktree; use `git -C .worktrees/<task-id>` and
  `uv run --directory .worktrees/<task-id>`;
- write the task ID, paths, and PR number literally instead of using shell
  variables;
- run every agent `gh` call, including issue commands, as
  `pwsh -NoProfile -File scripts/github-app/github-app.ps1 gh ... --repo Tom0llow/keiba-ai`,
  so it uses the App identity and never the human's `gh` credentials.

| Item | Value |
| --- | --- |
| Task ID | `YYYYMMDD-<short-kebab-slug>` |
| Handoff files | `.handoff/<task-id>/` |
| Worktree | `.worktrees/<task-id>/` |
| Branch | `agent/<task-id>` |

## Setup

1. Inspect the main checkout, and never touch unrelated user changes in it:

   ```bash
   git status --short --branch
   git fetch origin
   ```

2. Confirm the agent identity is configured:

   ```bash
   git remote get-url --push origin
   pwsh -NoProfile -File scripts/github-app/github-app.ps1 check
   ```

   The URL must start with `https://x-access-token@github.com/` and the check
   must print `ok:`. If not, stop and point the human to the setup section of
   `docs/rules/git-workflow.md`.
3. Read `.handoff/codex-status.md` if it exists. Codex is available unless the
   file records an outage of `all`, or of the model a step would use, that has
   not ended (section 8 of `docs/rules/agent-collaboration.md`). Its state never needs a question to the
   human: when it is unavailable or fails, Claude Code does the step.

## Phases

1. **Design** - follow `cc-design`: investigate, check the direction with the
   human once, and write the plan.
2. **Implement** - follow `cc-implement` (round 1).
3. **Review** - follow `cc-review`. For valid P0-P2 findings, run another
   `cc-implement` round with the review file, then review the complete diff
   again. At most two fix rounds.
4. **Ship** - follow `cc-ship`.
5. **READY** - report to the human in Japanese:
   - PR URL, PR number, and exact HEAD SHA,
   - what changed, mapped to the plan's acceptance criteria,
   - decisions made after the direction check that the reviewer should look at,
   - validation that actually ran, and review outcome (fixed / rejected /
     deferred findings),
   - which steps Codex ran, with the tier, model, and effort printed in each
     run's output header, and which steps Claude Code took over and why,
   - remaining risks,
   - Issue candidates for follow-up work and deferred findings (title, body,
     labels) per section 9 of `docs/rules/agent-collaboration.md`,
   - a request to leave change requests in chat or in the review summary, because
     the agent cannot read comments on individual lines.

   Then stop. Never approve or merge; the human does both on GitHub.
6. **Issue candidates** - after the human confirms which ones to file, write each
   body in Japanese to `issue-<n>.md` and file it:

   ```bash
   pwsh -NoProfile -File scripts/github-app/github-app.ps1 gh issue create --repo Tom0llow/keiba-ai --title '<title>' --body-file .handoff/<task-id>/issue-<n>.md
   ```

   Then add only `Refs #n` (never `Closes #n`) to `pr-body.md`, update the PR
   as in `cc-ship`, and tell the human which issues were filed and that the PR
   body changed.
7. **Human feedback** - if the human requests changes, in chat or as PR review
   comments, record them as findings in the next `review-<n>.md` with the ID
   prefix `HUMAN-`, and run `cc-implement` -> `cc-review` -> `cc-ship` (push a new
   commit) without asking again. The feedback starts a new count of fix rounds.
   Before editing, add the instruction to `Direction and answers` in `plan.md`,
   and bring in commits that GitHub added to the branch, for example when the
   human clicked "Update branch":

   ```bash
   git fetch origin
   git -C .worktrees/<task-id> pull --ff-only
   ```

   Read PR comments with:

   ```bash
   pwsh -NoProfile -File scripts/github-app/github-app.ps1 gh pr view <n> --repo Tom0llow/keiba-ai --json comments,reviews,reviewDecision
   ```

   This shows conversation comments and review summaries, not comments on
   individual lines. If the human refers to line comments, say so and ask for
   them in chat; never assume there were none.

8. **Cleanup** - only after the PR is reported as `MERGED`:

   ```bash
   pwsh -NoProfile -File scripts/github-app/github-app.ps1 gh pr view <n> --repo Tom0llow/keiba-ai --json state
   git worktree remove .worktrees/<task-id>
   git branch -D agent/<task-id>
   ```

   The squash merge leaves the branch unmerged locally, hence `-D`. Keep
   `.handoff/<task-id>/` unless the human asks to delete it.

## Stop conditions

Stop only for the reasons in section 4 of `docs/rules/agent-collaboration.md`.
An unavailable or failing Codex is not one of them.
Uncertainty about a detail inside the confirmed direction is not one of them:
decide it, record it in `plan.md`, and mention it in the PR body.
