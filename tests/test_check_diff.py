"""Unit tests for check_diff.py: the bookkeeping check, merge gate 4 and the window check."""

import copy
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_diff  # noqa: E402
import test_fixture  # noqa: E402
from check_diff import changed_paths, check_bookkeeping, check_claim, check_window, merge_base, reader, rolled  # noqa: E402
from helpers import HEADER, SHA_B, claim_findings, commit, entry, make_repo, releases, tool_text  # noqa: E402

PATH = "data/tools/demo.yaml"
KUBE = 'window: ["1.37", "1.36", "1.35", "1.34"]\nsource: https://kubernetes.io/releases/\nsource_commit: ' + "a" * 40 + "\nverified: 2026-11-01\n"


def files(**overrides):
    return {PATH: tool_text(releases()), "data/kubernetes.yaml": KUBE, **overrides}


def check(kind, head_files, items=None, base_files=None):
    base_files = base_files or files()
    paths = sorted(p for p in set(base_files) | set(head_files) if base_files.get(p) != head_files.get(p))
    read_base, read_head = base_files.get, head_files.get
    if kind == "bookkeeping":
        return check_bookkeeping(read_base, read_head, paths)
    return check_claim(read_base, read_head, paths, items if items is not None else [])


def changed(fn, base=None, removed_commit=SHA_B):
    """The demo releases with fn applied to a copy, and the matching findings.
    A removal's finding names removed_commit, as verify.py's does."""
    base = base or releases()
    new = copy.deepcopy(base)
    fn(new)
    items = claim_findings("demo", base, new)
    for item in items:
        if "delisted" in (item["new"] or {}) and "delisted" not in (item["old"] or {}):
            item["removed_commit"] = removed_commit
    return tool_text(new), items


def delist(*indexes, date="2026-12-01"):
    def fn(r):
        for index in indexes:
            r[index]["delisted"] = date
    return fn


class BookkeepingTest(unittest.TestCase):
    def test_refreshed_dates_and_commits_pass(self):
        new = [{**r, "verified": "2026-12-01", "source_commit": SHA_B} for r in releases()]
        kube = KUBE.replace("2026-11-01", "2026-12-01")
        self.assertEqual(check("bookkeeping", files(**{PATH: tool_text(new), "data/kubernetes.yaml": kube})), [])

    def test_a_claim_change_fails(self):
        text, _ = changed(lambda r: r[0]["tested"].append("1.38"))
        self.assertTrue(check("bookkeeping", files(**{PATH: text})))

    def test_a_window_change_fails(self):
        kube = KUBE.replace('"1.35"', '"1.38"')
        self.assertTrue(check("bookkeeping", files(**{"data/kubernetes.yaml": kube})))

    def test_any_other_file_fails(self):
        for path in ("scripts/verify.py", ".github/workflows/x.yml", "requirements.txt", "README.md"):
            self.assertTrue(check("bookkeeping", files(**{path: "x"})), path)

    def test_a_header_change_fails(self):
        text = tool_text(releases(), HEADER.replace("Demo", "Demo2"))
        self.assertTrue(check("bookkeeping", files(**{PATH: text})))

    def test_a_comment_hidden_in_releases_fails(self):
        text = tool_text(releases()).replace("    verified: 2026-11-01\n", "    verified: 2026-11-01  # note\n", 1)
        self.assertTrue(check("bookkeeping", files(**{PATH: text})))


