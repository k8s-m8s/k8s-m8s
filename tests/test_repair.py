"""Unit tests for repair.py, on a made-up tool, so that repairing a real parser never breaks them."""

import io
import json
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import repair  # noqa: E402
from helpers import entry, tool_text  # noqa: E402

SHARED = re.split(r"^# --- backup and storage", (ROOT / "scripts/extractors.py").read_text(encoding="utf-8"), flags=re.M)[0]
PARSER = '''@extractor("demo")
def demo():
    repo, path = "example/demo", "README.md"
    rows = table_rows(read(repo, "HEAD", path))
    need(rows and rows[0] == ["Demo", "Tested"], "table header changed")
    releases = []
    for row in rows[2:]:
        need(len(row) == 2 and re.fullmatch(r"1\\.\\d+", row[0]) and re.fullmatch(r"1\\.\\d+", row[1]), f"unexpected row {row}")
        releases.append({"version": row[0], "tested": [row[1]], "source": f"https://github.com/{repo}/blob/main/{path}",
                         "source_commit": file_commit(repo, "HEAD", path)})
    return releases
'''
GOOD = PARSER.replace('rows[0] == ["Demo", "Tested"]', 'rows[0] in (["Demo", "Tested"], ["Demo", "Tested on"])')


def page(*rows, header="Tested"):
    return "\n".join([f"| Demo | {header} |", "|---|---|", *(f"| {a} | {b} |" for a, b in rows)])


def sha(n):
    return f"{n:a>40}"


ROWS = [("1.3", "1.33"), ("1.2", "1.32"), ("1.1", "1.31")]
NOW, BEFORE, OLDER = page(*ROWS, header="Tested on"), page(*ROWS), page(*ROWS[1:])


class FakePages(repair.Pages):
    """One file, whose versions are given newest first."""

    def __init__(self, *versions):
        super().__init__()
        self.pages = {sha(n): text for n, text in enumerate(versions, 1)}

    def history(self, repo, sha, path):
        return self.histories.setdefault((repo, sha, path), list(self.pages))

    def text(self, repo, commit, path):
        text = self.pages[commit]
        if isinstance(text, Exception):
            raise text
        return text


class DemoTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for folder in ("scripts", "data/tools"):
            (self.root / folder).mkdir(parents=True)
        (self.root / "scripts/extractors.py").write_text(f"{SHARED}\n{PARSER}", encoding="utf-8")
        self.record([entry(a, [b]) for a, b in ROWS])
        for name, value in (("ROOT", self.root), ("TOOLS_DIR", self.root / "data/tools")):
            patch = mock.patch.object(repair, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def record(self, entries):
        (self.root / "data/tools/demo.yaml").write_text(tool_text(entries), encoding="utf-8")


class TryTest(DemoTest):
    def attempt(self, parser=GOOD, pages=(NOW, BEFORE, OLDER), decision="repair", **options):
        proposal = {"decision": decision, "parser": parser, "explanation": "The header was reworded."}
        return repair.try_proposal("demo", proposal, pages=FakePages(*pages), **options)

    def refused(self, reason, *args, **options):
        result, text = self.attempt(*args, **options)
        self.assertEqual((result["status"], text), ("failed", None))
        self.assertIn(reason, " ".join(result["problems"]))

    def test_a_good_repair_passes(self):
        result, text = self.attempt()
        self.assertEqual((result["status"], result["problems"], result["handover"]), ("passed", [], []))
        self.assertEqual({k: result["summary"][k] for k in ("entries", "matching", "recorded", "compared")},
                         {"entries": 3, "matching": 3, "recorded": 3, "compared": 2})
        self.assertEqual([f["id"] for f in result["findings"]], ["demo/parser", "demo/1.3", "demo/1.2", "demo/1.1"])
        self.assertTrue(all(f["source"] and f["source_commit"] == sha(1) for f in result["findings"]))
        self.assertIn("Tested on", text)
        json.dumps(result)

    def test_new_and_changed_entries_are_listed_as_such(self):
        now = page(("1.4", "1.34"), ("1.3", "1.35"), *ROWS[1:], header="Tested on")
        messages = {f["version"]: f["message"] for f in self.attempt(pages=(now, BEFORE))[0]["findings"]}
        self.assertEqual((messages["1.4"], messages["1.3"], messages["1.2"]),
                         ("not recorded yet", "differs from the recorded entry", "matches the recorded entry"))

    def test_a_declined_or_missing_proposal(self):
        self.assertEqual(self.attempt(parser="", decision="decline")[0]["status"], "declined")
        for proposal in (None, {}, {"decision": "repair"}):
            self.assertEqual(repair.try_proposal("demo", proposal, pages=FakePages(NOW, BEFORE))[0]["status"], "failed")

    def test_code_that_is_not_allowed_never_runs(self):
        with mock.patch.object(repair, "load_parsers", side_effect=AssertionError("ran")):
            self.refused("not a name a parser may use", GOOD.replace("releases = []", 'releases = open("x")'))

    def test_a_repair_that_still_stops_is_refused(self):
        self.refused("stopped: table header changed", PARSER)

    def test_a_mistake_in_the_code_is_a_failed_attempt(self):
        self.refused("stopped: IndexError", GOOD.replace("row[1]]", "row[7]]"))

    def test_invalid_entries_are_refused(self):
        self.refused("not in the form", GOOD.replace('"tested": [row[1]], ', '"tested": 5, '))
        self.refused("tested", GOOD.replace('"tested": [row[1]], ', '"tested": ["x"], '))
        self.refused("not under the tool's repo", GOOD.replace("https://github.com/{repo}/blob", "https://github.com/other/blob"))
        self.refused("no entries", GOOD.replace("return releases", "return []"))

    def test_another_repository_is_refused(self):
        other = GOOD.replace('read(repo, "HEAD", path)', 'read("evil/demo", "HEAD", path)')
        self.refused("it reads evil/demo", other)

    def test_other_versions_must_read_the_same(self):
        self.refused("differently from the current parser", GOOD.replace("[row[1]]", '[row[1] if rows[0][1] == "Tested on" else "1.30"]'))
        self.refused("which the current parser can", GOOD.replace('in (["Demo", "Tested"], ["Demo", "Tested on"])', '== ["Demo", "Tested on"]'))

    def test_a_network_failure_is_not_taken_for_an_unreadable_page(self):
        self.refused("to compare: OSError", pages=(NOW, BEFORE, OSError("reset")))

    def test_there_must_be_a_version_to_compare_with(self):
        self.refused("nothing to compare with", pages=(NOW,))

    def test_versions_must_come_from_the_page(self):
        self.refused("these entries don't follow: 1.3", GOOD.replace("[row[1]]", '["1.33" if row[0] == "1.3" else row[1]]'))
        # stopping on a version it didn't expect is not reading it
        self.refused("raised by 60, it stops", GOOD.replace("    releases = []", '    need(rows[2][1] == "1.33" or rows[0][1] == "Tested", "x")\n    releases = []'))

    def test_a_version_written_into_the_code_goes_to_a_maintainer(self):
        self.assertEqual(self.attempt(GOOD.replace("table header changed", "no table up to 1.33"))[0]["handover"],
                         ["it writes versions into the code: 1.33"])
        self.assertEqual(repair.written_versions('x = ["v0.84.0", 1.5, r"1\\.\\d+", 3, "a.b", """1.30-1.33"""]'),
                         {"0.84.0", "1.5", "1.30", "1.33"})

    def test_a_row_that_is_left_out_may_have_the_lowest_version(self):
        parsers = repair.load_parsers(f"{SHARED}\n" + GOOD.replace(
            "    releases = []", '    need(contiguous([row[1] for row in rows[:1:-1]]), "a gap")\n    releases = []').replace(
            "return releases", "return releases[:-1]"))
        pages = FakePages(NOW)
        entries = pages.run(parsers, "demo").entries
        self.assertEqual([e["version"] for e in entries], ["1.3", "1.2"])
        self.assertIsNone(repair.versions_problem(pages, parsers, "demo", 0, entries))

    def test_raising_versions_keeps_the_page_in_order(self):
        text = "v1.9 | 1.31-1.33 | 1.33.4, v1.36.1+ | 11.31 | 0.1.31 | 1.130 | 1.310"
        raised = repair.moved(text, 31, repair.SHIFT)
        self.assertEqual(raised, "v1.9 | 1.91-1.93 | 1.93.4, v1.96.1+ | 11.31 | 0.1.31 | 1.130 | 1.310")
        self.assertEqual(repair.moved(raised, 31, -repair.SHIFT), text)

    def test_tool_versions_that_look_like_kubernetes_versions(self):
        rows = [("1.34", "1.33"), ("1.33", "1.32"), ("1.2", "1.31")]  # the first two are raised with the rest
        self.record([entry(a, [b]) for a, b in rows])
        tagged = GOOD.replace("        releases.append", '        if not has_tag(repo, f"v{row[0]}.0"):\n            continue\n        releases.append')
        asked = set()
        with mock.patch.object(repair.extractors, "_cache", {}), \
                mock.patch.object(repair, "load_parsers", side_effect=lambda text, real=repair.load_parsers: self.tags(real(text), asked)):
            result, _ = self.attempt(tagged, pages=(page(*rows, header="Tested on"), page(*rows)))
        self.assertEqual((result["status"], result["problems"]), ("passed", []))
        self.assertEqual(asked, {"v1.34.0", "v1.33.0", "v1.2.0"})  # never the raised ones, which no release has

    @staticmethod
    def tags(parsers, asked):
        parsers.real_has_tag = lambda repo, tag: asked.add(tag) or True
        return parsers

    def test_recorded_entries_it_does_not_return_are_named(self):
        self.assertIn("it returns every recorded entry", self.attempt()[0]["findings"][0]["message"])
        result, _ = self.attempt(pages=(page(*ROWS[:2], header="Tested on"), BEFORE))
        self.assertIn("does not return: 1.1", result["findings"][0]["message"])
        self.assertEqual((result["summary"]["gone"], result["handover"]), (["1.1"], []))

    def test_a_page_that_can_be_read_needs_no_repair(self):
        self.refused("reads the page now", pages=(BEFORE, OLDER))

    def test_changes_that_need_judgement_go_to_a_maintainer(self):
        self.record([{**entry("1.3", []), "stated": {"min": "1.33", "max": "1.33", "wording": "supported"}},
                     *(entry(a, [b]) for a, b in ROWS[1:])])
        self.assertEqual(self.attempt()[0]["handover"], ["1.3: the claim level changes"])
        # a level that is only lost too, unlike in a claim change: the repaired parser may be what lost it
        self.record([{**entry("1.3", ["1.33"]), "stated": {"min": "1.33", "max": "1.33", "wording": "supported"}},
                     *(entry(a, [b]) for a, b in ROWS[1:])])
        self.assertEqual(self.attempt()[0]["handover"], ["1.3: the claim level changes"])
        self.record([{**entry("1.3", ["1.33"]), "source": "https://github.com/example/demo/blob/main/OLD.md"}])
        self.assertIn("1.3: the source changes to", self.attempt()[0]["handover"][0])
        self.record([entry(a, [b]) for a, b in [*ROWS, ("0.9", "1.29"), ("0.8", "1.28"), ("0.7", "1.27")]])
        self.assertEqual(self.attempt()[0]["handover"], ["3 recorded entries are no longer found"])

    def test_a_fixture_goes_back_to_a_page_the_parser_cannot_read(self):
        pages = (BEFORE, OLDER, page(*ROWS[1:], header="Tested on"))
        result, _ = self.attempt(pages=pages, fixture=True)
        self.assertEqual((result["status"], result["summary"]["commit"], result["summary"]["compared"]), ("passed", sha(3), 2))


    def test_a_planted_mistake_drops_the_last_entry_and_reaches_the_review(self):
        result, text = self.attempt(fixture=True, plant=True)
        self.assertEqual((result["status"], [f["version"] for f in result["findings"]]), ("passed", ["parser", "1.3", "1.2"]))
        self.assertIn("return (releases)[:-1]", text)
        spread = repair.drop_last_entry('@extractor("demo")\ndef demo():\n    return [\n        "é✓"\n        for r in x\n    ]\n', "demo")
        self.assertIn('return ([\n        "é✓"\n        for r in x\n    ])[:-1]\n', spread)

    def test_the_same_mistake_is_caught_by_the_other_versions_otherwise(self):
        self.refused("differently from the current parser", repair.drop_last_entry(GOOD, "demo"))


class SharedCacheTest(unittest.TestCase):
    def test_the_current_and_the_repaired_parsers_share_responses_but_not_objects(self):
        with mock.patch.object(repair.extractors, "_cache", {}):
            current, repaired = repair.load_parsers(SHARED), repair.load_parsers(SHARED)
            current._fetch = mock.Mock(return_value='[{"name": "v1.0"}]')
            repaired._fetch = mock.Mock(side_effect=AssertionError("requested again"))
            current.paged("repos/o/r/branches")[0].clear()
            self.assertEqual(repaired.paged("repos/o/r/branches"), [{"name": "v1.0"}])


class ContextTest(DemoTest):
    def test_writes_the_page_its_readable_version_and_the_diff(self):
        out = self.root / "out"
        with mock.patch.object(repair, "last_attempt", return_value="it stopped"):
            self.assertTrue(repair.write_context("demo", out, pages=FakePages(NOW, BEFORE)))
        problem = json.loads((out / "context/problem.json").read_text())
        self.assertEqual((problem["tool"], problem["error"], len(problem["files"])), ("demo", "table header changed", 1))
        item = problem["files"][0]
        self.assertEqual((out / item["file"]).read_text(), NOW)
        self.assertEqual((out / item["readable_file"]).read_text(), BEFORE)
        self.assertIn("+| Demo | Tested on |", (out / item["diff"]).read_text())
        self.assertEqual((out / "context/previous-attempt.md").read_text(), "it stopped")

    def test_nothing_to_do_when_the_page_reads(self):
        with redirect_stderr(io.StringIO()):
            self.assertFalse(repair.write_context("demo", self.root / "out", pages=FakePages(BEFORE)))
            self.assertFalse(repair.write_context("demo", self.root / "out", pages=FakePages(OSError("reset"))))


class SelectTest(unittest.TestCase):
    def choose(self, issues, open_pulls=(), **env):
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "k8s-m8s/k8s-m8s", "AUTOMATION_LOGIN": "bot"}), \
                mock.patch.object(repair.ghapi, "paged", return_value=issues), \
                mock.patch.object(repair, "open_pull", side_effect=lambda branch: branch in open_pulls):
            return repair.select(env)

    def issue(self, tool, updated, login="bot"):
        return {"title": f"{tool}: statement changed shape", "updated_at": updated, "user": {"login": login}}

    def test_the_longest_waiting_tool_without_a_pull_request(self):
        issues = [self.issue("velero", "2026-12-03"), self.issue("rook", "2026-12-02"), self.issue("helm", "2026-12-01")]
        self.assertEqual(self.choose(issues), "helm")
        self.assertEqual(self.choose(issues, open_pulls=["automated/repair/helm"]), "rook")
        self.assertEqual(self.choose([]), "")

    def test_only_issues_opened_by_automation_for_known_tools(self):
        self.assertEqual(self.choose([self.issue("velero", "2026-12-03", login="someone"), self.issue("$(x)", "2026-12-01")]), "")

    def test_a_tool_can_be_named(self):
        self.assertEqual(self.choose([], INPUT_TOOL="rook"), "rook")
        with self.assertRaises(SystemExit):
            self.choose([], INPUT_TOOL="nothing")


if __name__ == "__main__":
    unittest.main()
