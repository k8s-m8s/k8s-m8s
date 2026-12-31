"""The "Recent changes" page and its Atom feed, from the git history of data/.

generate.py calls build(). It reads the commits that changed data/ along the first-parent history of HEAD,
newest first, and compares each changed tool file and data/kubernetes.yaml before and after the commit as data,
not as text. Only claims (tested, stated, unsupported), delistings, whole tools and the Kubernetes window count
as changes. `verified`, `source_commit`, `source`, notes, order and formatting do not, so the daily bookkeeping
commits list nothing.

Each item is what one commit changed for one tool (or for the window), dated by the commit: when the change was
published here, not when upstream made it. A delisted patch release that a newer patch release replaced is named
as such, as on the tool pages (CONTRIBUTING.md rule 8). An entry whose key changed (a renamed version, a split
band) shows as removed and added: why is for the pull request to say, not for this script to guess. A commit that
adds many versions of one tool gets one sentence for them, not one each.

Nothing depends on the build date, so a rebuild at the same commit writes identical files. Without the history
(a shallow clone, or no git), the page says so and the feed has no entries.
"""

import re
import subprocess
import tomllib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

from common import (
    ROOT,
    format_range,
    format_stated,
    is_patch,
    md,
    minor_of,
    parse_yaml,
    patch_conditions,
    release_key,
    release_label,
    replaced,
    version_cell,
    version_key,
)

PAGE_DAYS = 90  # the page lists the changes of this many days, up to the newest commit to data/
PAGE_MAX = 200  # and at most this many items
FEED_MAX = 50  # the feed has the newest this many items, however old
ADDED_MAX = 5  # versions one commit adds to a tool are named one by one up to this many, and counted above it

_PROJECT = tomllib.loads((ROOT / "zensical.toml").read_text(encoding="utf-8"))["project"]
SITE_URL, REPO_URL = _PROJECT["site_url"], _PROJECT["repo_url"]
ATOM = "http://www.w3.org/2005/Atom"
# Item ids are tag URIs (RFC 4151): the site's domain, a year it held it, and a path that never changes.
TAG = f"tag:{urlsplit(SITE_URL).hostname},2026:"
EPOCH = "1970-01-01T00:00:00Z"
KUBERNETES = "data/kubernetes.yaml"
TOOL_PATH = re.compile(r"data/tools/([^/]+)\.yaml")
PULL_REQUEST = re.compile(r"\(#(\d+)\)$")  # a squash merge's subject ends with its pull request's number

LOG = [
    "-c", "log.showSignature=false", "-c", "core.quotePath=false",
    "log", "--first-parent", "--diff-merges=first-parent", "--root", "--raw", "--no-renames", "--no-abbrev",
    "--no-color", "--format=%x1e%H%x1f%cI%x1f%P%x1f%s", "HEAD", "--", "data/",
]


@dataclass
class Commit:
    sha: str
    updated: str  # committer date, UTC, RFC 3339
    root: bool
    subject: str
    files: list = field(default_factory=list)  # (status, old blob, new blob, path) under data/


@dataclass
class Item:
    """What one commit changed for one tool, for the Kubernetes window, or the data of the first commit."""

    sha: str
    updated: str  # the commit's committer date, UTC, RFC 3339 (2026-12-11T15:48:37Z)
    subject: str
    key: str  # the tool's name; "kubernetes" for the window; "start" for the first commit
    title: str  # a tool's title, "Compatibility matrix" or "k8s-m8s"
    page: str | None  # the docs page it links to (tools/<name>.md, matrix.md, index.md); None if it has none now
    short: list  # a few words per change, for the feed entry's title
    sentences: list  # one sentence per change, for the page and the feed entry's summary

    @property
    def id(self):
        return f"{TAG}{self.sha}/{self.key}"

    @property
    def day(self):
        return self.updated[:10]

    @property
    def pull_request(self):
        match = PULL_REQUEST.search(self.subject)
        return match.group(1) if match else None

    @property
    def commit_url(self):
        return f"{REPO_URL}/commit/{self.sha}"

    @property
    def pull_request_url(self):
        return f"{REPO_URL}/pull/{self.pull_request}" if self.pull_request else None


