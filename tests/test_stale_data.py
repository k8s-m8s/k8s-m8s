"""Unit tests for stale_data.py, against a fake GitHub API: when it opens, keeps and closes its one issue."""

import datetime
import io
import os
import re
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import publish_findings  # noqa: E402
import stale_data  # noqa: E402

BOT = {"login": "github-actions[bot]", "type": "Bot"}
ENV = {"GITHUB_REPOSITORY": "k8s-m8s/k8s-m8s"}
CHECKED = "2026-12-28"


def issue(number=7, title=stale_data.TITLE, user=BOT, **extra):
    return {"number": number, "title": title, "body": "b", "user": user, "labels": [{"name": "needs-human"}], **extra}


class StaleDataTest(unittest.TestCase):
    def look(self, today, *open_issues):
        """The API calls made on a day, as (method, path's end, body)."""
        calls = []
        with mock.patch.dict(os.environ, ENV), \
                mock.patch.object(stale_data.ghapi, "paged", return_value=list(open_issues)) as paged, \
                mock.patch.object(stale_data.ghapi, "call", side_effect=lambda *a: calls.append(a) or {"number": 99}):
            stale_data.look(CHECKED, datetime.date.fromisoformat(today))
        self.assertEqual(paged.call_args.kwargs, {"state": "open", "labels": "needs-human"})
        return [(method, path.removeprefix("repos/k8s-m8s/k8s-m8s/"), body) for method, path, body in calls]

    def test_an_issue_is_opened_only_once_the_data_is_more_than_three_days_old(self):
        for today in ("2026-12-28", "2026-12-29", "2026-12-31"):
            self.assertEqual(self.look(today), [], today)
        for today in ("2027-01-01", "2027-02-01"):
            ((method, path, body),) = self.look(today)
            self.assertEqual((method, path, body["title"], body["labels"]), ("POST", "issues", stale_data.TITLE, ["needs-human"]))

    def test_the_issue_says_what_to_do_and_stays_right_while_it_is_open(self):
        (_, _, first), (_, _, later) = *self.look("2027-01-01"), *self.look("2027-01-20")
        self.assertEqual(first, later)
        for text in (CHECKED, "actions/workflows/detect.yml", "Run workflow", "docs/maintainers/automation.md"):
            self.assertIn(text, first["body"])

    def test_an_open_issue_is_not_repeated(self):
        self.assertEqual(self.look("2027-01-02", issue()), [])

    def test_the_issue_is_closed_once_the_data_is_current_again(self):
        comment, close = self.look("2026-12-29", issue())
        self.assertEqual(comment[:2], ("POST", "issues/7/comments"))
        self.assertEqual(close, ("PATCH", "issues/7", {"state": "closed", "state_reason": "completed"}))

    def test_only_its_own_issue_counts(self):
        others = [issue(title="rook: could not read upstream"), issue(user={"login": "someone", "type": "User"}),
                  issue(pull_request={"url": "x"})]
        self.assertEqual(self.look("2026-12-29", *others), [])  # nothing of theirs is closed
        self.assertEqual([call[0] for call in self.look("2027-01-02", *others)], ["POST"])  # and none stands in for it

    def test_the_daily_check_leaves_the_issue_alone(self):
        calls = []
        with mock.patch.dict(os.environ, ENV), \
                mock.patch.object(publish_findings.ghapi, "paged", return_value=[issue()]), \
                mock.patch.object(publish_findings.ghapi, "call", side_effect=lambda *a: calls.append(a)), \
                redirect_stdout(io.StringIO()):
            publish_findings.publish_issues({"checked": ["rook", stale_data.TITLE], "findings": []})
        self.assertEqual(calls, [])

    def test_the_limit_is_the_one_the_site_uses(self):
        script = (ROOT / "docs" / "javascripts" / "last-checked.js").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"const MAX_AGE_DAYS = (\d+);", script), [str(stale_data.MAX_AGE_DAYS)])

    def test_it_reads_the_date_the_site_shows(self):
        with mock.patch.object(stale_data, "look", return_value="done") as look, redirect_stdout(io.StringIO()):
            stale_data.main()
        checked, today = look.call_args.args
        tools = [stale_data.load_yaml(path) for path in stale_data.tool_files()]
        self.assertEqual(checked, stale_data.site_checked(tools))
        self.assertLessEqual(abs((today - datetime.datetime.now(datetime.timezone.utc).date()).days), 1)


if __name__ == "__main__":
    unittest.main()
