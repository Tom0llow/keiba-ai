---
name: cc-ship
description: Commit the reviewed worktree changes, push them with the GitHub App identity, open or update the App-authored PR, and drive required CI to green. Never approves or merges. Use as the publication phase of cc-task, after cc-review has no open fix decisions.
---

# Publish with the Agent Identity

All remote writes use the GitHub App: `git push` through the `x-access-token`
push URL and `gh` through `scripts/github-app/github-app.ps1`. The App cannot
merge `main`, approve reviews, or change workflows; do not try to work around
any rejection - stop and report it.

The confirmed direction already authorizes the commit, the push to
`agent/<task-id>`, and the PR. Do not ask again. Use the command form in
`cc-task`: run from the main checkout root with literal paths.

## 1. Commit

1. Precondition: the latest `cc-review` has no open `fix` decisions and the
   full validation passed on the current worktree content.
2. Stage and inspect every path; nothing unintended may be included:

   ```bash
   git -C .worktrees/<task-id> add --all
   git -C .worktrees/<task-id> status --short
   git -C .worktrees/<task-id> diff --cached --check
   ```

   Trailing-whitespace reports in a file that Git already stores with CRLF line
   endings are expected; do not change the line endings to silence them.

3. Write a Conventional Commit message (`docs/rules/git-workflow.md`), ending
   with the attribution trailers your session requires, to
   `.handoff/<task-id>/commit-<n>.txt`, and commit with that file. The path is
   relative to the worktree. A file avoids shell expansion of backticks and
   quotes. Never amend a pushed commit.

   ```bash
   git -C .worktrees/<task-id> commit -F ../../.handoff/<task-id>/commit-<n>.txt
   ```

## 2. Push and open the PR

```bash
git -C .worktrees/<task-id> push -u origin agent/<task-id>
```

The pre-push hook runs the full test suite and hides unstaged changes while it
runs, so commit everything first, allow several minutes, and do not edit or
review the worktree until the push exits. Check its exit code. Run the command
exactly as shown: a deny rule rejects anything after the branch name.

Write `.handoff/<task-id>/pr-body.md` following
`.github/pull_request_template.md` (changed-file tree, commit purposes, per-file
details, validation actually run, ADR notes, risks including deferred findings,
and the plan's `Related issues` line copied as `Closes #n` / `Refs #n`). Write
the body prose in Japanese under the template's English headings
(`docs/rules/documentation.md`).

The PR is the only place where the human reviews the result, so the body must
stand on its own. Under `## Summary`, start with the confirmed direction in a
few lines. Under `## Risks / Notes`, list the decisions made without asking,
every rejected or deferred P0-P2 finding with its reason, and which steps Codex
ran and which Claude Code took over.

First round only:

```bash
pwsh -NoProfile -File scripts/github-app/github-app.ps1 gh pr create --repo Tom0llow/keiba-ai --base main --head agent/<task-id> --title '<conventional title>' --body-file .handoff/<task-id>/pr-body.md
```

Later rounds push new commits and refresh the body:

```bash
pwsh -NoProfile -File scripts/github-app/github-app.ps1 gh pr edit <n> --repo Tom0llow/keiba-ai --body-file .handoff/<task-id>/pr-body.md
```

Confirm the PR is App-authored and points at the local HEAD:

```bash
pwsh -NoProfile -File scripts/github-app/github-app.ps1 gh pr view <n> --repo Tom0llow/keiba-ai --json url,author,headRefOid,state
git -C .worktrees/<task-id> rev-parse HEAD
```

## 3. Drive CI

Run in the background and wait for the notification:

```bash
pwsh -NoProfile -File scripts/github-app/github-app.ps1 gh pr checks <n> --repo Tom0llow/keiba-ai --required --watch --interval 30
```

- Both `Quality` and `Test` must pass on the exact HEAD.
- On failure, collect evidence into `.handoff/<task-id>/ci-<n>.md`:

  ```bash
  pwsh -NoProfile -File scripts/github-app/github-app.ps1 gh run list --repo Tom0llow/keiba-ai --branch agent/<task-id> --json databaseId,name,conclusion,headSha
  pwsh -NoProfile -File scripts/github-app/github-app.ps1 gh run view <run-id> --repo Tom0llow/keiba-ai --log-failed
  ```

  Then `cc-implement` with that file, re-run validation, `cc-review` when the
  fix is more than mechanical, commit, push, and watch again. At most two CI fix
  rounds.
- If `main` advanced and the branch must be updated:

  ```bash
  pwsh -NoProfile -File scripts/github-app/github-app.ps1 gh pr update-branch <n> --repo Tom0llow/keiba-ai
  git -C .worktrees/<task-id> pull --ff-only
  ```

  If GitHub rejects it (for example because `main` changed workflow files the
  App may not touch), ask the human to click "Update branch", and then run the
  same `pull --ff-only` before anything else.

## 4. Hand over

Return the PR URL, number, and exact HEAD SHA to `cc-task` for the READY report.
