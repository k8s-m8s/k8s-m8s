#!/usr/bin/env python3
"""Validate Claude's verdict, render the review comment, and post it as the reviewer App.

Usage:
    python rules/scripts/post_review.py render --context context --execution-file "$EXECUTION_FILE" \
        --run-url URL --out comment.md      # with --no-verdict if Claude's step returned none
    python rules/scripts/post_review.py post --context context --body comment.md   # GH_TOKEN: reviewer App

render needs no token. It reads the verdict from Claude's session log, and
accepts it only if:
  - it matches schema/review.schema.json, with exactly one row per finding id;
  - no reason looks like a credential;
  - the log shows only Read, Glob, Grep and the structured output tool,
    reading only inside the workspace.
Otherwise the comment is `rejected` and says why. If the session or the text
fails its check, the comment quotes nothing Claude wrote. post adds nothing to
the body; the head SHA in the marker comes from context/pr.json, never from
Claude.
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ghapi  # noqa: E402
import reviews  # noqa: E402
from session_check import check_session, looks_like_credential, structured_output  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "schema" / "review.schema.json"


def check_verdict(verdict, ids):
    """Problems with Claude's verdict (empty if it is acceptable)."""
    if verdict is None:
        return ["no verdict was returned"]
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    errors = sorted(Draft202012Validator(schema).iter_errors(verdict), key=lambda e: list(e.absolute_path))
    if errors:
        return [f"verdict does not match the schema at {'/'.join(map(str, e.absolute_path)) or '(root)'}" for e in errors[:5]]
    got = [row["id"] for row in verdict["rows"]]
    problems = []
    if len(got) != len(set(got)):
        problems.append("a finding has more than one row")
    if set(got) - set(ids):
        problems.append(f"{len(set(got) - set(ids))} row(s) for findings that do not exist")
    if set(ids) - set(got):
        problems.append(f"{len(set(ids) - set(got))} finding(s) without a row")
    if any(re.search(r"<!--|--!?>|k8s-m8s-(review|findings|automerge)", row["reason"]) for row in verdict["rows"]):
        problems.append("a reason contains a comment marker; it is shown escaped")
    if any(looks_like_credential(row["reason"]) for row in verdict["rows"]):
        problems.append("a reason contains text that looks like a credential, so no reasons are shown")
    return problems


def render(args):
    context = Path(args.context)
    pr = json.loads((context / "pr.json").read_text(encoding="utf-8"))
    ids = [item["id"] for item in json.loads((context / "findings.json").read_text(encoding="utf-8"))]
    verdict = None if args.no_verdict else structured_output(args.execution_file)
    session_problems = check_session(args.execution_file, args.workspace, "claude-review.md")
    rows = [] if not isinstance(verdict, dict) or not isinstance(verdict.get("rows"), list) else [
        {"id": str(r.get("id")), "verdict": str(r.get("verdict")), "reason": str(r.get("reason", ""))}
        for r in verdict["rows"] if isinstance(r, dict)
    ]
    written = [text for row in rows for text in row.values() if text not in ids]  # the ids are the findings' own
    if session_problems or any(looks_like_credential(text) for text in written):
        rows = []  # the comment gives the problems, and quotes nothing Claude wrote
    for row in rows:
        row["reason"] = row["reason"][:300]
    body = reviews.render(pr["head"], rows, session_problems + check_verdict(verdict, ids), args.run_url)
    Path(args.out).write_text(body, encoding="utf-8")
    print(body)
    return 0


def post(args):
    pr = json.loads((Path(args.context) / "pr.json").read_text(encoding="utf-8"))
    body = Path(args.body).read_text(encoding="utf-8")
    reviews.parse(body)  # refuse to post anything that is not exactly one review
    comment = ghapi.call("POST", f"repos/{ghapi.repo()}/issues/{pr['number']}/comments", {"body": body})
    print(f"posted {comment['html_url']}")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["render", "post"])
    parser.add_argument("--context", required=True)
    parser.add_argument("--execution-file")
    parser.add_argument("--no-verdict", action="store_true", help="Claude's step returned none, whatever its log holds")
    parser.add_argument("--workspace", default=os.environ.get("GITHUB_WORKSPACE", "."))
    parser.add_argument("--run-url", default="")
    parser.add_argument("--out")
    parser.add_argument("--body")
    args = parser.parse_args()
    if args.command == "render":
        if not args.out:
            parser.error("render needs --out")
        return render(args)
    if not args.body:
        parser.error("post needs --body")
    return post(args)


if __name__ == "__main__":
    sys.exit(main())
