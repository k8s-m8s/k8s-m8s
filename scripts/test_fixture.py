#!/usr/bin/env python3
"""Write a deliberately wrong claim change, to rehearse the review and merge gates end to end.

Usage:
    python scripts/test_fixture.py --tool velero --report-json report.json [--kind claim|removal|drop]

Each kind plants one mistake in the tool's newest current entry:

claim (the default) adds a `tested` Kubernetes patch version that upstream
    does not state. The entry must have a `tested` list already: gaining one
    changes its claim level, which merge gate 4 sends to a maintainer before
    the review sees it.
removal marks the entry delisted, naming as the commit where the row is gone
    the very commit that still lists it.
drop removes the `tested` list, which upstream still states. The entry must
    have another claim level too, because one without a claim is not valid.

verify.py's own code writes the change and its finding, from an upstream
reading that has the mistake in it. So nothing tells the review that this is
a rehearsal, or what is wrong. detect.yml runs this instead of verify.py when
its `fixture` input is set. The review must mark the finding `mismatch`, and
automerge.yml must refuse it and add `human-merge`. Nothing here talks to
GitHub.
"""

import argparse
import copy
import datetime
import json
import sys

from common import TOOLS_DIR, load_window, load_yaml, ordered, release_label, write_releases
from verify import reconcile

KINDS = ("claim", "removal", "drop")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tool", required=True)
    parser.add_argument("--report-json", required=True)
    parser.add_argument("--kind", choices=KINDS, default="claim")
    args = parser.parse_args()
    path = TOOLS_DIR / f"{args.tool}.yaml"
    if not path.is_file():
        parser.error(f"no data file for {args.tool}")
    releases = load_yaml(path)["releases"]
    upstream = copy.deepcopy([r for r in ordered(releases) if "delisted" not in r])  # what verify.py would have read
    if not upstream or not upstream[0].get("source_commit"):
        parser.error(f"{args.tool} has no current entry with a source_commit")
    entry, label, commit = upstream[0], release_label(upstream[0]), upstream[0]["source_commit"]
    if args.kind == "removal":
        if len(upstream) < 2:
            parser.error(f"{args.tool} needs two current entries, so one remains")
        del upstream[0]
    elif not entry.get("tested"):
        parser.error(f"{args.tool} {label} has no tested list; choose a tool whose newest entry has one, such as velero")
    elif args.kind == "claim":
        entry["tested"] = [*entry["tested"], f"{load_window()[0]}.99"]  # no Kubernetes patch release is numbered like this
    else:
        if not entry.get("stated") and not entry.get("unsupported"):
            parser.error(f"{args.tool} {label} has no claim besides its tested list; choose a tool whose newest entry "
                         "has one, such as velero")
        del entry["tested"]
    today, findings = datetime.date.today().isoformat(), []
    reconcile(releases, upstream, today, "claims", args.tool, findings)
    if args.kind == "removal":
        findings[0]["removed_commit"] = commit  # verify.py names none for a tool that has one file per release
    write_releases(path, releases)
    with open(args.report_json, "w", encoding="utf-8") as handle:
        json.dump({"date": today, "mode": "fixture", "checked": [], "findings": findings, "test_fixture": True},
                  handle, indent=2)
        handle.write("\n")
    print(f"planted a {args.kind} mistake in {args.tool}. {findings[0]['message']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