class ClaimGateTest(unittest.TestCase):
    def test_a_matching_claim_change_passes(self):
        text, items = changed(lambda r: r[0].update(tested=["1.33", "1.34"], verified="2026-12-01"))
        self.assertEqual(check("claim", files(**{PATH: text}), items), [])

    def test_an_added_entry_passes(self):
        text, items = changed(lambda r: r.append(entry("1.4", ["1.37"], verified="2026-12-01")))
        self.assertEqual(check("claim", files(**{PATH: text}), items), [])

    def test_two_tools_are_refused(self):
        text, items = changed(lambda r: r[0]["tested"].append("1.38"))
        other = {"data/tools/other.yaml": tool_text(releases()).replace("name: demo", "name: other")}
        problems = check("claim", {**files(**{PATH: text}), **other}, items, {**files(), **other, "data/tools/other.yaml": "x"})
        self.assertTrue(any("exactly one tool" in p for p in problems))

    def test_a_removal_naming_the_commit_where_the_row_is_gone_passes(self):
        text, items = changed(delist(0))
        self.assertEqual(items[0]["fields"], ["delisted"])
        self.assertEqual(check("claim", files(**{PATH: text}), items), [])

    def test_a_removal_without_that_commit_is_refused(self):
        for missing in (None, "abc1234"):
            text, items = changed(delist(0), removed_commit=missing)
            self.assertTrue(any("showing the removal" in p for p in check("claim", files(**{PATH: text}), items)), missing)

    def test_a_plain_removal_changes_nothing_else(self):
        text, items = changed(lambda r: r[0].update(delisted="2026-12-01", verified="2026-12-01"))
        self.assertTrue(any("beyond delisted" in p for p in check("claim", files(**{PATH: text}), items)))

    def test_a_row_read_from_history_may_take_its_last_listed_values(self):
        last = {"source": "https://github.com/example/demo/blob/" + SHA_B + "/README.md", "source_commit": SHA_B,
                "tested": ["1.32"], "verified": "2026-12-01", "delisted": "2026-11-20"}
        text, items = changed(lambda r: r[0].update(last))
        self.assertEqual(items[0]["fields"], ["tested", "source", "delisted"])
        self.assertEqual(check("claim", files(**{PATH: text}), items), [])

    def test_more_than_two_removals_are_refused(self):
        base = releases(4)
        text, items = changed(delist(0, 1, 2), base=base)
        problems = check("claim", files(**{PATH: text}), items, files(**{PATH: tool_text(base)}))
        self.assertTrue(any("3 entries delisted" in p for p in problems))

    def test_delisting_every_current_entry_is_refused(self):
        base = releases(2)
        text, items = changed(delist(0, 1), base=base)
        problems = check("claim", files(**{PATH: text}), items, files(**{PATH: tool_text(base)}))
        self.assertTrue(any("every entry" in p for p in problems))

    def test_history_never_changes(self):
        base = [*releases(), entry("1.0", ["1.30"], delisted="2026-10-01")]
        for fn in (lambda r: r[3].update(delisted="2026-10-02"), lambda r: r[3].pop("delisted"),
                   lambda r: r[3].update(tested=["1.29"])):
            text, items = changed(fn, base=base)
            problems = check("claim", files(**{PATH: text}), items, files(**{PATH: tool_text(base)}))
            self.assertTrue(any("already delisted" in p for p in problems))

    def test_an_entry_added_already_delisted_is_refused(self):
        text, items = changed(lambda r: r.append(entry("0.9", ["1.29"], delisted="2026-01-01")))
        self.assertTrue(any("added already delisted" in p for p in check("claim", files(**{PATH: text}), items)))

    def test_a_removed_entry_is_refused(self):
        text, items = changed(lambda r: r.pop())
        self.assertTrue(any("removed" in p for p in check("claim", files(**{PATH: text}), items)))

    def test_more_than_ten_entries_are_refused(self):
        text, items = changed(lambda r: r.extend(entry(f"2.{n}", ["1.37"]) for n in range(11)))
        self.assertTrue(any("limit" in p for p in check("claim", files(**{PATH: text}), items)))

    def test_a_diff_that_disagrees_with_its_findings_is_refused(self):
        text, items = changed(lambda r: r[0]["tested"].append("1.38"))
        items[0]["new"]["tested"] = ["1.33"]
        self.assertTrue(any("does not match" in p for p in check("claim", files(**{PATH: text}), items)))
        self.assertTrue(check("claim", files(**{PATH: text}), []))

    def test_protected_paths_are_refused(self):
        text, items = changed(lambda r: r[0]["tested"].append("1.38"))
        for path in (".github/workflows/review.yml", "scripts/verify.py", "schema/tool.schema.json",
                     "docs/maintainers/claude-review.md", ".claude/settings.json", "CLAUDE.md",
                     "requirements.in", "requirements.txt", "zensical.toml"):
            problems = check("claim", files(**{PATH: text, path: "x"}), items)
            self.assertTrue(any("outside data/tools" in p for p in problems), path)

    def test_a_new_official_source_is_refused(self):
        header = HEADER + "official_sources:\n  - https://evil.example\n"
        text = tool_text([{**releases()[0], "source": "https://evil.example/x"}, *releases()[1:]], header)
        items = claim_findings("demo", releases(), [{**releases()[0], "source": "https://evil.example/x"}, *releases()[1:]])
        problems = check("claim", files(**{PATH: text}), items)
        self.assertTrue(any("header" in p for p in problems))
        self.assertTrue(any("not under" in p for p in problems))

    def test_a_short_source_commit_is_refused(self):
        text, items = changed(lambda r: r[0].update(source_commit="abc1234", tested=["1.38"]))
        self.assertTrue(any("source_commit" in p for p in check("claim", files(**{PATH: text}), items)))


    def test_a_recorded_entry_that_gains_a_level_is_refused(self):
        stated = {"min": "1.33", "max": "1.36", "wording": "supported"}
        base = [entry("1.3", ["1.33"], stated=stated), *releases(2)]
        for case, fn, words in (
            ("one", lambda r: r[1].update(unsupported=["1.30"]), "unsupported"),
            ("two", lambda r: r[1].update(unsupported=["1.30"], stated=stated), "stated, unsupported"),
            ("one for another", lambda r: (r[1].pop("tested"), r[1].update(stated=stated)), "stated"),
            ("one in a row read from history", lambda r: r[1].update(stated=stated, delisted="2026-11-20"), "stated"),
        ):
            with self.subTest(case):
                text, items = changed(fn, base=base)
                self.assertEqual([p for p in check("claim", files(**{PATH: text}), items, files(**{PATH: tool_text(base)}))],
                                 [f"{items[0]['version']}: gains a claim level ({words})"])

    def test_a_new_entry_a_change_within_the_levels_or_a_dropped_level_passes(self):
        stated = {"min": "1.33", "max": "1.36", "wording": "supported"}
        base = [entry("1.3", ["1.33"], stated=stated), *releases(2)]
        for case, fn in (
            ("a new entry with several levels", lambda r: r.append(entry("1.4", ["1.36"], stated=stated, unsupported=["1.30"]))),
            ("a patch release that adds a Kubernetes version", lambda r: r[0].update(stated={**stated, "from_patch": {"1.37": "1.3.4"}})),
            ("other versions and wording", lambda r: r[0].update(tested=["1.34", "1.35"], stated={**stated, "max": "1.37", "wording": "expected"})),
            ("a level upstream no longer states", lambda r: r[0].pop("tested")),
            ("one in a row read from history", lambda r: (r[0].pop("stated"), r[0].update(delisted="2026-11-20"))),
        ):
            with self.subTest(case):
                text, items = changed(fn, base=base)
                self.assertEqual(check("claim", files(**{PATH: text}), items, files(**{PATH: tool_text(base)})), [])


