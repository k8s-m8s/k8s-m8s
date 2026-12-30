"""Unit tests for extractors that parse a statement's text, and for the API cache they share, without reading upstream."""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import extractors  # noqa: E402
from extractors import UpstreamChanged, cloudnative_pg_rows, karpenter_rows  # noqa: E402

REPO, PATH, COMMIT = "cloudnative-pg/cloudnative-pg", "docs/src/supported_releases.md", "c" * 40

CURRENT = """
| Version | Currently supported  | Release date | End of life | Supported Kubernetes versions | Tested, but not supported | Supported Postgres versions |
|---------|----------------------|--------------|-------------|-------------------------------|---------------------------|-----------------------------|
| 1.31.x  | No, preview (RC)     | ~ Dec 2026   | ~ Jun 2027  | 1.35, 1.36, 1.37              | 1.34, 1.33                | 15 - 19                     |
| 1.30.x  | Yes                  | 29 Jun 2026  | ~ Mar 2027  | 1.34, 1.35, 1.36              | 1.37, 1.33                | 15 - 18                     |
| main    | No, development only |              |             |                               |                           | 15 - 19                     |
"""

OLD = """
| Version | Release date   | End of life        | Supported Kubernetes versions |
|---------|----------------|--------------------|-------------------------------|
| 1.29.x  | March 31, 2026 | September 29, 2026 | 1.33, 1.34, 1.35              |
"""


class CloudNativePGTest(unittest.TestCase):
    def rows(self, text):
        return {r["version"]: r["stated"] for r in cloudnative_pg_rows(text, REPO, PATH, COMMIT)}

    def test_release_candidates_and_the_development_branch_are_left_out(self):
        self.assertEqual(self.rows(CURRENT + OLD), {
            "1.30": {"min": "1.34", "max": "1.36", "wording": "Supported Kubernetes versions"},
            "1.29": {"min": "1.33", "max": "1.35", "wording": "Supported Kubernetes versions"},
        })

    def test_a_released_line_is_recorded_once_the_preview_mark_goes(self):
        released = CURRENT.replace("No, preview (RC)", "Yes             ")
        self.assertIn("1.31", self.rows(released + OLD))

    def test_a_current_table_without_its_status_column_needs_a_human(self):
        lines = CURRENT.strip().splitlines()
        no_status = "\n".join("|".join(c for i, c in enumerate(line.split("|")) if i != 2) for line in lines)
        with self.assertRaises(UpstreamChanged):
            cloudnative_pg_rows(no_status + "\n" + OLD, REPO, PATH, COMMIT)


KARPENTER = """name: "karpenter"
compatibility:
  - appVersion: 1.0.x
    minK8sVersion: 1.25
    maxK8sVersion: 1.30
  - appVersion: 1.0.5
    minK8sVersion: 1.25
    maxK8sVersion: 1.31
  - appVersion: 1.14.x
    minK8sVersion: 1.26
    maxK8sVersion: 1.36
  - appVersion: 1.14.x
    minK8sVersion: 1.26
    maxK8sVersion: 1.36
  - appVersion: 1.16.x
    minK8sVersion: 1.32
    maxK8sVersion: 1.37"""


class KarpenterTest(unittest.TestCase):
    def rows(self, text, released=lambda version: True):
        rows = karpenter_rows(text, "aws/karpenter-provider-aws", "compatibility.yaml", COMMIT, released)
        return [(r["version"], r["stated"]["min"], r["stated"]["max"]) for r in rows]

    def test_each_line_is_one_entry_newest_first(self):
        # 1.14 is listed twice with the same range, and 1.30 must not be read as the number 1.3
        self.assertEqual(self.rows(KARPENTER), [
            ("1.16", "1.32", "1.37"),
            ("1.14", "1.26", "1.36"),
            ("1.0.5", "1.25", "1.31"),
            ("1.0", "1.25", "1.30"),
        ])

    def test_a_line_listed_before_its_release_is_left_out(self):
        self.assertEqual([v for v, _, _ in self.rows(KARPENTER, lambda version: version != "1.16")],
                         ["1.14", "1.0.5", "1.0"])

    def test_a_changed_file_needs_a_human(self):
        last = "    maxK8sVersion: 1.37"
        changed = {
            "conflicting duplicate": KARPENTER.replace("maxK8sVersion: 1.36", "maxK8sVersion: 1.35", 1),
            "new key": KARPENTER + "\n    tested: true",
            "missing key": KARPENTER.replace("\n" + last, ""),
            "empty value": KARPENTER.replace(last, "    maxK8sVersion:"),
            "patch-level Kubernetes version": KARPENTER.replace(last, last + ".1"),
            "reversed range": KARPENTER.replace(last, "    maxK8sVersion: 1.31"),
            "another version format": KARPENTER.replace("1.16.x", "1.16+"),
            "another tool": KARPENTER.replace('"karpenter"', '"other"'),
            "no rows": 'name: "karpenter"\ncompatibility: []',
            "not YAML": KARPENTER + "\n  bad: [",
        }
        for case, text in changed.items():
            with self.subTest(case), self.assertRaises(UpstreamChanged):
                self.rows(text)


class ApiCacheTest(unittest.TestCase):
    RELEASES = [{"tag_name": "v1.19.0", "prerelease": False, "draft": False, "assets": [{"name": "a"}]}]

    def setUp(self):
        self.fetch = mock.Mock(return_value=json.dumps(self.RELEASES))
        for name, value in (("_cache", {}), ("_fetch", self.fetch)):
            patch = mock.patch.object(extractors, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_editing_a_response_changes_nothing_for_the_next_caller(self):
        first = extractors.paged("repos/o/r/releases")
        first[0]["assets"][0]["name"] = "b"
        first[0].update({"prerelease": True})  # without its own copy, the next caller would find no stable release
        self.assertEqual(extractors.stable_releases("o/r"), self.RELEASES)
        extractors.api("repos/o/r/releases?per_page=100&page=1").clear()
        self.assertEqual(extractors.paged("repos/o/r/releases"), self.RELEASES)
        self.fetch.assert_called_once()

    def test_a_file_is_returned_as_text_even_if_it_holds_json(self):
        for _ in range(2):
            self.assertEqual(extractors.read("o/r", COMMIT, "releases.json"), json.dumps(self.RELEASES))
        self.fetch.assert_called_once()


if __name__ == "__main__":
    unittest.main()
