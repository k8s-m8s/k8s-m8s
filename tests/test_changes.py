"""Unit tests for changes.py: the "Recent changes" page and its Atom feed, read from throwaway git repositories."""

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import changes  # noqa: E402
import generate  # noqa: E402
from common import dump_releases, ordered  # noqa: E402

ATOM = "{http://www.w3.org/2005/Atom}"
SOURCE = "https://github.com/example/demo/blob/main/README.md"
RFC3339_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def entry(version, verified="2026-11-01", commit="a" * 40, **claims):
    return {"version": version, **claims, "source": SOURCE, "source_commit": commit, "verified": verified}


def stated(low, high, wording="supported"):
    return {"min": low, "max": high, "wording": wording}


def header(name):
    return (f"name: {name}\ntitle: {name.title()}\ncategory: networking\nrepo: https://github.com/example/{name}\n"
            "upstream_license: Apache-2.0\n")


def tool_text(name, releases):
    return header(name) + "releases:\n" + dump_releases(ordered(releases))


def kubernetes(window=("1.37", "1.36", "1.35"), verified="2026-11-01"):
    return (f"window: {json.dumps(list(window))}\n"
            f"source: https://kubernetes.io/releases/\nsource_commit: {'c' * 40}\nverified: {verified}\n")


def day(n, time="12:00:00+00:00"):
    return f"2026-11-{n:02d}T{time}"


class Repo:
    """A throwaway repository whose commits have fixed dates."""

    def __init__(self, path, clone_of=None):
        self.path = path
        if clone_of:
            subprocess.run(["git", "clone", "-q", str(clone_of), str(path)], check=True, capture_output=True)
        else:
            path.mkdir(parents=True, exist_ok=True)
            self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "commit.gpgsign", "false")

    def git(self, *args, date=None):
        env = {**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date} if date else None
        return subprocess.run(["git", "-C", str(self.path), *args], check=True, capture_output=True, text=True,
                              env=env).stdout.strip()

    def commit(self, message, date, files=None, remove=()):
        for name, text in (files or {}).items():
            target = self.path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        for name in remove:
            self.git("rm", "-q", name)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message, date=date)
        return self.git("rev-parse", "HEAD")


ALPHA = [
    entry("2.9.0", stated=stated("1.32", "latest")),
    entry("2.8.1", tested=["1.34", "1.35"]),
    entry("2.7.0", stated=stated("1.30", "1.34")),
]
BETA = [
    entry("1.1", tested=["1.36", "1.37.1"]),
    entry("1.0", tested=["1.35"]),
    {"version_range": {"min": "0.10", "max": "0.12"}, "stated": stated("1.28", "1.33", "expected"),
     "source": SOURCE, "source_commit": "a" * 40, "verified": "2026-11-01"},
]
GAMMA = [entry("3.0", tested=["1.37"])]


