#!/usr/bin/env python3
"""Write the review inputs for one claim or repair pull request. Reads the pull request as data; runs nothing from it.

Usage:
    python rules/scripts/review_context.py --pr N --head SHA --pr-dir pr --tools-dir rules/data/tools --out context

Writes context/findings.json (from the pull request body's findings block),
context/diff.patch (the data file, or for a repair the parser), context/pr.json and context/tool.json
(the tool's header as main records it, notes included, so the reviewer knows
which part of the source the data records). Stops with an error if the head
moved, if the diff and the findings disagree (check_diff.py's claim or repair check), or
if main has no file for the tool, so no review is posted and automerge.yml
refuses the pull request.
"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import findings as block  # noqa: E402
import ghapi  # noqa: E402
from check_diff import changed_paths, git, merge_base, reader, reviewed_check  # noqa: E402
from common import load_yaml  # noqa: E402
from parser_check import PARSERS_FILE  # noqa: E402

TOOL_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
HEADER_KEYS = ("name", "title", "repo", "official_sources", "notes")


def tool_header(items, tools_dir):
    """The header of the one tool the findings name, from main's data file. Raises ValueError."""
    tools = {item.get("tool") for item in items}
    if len(tools) != 1:
        raise ValueError(f"findings name {len(tools)} tools, expected 1")
    tool = tools.pop()
    path = Path(tools_dir) / f"{tool}.yaml"
    if not TOOL_NAME.fullmatch(tool or "") or not path.is_file():
        raise ValueError(f"no data file for {tool!r} on main")
    data = load_yaml(path)
    return {key: data[key] for key in HEADER_KEYS if key in data}


def build(pull, pr_dir, head, out, tools_dir):
    """Write the four context files. Returns the problems that stop the review (empty if none)."""
    if pull["head"]["sha"] != head:
        return [f"head moved from {head[:7]} to {pull['head']['sha'][:7]}"]
    check = reviewed_check(pull["head"]["ref"])
    if check is None:
        return [f"{pull['head']['ref']} is not a branch that is reviewed"]
    try:
        items = block.parse(pull["body"])
    except ValueError as exc:
        return [str(exc)]
    base = merge_base(pr_dir, pull["base"]["sha"], head)
    problems = check(reader(pr_dir, base), reader(pr_dir, head), changed_paths(pr_dir, base, head), items)
    if problems:
        return problems
    try:
        header = tool_header(items, tools_dir)
    except ValueError as exc:
        return [str(exc)]
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "findings.json").write_text(json.dumps(items, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out / "diff.patch").write_text(git(pr_dir, "diff", f"{base}...{head}", "--", "data/tools/", PARSERS_FILE), encoding="utf-8")
    meta = {"number": pull["number"], "head": head, "base": base}  # not the title, which says if this is a rehearsal
    (out / "pr.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    (out / "tool.json").write_text(json.dumps(header, indent=2) + "\n", encoding="utf-8")
    return []


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--pr-dir", required=True)
    parser.add_argument("--tools-dir", required=True, help="data/tools from main, for the tool's header")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    pull = ghapi.get(f"repos/{ghapi.repo()}/pulls/{args.pr}")
    problems = build(pull, args.pr_dir, args.head, args.out, args.tools_dir)
    for problem in problems:
        print(f"stopped: {problem}")
    if problems:
        return 1
    print(f"context written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