# Words


def and_list(items):
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def names(releases):
    """Entries named as the pages name them, oldest first."""
    return and_list(version_cell(r) for r in sorted(releases, key=release_key))


def span(releases):
    """The oldest and newest version the entries name: "0.21 to 1.16". A band counts from its first to its last."""
    def end(release, side):
        return release.get("version_range", {}).get(side) or version_cell(release)

    return f"{end(min(releases, key=release_key), 'min')} to {end(max(releases, key=release_key), 'max')}"


def unsupported_items(release):
    return [i if isinstance(i, str) else format_range(i) for i in release.get("unsupported", [])]


def stated_text(stated):
    return f'{", ".join(format_stated(stated))} ("{stated["wording"]}")'


def claims(release):
    """An entry's claims in words, in the levels the site uses."""
    parts = []
    if release.get("tested"):
        parts.append("tested on " + and_list(sorted(release["tested"], key=version_key)))
    if release.get("stated"):
        parts.append("stated " + stated_text(release["stated"]))
    if release.get("unsupported"):
        parts.append("unsupported on " + and_list(unsupported_items(release)))
    return "; ".join(parts) or "no claim recorded"


def claim_changes(old, new):
    """What changed in one entry's claims, in words. Empty when only bookkeeping or formatting changed."""
    out = []

    def listed(words, before, after):
        added, removed = [v for v in after if v not in before], [v for v in before if v not in after]
        if added:
            out.append(f"{words} {and_list(added)} added")
        if removed:
            out.append(f"{words} {and_list(removed)} removed")

    listed("tested on", sorted(old.get("tested", []), key=version_key), sorted(new.get("tested", []), key=version_key))
    was, now = old.get("stated"), new.get("stated")
    if was and now:
        if (was.get("min"), was["max"]) != (now.get("min"), now["max"]):
            out.append(f"stated range {format_range(was)} → {format_range(now)}")
        listed("stated on", *([f"{minor} from patch {patch}" for minor, patch in patch_conditions(side)] for side in (was, now)))
        if was["wording"] != now["wording"]:
            out.append(f'stated wording "{was["wording"]}" → "{now["wording"]}"')
    elif now:
        out.append(f"stated {stated_text(now)} added")
    elif was:
        out.append(f"stated {format_range(was)} removed")
    listed("unsupported on", unsupported_items(old), unsupported_items(new))
    return out


def replacement(release, releases):
    """The newest patch release of a replaced patch release's minor that upstream still lists, if any."""
    minor, key = minor_of(release["version"]), version_key(release["version"])
    newer = [r["version"] for r in releases if is_patch(r) and "delisted" not in r
             and minor_of(r["version"]) == minor and version_key(r["version"]) > key]
    return max(newer, key=version_key) if newer else None


