"""Checks on a Claude session in CI, shared by the review (post_review.py) and the parser repairs (check_proposal.py).

Both jobs hold the Claude token while Claude reads pages that anyone upstream can edit, and what Claude
returns becomes public. So its session log must show only the tools and files the job is meant to use, and
its text must not look like a credential. The problems named here never quote Claude.

Standard library only: the repair job installs nothing.
"""

import json
import re
from pathlib import Path

ALLOWED_TOOLS = {"Read", "Glob", "Grep", "StructuredOutput"}
# Other tools of Claude Code, which a problem may name. Claude writes the name of the tool it calls, so any other
# name could be any text, and is not shown.
OTHER_TOOLS = {"Agent", "Bash", "Edit", "MultiEdit", "NotebookEdit", "Skill", "Task", "TaskCreate", "TaskGet", "TaskList",
               "TaskUpdate", "TodoWrite", "ToolSearch", "WebFetch", "WebSearch", "Write"}
READABLE = ("context/", "upstream/", "rules/")  # and the job's instructions file
CREDENTIAL = re.compile(r"sk-ant-|gh[pousr]_[A-Za-z0-9]|github_pat_|-----BEGIN")
LONG_TOKEN = re.compile(r"[A-Za-z0-9_-]{40,}")
COMMIT = re.compile(r"[0-9a-f]{40}")


def looks_like_credential(text):
    """Known token prefixes, or a long unbroken token that is not a commit SHA."""
    return bool(CREDENTIAL.search(text)) or any(not COMMIT.fullmatch(t) for t in LONG_TOKEN.findall(text))


def tool_calls(log):
    """Every tool_use block anywhere in the session log."""
    if isinstance(log, dict):
        if log.get("type") == "tool_use":
            yield log
        for value in log.values():
            yield from tool_calls(value)
    elif isinstance(log, list):
        for value in log:
            yield from tool_calls(value)


def inside(path, workspace, instructions):
    """True if a tool call's path stays within the job's inputs in the workspace."""
    if path is None or path == "":
        return True
    if not isinstance(path, str):
        return False
    resolved = (Path(workspace) / path).resolve()  # an absolute path replaces the workspace
    try:
        relative = resolved.relative_to(Path(workspace).resolve()).as_posix()
    except ValueError:
        return False
    return relative == "." or any(relative == r.rstrip("/") or relative.startswith(r) for r in (*READABLE, instructions))


def check_session(execution_file, workspace, instructions):
    """Problems with what Claude did in its session (empty if none).

    instructions is the file in the workspace that Claude was told to follow, claude-review.md or claude-repair.md."""
    if not execution_file or not Path(execution_file).is_file():
        return ["Claude's session log is missing, so the tools it used cannot be checked"]
    try:
        log = json.loads(Path(execution_file).read_text(encoding="utf-8"))
    except ValueError:
        return ["Claude's session log is not JSON"]
    job = instructions.removeprefix("claude-").removesuffix(".md")  # review or repair
    problems = set()
    for call in tool_calls(log):
        name, args = call.get("name"), call.get("input") or {}
        if name not in ALLOWED_TOOLS:
            problems.add(f"Claude used a tool that is not allowed: {name if name in OTHER_TOOLS else '(name not shown)'}")
        elif not all(inside(args.get(key), workspace, instructions) for key in ("file_path", "path")):
            problems.add(f"Claude's {name} call reached outside the {job} inputs")
    return sorted(problems)


def structured_output(execution_file):
    """What Claude returned, from the result message that ends its session log, or None.

    The action gives it as an output too, but a step must not take it from there: the runner prints a step's
    script and env in the public log before the step runs, so before anything has been checked."""
    try:
        log = json.loads(Path(execution_file).read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return None
    results = [m for m in log if isinstance(m, dict) and m.get("type") == "result"] if isinstance(log, list) else []
    return results[-1].get("structured_output") if results else None