def build_history(path):
    """One commit for each kind of change, and some that change nothing. Returns {name: sha}."""
    repo = Repo(path)
    sha = {}
    alpha, beta = [dict(r) for r in ALPHA], [dict(r) for r in BETA]
    sha["start"] = repo.commit("Initial release", day(1), {
        "data/kubernetes.yaml": kubernetes(), "data/tools/alpha.yaml": tool_text("alpha", alpha),
        "README.md": "demo\n"})
    for release in alpha:  # what the daily bookkeeping does
        release.update(verified="2026-11-02", source_commit="b" * 40)
    sha["bookkeeping"] = repo.commit("Bookkeeping: verified 2026-11-02 (#2)", day(2), {
        "data/kubernetes.yaml": kubernetes(verified="2026-11-02"), "data/tools/alpha.yaml": tool_text("alpha", alpha)})
    reformatted = yaml.safe_load(header("alpha"))
    reformatted["releases"] = list(reversed(alpha))
    sha["formatting"] = repo.commit("Reformat alpha (#3)", day(3), {
        "data/tools/alpha.yaml": "# the same data, laid out differently\n"
                                 + yaml.safe_dump(reformatted, default_flow_style=True, sort_keys=True)})
    sha["added"] = repo.commit("Add Beta and Gamma (#4)", day(4), {
        "data/tools/beta.yaml": tool_text("beta", beta), "data/tools/gamma.yaml": tool_text("gamma", GAMMA)})
    alpha.insert(0, entry("2.9.1", "2026-11-05", stated=stated("1.32", "latest")))
    alpha[1]["delisted"] = alpha[3]["delisted"] = "2026-11-05"  # 2.9.0 (replaced by 2.9.1) and 2.7.0 (dropped)
    sha["listing"] = repo.commit("alpha: upstream claim change (3 entries) (#5)", day(5), {
        "data/tools/alpha.yaml": tool_text("alpha", alpha)})
    alpha[0]["stated"] = stated("1.33", "latest", "supported versions")
    alpha[2].update(tested=["1.35", "1.36"], unsupported=["1.30"])
    sha["claims"] = repo.commit("alpha: upstream claim change (2 entries) (#6)", day(6), {
        "data/tools/alpha.yaml": tool_text("alpha", alpha)})
    beta += [entry("0.9", delisted="2026-01-01"), entry("0.8", delisted="2025-12-01")]
    sha["recovered"] = repo.commit("beta: recover earlier releases (#7)", day(7), {
        "data/tools/beta.yaml": tool_text("beta", beta)})
    beta[1]["version"] = "1.0.0"
    sha["renamed"] = repo.commit("beta: name 1.0 by its patch release (#8)", day(8), {
        "data/tools/beta.yaml": tool_text("beta", beta)})
    del alpha[3]["delisted"]
    sha["relisted"] = repo.commit("alpha: upstream claim change (1 entry) (#9)", day(9), {
        "data/tools/alpha.yaml": tool_text("alpha", alpha)})
    sha["window"] = repo.commit("Kubernetes window: 1.38, 1.37, 1.36 (#10)", day(10, "23:30:00-02:00"), {
        "data/kubernetes.yaml": kubernetes(("1.38", "1.37", "1.36"), "2026-11-10")})
    sha["removed"] = repo.commit("Remove Gamma (#11)", day(12), remove=["data/tools/gamma.yaml"])
    sha["docs"] = repo.commit("Docs only", day(13), {"README.md": "demo, changed\n"})
    repo.git("switch", "-q", "-c", "side")
    beta.insert(0, entry("1.2", tested=["1.37"]))
    sha["side"] = repo.commit("beta: add 1.2", day(14), {"data/tools/beta.yaml": tool_text("beta", beta)})
    repo.git("switch", "-q", "main")
    repo.git("merge", "-q", "--no-ff", "side", "-m", "Merge side (#12)", date=day(15))
    sha["merge"] = repo.git("rev-parse", "HEAD")
    return repo, sha


class HistoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.repo, cls.sha = build_history(cls.tmp / "repo")
        cls.tools = {"alpha", "beta"}  # gamma has no page now
        cls.newest, cls.start, cls.items = changes.collect(cls.repo.path, cls.tools)
        cls.by_commit = {}
        for item in cls.items:
            cls.by_commit.setdefault(item.sha, []).append(item)
        cls.available, cls.page, cls.feed = changes.build(cls.repo.path, cls.tools)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def only(self, name):
        (item,) = self.by_commit[self.sha[name]]
        return item

    def test_the_first_commit_names_what_it_published(self):
        item = self.only("start")
        self.assertEqual((item.key, item.title, item.page), ("start", "k8s-m8s", "index.md"))
        self.assertEqual(item.sentences, ["Published with 1 tool: Alpha.", "The matrix covers Kubernetes 1.37, 1.36 and 1.35."])

    def test_bookkeeping_and_formatting_list_nothing(self):
        for name in ("bookkeeping", "formatting", "docs"):
            self.assertNotIn(self.sha[name], self.by_commit, name)

    def test_added_tools_are_one_item_each_in_title_order(self):
        items = self.by_commit[self.sha["added"]]
        self.assertEqual([i.title for i in items], ["Beta", "Gamma"])
        self.assertEqual(items[0].sentences, ["Added to k8s-m8s with 3 recorded versions."])
        self.assertEqual(items[1].sentences, ["Added to k8s-m8s with 1 recorded version."])
        self.assertEqual(items[0].short, ["added to k8s-m8s"])

    def test_a_new_version_a_replaced_patch_and_a_dropped_line(self):
        item = self.only("listing")
        self.assertEqual(item.sentences, [
            '2.9.1 added: stated 1.32 to latest ("supported").',
            "2.9.0 replaced by 2.9.1 (now under Earlier patch releases).",
            "2.7.0 no longer listed upstream; its last values stay on the tool page.",
        ])
        self.assertEqual(item.short, ["2.9.1 added", "2.9.0 replaced", "2.7.0 no longer listed"])

    def test_changed_claims_say_what_was_added_and_removed(self):
        self.assertEqual(self.only("claims").sentences, [
            '2.9.1: stated range 1.32 to latest → 1.33 to latest; stated wording "supported" → "supported versions".',
            "2.8.1: tested on 1.36 added; tested on 1.34 removed; unsupported on 1.30 added.",
        ])

    def test_rows_recovered_from_upstream_history_are_not_new_releases(self):
        item = self.only("recovered")
        self.assertEqual(item.sentences, ["2 earlier releases recovered from upstream's history: 0.8 and 0.9."])

    def test_a_renamed_entry_is_removed_and_added_without_guessing(self):
        self.assertEqual(self.only("renamed").sentences, [
            "1.0.0 added: tested on 1.35.",
            "1.0 removed from the data; the linked change says why.",
        ])

    def test_a_row_listed_again(self):
        self.assertEqual(self.only("relisted").sentences, ["2.7.0 listed upstream again."])

    def test_a_window_change(self):
        item = self.only("window")
        self.assertEqual((item.key, item.title, item.page), ("kubernetes", "Compatibility matrix", "matrix.md"))
        self.assertEqual(item.sentences, ["Kubernetes 1.38 added.", "Kubernetes 1.35 removed; its data stays on each tool's page."])
        self.assertEqual(item.updated, "2026-11-11T01:30:00Z")  # in UTC

    def test_a_removed_tool_links_to_no_page(self):
        item = self.only("removed")
        self.assertEqual((item.title, item.page, item.sentences), ("Gamma", None, ["Removed from k8s-m8s."]))
        self.assertIn("- **Gamma**: Removed from k8s-m8s.", self.page)
        entries = ET.fromstring(self.feed).findall(f"{ATOM}entry")
        (node,) = [e for e in entries if e.findtext(f"{ATOM}id").endswith(f"{self.sha['removed']}/gamma")]
        self.assertEqual(node.find(f"{ATOM}link[@rel='alternate']").get("href"), f"{changes.SITE_URL}changes/")

    def test_a_merge_is_one_change_and_its_branch_commits_none(self):
        self.assertEqual(self.only("merge").sentences, ["1.2 added: tested on 1.37."])
        self.assertNotIn(self.sha["side"], self.by_commit)

    def test_items_are_newest_first_with_their_links(self):
        self.assertEqual(self.items[0].sha, self.sha["merge"])
        self.assertEqual(self.items[-1].sha, self.sha["start"])
        item = self.only("claims")
        self.assertEqual(item.pull_request, "6")
        self.assertEqual(item.pull_request_url, f"{changes.REPO_URL}/pull/6")
        self.assertIsNone(self.only("start").pull_request)
        self.assertIn(f"([#6]({changes.REPO_URL}/pull/6), commit [{item.sha[:7]}]({changes.REPO_URL}/commit/{item.sha}))",
                      self.page)

    def test_the_page_groups_items_by_day_newest_first(self):
        days = re.findall(r"^## (\S+)$", self.page, re.M)
        self.assertEqual(days, sorted(days, reverse=True))
        self.assertEqual(len(days), len(set(days)))
        self.assertEqual(days[0], "2026-11-15")
        self.assertIn("- **[Alpha](tools/alpha.md)**: 2.9.1 added", self.page)

    def test_only_the_site_levels_are_used(self):
        for text in (self.page, self.feed):
            self.assertIsNone(re.search(r"\bcompatible\b|works with", text, re.I))

    def test_the_feed_is_atom(self):
        root = ET.fromstring(self.feed)
        self.assertEqual(root.tag, f"{ATOM}feed")
        for tag in ("id", "title", "updated", "author"):
            self.assertIsNotNone(root.find(f"{ATOM}{tag}"), tag)
        self.assertIsNotNone(root.find(f"{ATOM}author/{ATOM}name"))
        self.assertIsNotNone(root.find(f"{ATOM}link[@rel='self']"))
        entries = root.findall(f"{ATOM}entry")
        self.assertEqual(len(entries), len(self.items))
        ids = [e.findtext(f"{ATOM}id") for e in entries]
        self.assertEqual(len(ids), len(set(ids)))
        for entry_node in entries:
            self.assertTrue(entry_node.findtext(f"{ATOM}id").startswith("tag:docs.k8s-m8s.io,2026:"))
            self.assertTrue(entry_node.findtext(f"{ATOM}title"))
            self.assertRegex(entry_node.findtext(f"{ATOM}updated"), RFC3339_UTC)
            self.assertEqual(len(entry_node.findall(f"{ATOM}link[@rel='alternate']")), 1)
            self.assertEqual(entry_node.find(f"{ATOM}summary").get("type"), "text")
        self.assertEqual(root.findtext(f"{ATOM}updated"), entries[0].findtext(f"{ATOM}updated"))
        first = entries[0]
        self.assertEqual(first.findtext(f"{ATOM}id"), f"tag:docs.k8s-m8s.io,2026:{self.sha['merge']}/beta")
        self.assertEqual(first.findtext(f"{ATOM}title"), "Beta: 1.2 added")
        self.assertEqual(first.find(f"{ATOM}link[@rel='alternate']").get("href"), f"{changes.SITE_URL}tools/beta/")

    def test_two_builds_are_identical(self):
        self.assertEqual(changes.build(self.repo.path, self.tools), (self.available, self.page, self.feed))

    def test_a_new_commit_keeps_every_earlier_item_and_id(self):
        clone = Repo(self.tmp / "later", clone_of=self.repo.path)
        clone.commit("gamma again (#13)", day(16), {"data/tools/gamma.yaml": tool_text("gamma", GAMMA)})
        _, _, later = changes.collect(clone.path, self.tools | {"gamma"})
        self.assertEqual(later[0].title, "Gamma")
        self.assertEqual([(i.id, i.sentences) for i in later[1:]], [(i.id, i.sentences) for i in self.items])


