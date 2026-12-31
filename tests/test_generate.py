"""Unit tests for generate.py: the "Upstream last checked" callouts, the tool tables and the JSON downloads."""

import copy
import filecmp
import html
import html.parser
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from common import (  # noqa: E402
    KUBERNETES_FILE,
    ROOT,
    cell,
    from_patch,
    load_window,
    load_yaml,
    md,
    minimum_only,
    newest_tested,
    outside_range,
    tool_files,
    version_cell,
)
from generate import (  # noqa: E402
    CATEGORY_TITLES,
    LEVEL_KEY,
    SITE_URL,
    badge,
    categories,
    cell_data,
    format_cell,
    index_data,
    last_checked,
    legacy_tool,
    level_key,
    marked_date,
    matrix_callout,
    matrix_page,
    matrix_table,
    nav_lines,
    provenance_table,
    publish_schemas,
    site_checked,
    tool_page,
    write_data,
)

WINDOW = ["1.37", "1.36", "1.35", "1.34"]


def tool(name="alpha", dates=("2026-12-01", "2026-12-01"), delisted_verified=None):
    entries = [{"version": f"1.{n}", "tested": ["1.37.1"], "source": "https://github.com/example/demo/blob/main/README.md",
                "source_commit": "a" * 40, "verified": date} for n, date in enumerate(dates, 1)]
    if delisted_verified:
        entries.append({**entries[0], "version": "0.9", "delisted": "2026-01-01", "verified": delisted_verified})
    return {"name": name, "title": name.title(), "category": "networking", "repo": "https://github.com/example/demo",
            "releases": entries}


class LastCheckedTest(unittest.TestCase):
    def test_a_tool_is_as_recent_as_its_latest_full_check(self):
        # a claim change merged on 12-01 dates only the entry it changed; that read checked the others too
        self.assertEqual(last_checked(tool(dates=("2026-12-01", "2026-11-30"))), "2026-12-01")

    def test_delisted_entries_do_not_count_unless_nothing_is_current(self):
        self.assertEqual(last_checked(tool(dates=("2026-11-30",), delisted_verified="2026-12-05")), "2026-11-30")
        gone = tool(dates=("2026-11-30",))
        gone["releases"][0]["delisted"] = "2026-11-30"
        self.assertEqual(last_checked(gone), "2026-11-30")


class ToolPageTest(unittest.TestCase):
    def test_the_page_opens_with_the_date(self):
        page = tool_page(tool(), WINDOW, "2026-12-01")
        self.assertIn(f'!!! info "Upstream last checked on {marked_date("2026-12-01")}"', page)
        self.assertLess(page.index("Upstream last checked"), page.index("Upstream repository"))

    def test_a_merged_claim_change_leaves_no_warning(self):
        page = tool_page(tool(dates=("2026-12-01", "2026-11-30")), WINDOW, "2026-12-01")
        self.assertIn(f'!!! info "Upstream last checked on {marked_date("2026-12-01")}"', page)
        self.assertNotIn("warning", page)

    def test_a_tool_behind_the_rest_of_the_site_gets_a_warning(self):
        page = tool_page(tool(dates=("2026-11-28", "2026-11-28")), WINDOW, "2026-12-01")
        self.assertIn('!!! warning "Upstream last checked on 2026-11-28"', page)
        self.assertIn(f"Most of the site was checked on {marked_date('2026-12-01')}. Since 2026-11-28,", page)
        self.assertIn("changed or could not be read", page)
        self.assertNotIn("waiting for review", page)  # it may have merged already; the page can't know

    def test_the_note_opens_what_upstream_states_after_the_first_table(self):
        note = "The README lists the versions."
        page = tool_page({**tool(), "notes": note}, WINDOW)
        self.assertEqual(page.count(note), 1)
        self.assertLess(page.index("| Alpha version |"), page.index(note))
        self.assertTrue(section(page, "What upstream states").strip().startswith(note))

    def test_the_note_is_still_shown_when_no_version_is_current(self):
        note = "The README lists the versions."
        gone = {**tool(), "notes": note}
        for entry in gone["releases"]:
            entry["delisted"] = "2026-12-01"
        page = tool_page(gone, WINDOW)
        self.assertEqual(page.count(note), 1)
        self.assertLess(page.index(note), page.index("## No longer listed upstream"))

    def test_the_table_has_no_per_row_date(self):
        table = provenance_table(tool()["releases"])
        self.assertNotIn("Verified", table)
        self.assertNotIn("2026-12-01", table)

    def test_a_band_of_one_release_line_is_named_as_that_line(self):
        entry = tool()["releases"][0]
        bands = [{**{k: v for k, v in entry.items() if k != "version"}, "version_range": band}
                 for band in ({"min": "2.4", "max": "2.4"}, {"min": "2.2.0", "max": "2.3.1"}, {"min": "2.5"})]
        table = provenance_table(bands)
        self.assertIn("| 2.4 |", table)
        self.assertNotIn("2.4 to 2.4", table)
        self.assertIn("| 2.2.0 to 2.3.1 |", table)
        self.assertIn("| 2.5 and later |", table)


def patches(*rows):
    """A tool whose entries are patch releases: (version, delisted date or None)."""
    entries = [{"version": v, "stated": {"min": "1.32", "max": "latest", "wording": "supports"},
                "source": "https://github.com/example/demo#specs", "source_commit": "a" * 40, "verified": "2026-12-01",
                **({"delisted": gone} if gone else {})} for v, gone in rows]
    return {"name": "demo", "title": "Demo", "category": "networking", "repo": "https://github.com/example/demo",
            "releases": entries}


def section(page, title):
    """The text of one ## section of a page, or '' if the page has none."""
    if f"## {title}\n" not in page:
        return ""
    return page.split(f"## {title}\n", 1)[1].split("\n## ", 1)[0]