class RehearsalTest(unittest.TestCase):
    """The mistake scripts/test_fixture.py plants has to pass gate 4, because only then does the review see it. And it
    has to look like a real change, because otherwise the review is told the answer."""

    STATED = {"min": "1.31", "max": "1.33", "wording": "supported"}
    BOTH = [entry("1.4", ["1.32", "1.33"], stated=STATED), *releases()]
    ONLY_STATED = [{**entry("1.4", []), "stated": STATED}, *releases()]

    def plant(self, kind, items):
        """The findings of a rehearsal, and gate 4's problems with it."""
        with tempfile.TemporaryDirectory() as tmp:
            path, report = Path(tmp) / "demo.yaml", Path(tmp) / "report.json"
            path.write_text(tool_text(items), encoding="utf-8")
            with mock.patch.object(test_fixture, "TOOLS_DIR", Path(tmp)), redirect_stdout(io.StringIO()), \
                    mock.patch.object(test_fixture, "load_window", return_value=["1.37", "1.36", "1.35", "1.34"]), \
                    mock.patch.object(sys, "argv", ["x", "--tool", "demo", "--report-json", str(report), "--kind", kind]):
                test_fixture.main()
            findings = json.loads(report.read_text(encoding="utf-8"))["findings"]
            head = files(**{PATH: path.read_text(encoding="utf-8")})
            return findings, check("claim", head, findings, files(**{PATH: tool_text(items)}))

    def test_every_kind_reaches_the_review_and_reads_like_a_real_change(self):
        for kind, message in {
            "claim": "1.4: changed upstream (tested: recorded ['1.32', '1.33'], upstream ['1.32', '1.33', '1.37.99'])",
            "removal": "1.4: no longer listed upstream; marked delisted, last values kept",
            "drop": "1.4: changed upstream (tested: recorded ['1.32', '1.33'], upstream None)",
        }.items():
            with self.subTest(kind):
                findings, problems = self.plant(kind, self.BOTH)
                self.assertEqual(problems, [])
                self.assertEqual([f["message"] for f in findings], [message])
                self.assertNotIn("fixture", json.dumps(findings))

    def test_a_removal_names_the_commit_that_still_lists_the_row(self):
        elsewhere = [{**r, "source": f"{r['source']}?{r['version']}"} for r in self.BOTH]  # one file per release
        for items in (self.BOTH, elsewhere):
            (item,), problems = self.plant("removal", items)
            self.assertEqual((item["removed_commit"], problems), (items[0]["source_commit"], []))

    def test_a_tool_whose_newest_entry_does_not_fit_is_refused(self):
        for kind, items, reason in (("claim", self.ONLY_STATED, "demo 1.4 has no tested list"),
                                    ("drop", self.ONLY_STATED, "demo 1.4 has no tested list"),
                                    ("drop", releases(), "demo 1.3 has no claim besides its tested list"),
                                    ("removal", releases(1), "demo needs two current entries")):
            with self.subTest(kind=kind, reason=reason):
                stderr = io.StringIO()
                with self.assertRaises(SystemExit), redirect_stderr(stderr):
                    self.plant(kind, items)
                self.assertIn(reason, stderr.getvalue())
        self.assertEqual(self.plant("removal", self.ONLY_STATED)[1], [])


