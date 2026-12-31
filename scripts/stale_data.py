#!/usr/bin/env python3
"""Open an issue once the data has not been checked for more than MAX_AGE_DAYS days, and close it once it has been.

Usage: python scripts/stale_data.py

Run daily by .github/workflows/stale-data.yml. The daily check (detect.yml) is started from outside GitHub, so nothing
in the repository would notice if it stopped. This looks only at the date in the data, so it also notices a check that
fails, and one whose bookkeeping pull request is never merged.

One issue at a time, labelled needs-human. GH_TOKEN is the workflow's own token, so github-actions[bot] opens the issue.
publish_findings.py only closes issues that the automation App opened, and leaves this one alone.
"""

import datetime
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ghapi  # noqa: E402
from common import load_yaml, tool_files  # noqa: E402
from generate import site_checked  # noqa: E402

MAX_AGE_DAYS = 3  # as in docs/javascripts/last-checked.js, which warns the site's readers from the same day on
TITLE = "The daily check has stopped"
LABEL = "needs-human"
AUTHOR = "github-actions[bot]"


def is_stale(checked, today):
    """More than MAX_AGE_DAYS days old, counting days in UTC."""
    return (today - datetime.date.fromisoformat(checked)).days > MAX_AGE_DAYS


def body(checked):
    """The issue's text. It names the date and no number of days, so it stays right while the issue is open."""
    actions = f"https://github.com/{ghapi.repo()}/actions/workflows/detect.yml"
    return (
        f"Most tools were last compared with upstream on {checked}, more than {MAX_AGE_DAYS} days ago. The site now shows "
        "its readers a warning.\n\n"
        f"1. Open the [runs of `detect.yml`]({actions}). There should be one a day, shortly after 05:43 UTC.\n"
        "2. If there are none since then, the dispatch scheduler has stopped. See \"The dispatch scheduler\" in "
        "`docs/maintainers/automation.md`.\n"
        "3. If a run failed, its log says why. If the runs passed, look for an open pull request labelled `bookkeeping`.\n"
        "4. Until it is solved, start the check by hand: **Run workflow** on the same page.\n\n"
        "This issue closes itself on the first run of `stale-data.yml` after the data is current again.\n"
    )


def look(checked, today):
    """Open, keep or close the issue. Returns what was done."""
    repo = ghapi.repo()
    issues = [i for i in ghapi.paged(f"repos/{repo}/issues", state="open", labels=LABEL)
              if i["title"] == TITLE and i["user"]["login"] == AUTHOR and "pull_request" not in i]
    if is_stale(checked, today):
        if issues:
            return f"last checked on {checked}: issue #{issues[0]['number']} is open already"
        number = ghapi.call("POST", f"repos/{repo}/issues", {"title": TITLE, "body": body(checked), "labels": [LABEL]})["number"]
        return f"last checked on {checked}: opened issue #{number}"
    for issue in issues:
        path = f"repos/{repo}/issues/{issue['number']}"
        ghapi.call("POST", f"{path}/comments", {"body": f"The data was checked on {checked}, so this issue is closed."})
        ghapi.call("PATCH", path, {"state": "closed", "state_reason": "completed"})
    return f"last checked on {checked}: " + (f"closed issue #{issues[0]['number']}" if issues else "nothing to do")


def main():
    checked = site_checked([load_yaml(path) for path in tool_files()])
    print(look(checked, datetime.datetime.now(datetime.timezone.utc).date()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