def tool_changes(before, after):
    """(short phrases, sentences) for what changed between two versions of one tool's data."""
    old = {release_label(r): r for r in before.get("releases") or []}
    new = {release_label(r): r for r in after.get("releases") or []}
    releases = list(new.values())
    short, sentences = [], []

    def add(phrase, sentence):
        short.append(phrase)
        sentences.append(sentence)

    def newest_first(labels, side):
        return sorted((side[label] for label in labels), key=release_key, reverse=True)

    added, kept = newest_first(new.keys() - old.keys(), new), newest_first(new.keys() & old.keys(), new)
    listed = [r for r in added if "delisted" not in r]
    if len(listed) > ADDED_MAX:
        add(f"{len(listed)} versions added",
            f"{len(listed)} versions added, {span(listed)}; the tool page lists what upstream states for each.")
    else:
        for release in listed:
            add(f"{version_cell(release)} added", f"{version_cell(release)} added: {claims(release)}.")
    for release in kept:
        changed = claim_changes(old[release_label(release)], release)
        if changed:
            add(f"{version_cell(release)} claims changed", f"{version_cell(release)}: {'; '.join(changed)}.")

    gone = [r for r in kept if "delisted" in r and "delisted" not in old[release_label(r)]]
    by_newer = {}
    for release in (r for r in gone if replaced(r, releases)):
        by_newer.setdefault(replacement(release, releases), []).append(release)
    for newer, group in sorted(by_newer.items(), key=lambda item: item[0] or ""):
        add(f"{names(group)} replaced",
            f"{names(group)} replaced by {newer or 'a newer patch release'} (now under Earlier patch releases).")
    dropped = [r for r in gone if not replaced(r, releases)]
    if dropped:
        their = "its" if len(dropped) == 1 else "their"
        add(f"{names(dropped)} no longer listed",
            f"{names(dropped)} no longer listed upstream; {their} last values stay on the tool page.")

    back = [r for r in kept if "delisted" not in r and "delisted" in old[release_label(r)]]
    if back:
        add(f"{names(back)} listed again", f"{names(back)} listed upstream again.")
    recovered = [r for r in added if "delisted" in r]
    if len(recovered) == 1:
        add(f"earlier release {names(recovered)} recovered",
            f"Earlier release {names(recovered)} recovered from upstream's history.")
    elif recovered:
        add(f"{len(recovered)} earlier releases recovered",
            f"{len(recovered)} earlier releases recovered from upstream's history: {names(recovered)}.")
    removed = newest_first(old.keys() - new.keys(), old)
    if removed:
        add(f"{names(removed)} removed from the data",
            f"{names(removed)} removed from the data; the linked change says why.")
    return short, sentences


def window_changes(before, after):
    """(short phrases, sentences) for a change to the Kubernetes versions in the matrix."""
    was, now = before.get("window") or [], after.get("window") or []
    added, removed = [m for m in now if m not in was], [m for m in was if m not in now]
    short, sentences = [], []
    if added:
        short.append(f"Kubernetes {and_list(added)} added")
        sentences.append(f"Kubernetes {and_list(added)} added.")
    if removed:
        its = "its" if len(removed) == 1 else "their"
        short.append(f"Kubernetes {and_list(removed)} removed")
        sentences.append(f"Kubernetes {and_list(removed)} removed; {its} data stays on each tool's page.")
    return short, sentences


# Git


def utc(stamp):
    return datetime.fromisoformat(stamp).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def history_available(repo):
    """True in a complete clone. A shallow one lacks the parents that the comparisons need."""
    try:
        result = subprocess.run(["git", "-C", str(repo), "rev-parse", "--is-shallow-repository"],
                                capture_output=True, text=True)
    except OSError:
        return False
    return result.returncode == 0 and result.stdout.strip() == "false"


def head_updated(repo):
    """HEAD's committer date: the feed's date when it has no entries."""
    try:
        result = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%cI", "HEAD"],
                                capture_output=True, text=True)
    except OSError:
        return EPOCH
    return utc(result.stdout.strip()) if result.returncode == 0 and result.stdout.strip() else EPOCH