def window_roll(window=("1.38", "1.37", "1.36", "1.35"), commit_sha="c" * 40, text=None):
    """data/kubernetes.yaml after a roll, and its finding, as verify.py writes them."""
    listed = ", ".join(f'"{m}"' for m in window)
    text = text or KUBE.replace('["1.37", "1.36", "1.35", "1.34"]', f"[{listed}]").replace("a" * 40, commit_sha).replace(
        "2026-11-01", "2026-12-17")
    item = {"id": "kubernetes/window", "tool": "kubernetes", "version": "window", "class": "window", "fields": ["window"],
            "old": {"window": ["1.37", "1.36", "1.35", "1.34"], "source_commit": "a" * 40},
            "new": {"window": list(window), "source_commit": commit_sha}}
    return text, [item]


class WindowGateTest(unittest.TestCase):
    def check(self, kube, items, **extra):
        base, head = files(), {**files(), "data/kubernetes.yaml": kube, **extra}
        paths = sorted(p for p in set(base) | set(head) if base.get(p) != head.get(p))
        return check_window(base.get, head.get, paths, items)

    def test_a_roll_by_one_minor_passes(self):
        self.assertEqual(self.check(*window_roll()), [])

    def test_anything_but_the_next_minor_is_refused(self):
        for window in (("1.39", "1.38", "1.37", "1.36"), ("1.36", "1.35", "1.34", "1.33"), ("1.38", "1.36", "1.37", "1.35"),
                       ("1.38", "1.37", "1.36"), ("1.38", "1.37", "1.36", "1.35", "1.34"), ("1.38.0", "1.37", "1.36", "1.35")):
            self.assertTrue(any("rolled forward" in p for p in self.check(*window_roll(window))), window)

    def test_only_the_window_file_may_change(self):
        kube, items = window_roll()
        self.assertTrue(self.check(kube, items, **{PATH: "x"}))
        other = kube.replace("https://kubernetes.io/releases/", "https://example.invalid/")
        self.assertTrue(any("outside window" in p for p in self.check(other, items)))
        self.assertTrue(any("outside window" in p for p in self.check(kube + "# note\n", items)))

    def test_a_short_commit_is_refused(self):
        self.assertTrue(any("full commit" in p for p in self.check(*window_roll(commit_sha="abc1234"))))

    def test_the_finding_must_match_the_diff(self):
        kube, items = window_roll()
        items[0]["new"]["window"] = ["1.38", "1.37", "1.36", "1.34"]
        self.assertTrue(any("does not match" in p for p in self.check(kube, items)))
        self.assertTrue(any("one kubernetes/window finding" in p for p in self.check(kube, [])))
        self.assertTrue(any("one kubernetes/window finding" in p for p in self.check(kube, items * 2)))

    def test_rolled(self):
        self.assertEqual(rolled(["1.37", "1.36", "1.35", "1.34"]), ["1.38", "1.37", "1.36", "1.35"])
        self.assertEqual(rolled(["1.9", "1.8", "1.7", "1.6"]), ["1.10", "1.9", "1.8", "1.7"])
        self.assertIsNone(rolled(["1.37", "1.36", "1.34", "1.33"]))
        self.assertIsNone(rolled(["1.37", "1.36", "1.35"]))  # the window is four minors
        self.assertIsNone(rolled("1.37"))