class WindowChangeTest(unittest.TestCase):
    def test_a_wider_window_only_adds(self):
        short, sentences = changes.window_changes({"window": ["1.38", "1.37", "1.36"]},
                                                  {"window": ["1.38", "1.37", "1.36", "1.35"]})
        self.assertEqual((short, sentences), (["Kubernetes 1.35 added"], ["Kubernetes 1.35 added."]))


class ManyAddedTest(unittest.TestCase):
    """Versions one commit adds are named one by one up to ADDED_MAX, and counted in one sentence above it."""

    KEPT = entry("1.0", stated=stated("1.30", "1.34"))

    def added(self, count):
        return [entry(f"1.{n}", tested=["1.37"]) for n in range(count, 0, -1)]

    def test_few_are_named_with_their_claims(self):
        count = changes.ADDED_MAX
        short, sentences = changes.tool_changes({"releases": [self.KEPT]}, {"releases": [*self.added(count), self.KEPT]})
        self.assertEqual(short, [f"1.{n} added" for n in range(count, 0, -1)])
        self.assertEqual(sentences, [f"1.{n} added: tested on 1.37." for n in range(count, 0, -1)])

    def test_many_are_counted_and_other_changes_still_listed(self):
        count = changes.ADDED_MAX + 1
        before = [entry("0.9", tested=["1.35"]), entry("0.8", tested=["1.34"]), entry("0.7", tested=["1.33"])]
        after = [*self.added(count), entry("0.9", tested=["1.35", "1.36"]),
                 entry("0.8", tested=["1.34"], delisted="2026-11-02"), entry("0.6", delisted="2026-01-01")]
        short, sentences = changes.tool_changes({"releases": before}, {"releases": after})
        self.assertEqual(short, [f"{count} versions added", "0.9 claims changed", "0.8 no longer listed",
                                 "earlier release 0.6 recovered", "0.7 removed from the data"])
        self.assertEqual(sentences, [
            f"{count} versions added, 1.1 to 1.{count}; the tool page lists what upstream states for each.",
            "0.9: tested on 1.36 added.",
            "0.8 no longer listed upstream; its last values stay on the tool page.",
            "Earlier release 0.6 recovered from upstream's history.",
            "0.7 removed from the data; the linked change says why.",
        ])

    def test_versions_sort_as_versions_and_bands_by_their_ends(self):
        self.assertEqual(changes.span([entry("1.9"), entry("1.10"), entry("1.2")]), "1.2 to 1.10")
        first, last = {"version_range": {"min": "0.10", "max": "0.12"}}, {"version_range": {"min": "2.0", "max": "2.3"}}
        self.assertEqual(changes.span([last, entry("1.0"), first]), "0.10 to 2.3")
        first, last = {"version_range": {"max": "0.12"}}, {"version_range": {"min": "2.0"}}
        self.assertEqual(changes.span([last, entry("1.0"), first]), "0.12 and earlier to 2.0 and later")

    def test_the_page_and_the_feed_show_the_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repo(Path(tmp) / "repo")
            repo.commit("Initial release", day(1), {"data/kubernetes.yaml": kubernetes(),
                                                    "data/tools/alpha.yaml": tool_text("alpha", [self.KEPT])})
            sha = repo.commit("alpha: read every release line (#2)", day(2), {
                "data/tools/alpha.yaml": tool_text("alpha", [*self.added(33), self.KEPT])})
            _, page, feed = changes.build(repo.path, {"alpha"})
        sentence = "33 versions added, 1.1 to 1.33; the tool page lists what upstream states for each."
        self.assertIn(f"- **[Alpha](tools/alpha.md)**: {sentence} ([#2]", page)
        first = ET.fromstring(feed).find(f"{ATOM}entry")
        self.assertEqual(first.findtext(f"{ATOM}id"), f"{changes.TAG}{sha}/alpha")
        self.assertEqual(first.findtext(f"{ATOM}updated"), "2026-11-02T12:00:00Z")
        self.assertEqual(first.findtext(f"{ATOM}title"), "Alpha: 33 versions added")
        self.assertEqual(first.findtext(f"{ATOM}summary"), sentence)


