---
name: cc-implement
description: Implement the plan (or a round of review or CI findings) inside the task worktree, with Codex when it is available and by Claude Code itself otherwise, then verify the result independently. Use as the implementation phase of cc-task.
---

# Implement and Verify

Codex implements when it is available; otherwise Claude Code implements itself.
Either way Claude Code verifies the result and never accepts a report as
evidence by itself. Use the command form in `cc-task`: run from the main
checkout root with literal paths.

## 1. Prepare the worktree (first round only)

```bash
git fetch origin
git worktree add -b agent/<task-id> .worktrees/<task-id> origin/main
uv sync --locked --directory .worktrees/<task-id>
```

If the worktree already exists from an earlier session, inspect its status and
diff and continue from there instead of recreating it.

## 2. Implement with Codex, when available

Skip to section 3 when `.handoff/codex-status.md` records an outage of `all`, or
of the model this step would use, that has not ended (section 8 of
`docs/rules/agent-collaboration.md`).

Choose the tier by the rules in section 8 and take `<codex-model>` and
`<codex-effort>` from its row. `<n>` starts at 1. `<findings>` is `none` in
round 1, otherwise the paths of the review, CI, or verification files as seen
from the worktree, for example `../../.handoff/<task-id>/review-1.md`. Run in the
background; a run can take many minutes, and the sandbox has no network:

```bash
codex exec -C .worktrees/<task-id> -s workspace-write -c sandbox_workspace_write.network_access=false -c 'windows.sandbox="unelevated"' -c 'shell_environment_policy.set={UV_NO_SYNC="1",UV_CACHE_DIR=".uv-cache"}' -m <codex-model> -c 'model_reasoning_effort="<codex-effort>"' -o .handoff/<task-id>/codex-impl-<n>.md "Use the implement-plan skill (.agents/skills/implement-plan/SKILL.md). Plan: ../../.handoff/<task-id>/plan.md. Findings to address: <findings>." < /dev/null
```

Judge the run by the result table in section 8:

- on success, continue with section 4 of this skill;
- on `Status: BLOCKED`, answer the question yourself if it lies inside the
  confirmed direction, record the answer in `plan.md`, and run Codex again or
  finish the work yourself; otherwise stop and ask the human;
- for every rerun in the same round, whatever the reason, use a new output name
  (`codex-impl-<n>b.md`), so that an old report never passes for a new one;
- when Codex is unavailable or fails, inspect what the run left in the
  worktree, keep only what fits the plan (section 4, step 2 shows how to undo the
  rest), and finish the round yourself with section 3. Do not ask the human.

## 3. Implement yourself, otherwise

- Edit only files under `.worktrees/<task-id>/`; the main checkout stays
  untouched.
- Follow `implement-feature` for new behavior or `fix-bug` for a defect.
- Stay within the plan and its acceptance criteria. Do not edit a trust-boundary
  or agent-instruction file (section 4 of `docs/rules/agent-collaboration.md`)
  unless the direction that the human confirmed names it; listing it in the plan
  is not enough.
- In a findings round, validate each finding against the code first. Fix the
  valid ones, and reject the others with concrete evidence in the round's
  review file.
- If the work turns out to need something the confirmed direction did not cover,
  stop as section 4 of `docs/rules/agent-collaboration.md` describes. Decide
  smaller questions yourself and record them in `plan.md`.
- Run the nearest tests while working, for example:

  ```bash
  uv run --directory .worktrees/<task-id> pytest <test-path> -q
  ```

## 4. Verify

The index holds the state that passed the previous round's verification, so
`git diff` shows only this round's changes and `git restore` returns to that
state. Do not stage anything before step 5.

1. Inspect the branch and this round's changes. The branch must be
   `agent/<task-id>`, and the log must list only commits that `cc-ship` made and
   merge commits of `main` that GitHub added when the branch was updated:

   ```bash
   git -C .worktrees/<task-id> rev-parse --abbrev-ref HEAD
   git -C .worktrees/<task-id> log --oneline origin/main..HEAD
   git -C .worktrees/<task-id> status --short --branch
   git -C .worktrees/<task-id> diff
   git -C .worktrees/<task-id> diff --check
   ```

   New files appear only in `status` until step 5; read them directly. In a file
   that Git already stores with CRLF line endings, `--check` reports every added
   line as trailing whitespace. Ignore those reports and keep the line endings.

2. Every changed path must be justified by an implementation step or a finding.
   Undo accidental changes only after inspecting them, one path at a time. The
   first command restores a changed or deleted file; the other two delete a new
   file:

   ```bash
   git -C .worktrees/<task-id> restore -- <path>
   git -C .worktrees/<task-id> add --intent-to-add -- <path>
   git -C .worktrees/<task-id> rm -f -- <path>
   ```

3. Run the full validation:

   ```bash
   uv run --directory .worktrees/<task-id> ruff format --check .
   uv run --directory .worktrees/<task-id> ruff check .
   uv run --directory .worktrees/<task-id> mypy src
   uv run --directory .worktrees/<task-id> pytest
   ```

4. Check every acceptance criterion with its test or command. When something
   fails, never weaken, skip, or delete a valid test to pass:
   - after a Codex run, record the failure in `verify-<n>.md` and run Codex once
     more with that file as the findings (section 8, rule 3 chooses the tier);
     if it still fails, fix it yourself;
   - when you implement, diagnose the cause, fix it, and repeat. Section 6 of
     `docs/rules/agent-collaboration.md` says when to stop.
5. When everything passes, stage the result as the state to return to, and read
   the complete diff once more:

   ```bash
   git -C .worktrees/<task-id> add --all
   git -C .worktrees/<task-id> diff --merge-base origin/main
   ```

6. Complete `.handoff/<task-id>/verify-<n>.md`, keeping any failure recorded in
   step 4: who implemented the round (the
   Codex tier and the `model:` and `reasoning effort:` values from the run's
   output header, or why Claude Code took over), the result for each acceptance
   criterion, the commands that ran with their outcome, and anything left open.

Then continue to `cc-review` in the same turn.