class HistoryTest(unittest.TestCase):
    def test_a_patch_replaced_by_a_newer_patch_of_the_same_minor_is_an_earlier_patch_release(self):
        page = tool_page(patches(("2.9.2", None), ("2.9.1", "2026-12-10"), ("2.9.0", "2026-12-10"), ("2.8.1", None)), WINDOW)
        earlier = section(page, "Earlier patch releases")
        self.assertIn("| 2.9.1 |", earlier)
        self.assertIn("| 2.9.0 |", earlier)
        self.assertIn("Replaced on", earlier)
        self.assertNotIn("No longer listed upstream", page)

    def test_a_minor_dropped_whole_is_no_longer_listed(self):
        page = tool_page(patches(("2.9.2", None), ("2.8.1", "2026-12-10"), ("2.8.0", "2026-12-10")), WINDOW)
        self.assertNotIn("Earlier patch releases", page)
        dropped = section(page, "No longer listed upstream")
        self.assertIn("| 2.8.1 |", dropped)
        self.assertIn("| 2.8.0 |", dropped)

    def test_only_the_last_patch_of_a_dropped_minor_is_no_longer_listed(self):
        page = tool_page(patches(("2.9.2", None), ("2.8.1", "2026-12-10"), ("2.8.0", "2026-11-20")), WINDOW)
        self.assertIn("| 2.8.0 |", section(page, "Earlier patch releases"))
        self.assertNotIn("| 2.8.1 |", section(page, "Earlier patch releases"))
        self.assertIn("| 2.8.1 |", section(page, "No longer listed upstream"))

    def test_a_release_line_replaced_by_the_next_is_no_longer_listed(self):
        lines = patches(("1.20", None), ("1.19", "2026-11-08"))
        self.assertIn("| 1.19 |", section(tool_page(lines, WINDOW), "No longer listed upstream"))
        self.assertNotIn("Earlier patch releases", tool_page(lines, WINDOW))

    def test_an_older_patch_is_not_replaced_by_a_newer_one_already_gone(self):
        # 2.9.1 went first, so 2.9.0, delisted later, was not replaced by it
        page = tool_page(patches(("2.10.0", None), ("2.9.1", "2026-11-20"), ("2.9.0", "2026-12-10")), WINDOW)
        self.assertIn("| 2.9.0 |", section(page, "No longer listed upstream"))
        self.assertNotIn("Earlier patch releases", page)

    def test_no_history_sections_without_delisted_entries(self):
        page = tool_page(patches(("2.9.2", None)), WINDOW)
        self.assertNotIn("Earlier patch releases", page)
        self.assertNotIn("No longer listed upstream", page)


class SiteCheckedTest(unittest.TestCase):
    def test_the_site_date_is_the_one_most_tools_share(self):
        tools = [tool("a", ("2026-11-23",)), tool("b", ("2026-11-23",)), tool("c", ("2026-11-25",)), tool("d", ("2026-11-26",))]
        self.assertEqual(site_checked(tools), "2026-11-23")

    def test_ties_go_to_the_newer_date(self):
        self.assertEqual(site_checked([tool("a", ("2026-11-23",)), tool("b", ("2026-11-24",))]), "2026-11-24")


class MatrixCalloutTest(unittest.TestCase):
    def test_every_tool_on_the_same_date(self):
        callout = matrix_callout([tool("alpha"), tool("beta")])
        self.assertEqual(callout, f'!!! info "Upstream last checked on {marked_date("2026-12-01")}"\n'
                                  "    2 tools. Every current entry was compared with its upstream source on this date.\n")

    def test_a_claim_merged_on_a_day_without_bookkeeping_makes_no_tool_look_behind(self):
        # bookkeeping last merged on 11-30; one tool's claim change merged on 12-01
        tools = [tool("alpha", ("2026-11-30",)), tool("beta", ("2026-11-30",)), tool("gamma", ("2026-12-01", "2026-11-30"))]
        callout = matrix_callout(tools)
        self.assertIn(f"Upstream last checked on {marked_date('2026-11-30')}", callout)
        self.assertIn("on this date or later.", callout)
        self.assertNotIn("except", callout)
        self.assertNotIn("warning", tool_page(tools[0], WINDOW, site_checked(tools)))

    def test_a_tool_behind_is_named_with_its_date(self):
        tools = [tool("alpha"), tool("beta", ("2026-11-20", "2026-11-20")), tool("gamma", ("2026-12-01", "2026-11-20"))]
        callout = matrix_callout(tools)
        self.assertIn("except for [Beta](tools/beta.md) (last checked 2026-11-20): the upstream statement changed", callout)
        self.assertNotIn("Alpha", callout)
        self.assertNotIn("Gamma", callout)  # its newest entry is current

    def test_many_tools_behind_are_counted_not_listed(self):
        tools = [tool(f"t{n}") for n in range(6)] + [tool(f"old{n}", ("2026-11-20",)) for n in range(4)]
        callout = matrix_callout(tools)
        self.assertIn("Every current entry of 6 of them was compared", callout)
        self.assertIn("For the other 4,", callout)
        self.assertNotIn("Old0", callout)
        self.assertEqual(callout.count("\n"), 2)  # still a title and one paragraph


class MarkedDateTest(unittest.TestCase):
    """docs/javascripts/last-checked.js warns about the marked date once it is old, whatever the box says."""

    def marked(self, text):
        return re.findall(r"<time class='k8s-checked' datetime='([^']*)'>\1</time>", text)

    def test_each_page_marks_the_day_the_site_was_checked_once(self):
        tools = [tool("alpha"), tool("beta"), tool("gamma", ("2026-11-20", "2026-11-20"))]
        self.assertEqual(self.marked(matrix_page(tools, WINDOW)), ["2026-12-01"])
        for one in tools:  # gamma is behind: marking its own date would say that the daily check stopped
            self.assertEqual(self.marked(tool_page(one, WINDOW, site_checked(tools))), ["2026-12-01"], one["name"])

    @unittest.skipUnless(importlib.util.find_spec("markdown"), "Markdown is not installed")
    def test_the_mark_survives_in_a_boxs_title(self):
        import markdown
        box = markdown.markdown(matrix_callout([tool("alpha")]), extensions=["admonition"])
        self.assertIn('<div class="admonition info">', box)
        self.assertIn(f'<p class="admonition-title">Upstream last checked on {marked_date("2026-12-01")}</p>', box)


