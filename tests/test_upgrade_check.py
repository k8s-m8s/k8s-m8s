"""The upgrade check page: docs/upgrade-check.md, docs/javascripts/upgrade-check.js, and what it reads from index.json.

The script's behaviour is tested in tests/js/upgrade_check.test.js (node --test). These tests check its source:
every level it shows must come straight from index.json, so it may filter on levels but never work one out.
"""

import copy
import json
import re
import sys
import tomllib
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from common import ROOT, load_window, load_yaml, tool_files  # noqa: E402
from generate import (  # noqa: E402
    CATEGORY_TITLES,
    LEVEL_KEY,
    current,
    index_data,
    level_key,
    matrix_page,
    nav_lines,
    source_cell,
    source_link,
    tool_page,
)

SCRIPT = ROOT / "docs" / "javascripts" / "upgrade-check.js"
PAGE = ROOT / "docs" / "upgrade-check.md"
FIXTURE = ROOT / "tests" / "fixtures" / "upgrade-check" / "index.json"
LEVELS = list(LEVEL_KEY)
WINDOW = ["1.37", "1.36", "1.35", "1.34"]


def scan(source):
    """The script with comments removed and each string literal replaced by "", and its string literals, each
    with the code before it. The script uses no template literals, so quotes and comments are all there is."""
    code, strings, i = [], [], 0
    while i < len(source):
        if source.startswith("//", i):
            end = source.find("\n", i)
            i = len(source) if end < 0 else end
            continue
        if source.startswith("/*", i):
            i = source.index("*/", i) + 2
            continue
        char = source[i]
        if char == "`":
            raise AssertionError("upgrade-check.js uses a template literal, which scan() can't read")
        if char in "\"'":
            end = i + 1
            while source[end] != char:
                end += 2 if source[end] == "\\" else 1
            strings.append(("".join(code), source[i + 1:end]))
            code.append('""')
            i = end + 1
            continue
        code.append(char)
        i += 1
    return "".join(code), strings