class GitTest(unittest.TestCase):
    def test_reads_the_diff_from_the_merge_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            base = make_repo(repo, files())
            text, items = changed(lambda r: r[0].update(tested=["1.38"], verified="2026-12-01"))
            from helpers import git
            git(repo, "checkout", "-q", "-b", "automated/claim/demo")
            head = commit(repo, {PATH: text}, "claim")
            git(repo, "checkout", "-q", "main")
            commit(repo, {"README.md": "main moved on"}, "unrelated")  # not part of the pull request's diff
            mb = merge_base(repo, "main", head)
            self.assertEqual(mb, base)
            paths = changed_paths(repo, "main", head)
            self.assertEqual(paths, [PATH])
            self.assertEqual(check_claim(reader(repo, mb), reader(repo, head), paths, items), [])


class RepairTest(unittest.TestCase):
    PATH = "scripts/extractors.py"
    OLD = '@extractor("demo")\ndef demo():\n    return []\n\n\n@extractor("other")\ndef other():\n    return []\n'
    NEW = OLD.replace("    return []", "    return [need(True)]", 1)
    ITEMS = [{"id": "demo/parser", "tool": "demo", "class": "repair"}, {"id": "demo/1.3", "tool": "demo", "class": "repair"}]

    def check(self, new=NEW, paths=(PATH,), items=ITEMS):
        return check_diff.check_repair(lambda p: self.OLD, lambda p: new, list(paths), list(items))

    def test_a_change_to_the_one_parser_passes(self):
        self.assertEqual(self.check(), [])

    def test_anything_else_is_refused(self):
        for case, options in {
            "another file": {"paths": (self.PATH, "data/tools/demo.yaml")},
            "only another file": {"paths": ("scripts/verify.py",)},
            "nothing": {"paths": ()},
            "another parser": {"new": self.OLD.replace("return []", "return [need(True)]")},
            "code that is not allowed": {"new": self.OLD.replace("return []", 'return open("x")', 1)},
            "a deleted file": {"new": None},
            "another tool's findings": {"items": [{**i, "tool": "other"} for i in self.ITEMS]},
            "two tools": {"items": [*self.ITEMS, {"id": "other/1", "tool": "other", "class": "repair"}]},
            "claim findings": {"items": [{**i, "class": "claim"} for i in self.ITEMS]},
            "no parser finding": {"items": self.ITEMS[1:]},
            "no entries": {"items": self.ITEMS[:1]},
            "a finding twice": {"items": [*self.ITEMS, self.ITEMS[1]]},
            "no findings": {"items": []},
        }.items():
            with self.subTest(case):
                self.assertNotEqual(self.check(**options), [])

    def test_each_reviewed_branch_has_its_own_check(self):
        self.assertIs(check_diff.reviewed_check("automated/claim/demo"), check_diff.check_claim)
        self.assertIs(check_diff.reviewed_check("automated/repair/demo"), check_diff.check_repair)
        for branch in ("automated/window", "automated/bookkeeping", "main", "x/automated/repair/demo"):
            self.assertIsNone(check_diff.reviewed_check(branch))


if __name__ == "__main__":
    unittest.main()