HOSTILE = [
    "Expected <script>alert(1)</script> versions",
    "<img src=x onerror=alert(1)>",
    "see [here](https://evil.example)",
    "Kubernetes | versions",
    "https://evil.example www.evil.example a@evil.example",
    ":smile: **b** _i_ `c` ~~d~~ ==m== ^^u^^ ++ctrl+c++ $x$",
    "&lt;b&gt; a\\|b \\",
]


class WordingCells(html.parser.HTMLParser):
    """The cells of each table row of a rendered page, and the text and tags inside each quoted wording."""

    def __init__(self, page):
        super().__init__()
        self.rows, self.wordings, self.depth = [], [], 0
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        wording = dict(attrs).get("class") == "k8s-wording"
        if tag == "tr":
            self.rows.append(0)
        elif tag == "td":
            self.rows[-1] += 1
        if wording:
            self.wordings.append(["", []])
        elif self.depth:
            self.wordings[-1][1].append(tag)
        if wording or self.depth:
            self.depth += 1

    def handle_endtag(self, tag):
        self.depth = max(0, self.depth - 1)

    def handle_data(self, data):
        if self.depth:
            self.wordings[-1][0] += data


class WordingTest(unittest.TestCase):
    """A stated wording is copied from upstream's page, which anyone upstream can edit, so it shows as plain text."""

    def table(self):
        demo = tool()["releases"][0]
        del demo["tested"]
        return provenance_table([{**demo, "version": f"1.{n}", "stated": {"min": "1.32", "max": "1.37", "wording": wording}}
                                 for n, wording in enumerate(HOSTILE)])

    def test_a_wording_stays_in_its_cell_as_plain_text(self):
        lines = self.table().splitlines()
        self.assertEqual(len(lines), 2 + len(HOSTILE))
        for wording, line in zip(HOSTILE, lines[2:]):
            with self.subTest(wording):
                self.assertEqual(line.count("|"), 4)  # three cells
                shown = re.search(r'<span class="k8s-wording">"(.*)"</span>', line).group(1)
                self.assertNotRegex(shown, r"[<>|]|(?<!\\)\]\(|://|www\.|@")
                self.assertEqual(html.unescape(re.sub(r"\\([\\`*_\[\]])", r"\1", shown)), wording)

    def test_an_ordinary_wording_is_left_as_it_is(self):
        for wording in ("Supported Postgres & K8s versions", "Supported Kubernetes / OpenShift Versions", "tested with 1.37"):
            self.assertEqual(md(wording), html.escape(wording, quote=False))

    @unittest.skipUnless(importlib.util.find_spec("zensical"), "Zensical is not installed")
    def test_a_built_page_shows_them_as_plain_text(self):
        """With the site's own settings, so this also covers what Zensical's default extensions make of a wording."""
        config = (ROOT / "zensical.toml").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            (site / "zensical.toml").write_text(re.sub(r"(?s)# BEGIN generated nav.*# END generated nav", "", config),
                                                encoding="utf-8")
            shutil.copytree(ROOT / "overrides", site / "overrides")
            (site / "docs").mkdir()
            (site / "docs" / "index.md").write_text(f"# Demo\n\n{self.table()}\n", encoding="utf-8")
            subprocess.run([sys.executable, "-m", "zensical", "build"], cwd=site, check=True, capture_output=True)
            page = WordingCells((site / "site" / "index.html").read_text(encoding="utf-8"))
        self.assertEqual(page.wordings, [[f'"{wording}"', []] for wording in HOSTILE])
        self.assertEqual(page.rows[-len(HOSTILE):], [3] * len(HOSTILE))