class LimitTest(unittest.TestCase):
    """The page keeps the days and items it is meant to; the feed the newest items, however old."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        repo = Repo(cls.tmp / "repo")
        releases = [entry("1.0", tested=["1.35"])]
        repo.commit("Initial release", day(1), {"data/kubernetes.yaml": kubernetes(),
                                                "data/tools/alpha.yaml": tool_text("alpha", releases)})
        for n in range(2, 11):
            releases.insert(0, entry(f"1.{n}", tested=["1.37"]))
            repo.commit(f"alpha 1.{n} (#{n})", day(n), {"data/tools/alpha.yaml": tool_text("alpha", releases)})
        cls.path = repo.path

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def headings(self, page):
        return re.findall(r"^## (\S+)$", page, re.M)

    def test_the_page_keeps_its_days_counted_back_from_the_newest_commit(self):
        _, page, feed = changes.build(self.path, {"alpha"}, page_days=3, page_max=200, feed_max=5)
        self.assertEqual(self.headings(page), ["2026-11-10", "2026-11-09", "2026-11-08"])
        self.assertEqual(len(ET.fromstring(feed).findall(f"{ATOM}entry")), 5)  # older than the page's days

    def test_the_page_keeps_at_most_its_number_of_items(self):
        _, page, feed = changes.build(self.path, {"alpha"}, page_days=90, page_max=4, feed_max=2)
        self.assertEqual(self.headings(page), ["2026-11-10", "2026-11-09", "2026-11-08", "2026-11-07"])
        self.assertEqual(len(ET.fromstring(feed).findall(f"{ATOM}entry")), 2)

    def test_reading_stops_once_the_page_and_feed_are_full(self):
        _, _, items = changes.collect(self.path, {"alpha"}, page_days=2, page_max=200, feed_max=3)
        self.assertEqual([i.day for i in items], ["2026-11-10", "2026-11-09", "2026-11-08"])


class NoHistoryTest(unittest.TestCase):
    """validate.yml checks out one commit: the page says the history is missing, and the feed is empty but valid."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        repo = Repo(cls.tmp / "repo")
        repo.commit("Initial release", day(1), {"data/kubernetes.yaml": kubernetes(),
                                                "data/tools/alpha.yaml": tool_text("alpha", ALPHA)})
        repo.commit("alpha: add 3.0 (#2)", day(2), {"data/tools/alpha.yaml": tool_text("alpha", [entry("3.0"), *ALPHA])})
        cls.shallow = cls.tmp / "shallow"
        subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo.path}", str(cls.shallow)], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def check_empty(self, path, updated):
        available, page, feed = changes.build(path, {"alpha"})
        self.assertFalse(available)
        self.assertIn("This build was made without the repository's history, so it lists no changes.", page)
        self.assertNotIn("## ", page)
        root = ET.fromstring(feed)
        self.assertEqual(root.findall(f"{ATOM}entry"), [])
        self.assertEqual(root.findtext(f"{ATOM}updated"), updated)

    def test_a_shallow_clone(self):
        self.check_empty(self.shallow, "2026-11-02T12:00:00Z")

    def test_no_git_repository(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        self.check_empty(plain, changes.EPOCH)

    def test_generate_warns_and_require_history_makes_it_an_error(self):
        docs = self.tmp / "docs"
        docs.mkdir()
        for require, level in ((False, "warning"), (True, "error")):
            stderr = io.StringIO()
            with mock.patch.object(generate, "ROOT", self.shallow), mock.patch.object(generate, "DOCS", docs), \
                    contextlib.redirect_stderr(stderr):
                self.assertFalse(generate.write_changes([{"name": "alpha"}], require))
            self.assertTrue(stderr.getvalue().startswith(f"{level}: no git history of data/"))
            self.assertTrue((docs / "changes.md").read_text(encoding="utf-8").startswith("---\ndescription: "))
            ET.fromstring((docs / "feed.xml").read_text(encoding="utf-8"))


class WordsTest(unittest.TestCase):
    def test_claims_in_words(self):
        conditions = {"stated": {**stated("1.33", "1.36"), "from_patch": {"1.38": "1.14.6", "1.37": "1.14.1"}}}
        self.assertEqual(changes.claims(conditions),
                         'stated 1.33 to 1.36, from patch 1.14.1 also 1.37, from patch 1.14.6 also 1.38 ("supported")')
        self.assertEqual(changes.claim_changes({"stated": stated("1.33", "1.36")}, conditions),
                         ["stated on 1.37 from patch 1.14.1 and 1.38 from patch 1.14.6 added"])
        covered = {"stated": {**stated("1.33", "1.37"), "from_patch": {"1.38": "1.14.7"}}}  # one joins the range, one moves
        self.assertEqual(changes.claim_changes(conditions, covered),
                         ["stated range 1.33 to 1.36 → 1.33 to 1.37", "stated on 1.38 from patch 1.14.7 added",
                          "stated on 1.37 from patch 1.14.1 and 1.38 from patch 1.14.6 removed"])

        release = {"tested": ["1.37", "1.36.1"], "stated": {"max": "1.37", "wording": "expected"},
                   "unsupported": ["1.29", {"min": "1.20", "max": "1.25"}]}
        self.assertEqual(changes.claims(release),
                         'tested on 1.36.1 and 1.37; stated up to 1.37 ("expected"); unsupported on 1.29 and 1.20 to 1.25')

    def test_a_patch_replaced_by_one_already_gone_names_no_version(self):
        releases = [entry("2.9.2", delisted="2026-11-03"), entry("2.9.1", delisted="2026-11-02")]
        self.assertEqual(changes.tool_changes({"releases": [releases[0], entry("2.9.1")]}, {"releases": releases})[1],
                         ["2.9.1 replaced by a newer patch release (now under Earlier patch releases)."])

    def test_data_text_shows_as_it_is_in_markdown(self):
        self.assertEqual(changes.md("a *b* [c] <d> e_f"), r"a \*b\* \[c\] &lt;d&gt; e\_f")
        self.assertEqual(changes.md("a|b https://c.example www.d.example e@f :g:"),
                         "a&#124;b https&#58;//c.example www&#46;d.example e&#64;f &#58;g:")
        plain = '1.20 added: tested on 1.35, 1.36.2; stated 1.18 to latest ("Expected") → up to 1.30.'
        self.assertEqual(changes.md(plain), plain)


if __name__ == "__main__":
    unittest.main()