def schema_validator():
    schema = json.loads((ROOT / "schema" / "index.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


class NoLevelLogicTest(unittest.TestCase):
    """Every level the page shows is read from a cell in index.json. The script may filter on a level it read,
    but it has nothing to work one out with: no level values of its own, and no way to compare versions."""

    @classmethod
    def setUpClass(cls):
        cls.source = SCRIPT.read_text(encoding="utf-8")
        cls.code, cls.strings = scan(cls.source)

    def test_a_level_name_is_only_compared_with_a_level_read_from_the_index(self):
        for before, text in self.strings:
            if text not in LEVELS:
                continue
            with self.subTest(level=text, before=before[-60:]):
                compared = re.search(r"\.level\s*[!=]==\s*$", before)
                in_order = re.search(r"const LEVELS = \[[^\]]*$", before)
                self.assertTrue(compared or in_order)

    def test_the_only_level_order_is_the_keys(self):
        match = re.search(r"const LEVELS = (\[[^\]]*\]);", self.source)
        self.assertEqual(json.loads(match.group(1)), LEVELS)
        self.assertEqual(self.source.count("const LEVELS"), 1)

    def test_no_level_name_is_used_as_a_name_in_the_code(self):
        # Only index.json's own `tested` field (the versions a tested cell names) is read by that name.
        for match in re.finditer(r"\b(tested|stated|unsupported|unknown)\b", self.code):
            with self.subTest(at=self.code[max(0, match.start() - 40):match.end() + 10]):
                self.assertEqual(match.group(), "tested")
                self.assertEqual(self.code[match.start() - 1], ".")

    def test_nothing_to_compare_versions_with(self):
        for forbidden in ('split("."', "split('.'", "parseInt", "parseFloat", "Number(", "numeric", "localeCompare",
                          "version_range", ".version", "Math."):
            self.assertNotIn(forbidden, self.code, forbidden)
        self.assertNotIn("latest", [text for _, text in self.strings])

    def test_it_reads_index_json_and_nothing_else(self):
        self.assertEqual(self.code.count("fetch("), 1)
        self.assertIn("../data/v2/index.json", [text for _, text in self.strings])
        for forbidden in ("XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon", "import(", "importScripts"):
            self.assertNotIn(forbidden, self.code, forbidden)
        self.assertFalse([text for _, text in self.strings if "://" in text])

    def test_text_goes_in_as_text(self):
        for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "Function("):
            self.assertNotIn(forbidden, self.code, forbidden)

    def test_the_unknown_note_is_the_sentence_from_how_to_read(self):
        text = (ROOT / "docs" / "how-to-read.md").read_text(encoding="utf-8")
        sentence = re.search(r"^- \*\*unknown\*\*( does not mean incompatible\..*)$", text, re.M).group(1)
        self.assertIn(sentence, [t for _, t in self.strings])
        # shown for an unknown cell only, after the cell's own level in bold
        before = self.source[:self.source.index(json.dumps(sentence))]
        self.assertRegex(before, r'\.level === "unknown" \? el\("p", \{ class: "k8s-upgrade-note" \}, \[\s*'
                                 r'el\("strong", \{ text: result\.cell\.level \}\),\s*$')


class PageTest(unittest.TestCase):
    def setUp(self):
        self.page = PAGE.read_text(encoding="utf-8")

    def test_the_page_has_the_sites_level_key(self):
        self.assertIn(level_key().strip(), self.page)
        self.assertIn("[How to read this](how-to-read.md)", self.page)

    def test_without_javascript_it_says_so_and_links_the_matrix(self):
        noscript = re.search(r"<noscript>(.*?)</noscript>", self.page, re.S).group(1)
        self.assertIn("needs JavaScript", noscript)
        self.assertIn('<a href="../matrix/">compatibility matrix</a>', noscript)
        self.assertIn('<div id="k8s-upgrade" class="k8s-upgrade"></div>', self.page)

    def test_the_site_loads_the_script_and_its_styles(self):
        config = tomllib.loads((ROOT / "zensical.toml").read_text(encoding="utf-8"))["project"]
        self.assertIn("javascripts/upgrade-check.js", config["extra_javascript"])
        self.assertIn("stylesheets/upgrade-check.css", config["extra_css"])
        for path in ("javascripts/upgrade-check.js", "stylesheets/upgrade-check.css"):
            self.assertTrue((ROOT / "docs" / path).is_file(), path)

    def test_the_navigation_lists_it_after_the_matrix(self):
        lines = nav_lines([])
        matrix = lines.index('  { "Compatibility matrix" = "matrix.md" },')
        self.assertEqual(lines[matrix + 1], '  { "Upgrade check" = "upgrade-check.md" },')

    def test_the_home_page_and_the_matrix_page_link_it(self):
        self.assertIn("[Upgrade check](upgrade-check.md)", (ROOT / "docs" / "index.md").read_text(encoding="utf-8"))
        demo = {"name": "alpha", "title": "Alpha", "category": "networking", "repo": "https://github.com/example/demo",
                "releases": [{"version": "1.1", "tested": ["1.37.1"], "verified": "2026-12-01",
                              "source": "https://github.com/example/demo/blob/main/README.md"}]}
        self.assertEqual(matrix_page([demo], WINDOW).count("[Upgrade check](upgrade-check.md)"), 1)


class IndexAdditionsTest(unittest.TestCase):
    """The fields the page needs, added to index.json within a format version: optional in the schema."""

    @classmethod
    def setUpClass(cls):
        cls.tools = [load_yaml(path) for path in tool_files()]
        cls.window = load_window()
        cls.index = index_data(cls.tools, cls.window)

    def test_categories_are_the_sites_in_its_order(self):
        self.assertEqual(self.index["categories"], [{"name": n, "title": t} for n, t in CATEGORY_TITLES.items()])

    def test_each_rows_source_url_is_the_link_on_its_tool_page(self):
        for tool in self.tools:
            rows = next(t for t in self.index["tools"] if t["name"] == tool["name"])["matrix"]
            page = tool_page(tool, self.window)
            for release, row in zip(current(tool["releases"]), rows, strict=True):
                with self.subTest(tool=tool["name"], row=row["label"]):
                    self.assertEqual(row["source_url"], source_link(release))
                    self.assertIn(f"]({row['source_url']})", source_cell(release))
                    self.assertIn(f"]({row['source_url']})", page)

    def test_a_source_link_points_at_the_recorded_commit(self):
        commit = "c" * 40
        cases = {
            "https://github.com/a/b/blob/main/docs/x.md#y": f"https://github.com/a/b/blob/{commit}/docs/x.md#y",
            "https://github.com/a/b#compat": f"https://github.com/a/b/blob/{commit}/README.md#compat",
            "https://example.org/docs/compat/": "https://example.org/docs/compat/",
        }
        for source, expected in cases.items():
            self.assertEqual(source_link({"source": source, "source_commit": commit}), expected)
            self.assertEqual(source_cell({"source": source, "source_commit": commit}), f"[upstream at ccccccc]({expected})")
        self.assertEqual(source_link({"source": "https://github.com/a/b#c"}), "https://github.com/a/b#c")

    def test_the_page_can_key_versions_by_their_labels(self):
        # The query string is ?t=<tool>:<label>,<tool>:<label>, so a label must be unique in its tool and free of
        # the separators.
        for tool in self.index["tools"]:
            labels = [row["label"] for row in tool["matrix"]]
            self.assertEqual(len(labels), len(set(labels)), tool["name"])
            for label in labels:
                self.assertNotRegex(label, r"[:,]", tool["name"])

    def test_the_new_fields_are_optional(self):
        schema = json.loads((ROOT / "schema" / "index.schema.json").read_text(encoding="utf-8"))
        self.assertNotIn("categories", schema["required"])
        self.assertNotIn("source_url", schema["$defs"]["row"]["required"])
        without = copy.deepcopy(self.index)
        del without["categories"]
        for tool in without["tools"]:
            for row in tool["matrix"]:
                del row["source_url"]
                for cell in row["kubernetes"].values():
                    cell.pop("minimum", None)
        self.assertEqual(list(schema_validator().iter_errors(without)), [])

    def test_only_a_stated_cell_may_have_a_minimum(self):
        defs = json.loads((ROOT / "schema" / "index.schema.json").read_text(encoding="utf-8"))["$defs"]
        cells = Draft202012Validator({"$ref": "#/$defs/cell", "$defs": defs})
        for cell, valid in (({"level": "stated", "minimum": "1.18"}, True), ({"level": "stated"}, True),
                            ({"level": "stated", "minimum": "1.18+"}, False), ({"level": "unknown", "minimum": "1.18"}, False),
                            ({"level": "tested", "tested": ["1.37"], "minimum": "1.18"}, False)):
            with self.subTest(cell):
                self.assertEqual(cells.is_valid(cell), valid)

    def test_the_js_tests_fixture_follows_the_schema(self):
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual([e.message for e in schema_validator().iter_errors(fixture)], [])
        self.assertEqual(fixture["kubernetes"]["window"], WINDOW)


if __name__ == "__main__":
    unittest.main()