def validator(name, version=None):
    """The current schema, or with version (for example "v1") the frozen schema of that earlier version."""
    schema = json.loads((ROOT / "schema" / (version or "") / name).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


class JsonDownloadsTest(unittest.TestCase):
    """The data as JSON under docs/data/v2/, and docs/data/v1/ in the previous format, from the repository's real
    data. That changes all the time, so these tests check only what holds for any valid data. One that relied on what
    a tool says today would fail the pull request that updates it."""

    @classmethod
    def setUpClass(cls):
        cls.tools = [load_yaml(path) for path in tool_files()]
        cls.window = load_window()
        cls.tmp = Path(tempfile.mkdtemp())
        cls.out = cls.tmp / "data"
        write_data(cls.tools, cls.window, load_yaml(KUBERNETES_FILE), cls.out)
        cls.index = json.loads((cls.out / "v2" / "index.json").read_text(encoding="utf-8"))
        cls.legacy = json.loads((cls.out / "v1" / "index.json").read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def assertValid(self, schema, path, version=None):
        errors = [e.message for e in validator(schema, version).iter_errors(json.loads(path.read_text(encoding="utf-8")))]
        self.assertEqual(errors, [], path.name)

    def test_every_file_validates_against_its_schema(self):
        for folder, version in (("v2", None), ("v1", "v1")):  # v1 against its frozen schemas
            with self.subTest(folder=folder):
                tool_jsons = sorted((self.out / folder / "tools").glob("*.json"))
                self.assertEqual(len(tool_jsons), len(self.tools))
                for path in tool_jsons:
                    self.assertValid("tool.schema.json", path, version)
                self.assertValid("index.schema.json", self.out / folder / "index.json", version)
                self.assertValid("kubernetes.schema.json", self.out / folder / "kubernetes.json", version)

    def test_each_tool_file_is_its_yaml_one_to_one(self):
        """In v1 without the patch conditions, which its frozen schema doesn't allow."""
        for folder, expected in (("v2", lambda tool: tool), ("v1", legacy_tool)):
            for tool in self.tools:
                path = self.out / folder / "tools" / f"{tool['name']}.json"
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), expected(tool))

    def test_v1_tool_files_leave_out_only_the_patch_conditions(self):
        stated = {"min": "1.33", "max": "1.35", "wording": "x"}
        plain = {**patches(("2.9.2", None)), "releases": [{"version": "3.14", "stated": stated}, {"version": "3.13", "tested": ["1.34"]}]}
        conditions = copy.deepcopy(plain)
        conditions["releases"][0]["stated"]["from_patch"] = {"1.36": "3.14.1"}
        self.assertEqual(legacy_tool(conditions), plain)
        self.assertEqual(legacy_tool(plain), plain)

    def test_v1_is_v2_on_the_newest_three_minors(self):
        newest = self.window[:3]
        self.assertEqual(len(self.window), 4)
        expected = copy.deepcopy(self.index)
        expected["$schema"] = f"{SITE_URL}schema/v1/index.schema.json"
        expected["kubernetes"] = {"window": newest, "data_url": f"{SITE_URL}data/v1/kubernetes.json"}
        for tool in expected["tools"]:
            tool["data_url"] = tool["data_url"].replace("/data/v2/", "/data/v1/")
            for row in tool["matrix"]:
                row["kubernetes"] = {minor: row["kubernetes"][minor] for minor in newest}
                for cells in row["kubernetes"].values():
                    for added in ("minimum", "stated_from_patch", "stated_max", "stated_min", "tested_max"):  # v1 has none
                        cells.pop(added, None)
        self.assertEqual(self.legacy, expected)
        self.assertLessEqual({key for tool in self.legacy["tools"] for row in tool["matrix"]
                              for cells in row["kubernetes"].values() for key in cells}, {"level", "tested"})
        kubernetes = json.loads((self.out / "v2" / "kubernetes.json").read_text(encoding="utf-8"))
        self.assertEqual(json.loads((self.out / "v1" / "kubernetes.json").read_text(encoding="utf-8")),
                         {**kubernetes, "window": newest})

    def test_the_index_lists_every_tool_with_links_that_exist(self):
        self.assertEqual([t["name"] for t in self.index["tools"]], sorted(p.stem for p in tool_files()))
        prefix = f"{SITE_URL}data/"
        for url in [t["data_url"] for t in self.index["tools"]] + [self.index["kubernetes"]["data_url"]]:
            self.assertTrue(url.startswith(prefix), url)
            self.assertTrue((self.out / url.removeprefix(prefix)).is_file(), url)
        for tool in self.index["tools"]:
            self.assertEqual(tool["page_url"], f"{SITE_URL}tools/{tool['name']}/")
        self.assertEqual(self.index["license"], "CC-BY-4.0")
        self.assertEqual(self.index["kubernetes"]["window"], self.window)

    def test_the_matrix_is_the_sites_matrix(self):
        listed = {t["name"]: t["matrix"] for t in self.index["tools"]}
        for tool in self.tools:
            current = {version_cell(r): r for r in tool["releases"] if "delisted" not in r}
            self.assertEqual(sorted(row["label"] for row in listed[tool["name"]]), sorted(current), tool["name"])
            for row in listed[tool["name"]]:
                for minor in self.window:
                    level, detail = cell(current[row["label"]], minor, self.window)
                    expected = {"level": level, "tested": detail.split(", ")} if level == "tested" else {"level": level}
                    if minimum := minimum_only(current[row["label"]], minor, self.window):
                        expected["minimum"] = minimum
                    if tested := newest_tested(current[row["label"]], minor, self.window):
                        expected["tested_max"] = tested
                    if patch := from_patch(current[row["label"]], minor, self.window):
                        expected["stated_from_patch"] = patch
                    expected |= outside_range(current[row["label"]], minor, self.window)
                    self.assertEqual(row["kubernetes"][minor], expected, f"{tool['name']} {row['label']} on {minor}")

    def test_a_band_entry_keeps_its_version_range(self):
        bands = [r for t in self.index["tools"] for r in t["matrix"] if "version_range" in r]
        self.assertTrue(bands)
        self.assertTrue(all("version" not in r for r in bands))

    def test_the_index_reads_its_dates_from_the_data(self):
        self.assertEqual(self.index["last_checked"], site_checked(self.tools))
        self.assertEqual(self.index, index_data(self.tools, self.window))

    def test_two_builds_are_identical(self):
        again = self.tmp / "again"
        write_data(self.tools, self.window, load_yaml(KUBERNETES_FILE), again)
        comparison = filecmp.dircmp(self.out, again)
        files = sorted(p.relative_to(self.out) for p in self.out.rglob("*") if p.is_file())
        match, mismatch, errors = filecmp.cmpfiles(self.out, again, [str(f) for f in files], shallow=False)
        self.assertEqual((mismatch, errors), ([], []))
        self.assertEqual(len(match), len(files))
        self.assertEqual(comparison.left_only + comparison.right_only, [])

    def test_a_rebuild_removes_files_of_tools_that_are_gone(self):
        out = self.tmp / "stale"
        write_data(self.tools, self.window, load_yaml(KUBERNETES_FILE), out)
        write_data(self.tools[1:], self.window, load_yaml(KUBERNETES_FILE), out)
        for folder in ("v2", "v1"):
            self.assertFalse((out / folder / "tools" / f"{self.tools[0]['name']}.json").exists())


