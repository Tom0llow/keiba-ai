---
name: cc-review
description: Independently review the task diff with a fresh Claude reviewer subagent and a read-only Codex review (or a second Claude subagent when Codex is unavailable), then adjudicate findings into .handoff/<task-id>/review-<n>.md. Use as the review phase of cc-task.
---

# Dual Independent Review

Two reviewers with no implementation context look at the complete diff. Claude
Code then validates every finding; reviewers can be wrong, and so can the
author.

## 1. Fix the review target

The review runs before `cc-ship` commits, so the target is always the worktree
against its merge base with `origin/main`. This covers commits of earlier
rounds, uncommitted changes, and new files, and leaves out changes that other
PRs merged meanwhile. Record the HEAD SHA with it:

```bash
git -C .worktrees/<task-id> add --all
git -C .worktrees/<task-id> rev-parse HEAD
git -C .worktrees/<task-id> diff --merge-base origin/main
```

Always review the complete diff, not only the latest round's changes.

## 2. Run both reviewers in parallel

- **Reviewer A**: launch the `reviewer` subagent (`.claude/agents/reviewer.md`).
- **Reviewer B**: Codex when it is available. Use the higher of the plan tier and
  `standard`, take `<codex-model>` and `<codex-effort>` from its row in section 8
  of `docs/rules/agent-collaboration.md`, and run in the background:

  ```bash
  codex exec -C .worktrees/<task-id> -s read-only -c 'windows.sandbox="unelevated"' -m <codex-model> -c 'model_reasoning_effort="<codex-effort>"' -o .handoff/<task-id>/codex-review-<n>.md "Review the output of git diff --merge-base origin/main in this worktree, which includes uncommitted and new files. Read-only. Follow .agents/skills/review-rubric/SKILL.md. The plan is ../../.handoff/<task-id>/plan.md; also report unmet acceptance criteria. Prefix finding IDs with CX-." < /dev/null
  ```

  Judge the run by the result table in section 8. When Codex is unavailable or
  fails, launch a second fresh `reviewer` subagent instead, without asking the
  human and without using a fix round.

Every reviewer covers the complete diff. The focus only sets where a subagent
digs deepest:

| Reviewer | ID prefix | Focus |
| --- | --- | --- |
| A | `REV-A-` | Correctness, data and state integrity, time ordering and leakage, failure handling |
| B, Codex | `CX-` | none |
| B, subagent | `REV-B-` | Acceptance criteria, public and persisted contracts, architecture and ADRs, security, test effectiveness, documentation |

Give a subagent only the relative worktree path (`.worktrees/<task-id>`), the
plan path, the diff command, its ID prefix, and its focus. Do not pass earlier review files, implementation or
verification reports, or your own conclusions. Do not edit the worktree while
reviewers run.

## 3. Adjudicate

For every finding:

1. Trace the code path and confirm the issue against the current diff.
2. Merge duplicates. When both reviewers independently report the same issue,
   raise its severity by one level.
3. Decide: `fix` (valid P0-P2, or a P3 that is cheap and in scope),
   `reject` (with evidence), or `defer` (valid but out of plan scope; list it in
   the PR body under Risks / Notes and propose it as a GitHub Issue candidate,
   section 9 of `docs/rules/agent-collaboration.md`).

Never reject or defer a finding because fixing it is inconvenient: the human no
longer sees findings before the PR, so the PR body must show every rejected or
deferred P0-P2 with its reason.

Write `.handoff/<task-id>/review-<n>.md`:

```text
Target: git diff --merge-base origin/main @ <HEAD SHA> plus uncommitted changes
Plan: <plan path>
Reviewers: REV-A and <CX: tier / model / effort | REV-B: why Codex was unavailable>

ID | Severity | Location | Decision | Summary / evidence
REV-A-1 | P1 | src/x.py:10-20 | fix | ...
CX-2 | P2 | ... | reject | ...
```

## 4. Outcome

- Any `fix` decision -> `cc-implement` with this file as the findings, then
  repeat this skill on the complete diff with new reviewers. At most two fix
  rounds; then stop and report to the human if a P0-P2 is still open, or `defer`
  the remaining P3s and continue.
- No `fix` decisions -> continue to `cc-ship` in the same turn.