def commits(repo):
    """The commits that changed data/, newest first, from one `git log` read as the caller goes."""
    proc = subprocess.Popen(["git", "-C", str(repo), *LOG], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8")
    finished = False
    try:
        commit = None
        for line in proc.stdout:
            line = line.rstrip("\n")
            if line.startswith("\x1e"):
                if commit:
                    yield commit
                sha, updated, parents, subject = line[1:].split("\x1f", 3)
                commit = Commit(sha, utc(updated), not parents, subject)
            elif line.startswith(":") and commit:
                meta, path = line.split("\t", 1)
                _, _, old, new, status = meta.split()
                commit.files.append((status[0], old, new, path))
        if commit:
            yield commit
        finished = True
    finally:
        if finished:
            error = proc.stderr.read()
            if proc.wait() != 0:
                raise RuntimeError(f"git log failed: {error.strip()}")
        else:  # the caller stopped early
            proc.kill()
            proc.wait()
        proc.stdout.close()
        proc.stderr.close()


class Blobs:
    """Reads files from the history through one `git cat-file --batch` process, parsed as YAML."""

    def __init__(self, repo):
        self.proc = subprocess.Popen(["git", "-C", str(repo), "cat-file", "--batch"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.cache = {}  # a file's old version in one commit is usually its new version in the one before

    def load(self, blob):
        if blob not in self.cache:
            if len(self.cache) >= 256:
                self.cache.clear()
            self.proc.stdin.write(blob.encode() + b"\n")
            self.proc.stdin.flush()
            header = self.proc.stdout.readline().split()
            if len(header) != 3 or header[1] != b"blob":
                raise RuntimeError(f"git cat-file: no blob {blob}")
            data = self.proc.stdout.read(int(header[2]))
            self.proc.stdout.read(1)  # the newline after each object
            self.cache[blob] = parse_yaml(data.decode("utf-8")) or {}
        return self.cache[blob]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.proc.stdin.close()
        self.proc.wait()
        self.proc.stdout.close()


def start_item(commit, blobs):
    """The first commit has nothing to compare with: one item names the tools and the window it published."""
    tools, window = [], []
    for _, _, new, path in commit.files:
        if TOOL_PATH.fullmatch(path):
            tools.append(blobs.load(new).get("title", path))
        elif path == KUBERNETES:
            window = blobs.load(new).get("window") or []
    tools.sort(key=str.lower)
    sentences = [f"Published with {len(tools)} tool{'s' if len(tools) != 1 else ''}: {and_list(tools)}."] if tools else []
    if window:
        sentences.append(f"The matrix covers Kubernetes {and_list(window)}.")
    short = [f"published with {len(tools)} tool{'s' if len(tools) != 1 else ''}"]
    return Item(commit.sha, commit.updated, commit.subject, "start", "k8s-m8s", "index.md", short, sentences)


def commit_items(commit, blobs, tools):
    """One commit's items: the window first, then each tool by title."""
    if commit.root:
        return [start_item(commit, blobs)]
    items = []
    for status, old, new, path in commit.files:
        before = {} if status == "A" else blobs.load(old)
        after = {} if status == "D" else blobs.load(new)
        if path == KUBERNETES:
            key, title, page = "kubernetes", "Compatibility matrix", "matrix.md"
            short, sentences = window_changes(before, after)
        elif match := TOOL_PATH.fullmatch(path):
            key = match.group(1)
            title = (after or before).get("title", key)
            page = f"tools/{key}.md" if key in tools else None
            if status == "A":
                count = len(after.get("releases") or [])
                short = ["added to k8s-m8s"]
                sentences = [f"Added to k8s-m8s with {count} recorded version{'s' if count != 1 else ''}."]
            elif status == "D":
                short, sentences = ["removed from k8s-m8s"], ["Removed from k8s-m8s."]
            else:
                short, sentences = tool_changes(before, after)
        else:
            continue
        if sentences:
            items.append(Item(commit.sha, commit.updated, commit.subject, key, title, page, short, sentences))
    return sorted(items, key=lambda item: (item.key != "kubernetes", item.title.lower()))


def collect(repo, tools, page_days=PAGE_DAYS, page_max=PAGE_MAX, feed_max=FEED_MAX):
    """(the newest commit's day, the page's first day, items newest first).

    Reads back only as far as the page and the feed need: past the page's first day once the feed is full.
    """
    newest = start = None
    items = []
    with Blobs(repo) as blobs:
        history = commits(repo)
        try:
            for commit in history:
                day = commit.updated[:10]
                if newest is None:
                    newest = day
                    start = (date.fromisoformat(day) - timedelta(days=page_days - 1)).isoformat()
                if len(items) >= page_max or (day < start and len(items) >= feed_max):
                    break
                items.extend(commit_items(commit, blobs, tools))
        finally:
            history.close()
    return newest, start, items


# Output


def page_url(page):
    if page is None:
        return f"{SITE_URL}changes/"
    return SITE_URL + ("" if page == "index.md" else page.removesuffix(".md") + "/")


def page_line(item):
    title = f"[{md(item.title)}]({item.page})" if item.page else md(item.title)
    links = [f"[#{item.pull_request}]({item.pull_request_url})"] if item.pull_request else []
    links.append(f"commit [{item.sha[:7]}]({item.commit_url})")
    return f"- **{title}**: {md(' '.join(item.sentences))} ({', '.join(links)})"


def page(available, newest, start, items, page_days=PAGE_DAYS, page_max=PAGE_MAX, feed_max=FEED_MAX):
    """The Markdown of docs/changes.md, after its front matter."""
    parts = ["# Recent changes\n"]
    if not available:
        parts.append("This build was made without the repository's history, so it lists no changes.\n")
        return "\n".join(parts)
    parts.append(
        "Tool versions added, claims changed, rows upstream no longer lists, tools added, and Kubernetes versions "
        "added to or removed from the matrix, newest first. Each date is when the change was published here, "
        "which can be a day or more after upstream made it. "
        f"The [Atom feed](feed.xml) has the latest {feed_max} changes.\n"
    )
    shown = sorted((i for i in items if i.day >= start), key=lambda i: i.day, reverse=True)[:page_max]
    if not shown:
        parts.append(f"No changes in the {page_days} days to {newest}.\n" if newest else "No changes yet.\n")
    days = []
    for item in shown:
        if not days or days[-1][0] != item.day:
            days.append((item.day, []))
        days[-1][1].append(page_line(item))
    for day, lines in days:
        parts.append(f"## {day}\n")
        parts.append("\n".join(lines) + "\n")
    return "\n".join(parts)


def feed(items, updated):
    """docs/feed.xml: the items as an Atom 1.0 feed."""
    ET.register_namespace("", ATOM)

    def add(parent, tag, text=None, **attributes):
        node = ET.SubElement(parent, f"{{{ATOM}}}{tag}", attributes)
        node.text = text
        return node

    root = ET.Element(f"{{{ATOM}}}feed")
    add(root, "id", f"{TAG}changes")
    add(root, "title", "k8s-m8s: recent changes")
    add(root, "subtitle", "Tool versions added, claims changed, rows upstream no longer lists and tools added. "
                          "Each date is when the change was published on k8s-m8s.")
    add(root, "updated", updated)
    add(root, "link", rel="self", type="application/atom+xml", href=f"{SITE_URL}feed.xml")
    add(root, "link", rel="alternate", type="text/html", href=f"{SITE_URL}changes/")
    author = add(root, "author")
    add(author, "name", "k8s-m8s contributors")
    add(author, "uri", SITE_URL)
    add(root, "rights", "Data and documentation: CC BY 4.0, https://creativecommons.org/licenses/by/4.0/")
    for item in items:
        entry = add(root, "entry")
        add(entry, "id", item.id)
        add(entry, "title", f"{item.title}: {'; '.join(item.short)}")
        add(entry, "updated", item.updated)
        add(entry, "link", rel="alternate", type="text/html", href=page_url(item.page))
        if item.pull_request:
            add(entry, "link", rel="related", type="text/html", href=item.pull_request_url)
        add(entry, "link", rel="related", type="text/html", href=item.commit_url)
        add(entry, "summary", " ".join(item.sentences), type="text")
    ET.indent(root)
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def build(repo, tools, page_days=PAGE_DAYS, page_max=PAGE_MAX, feed_max=FEED_MAX):
    """(whether the history was there, the page's Markdown, the feed) for the git repository at repo.

    tools: the names of the tools that have a page now; items about any other tool link to none.
    """
    if not history_available(repo):
        return False, page(False, None, None, [], page_days, page_max, feed_max), feed([], head_updated(repo))
    newest, start, items = collect(repo, tools, page_days, page_max, feed_max)
    updated = items[0].updated if items else head_updated(repo)
    return True, page(True, newest, start, items, page_days, page_max, feed_max), feed(items[:feed_max], updated)
