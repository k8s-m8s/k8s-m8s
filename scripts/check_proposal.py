#!/usr/bin/env python3
"""Check a proposed parser repair, and the session Claude wrote it in, before it leaves the job.

Usage (repair.yml, the step after Claude; nothing needs to be installed):
    python3 rules/scripts/check_proposal.py --execution-file "$EXECUTION_FILE" >> "$GITHUB_OUTPUT"

Prints proposal=<JSON> for the job's output:
  - what Claude returned, unchanged, if session_check.py finds nothing wrong with the session, and neither
    the explanation nor the parser looks like it holds a credential;
  - otherwise WITHHELD, a decline, so that the issue goes to a maintainer at once;
  - nothing at all if Claude returned no proposal in the expected form. repair.py try then says so.
The job's log is public. It names the check that failed, and never quotes Claude.
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from session_check import check_session, looks_like_credential, structured_output  # noqa: E402

FIELDS = {"decision", "parser", "explanation"}  # schema/repair.schema.json, which repair.py try checks in full
WITHHELD = {
    "decision": "decline",
    "parser": "",
    "explanation": "Claude's proposal was withheld, because its session or its text failed a check. "
                   "The log of the propose job in repair.yml names the check.",
}


def in_form(proposal):
    """Whether it has the expected fields and nothing else, so that no text goes out unchecked."""
    return (isinstance(proposal, dict) and set(proposal) == FIELDS and proposal["decision"] in ("repair", "decline")
            and all(isinstance(text, str) for text in proposal.values()))


def check(execution_file, workspace):
    """(the proposal to pass on or None, why Claude's own was withheld)."""
    problems = check_session(execution_file, workspace, "claude-repair.md")
    if problems:
        return WITHHELD, problems
    proposal = structured_output(execution_file)
    if not in_form(proposal):
        return None, []
    problems = [f"the {field} looks like it holds a credential" for field in ("explanation", "parser")
                if looks_like_credential(proposal[field])]
    return (WITHHELD if problems else proposal), problems


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--execution-file", required=True, help="the session log the Claude action wrote")
    parser.add_argument("--workspace", default=os.environ.get("GITHUB_WORKSPACE", "."))
    args = parser.parse_args()
    try:
        proposal, problems = check(args.execution_file, args.workspace)
    except Exception as exc:  # a log the checks can't follow; the traceback could quote it
        proposal, problems = WITHHELD, [f"the session log could not be checked ({type(exc).__name__})"]
    for problem in problems:
        print(f"proposal withheld: {problem}", file=sys.stderr)
    if proposal is None:
        print("Claude returned no proposal in the expected form", file=sys.stderr)
    else:
        print(f"proposal={json.dumps(proposal)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
