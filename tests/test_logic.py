"""Unit tests for the logic that decides what every cell shows."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import entry, tool_text  # noqa: E402
from common import (  # noqa: E402
    SCHEMA_FILE,
    cell,
    dump_releases,
    format_range,
    format_stated,
    from_patch,
    load_yaml,
    minimum_only,
    newest_tested,
    ordered,
    outside_range,
    parse_yaml,
    release_key,
    release_label,
    tool_files,
)
from extractors import UpstreamChanged, kyverno_statement  # noqa: E402
from validate import bands_overlap, check_tool, date_problem, is_under  # noqa: E402
from verify import reconcile  # noqa: E402

WINDOW = ["1.37", "1.36", "1.35", "1.34"]


class CellTest(unittest.TestCase):
    def test_tested_patch_and_minor(self):
        release = {"tested": ["1.36.5", "1.37"]}
        self.assertEqual(cell(release, "1.36", WINDOW), ("tested", "1.36.5"))
        self.assertEqual(cell(release, "1.37", WINDOW), ("tested", "1.37"))
        self.assertEqual(cell(release, "1.35", WINDOW), ("unknown", ""))

    def test_several_tested_patches_of_one_minor(self):
        release = {"tested": ["1.36.7", "1.36.5"]}
        self.assertEqual(cell(release, "1.36", WINDOW), ("tested", "1.36.5, 1.36.7"))

    def test_stated_is_never_reported_as_tested(self):
        release = {"stated": {"min": "1.18", "max": "latest", "wording": "x"}}
        for minor in WINDOW:
            self.assertEqual(cell(release, minor, WINDOW), ("stated", ""))

    def test_stated_range_is_inclusive_and_bounded(self):
        release = {"stated": {"min": "1.30", "max": "1.35", "wording": "x"}}
        self.assertEqual(cell(release, "1.35", WINDOW)[0], "stated")
        self.assertEqual(cell(release, "1.36", WINDOW)[0], "unknown")

    def test_stated_without_lower_bound(self):
        release = {"stated": {"max": "1.35", "wording": "x"}}
        self.assertEqual(cell(release, "1.35", WINDOW)[0], "stated")
        self.assertEqual(cell(release, "1.36", WINDOW)[0], "unknown")

    def test_tested_beats_stated(self):
        release = {"tested": ["1.37.1"], "stated": {"min": "1.18", "max": "latest", "wording": "x"}}
        self.assertEqual(cell(release, "1.37", WINDOW)[0], "tested")
        self.assertEqual(cell(release, "1.36", WINDOW)[0], "stated")

    def test_unsupported_minor_and_ranges(self):
        release = {
            "stated": {"min": "1.19", "max": "1.35", "wording": "x"},
            "unsupported": ["1.35", {"max": "1.18"}, {"min": "1.37", "max": "latest"}],
        }
        self.assertEqual(cell(release, "1.35", WINDOW)[0], "unsupported")
        self.assertEqual(cell(release, "1.37", WINDOW)[0], "unsupported")
        self.assertEqual(cell(release, "1.36", WINDOW)[0], "unknown")

    def test_silence_is_unknown(self):
        self.assertEqual(cell({}, "1.37", WINDOW), ("unknown", ""))


class MinimumOnlyTest(unittest.TestCase):
    """Which stated cells rest on nothing but a minimum: "1.35 or later", read on a version it does not name."""

    def minimums(self, **release):
        return [minimum_only(release, minor, WINDOW) for minor in WINDOW]

    def test_every_minor_above_an_open_minimum_but_not_the_minimum_itself(self):
        self.assertEqual(self.minimums(stated={"min": "1.35", "max": "latest", "wording": "x"}), ["1.35", "1.35", None, None])
        self.assertEqual(self.minimums(stated={"min": "1.16", "max": "latest", "wording": "x"}), ["1.16"] * 4)

    def test_no_minimum_where_upstream_gave_another_bound_or_none(self):
        self.assertEqual(self.minimums(stated={"min": "1.30", "max": "1.37", "wording": "x"}), [None] * 4)
        self.assertEqual(self.minimums(stated={"max": "latest", "wording": "x"}), [None] * 4)

    def test_only_a_stated_cell_has_one(self):
        self.assertEqual(self.minimums(tested=["1.37.1"], unsupported=["1.36"],
                                       stated={"min": "1.18", "max": "latest", "wording": "x"}), [None, None, "1.18", "1.18"])
        self.assertEqual(self.minimums(), [None] * 4)


class OutsideRangeTest(unittest.TestCase):
    """Which unknown cells lie beyond the range upstream stated, and at which end."""

    def ends(self, **release):
        return [outside_range(release, minor, WINDOW) for minor in WINDOW]

    def test_above_and_below_a_range_and_neither_inside_it(self):
        self.assertEqual(self.ends(stated={"min": "1.35", "max": "1.36", "wording": "x"}),
                         [{"stated_max": "1.36"}, {}, {}, {"stated_min": "1.35"}])
        self.assertEqual(self.ends(stated={"max": "1.35", "wording": "x"}), [{"stated_max": "1.35"}] * 2 + [{}, {}])

    def test_an_open_ended_range_has_only_a_lower_end(self):
        self.assertEqual(self.ends(stated={"min": "1.36", "max": "latest", "wording": "x"}),
                         [{}, {}, {"stated_min": "1.36"}, {"stated_min": "1.36"}])
        # a minor newer than the window is beyond what "latest" covers, but upstream stated no end
        self.assertEqual(outside_range({"stated": {"min": "1.36", "max": "latest", "wording": "x"}}, "1.38", WINDOW), {})

    def test_versions_compare_as_numbers(self):
        self.assertEqual(self.ends(stated={"min": "1.8", "max": "1.9", "wording": "x"}), [{"stated_max": "1.9"}] * 4)

    def test_only_an_unknown_cell_of_an_entry_with_a_stated_range(self):
        self.assertEqual(self.ends(tested=["1.37.1"], unsupported=["1.36"], stated={"min": "1.30", "max": "1.34", "wording": "x"}),
                         [{}, {}, {"stated_max": "1.34"}, {}])
        self.assertEqual(self.ends(tested=["1.35", "1.34"]), [{}] * 4)  # upstream only listed what it tested
        self.assertEqual(self.ends(), [{}] * 4)

    def test_a_minor_stated_from_a_patch_release_on_moves_the_end(self):
        stated = {"min": "1.33", "max": "1.34", "wording": "x", "from_patch": {"1.36": "3.14.6", "1.35": "3.14.1"}}
        self.assertEqual(self.ends(stated=stated), [{"stated_max": "1.36"}, {}, {}, {}])
        # with a hole: upstream says nothing about 1.36, which lies within what it states
        self.assertEqual(self.ends(stated={**stated, "from_patch": {"1.37": "3.14.6"}}), [{}, {}, {}, {}])


class NewestTestedTest(unittest.TestCase):
    """What the upgrade check can add to unknown, where upstream only lists the versions it tested."""

    def newest(self, **release):
        return [newest_tested(release, minor, WINDOW) for minor in WINDOW]

    def test_only_for_minors_newer_than_the_newest_tested_one(self):
        self.assertEqual(self.newest(tested=["1.35.4", "1.34"]), ["1.35", "1.35", None, None])
        self.assertEqual(self.newest(tested=["1.9", "1.10.2"]), ["1.10"] * 4)  # as numbers
        self.assertEqual(self.newest(tested=["1.37"]), [None] * 4)  # older minors: upstream tested a newer one only
        self.assertEqual(self.newest(tested=["1.36.2", "1.34.9"]), ["1.36", None, None, None])  # 1.35 is a hole

    def test_not_where_upstream_gives_a_range_or_says_more(self):
        self.assertEqual(self.newest(tested=["1.35"], stated={"max": "1.35", "wording": "x"}), [None] * 4)
        self.assertEqual(self.newest(tested=["1.35"], unsupported=["1.37"]), [None, "1.35", None, None])
        self.assertEqual(self.newest(), [None] * 4)


class FromPatchTest(unittest.TestCase):
    """The minors upstream states only from a patch release on: "✓ >= v3.14.6"."""

    STATED = {"min": "1.33", "max": "1.35", "from_patch": {"1.37": "3.14.6", "1.36": "3.14.1"}, "wording": "x"}

    def test_the_cell_stays_unknown_and_names_the_patch_release(self):
        release = {"version": "3.14", "stated": self.STATED}
        self.assertEqual([cell(release, m, WINDOW)[0] for m in WINDOW], ["unknown", "unknown", "stated", "stated"])
        self.assertEqual([from_patch(release, m, WINDOW) for m in WINDOW], ["3.14.6", "3.14.1", None, None])

    def test_a_claim_for_every_patch_release_comes_first(self):
        release = {"version": "3.14", "stated": self.STATED, "tested": ["1.37"], "unsupported": ["1.36"]}
        self.assertEqual([from_patch(release, m, WINDOW) for m in WINDOW], [None] * 4)

    def test_entries_without_one(self):
        self.assertEqual([from_patch({"stated": {"max": "1.35", "wording": "x"}}, m, WINDOW) for m in WINDOW], [None] * 4)
        self.assertEqual([from_patch({}, m, WINDOW) for m in WINDOW], [None] * 4)


class LabelTest(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(release_label({"version": "1.19"}), "1.19")
        self.assertEqual(release_label({"version_range": {"min": "0.18"}}), "0.18 and later")
        self.assertEqual(release_label({"version_range": {"max": "0.9"}}), "0.9 and earlier")
        self.assertEqual(release_label({"version_range": {"min": "0.10", "max": "0.17"}}), "0.10 to 0.17")

    def test_ranges(self):
        self.assertEqual(format_range({"min": "1.18", "max": "latest"}), "1.18 to latest")
        self.assertEqual(format_range({"max": "1.20"}), "up to 1.20")
        self.assertEqual(format_range({"min": "1.31", "max": "1.31"}), "1.31")
        self.assertEqual(format_stated(FromPatchTest.STATED), ["1.33 to 1.35", "from patch 3.14.1 also 1.36", "from patch 3.14.6 also 1.37"])

    def test_sort_order_is_numeric_and_open_bands_come_last(self):
        releases = [{"version": "2.9"}, {"version_range": {"min": "2.11"}}, {"version": "2.10"}]
        ordered = [release_label(r) for r in sorted(releases, key=release_key, reverse=True)]
        self.assertEqual(ordered, ["2.11 and later", "2.10", "2.9"])


class ValidationTest(unittest.TestCase):
    def test_bands_overlap(self):
        version = lambda v: {"version": v}  # noqa: E731
        band = lambda **bounds: {"version_range": bounds}  # noqa: E731
        self.assertTrue(bands_overlap(band(min="0.18"), version("0.19")))
        self.assertFalse(bands_overlap(band(min="0.18"), version("0.17")))
        self.assertTrue(bands_overlap(band(min="0.10", max="0.17"), band(min="0.17")))
        self.assertFalse(bands_overlap(band(min="0.10", max="0.17"), band(min="0.18")))
        self.assertTrue(bands_overlap(band(max="0.9"), version("0.9.1")))

    def test_dates_must_be_real_and_not_in_the_future(self):
        self.assertIsNone(date_problem(None))
        self.assertIsNone(date_problem("2026-11-15"))
        self.assertIn("not a real date", date_problem("2026-02-30"))
        self.assertIn("future", date_problem("2999-01-01"))

    def test_source_must_sit_under_the_repo(self):
        repo = "https://github.com/velero-io/velero"
        self.assertTrue(is_under(repo + "#velero-compatibility-matrix", repo))
        self.assertTrue(is_under(repo + "/blob/main/README.md", repo))
        self.assertFalse(is_under("https://github.com/velero-io/velero-fork", repo))
        self.assertFalse(is_under("https://example.com/velero", repo))


    def test_a_wording_is_a_phrase_without_markup_or_invisible_characters(self):
        validator = Draft202012Validator(json.loads(SCHEMA_FILE.read_text(encoding="utf-8")))
        with tempfile.TemporaryDirectory() as tmp:
            for wording, problem in {
                "Supported Postgres & K8s versions": None,
                "1.19 → 1.31, [as tested] | *expected*": None,  # odd, but the site shows it as it is
                "versions <script>alert(1)</script>": "contains '<'",
                "a\nb": "invisible character",
                "a\x07b": "invisible character",
                "a\u202eb": "invisible character",  # turns the text direction around
                "a\u200bb": "invisible character",  # a space without width
            }.items():
                with self.subTest(wording):
                    path = Path(tmp) / "demo.yaml"
                    path.write_text(tool_text([entry("1.1", ["1.35"], stated={"min": "1.30", "max": "1.35", "wording": wording})]),
                                    encoding="utf-8")
                    errors = " ".join(check_tool(path, validator, strict=True))
                    self.assertIn(problem, errors) if problem else self.assertEqual(errors, "")


    def test_a_patch_condition_names_a_patch_release_of_its_entry_and_a_newer_kubernetes(self):
        validator = Draft202012Validator(json.loads(SCHEMA_FILE.read_text(encoding="utf-8")))
        with tempfile.TemporaryDirectory() as tmp:
            for (key, high, conditions), problem in {
                ("1.1", "1.35", (("1.36", "1.1.4"), ("1.37", "1.1.9"))): None,
                ("1.1", "1.35", (("1.36", "1.2.4"),)): "1.2.4 is not a patch release of 1.1",
                ("1.1", "1.35", (("1.35", "1.1.4"),)): "1.35 is not newer than the range",
                ("1.1", "latest", (("1.38", "1.1.4"),)): "1.38 is not newer than the range",
                ("1.1.0", "1.35", (("1.36", "1.1.4"),)): "only such an entry can have it",
                ("1.1", "1.35", (("1.36", "1.1"),)): "does not match",
                ("1.1", "1.35", (("1.36.2", "1.1.4"),)): "does not match",
            }.items():
                with self.subTest(key=key, high=high, conditions=conditions):
                    path = Path(tmp) / "demo.yaml"
                    stated = {"min": "1.30", "max": high, "from_patch": dict(conditions), "wording": "x"}
                    path.write_text(tool_text([{**entry(key, ["1.31"]), "stated": stated}]), encoding="utf-8")
                    errors = " ".join(check_tool(path, validator, strict=True))
                    self.assertIn(problem, errors) if problem else self.assertEqual(errors, "")


class DataFileLayoutTest(unittest.TestCase):
    def test_every_data_file_is_in_the_layout_the_writer_produces(self):
        # verify.py rewrites these files, so a rewrite of unchanged data must change nothing
        for path in tool_files():
            _, _, body = path.read_text(encoding="utf-8").partition("\nreleases:\n")
            self.assertEqual(dump_releases(ordered(load_yaml(path)["releases"])), body, path.name)

    def test_patch_conditions_are_written_oldest_kubernetes_first(self):
        release = {"version": "3.14", "stated": {"min": "1.33", "max": "1.35", "wording": "x",
                                                 "from_patch": {"1.37": "3.14.6", "1.36": "3.14.1"}},
                   "source": "https://e.org", "verified": "2026-01-01"}
        text = dump_releases([release])
        self.assertIn('      max: "1.35"\n      from_patch:\n        "1.36": "3.14.1"\n        "1.37": "3.14.6"\n      wording: x\n', text)
        self.assertEqual(parse_yaml("releases:\n" + text)["releases"], [release])

    def test_a_field_the_writer_does_not_know_stops_it(self):
        release = {"version": "1.0", "stated": {"max": "latest", "wording": "x"}, "source": "https://e.org", "verified": "2026-01-01"}
        for changed in ({**release, "end_of_life": "2027-01-01"}, {**release, "stated": {**release["stated"], "until": "2.0"}}):
            with self.assertRaisesRegex(ValueError, "1.0: no layout for (end_of_life|until)"):
                dump_releases([changed])

    def test_wording_is_quoted_only_when_yaml_needs_it(self):
        release = {"version": "1.0", "stated": {"max": "latest", "wording": "x"}, "source": "https://e.org", "verified": "2026-01-01"}
        self.assertIn("wording: x\n", dump_releases([release]))
        release["stated"]["wording"] = "supported: yes"
        self.assertIn('wording: "supported: yes"\n', dump_releases([release]))


class ReconcileTest(unittest.TestCase):
    TODAY = "2026-12-01"

    def recorded(self):
        return [
            {"version": "1.2", "tested": ["1.37"], "source": "https://e.org/a", "source_commit": "aaaaaaa", "verified": "2026-11-01"},
            {"version": "1.1", "tested": ["1.36"], "source": "https://e.org/a", "source_commit": "aaaaaaa", "verified": "2026-11-01"},
            {"version": "1.0", "tested": ["1.35"], "source": "https://e.org/a", "source_commit": "aaaaaaa", "verified": "2026-11-01"},
        ]

    def upstream(self):
        row = {"source": "https://e.org/a", "source_commit": "bbbbbbb"}
        return [
            {"version": "1.3", "tested": ["1.38", "1.37"], **row},  # new
            {"version": "1.2", "tested": ["1.37"], **row},  # unchanged
            {"version": "1.1", "tested": ["1.36", "1.37"], **row},  # changed
        ]  # 1.0 removed

    def test_report_changes_nothing(self):
        releases = self.recorded()
        matching, differences, problems = reconcile(releases, self.upstream(), self.TODAY, "report")
        self.assertEqual((matching, len(differences), problems), (1, 3, []))
        self.assertEqual(releases, self.recorded())

    def test_write_refreshes_only_matching_entries(self):
        releases = self.recorded()
        reconcile(releases, self.upstream(), self.TODAY, "write")
        self.assertEqual((releases[0]["verified"], releases[0]["source_commit"]), (self.TODAY, "bbbbbbb"))
        self.assertEqual(releases[1:], self.recorded()[1:])

    def test_apply_takes_over_new_changed_and_removed_rows(self):
        releases = self.recorded()
        reconcile(releases, self.upstream(), self.TODAY, "apply")
        by_version = {r["version"]: r for r in releases}
        self.assertEqual(by_version["1.3"]["tested"], ["1.37", "1.38"])
        self.assertEqual(by_version["1.3"]["verified"], self.TODAY)
        self.assertEqual(by_version["1.1"]["tested"], ["1.36", "1.37"])
        self.assertEqual(by_version["1.1"]["source_commit"], "bbbbbbb")
        self.assertEqual(by_version["1.0"]["delisted"], self.TODAY)
        self.assertEqual(by_version["1.0"]["tested"], ["1.35"])  # last known values are kept
        self.assertEqual(by_version["1.0"]["verified"], "2026-11-01")

    def test_a_relisted_row_is_left_for_a_human(self):
        releases = [{**self.recorded()[0], "delisted": "2026-11-10"}]
        _, differences, problems = reconcile(releases, self.upstream()[1:2], self.TODAY, "apply")
        self.assertEqual(differences, [])
        self.assertEqual(len(problems), 1)
        self.assertEqual(releases[0]["delisted"], "2026-11-10")

    def history_row(self):
        return {"version": "1.0", "tested": ["1.35"], "source": "https://e.org/a/ccccccc",
                "source_commit": "ccccccc", "delisted": "2026-11-20"}

    def test_apply_never_writes_the_removal_commit_into_data(self):
        releases = []
        reconcile(releases, [{**self.history_row(), "removed_commit": "d" * 40}], self.TODAY, "apply")
        self.assertEqual(len(releases), 1)
        self.assertNotIn("removed_commit", releases[0])

    def test_apply_takes_over_a_row_upstream_history_delists(self):
        releases = self.recorded()[2:]
        _, differences, problems = reconcile(releases, [self.history_row()], self.TODAY, "apply")
        self.assertEqual((len(differences), problems), (1, []))
        self.assertEqual(releases[0]["delisted"], "2026-11-20")  # upstream's date, not today
        self.assertEqual(releases[0]["source"], "https://e.org/a/ccccccc")
        self.assertEqual(releases[0]["source_commit"], "ccccccc")

    def test_a_matching_history_row_is_not_a_difference(self):
        releases = [{**self.history_row(), "verified": "2026-11-21"}]
        matching, differences, problems = reconcile(releases, [self.history_row()], self.TODAY, "write")
        self.assertEqual((matching, differences, problems), (0, [], []))  # not a current entry
        self.assertEqual(releases[0]["verified"], self.TODAY)

    def test_a_history_row_with_another_delisted_date_differs(self):
        releases = [{**self.history_row(), "delisted": "2026-11-25", "verified": "2026-11-26"}]
        _, differences, _ = reconcile(releases, [self.history_row()], self.TODAY, "report")
        self.assertEqual(len(differences), 1)
        self.assertEqual(releases[0]["delisted"], "2026-11-25")


class KyvernoStatementTest(unittest.TestCase):
    def test_current_and_earlier_labels(self):
        current = "| **Supported Release:** | v1.20 (released: Nov 2026) |\n" \
                  "| **Kubernetes Versions Supported:** | v1.34 - v1.37 |"
        earlier = "| **Latest Release:** | v1.17 (released: Feb 2, 2026) |\n" \
                  "| **Kubernetes Versions Supported:** | v1.32 - v1.35 |"
        self.assertEqual(kyverno_statement(current), ("1.20", "1.34", "1.37"))
        self.assertEqual(kyverno_statement(earlier), ("1.17", "1.32", "1.35"))

    def test_no_statement_and_half_a_statement(self):
        self.assertIsNone(kyverno_statement("## Release Notes and Assets"))
        with self.assertRaises(UpstreamChanged):
            kyverno_statement("| **Supported Release:** | v1.20 |")


if __name__ == "__main__":
    unittest.main()