class SchemaPublishingTest(unittest.TestCase):
    def test_each_schema_is_published_at_its_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "schema"
            publish_schemas(out)
            for schema in sorted([*(ROOT / "schema").glob("*.schema.json"), *(ROOT / "schema" / "v1").glob("*.json")]):
                schema_id = json.loads(schema.read_text(encoding="utf-8"))["$id"]
                published = Path(tmp) / schema_id.removeprefix(SITE_URL)
                self.assertTrue(published.is_file(), schema_id)
                self.assertEqual(published.read_bytes(), schema.read_bytes())
            self.assertFalse((out / "tool.schema.json").exists())  # the unversioned URL is no longer published

    def test_public_schemas_are_versioned(self):
        # The current schemas are v2; v1's are kept, frozen, while v1 is still published.
        for name in ("tool.schema.json", "index.schema.json", "kubernetes.schema.json"):
            for path, version in ((ROOT / "schema" / name, "v2"), (ROOT / "schema" / "v1" / name, "v1")):
                schema_id = json.loads(path.read_text(encoding="utf-8"))["$id"]
                self.assertEqual(schema_id, f"{SITE_URL}schema/{version}/{name}")

    def test_the_site_url_comes_from_the_site_configuration(self):
        config = tomllib.loads((ROOT / "zensical.toml").read_text(encoding="utf-8"))
        self.assertEqual(SITE_URL, config["project"]["site_url"])
        self.assertTrue(SITE_URL.startswith("https://") and SITE_URL.endswith("/"))


