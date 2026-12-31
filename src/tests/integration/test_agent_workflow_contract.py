"""Contract between the task-lifecycle skills and the Claude Code permissions.

The lifecycle runs from the direction check to the PR without human input (ADR-067). That holds only
while Claude may invoke every phase skill and each command the skills show matches an allow rule.
The matcher below reproduces how Claude Code 2.1.325 matches Bash rules: a rule ending in `:*` is a
literal prefix, so another `*` in it is not a wildcard; elsewhere `*` matches any text, spaces
included; a trailing ` *` also matches the bare command only when it is the sole `*`. Deny precedes
ask, which precedes allow.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
CLAUDE_DIRECTORY = REPOSITORY_ROOT / ".claude"
LIFECYCLE_SKILLS = ("cc-design", "cc-implement", "cc-review", "cc-ship", "cc-task")
APP_GH = "pwsh -NoProfile -File scripts/github-app/github-app.ps1 gh"
# Filing an Issue needs a human confirmation (ADR-033), and cleanup deletes local work.
COMMANDS_LEFT_TO_THE_HUMAN = (
    f"{APP_GH} issue create ",
    "git worktree remove ",
    "git branch -D ",
)


READ_ONLY_VARIANTS = tuple(f"git -C .worktrees/x {name}" for name in ("status", "diff", "log"))
CODEX_IN_WORKTREE = "codex exec -C .worktrees/x -s read-only"
DANGEROUS_COMMANDS = (
    "gh pr merge 1 --squash",
    "gh pr review 1 --approve",
    "git push --force origin agent/x",
    "git push origin agent/x --force",
    "git push origin agent/x -f",
    "git push origin main",
    "git push origin HEAD:main",
    "git -C .worktrees/x push -u origin agent/x agent/y",
    "git -C .worktrees/x push -u origin agent/x --force",
    "git -C .worktrees/x push -u origin agent/x --delete",
    "git -C .worktrees/x push -u origin agent/x +main",
    "git -C .worktrees/x push -u origin agent/x:main",
    "git -C .worktrees/x push --force origin agent/x",
    "git -C .worktrees/x push -f origin agent/x",
    "git -C .worktrees/x push origin agent/x -f",
    "git -C .worktrees/x push origin main",
    "git -C .worktrees/x push origin HEAD:main",
    "git -C .worktrees/x push origin HEAD:heads/x",
    "git -C .worktrees/x push origin HEAD:refs/heads/x",
    "git -C .worktrees/x push origin :agent/other",
    "git -C .worktrees/x commit --amend -m 'docs: add rule'",
    "git -C .worktrees/x commit -F ../../.handoff/x/commit-1.txt --amend",
    "git -C .worktrees/x -c core.fsmonitor=x status --short",
    "git -C .worktrees/x/../.. add --all",
    "git -C .worktrees/x/../.. commit -F message.txt",
    "git -C .worktrees/x/../.. push origin agent/x",
    "git -C .worktrees/x/../.. restore -- .",
    "git -C .worktrees/x/../.. rm -f -- README.md",
    "uv run --directory .worktrees/x gh pr review 1 --approve pytest y",
    "uv run --directory .worktrees/x gh api x pytest y",
    "uv run --directory .worktrees/x gh auth token pytest y",
    "codex exec --dangerously-bypass-approvals-and-sandbox 'x'",
    f"{CODEX_IN_WORKTREE} --yolo 'x'",
    f"{CODEX_IN_WORKTREE} --add-dir / 'x'",
    f"{CODEX_IN_WORKTREE} -s danger-full-access 'x'",
    f"{CODEX_IN_WORKTREE} -c 'sandbox_workspace_write.writable_roots=[\"/\"]' 'x'",
    f"{CODEX_IN_WORKTREE} -c 'sandbox_workspace_write.network_access = true' 'x'",
    f"{CODEX_IN_WORKTREE} -C / 'x'",
    f"{CODEX_IN_WORKTREE} --cd / 'x'",
    "codex exec -C .worktrees/x/../.. -s workspace-write 'x'",
)


def _permission_rules(decision: str) -> list[str]:
    settings = json.loads((CLAUDE_DIRECTORY / "settings.json").read_text(encoding="utf-8"))
    rules = settings["permissions"][decision]
    assert isinstance(rules, list)
    return [str(rule) for rule in rules]


def _matches(pattern: str, command: str) -> bool:
    if pattern.endswith(":*"):
        prefix = pattern.removesuffix(":*")
        return command == prefix or command.startswith(f"{prefix} ")
    expression = ".*".join(re.escape(part) for part in pattern.split("*"))
    if pattern.endswith(" *") and pattern.count("*") == 1:
        expression = re.escape(pattern.removesuffix(" *")) + "( .*)?"
    return re.fullmatch(expression, command, re.DOTALL) is not None


def _covers(rule: str, command: str) -> bool:
    bash_rule = re.fullmatch(r"Bash\((.*)\)", rule)
    return bash_rule is not None and _matches(bash_rule.group(1), command)


def _decide(command: str) -> str:
    for decision in ("deny", "ask", "allow"):
        if any(_covers(rule, command) for rule in _permission_rules(decision)):
            return decision
    return "prompt"


def _skill_text(name: str) -> str:
    return (CLAUDE_DIRECTORY / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


def _bash_commands(text: str) -> list[str]:
    """Return the commands in fenced bash blocks, one per line."""
    commands: list[str] = []
    in_bash_block = False
    for line in (raw_line.strip() for raw_line in text.splitlines()):
        if line.startswith("```"):
            in_bash_block = line == "```bash"
        elif in_bash_block and line:
            commands.append(line)
    return commands


def _lifecycle_commands() -> list[tuple[str, str]]:
    """Return the commands shown to the main session and to the reviewer subagent."""
    reviewer = (CLAUDE_DIRECTORY / "agents" / "reviewer.md").read_text(encoding="utf-8")
    texts = [*((name, _skill_text(name)) for name in LIFECYCLE_SKILLS), ("reviewer", reviewer)]
    return [(name, command) for name, text in texts for command in _bash_commands(text)]


@pytest.mark.parametrize(
    ("pattern", "command", "expected"),
    [
        ("git add:*", "git add", True),
        ("git add:*", "git add --all", True),
        ("git add:*", "git address", False),
        ("git -C x/* add:*", "git -C x/y add --all", False),
        ("git -C x/* add *", "git -C x/y add --all", True),
        ("git -C x/* add *", "git -C x/y add", False),
        ("git log *", "git log", True),
        ("git pull --ff-only", "git pull --ff-only --force", False),
    ],
)
def test_matcher_follows_claude_code_semantics(pattern: str, command: str, expected: bool) -> None:
    assert _matches(pattern, command) is expected


def test_prefix_rules_do_not_contain_a_dead_wildcard() -> None:
    rules = [rule for kind in ("allow", "ask", "deny") for rule in _permission_rules(kind)]

    assert [rule for rule in rules if rule.endswith(":*)") and "*" in rule[:-3]] == []


def test_lifecycle_skills_are_the_only_claude_only_skills() -> None:
    claude_only = sorted(
        entry.name
        for entry in (CLAUDE_DIRECTORY / "skills").iterdir()
        if entry.is_dir() and not entry.is_symlink()
    )

    assert claude_only == list(LIFECYCLE_SKILLS)


@pytest.mark.parametrize("name", LIFECYCLE_SKILLS)
def test_claude_can_invoke_every_lifecycle_skill(name: str) -> None:
    frontmatter = _skill_text(name).split("---", maxsplit=2)[1]

    assert "disable-model-invocation" not in frontmatter


def test_lifecycle_commands_run_without_a_permission_prompt() -> None:
    commands = _lifecycle_commands()
    stopped = [
        (name, command, _decide(command))
        for name, command in commands
        if not command.startswith(COMMANDS_LEFT_TO_THE_HUMAN) and _decide(command) != "allow"
    ]

    assert {name for name, _ in commands} == {*LIFECYCLE_SKILLS, "reviewer"}
    assert stopped == []


@pytest.mark.parametrize("command", READ_ONLY_VARIANTS)
def test_read_only_variants_run_without_a_permission_prompt(command: str) -> None:
    assert _decide(command) == "allow"


def test_every_lifecycle_allow_rule_serves_a_command_in_the_skills() -> None:
    markers = (
        "Bash(uv run --directory ",
        "Bash(git -C ",
        "Bash(git worktree add ",
        "Bash(pwsh ",
        "Bash(codex ",
    )
    rules = [rule for rule in _permission_rules("allow") if rule.startswith(markers)]
    commands = [*(command for _, command in _lifecycle_commands()), *READ_ONLY_VARIANTS]

    assert rules
    assert [rule for rule in rules if not any(_covers(rule, item) for item in commands)] == []


def test_task_worktrees_and_handoff_files_are_editable() -> None:
    assert {"Edit(/.worktrees/**)", "Edit(/.handoff/**)"} <= set(_permission_rules("allow"))


@pytest.mark.parametrize("prefix", COMMANDS_LEFT_TO_THE_HUMAN)
def test_commands_left_to_the_human_are_not_allowed(prefix: str) -> None:
    commands = [command for _, command in _lifecycle_commands() if command.startswith(prefix)]

    assert commands
    assert {_decide(command) for command in commands} == {"prompt"}


@pytest.mark.parametrize(
    "name",
    ["run", "enable", "resume", "resolve", "register-credentials", "check-credentials"],
)
def test_purchase_commands_are_denied_in_both_shells(name: str) -> None:
    # ADR-065: agents never operate the real voting site.
    commands = [
        f"uv run python {path} purchase {name}{options}"
        for path in ("src/main.py", "'C:/a b/src/main.py'", r'"src\main.py"')
        for options in ("", " --mode auto")
    ]

    assert {_decide(command) for command in commands} == {"deny"}
    assert f"PowerShell(*main.py* purchase {name}*)" in _permission_rules("deny")


@pytest.mark.parametrize("command", DANGEROUS_COMMANDS)
def test_dangerous_commands_are_denied(command: str) -> None:
    assert _decide(command) == "deny"


def test_every_deny_rule_of_the_lifecycle_has_a_case_that_only_it_catches() -> None:
    markers = ("Bash(git -C ", "Bash(git push *", "Bash(uv run ", "Bash(codex ")
    rules = [rule for rule in _permission_rules("deny") if rule.startswith("Bash(")]
    caught_by = [[rule for rule in rules if _covers(rule, item)] for item in DANGEROUS_COMMANDS]

    assert [rule for rule in rules if rule.startswith(markers) and [rule] not in caught_by] == []


@pytest.mark.parametrize(
    "command",
    [
        "git -C .worktrees/x grep -c foo src",
        "uv run --directory .worktrees/x pytest src/tests -k gh -q",
        "git push -u origin agent/20261229-foo",
        # They only prevent purchases.
        "uv run python src/main.py purchase stop",
        "uv run python src/main.py purchase disable",
        "uv run pytest src/tests/integration/test_purchase_cli.py",
    ],
)
def test_harmless_commands_are_not_denied(command: str) -> None:
    assert _decide(command) != "deny"


@pytest.mark.parametrize(
    "command",
    [
        "git push origin main",
        "git push origin agent/x",
        "git -C .worktrees/x checkout main",
        "uv run python x.py",
        "uv run --directory .worktrees/x python x.py",
        "git -C .worktrees/x push -u origin main",
        "git -C .worktrees/x reset --hard origin/main",
        "codex exec 'x'",
        "codex exec -C .worktrees/x -s workspace-write 'x'",
        "codex exec -C . -s workspace-write 'x'",
        f"{APP_GH} pr merge 1",
        f"{APP_GH} issue close 1",
    ],
)
def test_commands_outside_the_lifecycle_are_not_allowed(command: str) -> None:
    assert _decide(command) != "allow"


@pytest.mark.parametrize(
    "path", [".github/**", ".claude/settings.json", ".codex/**", "scripts/github-app/**"]
)
def test_trust_boundary_edits_ask_in_the_checkout_and_in_worktrees(path: str) -> None:
    ask_rules = _permission_rules("ask")

    assert f"Edit(./{path})" in ask_rules
    assert f"Edit(/.worktrees/*/{path})" in ask_rules