class NavigationTest(unittest.TestCase):
    def setUp(self):
        self.tools = [
            {**tool("zeta"), "category": "networking"},
            {**tool("alpha"), "category": "networking"},
            {**tool("beta"), "category": "cluster-lifecycle"},
            {**tool("gamma"), "category": "backup-storage"},
        ]

    def tool_groups(self):
        nav = tomllib.loads("\n".join(nav_lines(self.tools)))["nav"]
        (tools_section,) = [entry["Tools"] for entry in nav if "Tools" in entry]
        return [(title, [next(iter(page)) for page in pages])
                for group in tools_section for title, pages in group.items()]

    def test_tools_are_grouped_as_on_the_matrix_page(self):
        expected = [(title, [t["title"] for t in group]) for title, group in categories(self.tools)]
        self.assertEqual(self.tool_groups(), expected)
        self.assertEqual(expected, [("Backup, storage and data", ["Gamma"]),
                                    ("Networking and ingress", ["Alpha", "Zeta"]),
                                    ("Cluster lifecycle", ["Beta"])])
        page = matrix_page(self.tools, WINDOW)
        headings = [line.removeprefix("## ") for line in page.splitlines() if line.startswith("## ")]
        self.assertEqual(headings, [title for title, _ in expected])

    def test_the_jump_list_links_each_tool_once_in_matrix_order(self):
        self.tools.append({**tool("delta"), "title": "Delta <&> Co", "category": "security"})
        page = matrix_page(self.tools, WINDOW)
        block = page[page.index('<dl class="k8s-jump">'):page.index("</dl>")]
        self.assertNotIn("\n\n", block)  # a blank line would end the HTML block
        self.assertEqual(re.findall(r"<dt>([^<]+)</dt>", block),
                         [html.escape(title) for title, _ in categories(self.tools)])
        anchors = re.findall(r'<a href="#([^"]+)">', block)
        self.assertEqual(anchors, [t["name"] for _, group in categories(self.tools) for t in group])
        self.assertIn(">Delta &lt;&amp;&gt; Co</a>", block)

    def test_each_tool_page_is_listed_once(self):
        nav = "\n".join(nav_lines(self.tools))
        for t in self.tools:
            self.assertEqual(nav.count(f'"tools/{t["name"]}.md"'), 1, t["name"])

    def test_every_category_in_the_schema_has_a_title(self):
        schema = json.loads((ROOT / "schema" / "tool.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(list(CATEGORY_TITLES), schema["properties"]["category"]["enum"])

    def test_a_category_without_a_title_stops_generation(self):
        with self.assertRaises(SystemExit):
            categories([{**tool("alpha"), "category": "unheard-of"}])


class LevelKeyTest(unittest.TestCase):
    def test_the_matrix_page_has_the_key_before_the_first_table(self):
        page = matrix_page([tool("alpha")], WINDOW)
        start = page.index('<ul class="k8s-key">')
        block = page[start:page.index("</ul>", start)]
        self.assertLess(start, page.index("| Version |"))
        self.assertNotIn("\n", block)  # one line, so Markdown leaves the HTML block as it is
        for label in LEVEL_KEY:
            self.assertEqual(block.count(badge(label)), 1, label)

    def test_a_tool_page_has_the_key_above_its_current_versions_table(self):
        page = tool_page(tool("alpha"), WINDOW)
        key = page.index('<ul class="k8s-key">')
        self.assertLess(page.index("## Current Kubernetes versions"), key)
        self.assertLess(key, page.index("| Alpha version |"))
        self.assertEqual(page.count('<ul class="k8s-key">'), 1)

    def test_a_tool_pages_key_has_the_labels_of_its_table_and_no_others(self):
        """From the real data, whatever it is. The two ends of a range share a style, as they share a line of the key."""
        def styles(text):
            return list(dict.fromkeys(re.findall(r'"k8s-level (k8s-\w+)"', text)))
        in_order, window = styles(level_key()), load_window()
        for one in [tool(), *(load_yaml(path) for path in tool_files())]:
            _, found, rest = tool_page(one, window).partition('<ul class="k8s-key">')
            key, _, rest = rest.partition("</ul>")
            table = rest.strip().split("\n\n")[0] if found else ""
            self.assertEqual(styles(key), [style for style in in_order if style in styles(table)], one["name"])
        self.assertEqual(styles(level_key(badge("below range") + badge("tested"))), ["k8s-tested", "k8s-outside"])

    def test_a_tool_page_without_that_table_has_no_key(self):
        old = tool("alpha")
        for entry in old["releases"]:
            entry["tested"] = ["1.20.1"]  # outside the window, so no version is covered
        page = tool_page(old, WINDOW)
        self.assertIn("No recorded version has an upstream statement covering", page)
        self.assertNotIn('<ul class="k8s-key">', page)

    def test_the_key_has_the_labels_of_how_to_read_and_the_readme_in_their_order(self):
        text = (ROOT / "docs" / "how-to-read.md").read_text(encoding="utf-8")
        table = [line for line in text.splitlines() if line.startswith("| <span")]
        labels = [re.search(r'k8s-level k8s-\w+">([^<]+)</span>', line).group(1) for line in table]
        self.assertEqual(list(LEVEL_KEY), labels)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertEqual(list(LEVEL_KEY), re.findall(r"^\| \*\*([^*]+)\*\* \|", readme, re.M))


UNKNOWN = '<span class="k8s-level k8s-unknown">unknown</span>'


def declarations(label):
    """What docs/stylesheets/extra.css declares for a label of the key, wherever the label is."""
    css = re.sub(r"(?s)/\*.*?\*/", "", (ROOT / "docs" / "stylesheets" / "extra.css").read_text(encoding="utf-8"))
    style = re.search(r'"k8s-level (k8s-\w+)"', badge(label)).group(1)
    return " ".join(body for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
                    if f".{style}" in [selector.strip() for selector in selectors.split(",")])


def filled(label):
    return "background: var(" in declarations(label)


def outside_cell(where, end):
    return f'<span class="k8s-level k8s-outside">{where} range</span> <span class="k8s-detail">({end})</span>'


# The backgrounds behind the tables: Zensical's "modern" variant, as zensical-ui 0.0.47 sets them (a hovered row
# is tinted). requirements-site.txt pins that version: recheck these when an update changes the theme.
THEME_BACKGROUNDS = {
    ":root": {"page": "#ffffff", "hovered row": "#f6f6f6"},
    '[data-md-color-scheme="slate"]': {"page": "#0b0c0f", "hovered row": "#131417"},
}


def contrast(a, b):
    """The WCAG 2 contrast ratio of two #rrggbb colours."""
    def luminance(colour):
        channels = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


class UnknownCellTest(unittest.TestCase):
    """unknown is plain muted text, styled by docs/stylesheets/extra.css alone: the markup is one span with the word."""

    def test_an_unknown_cell_is_the_word_alone(self):
        self.assertEqual(format_cell({"level": "unknown"}, "1.37"), UNKNOWN)

    def test_every_unknown_cell_in_a_row_uses_that_markup(self):
        table = matrix_table("Version", tool(), tool()["releases"][:1], WINDOW)  # tested on 1.37.1 only
        self.assertEqual(table.splitlines()[2],
                         '| 1.1 | <span class="k8s-level k8s-tested">tested</span> <span class="k8s-detail">1.37.1</span>'
                         f" | {UNKNOWN} | {UNKNOWN} | {UNKNOWN} |")

    def test_the_key_and_how_to_read_use_the_same_markup_as_the_tables(self):
        text = (ROOT / "docs" / "how-to-read.md").read_text(encoding="utf-8")
        for label in LEVEL_KEY:
            self.assertIn(f"<li>{badge(label)} ", level_key(), label)
            self.assertIn(f"| {badge(label)} |", text, label)

    def test_the_tables_leave_the_newest_tested_version_to_the_index(self):
        """The row shows it already: it has the tested cell itself."""
        demo = tool()
        demo["releases"] = [{**demo["releases"][0], "tested": ["1.36", "1.35"]}]
        row = f"| 1.1 | {UNKNOWN} | {badge('tested')} | {badge('tested')} | {UNKNOWN} |"
        self.assertIn(row, matrix_page([demo], WINDOW))
        self.assertIn(row, tool_page(demo, WINDOW))
        cells = index_data([demo], WINDOW)["tools"][0]["matrix"][0]["kubernetes"]
        self.assertEqual((cells["1.37"], cells["1.34"]), ({"level": "unknown", "tested_max": "1.36"}, {"level": "unknown"}))

    def test_a_row_unknown_in_every_column_is_still_left_out(self):
        demo = tool()
        demo["releases"][1]["tested"] = ["1.20.1"]  # 1.2 has no claim covering the window
        tables = (matrix_page([demo], WINDOW), tool_page(demo, WINDOW).split("## What upstream states")[0])
        for page in tables:
            self.assertIn("| 1.1 |", page)
            self.assertNotIn("| 1.2 |", page)

    def test_a_plain_claim_is_filled_and_one_with_a_condition_is_only_outlined(self):
        self.assertEqual([label for label in LEVEL_KEY if filled(label)], ["tested", "stated", "unsupported"])
        self.assertEqual([label for label in LEVEL_KEY if "border-color: var(" in declarations(label)],
                         ["stated from", "minimum only"])

    def test_labels_without_a_filled_badge_meet_wcag_aa_contrast_in_both_palettes(self):
        css = (ROOT / "docs" / "stylesheets" / "extra.css").read_text(encoding="utf-8")
        colours = {label: re.search(r"\bcolor: var\((--k8s-[a-z]+-fg)\)", declarations(label)).group(1)
                   for label in LEVEL_KEY if not filled(label)}
        self.assertIn("stated from", colours)
        for selector, backgrounds in THEME_BACKGROUNDS.items():
            block = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css).group(1)
            for name, variable in colours.items():
                colour = re.search(re.escape(variable) + r":\s*(#[0-9a-fA-F]{6})\s*;", block).group(1)
                for where, background in backgrounds.items():
                    with self.subTest(label=name, palette=selector, background=where):
                        self.assertGreaterEqual(contrast(colour, background), 4.5)


TESTED = '<span class="k8s-level k8s-tested">tested</span>'


def detail(text):
    return f'{TESTED} <span class="k8s-detail">{text}</span>'


class TestedCellTest(unittest.TestCase):
    """A tested cell names only the patch versions upstream gave: a bare minor repeats the column's header."""

    def test_a_minor_only_cell_is_the_badge_alone(self):
        self.assertEqual(format_cell({"level": "tested", "tested": ["1.37"]}, "1.37"), TESTED)

    def test_one_patch_is_shown(self):
        self.assertEqual(format_cell({"level": "tested", "tested": ["1.37.1"]}, "1.37"), detail("1.37.1"))

    def test_several_patches_are_all_listed(self):
        self.assertEqual(format_cell({"level": "tested", "tested": ["1.37.1", "1.37.4"]}, "1.37"), detail("1.37.1, 1.37.4"))

    def test_a_cell_mixing_the_minor_and_patches_shows_only_the_patches(self):
        release = {**tool()["releases"][0], "tested": ["1.37", "1.37.1"]}
        data = cell_data(release, "1.37", WINDOW)
        self.assertEqual(data, {"level": "tested", "tested": ["1.37", "1.37.1"]})  # the JSON keeps both
        self.assertEqual(format_cell(data, "1.37"), detail("1.37.1"))

    def test_the_matrix_page_and_the_tool_page_render_tested_cells_alike(self):
        demo = tool()
        demo["releases"] = [{**demo["releases"][0], "tested": ["1.37", "1.36.2"]}]
        row = f"| 1.1 | {TESTED} | {detail('1.36.2')} | {UNKNOWN} |"
        page = tool_page(demo, WINDOW)
        current_table, upstream = page.split("## What upstream states")
        self.assertIn(row, matrix_page([demo], WINDOW))
        self.assertIn(row, current_table)
        self.assertIn("| 1.1 | 1.36.2, 1.37 |", upstream)  # the "Tested on" column keeps every value


class StatedCellTest(unittest.TestCase):
    """A stated cell has a label of its own, "minimum only", if a minimum is all upstream gave."""

    STATED = '<span class="k8s-level k8s-stated">stated</span>'

    def test_a_minimum_has_its_own_label_and_a_plus(self):
        self.assertEqual(format_cell({"level": "stated", "minimum": "1.16"}, "1.37"),
                         '<span class="k8s-level k8s-minimum">minimum only</span> <span class="k8s-detail">1.16+</span>')
        self.assertEqual(format_cell({"level": "stated"}, "1.37"), self.STATED)

    def test_the_pages_and_the_index_show_it_alike(self):
        demo = tool()
        demo["releases"] = [{**{k: v for k, v in demo["releases"][0].items() if k != "tested"},
                             "stated": {"min": "1.35", "max": "latest", "wording": "or later"}}]
        shown, below = format_cell({"level": "stated", "minimum": "1.35"}, "1.37"), outside_cell("below", "from 1.35")
        row = f"| 1.1 | {shown} | {shown} | {self.STATED} | {below} |"  # upstream names 1.35 itself
        self.assertIn(row, matrix_page([demo], WINDOW))
        self.assertIn(row, tool_page(demo, WINDOW))
        cells = index_data([demo], WINDOW)["tools"][0]["matrix"][0]["kubernetes"]
        self.assertEqual(cells, {"1.37": {"level": "stated", "minimum": "1.35"}, "1.36": {"level": "stated", "minimum": "1.35"},
                                 "1.35": {"level": "stated"}, "1.34": {"level": "unknown", "stated_min": "1.35"}})


class OutsideRangeCellTest(unittest.TestCase):
    """A cell beyond the range upstream stated says where that range ends. Its level is still unknown."""

    def demo(self, name="alpha"):
        demo = tool(name)
        demo["releases"] = [{**{k: v for k, v in demo["releases"][0].items() if k != "tested"},
                             "stated": {"min": "1.35", "max": "1.36", "wording": "supported"}}]
        return demo

    def test_the_pages_and_the_index_show_it_alike(self):
        stated = badge("stated")
        row = f"| 1.1 | {outside_cell('above', 'up to 1.36')} | {stated} | {stated} | {outside_cell('below', 'from 1.35')} |"
        self.assertIn(row, matrix_page([self.demo()], WINDOW))
        self.assertIn(row, tool_page(self.demo(), WINDOW))
        cells = index_data([self.demo()], WINDOW)["tools"][0]["matrix"][0]["kubernetes"]
        self.assertEqual(cells, {"1.37": {"level": "unknown", "stated_max": "1.36"}, "1.36": {"level": "stated"},
                                 "1.35": {"level": "stated"}, "1.34": {"level": "unknown", "stated_min": "1.35"}})

    def test_it_is_plain_text_and_never_the_unsupported_badge(self):
        for label in ("above range", "below range"):
            self.assertIn('class="k8s-level k8s-outside"', badge(label))
        css = (ROOT / "docs" / "stylesheets" / "extra.css").read_text(encoding="utf-8")
        rule = re.search(r"\.k8s-unknown,\s*\.k8s-outside \{([^}]*)\}", css).group(1)  # styled as unknown is
        self.assertIn("background: none", rule)
        self.assertIn("var(--k8s-unknown-fg)", rule)

    def test_a_row_beyond_the_range_in_every_column_is_still_left_out(self):
        demo = self.demo()
        demo["releases"].append({**demo["releases"][0], "version": "1.0", "stated": {"min": "1.28", "max": "1.33", "wording": "x"}})
        page = matrix_page([demo], WINDOW)
        self.assertIn("| 1.1 |", page)
        self.assertNotIn("| 1.0 |", page)


class StatedFromPatchTest(unittest.TestCase):
    """A Kubernetes version that upstream states only from a patch release of the entry's version on."""

    def demo(self, **stated):
        demo = tool()
        base = {k: v for k, v in demo["releases"][0].items() if k != "tested"}
        demo["releases"] = [{**base, "version": "3.14", "stated": {
            "min": "1.33", "max": "1.35", "from_patch": {"1.36": "3.14.1"}, "wording": "supported", **stated}}]
        return demo

    def test_the_pages_and_the_index_name_the_patch_release(self):
        shown = '<span class="k8s-level k8s-from">stated from</span> <span class="k8s-detail">patch 3.14.1</span>'
        above = outside_cell("above", "up to 1.36")  # what upstream states ends there, patch release or not
        row = f"| 3.14 | {above} | {shown} | {badge('stated')} | {badge('stated')} |"
        self.assertIn(row, matrix_page([self.demo()], WINDOW))
        page = tool_page(self.demo(), WINDOW)
        self.assertIn(row, page)
        self.assertIn('| 3.14 | 1.33 to 1.35<br>from patch 3.14.1 also 1.36<br><span class="k8s-wording">"supported"</span> |', page)
        cells = index_data([self.demo()], WINDOW)["tools"][0]["matrix"][0]["kubernetes"]
        self.assertEqual(cells, {"1.37": {"level": "unknown", "stated_max": "1.36"},
                                 "1.36": {"level": "unknown", "stated_from_patch": "3.14.1"},
                                 "1.35": {"level": "stated"}, "1.34": {"level": "stated"}})

    def test_a_version_with_nothing_else_in_the_window_is_still_listed(self):
        demo = self.demo(min="1.30", max="1.33", from_patch={"1.34": "3.14.2"})
        self.assertIn("| 3.14 |", matrix_page([demo], WINDOW))
        self.assertNotIn("No recorded version", tool_page(demo, WINDOW))


def rows_on(page):
    """The rows of a page's compatibility tables: ([version, ...], [cell, ...]), with a shared row's versions apart."""
    rows = []
    for line in page.splitlines():
        if line.startswith("| ") and '"k8s-level ' in line:
            first, *cells = line.strip("| ").split(" | ")
            shared = re.fullmatch(r'<span class="k8s-versions">(.*)</span>', first)
            rows.append((shared.group(1).split(", ") if shared else [first], cells))
    return rows


class MergedRowsTest(unittest.TestCase):
    """On the matrix page, neighbouring versions that read the same share a row that names each of them."""

    def rows(self, *entries):
        """The matrix page's rows for a tool with these entries, each a version or a band, and its claims."""
        demo = tool()
        base = {k: v for k, v in demo["releases"][0].items() if k not in ("version", "tested")}
        demo["releases"] = [{**base, **({"version": key} if isinstance(key, str) else {"version_range": key}), **claims}
                            for key, claims in entries]
        return [versions for versions, _ in rows_on(matrix_page([demo], WINDOW))]

    def test_neighbours_that_read_the_same_share_a_row(self):
        old, new = {"tested": ["1.35"]}, {"tested": ["1.36", "1.35"]}
        self.assertEqual(self.rows(("1.9", old), ("1.10", old), ("1.12", new), ("1.11", new), ("1.8", old)),
                         [["1.12", "1.11"], ["1.10", "1.9", "1.8"]])

    def test_any_difference_that_shows_keeps_rows_apart(self):
        self.assertEqual(self.rows(("1.2", {"tested": ["1.37.1"]}), ("1.1", {"tested": ["1.37.0"]})), [["1.2"], ["1.1"]])
        above = [{"stated": {"min": "1.35", "max": end, "wording": "x"}} for end in ("1.36", "1.35")]
        self.assertEqual(self.rows(("1.2", above[0]), ("1.1", above[1])), [["1.2"], ["1.1"]])
        lowest = [{"stated": {"min": low, "max": "latest", "wording": "x"}} for low in ("1.30", "1.28")]
        self.assertEqual(self.rows(("1.2", lowest[0]), ("1.1", lowest[1])), [["1.2"], ["1.1"]])

    def test_a_band_never_shares_a_row(self):
        same = {"unsupported": ["1.37"]}
        self.assertEqual(self.rows(({"min": "0.18"}, same), ("0.17", same), ({"min": "0.10", "max": "0.16"}, same), ({"max": "0.9"}, same)),
                         [["0.18 and later"], ["0.17"], ["0.10 to 0.16"], ["0.9 and earlier"]])

    def test_versions_with_a_recorded_one_left_out_between_them_stay_apart(self):
        same = {"tested": ["1.37"]}
        self.assertEqual(self.rows(("1.3", same), ("1.2", {"tested": ["1.20"]}), ("1.1", same)), [["1.3"], ["1.1"]])

    def test_a_tool_page_keeps_a_row_for_every_version(self):
        page = tool_page(tool(), WINDOW)  # 1.1 and 1.2 read the same
        self.assertEqual([versions for versions, _ in rows_on(page)], [["1.2"], ["1.1"]])
        self.assertEqual([versions for versions, _ in rows_on(matrix_page([tool()], WINDOW))], [["1.2", "1.1"]])

    def test_the_page_says_what_the_json_says_for_every_version(self):
        """From the real data, whatever it is: taking shared rows apart gives each version its own cells, in order."""
        tools, window = [load_yaml(path) for path in tool_files()], load_window()
        listed = {t["name"]: t["matrix"] for t in index_data(tools, window)["tools"]}
        for one in tools:
            expected = [(row["label"], [format_cell(row["kubernetes"][minor], minor) for minor in window])
                        for row in listed[one["name"]]
                        if any(c["level"] != "unknown" or "stated_from_patch" in c for c in row["kubernetes"].values())]
            rows = rows_on(matrix_page([one], window))
            self.assertEqual([(version, cells) for versions, cells in rows for version in versions], expected, one["name"])


class GeneratedFilesTest(unittest.TestCase):
    def test_generated_json_is_not_committed(self):
        if shutil.which("git") is None or not (ROOT / ".git").exists():
            self.skipTest("not a git checkout")
        tracked = subprocess.run(["git", "ls-files", "docs/data", "docs/schema"], cwd=ROOT,
                                 capture_output=True, text=True, check=True).stdout
        self.assertEqual(tracked, "")
        ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("docs/data/", ignored)
        self.assertIn("docs/schema/", ignored)


if __name__ == "__main__":
    unittest.main()
