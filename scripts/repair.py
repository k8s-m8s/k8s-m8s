#!/usr/bin/env python3
"""Repair a parser whose upstream page changed format: choose it, collect the evidence, test a proposal.

Usage (repair.yml, in jobs without secrets, with a read-only GH_TOKEN):
    python scripts/repair.py select >> "$GITHUB_OUTPUT"              # tool=<name>, or tool= if nothing needs a repair
    python scripts/repair.py context --tool T --out DIR              # Claude's inputs; prints needed=true or needed=false
    python scripts/repair.py try --tool T --proposal P --out DIR     # DIR/result.json and, if it passed, DIR/extractors.py

--fixture rehearses on a past format change: it takes the page back to the newest version that the
current parser can't read. --plant makes that rehearsal's repair drop its last entry, to check that
the review notices. Nothing here writes to GitHub or to the repository.

try accepts a proposal only if:
  1. it changes that one parser and nothing else, and
  2. uses only the code parser_check.py allows (both checked before any of it runs);
  3. it reads the page and returns valid entries, from the repositories the tool's data may cite;
  4. on every version of the last VERSIONS that the current parser can read, it returns the same entries;
  5. with every Kubernetes version on the page raised by SHIFT, it returns the same entries, raised by
     SHIFT, so it takes them from the page.
If the repair would also change what is claimed in a way that needs judgement (`handover` in the
result), the pull request is left to a maintainer.
"""

import argparse
import ast
import datetime
import difflib
import json
import os
import re
import sys
import tempfile
import types
import urllib.error
import urllib.parse
from pathlib import Path

from jsonschema import Draft202012Validator

sys.path.insert(0, str(Path(__file__).resolve().parent))

import extractors  # noqa: E402
import findings as block  # noqa: E402
import ghapi  # noqa: E402
from check_diff import MAX_REMOVALS  # noqa: E402
from common import SCHEMA_FILE, TOOLS_DIR, dump_releases, load_yaml, ordered, release_label  # noqa: E402
from fetch_sources import download  # noqa: E402
from findings import CLAIM_FIELDS, claims, finding, snapshot  # noqa: E402
from parser_check import PARSERS_FILE, check_parser, parser_source, registered, replace, split  # noqa: E402
from publish_findings import REPAIR_BRANCH, REPAIR_LABEL, is_ours, issue_tool, open_pull  # noqa: E402
from validate import check_tool, is_under  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
REPAIR_SCHEMA = ROOT / "schema" / "repair.schema.json"
VERSIONS = 20         # how many earlier versions of a file a repair is tried on
SHIFT = 60             # above every Kubernetes minor there is, so a raised version can't be a real one
MAX_FINDINGS = 50000  # characters; GitHub allows 65,536 in a pull request description
MAX_FILES = 10        # files given to Claude, the last ones the parser read


# --- running parsers on today's and earlier pages --------------------------------

class Reading:
    """What a parser made of the pages: its entries, or the error it stopped with, and the files it read."""

    def __init__(self, entries, error, changed, files):
        self.entries, self.error, self.changed, self.files = entries, error, changed, files
        self.failed = entries is None and not changed  # not the page's format: a network failure, or a mistake in the code


def load_parsers(text):
    """extractors.py from text, as a module of its own that shares the request cache."""
    module = types.ModuleType("parsers")
    exec(compile(text, PARSERS_FILE, "exec"), module.__dict__)  # only main's file, or one that passed check_parser
    module._cache = extractors._cache
    module.real_has_tag = module.has_tag
    return module


class Pages:
    """Upstream's files, each as of today or some versions back."""

    def __init__(self, versions=VERSIONS):
        self.versions, self.histories, self.texts = versions, {}, {}

    def history(self, repo, sha, path):
        """The commits that changed a file, newest first."""
        key = (repo, sha, path)
        if key not in self.histories:
            query = urllib.parse.urlencode({"path": path, "sha": sha, "per_page": self.versions + 1})
            self.histories[key] = [c["sha"] for c in extractors.api(f"repos/{repo}/commits?{query}")]
        return self.histories[key]

    def commit(self, repo, sha, path, back):
        history = self.history(repo, sha, path)
        if not history:
            raise urllib.error.HTTPError(f"{repo}/{path}", 404, "Not Found", None, None)
        return history[min(back, len(history) - 1)]

    def text(self, repo, commit, path):
        key = (repo, commit, path)
        if key not in self.texts:
            self.texts[key] = download(
                f"https://raw.githubusercontent.com/{repo}/{commit}/{urllib.parse.quote(path)}").decode("utf-8")
        return self.texts[key]

    def longest(self):
        return max((len(h) for h in self.histories.values()), default=1) - 1

    def run(self, parsers, tool, back=0, edit=None, tag=None):
        """The parser's reading some versions back. edit changes the text it reads, and tag the tags it looks up."""
        files = []

        def read(repo, sha, path):
            files.append((repo, sha, path))
            text = self.text(repo, self.commit(repo, sha, path, back), path)
            return edit(text) if edit else text
        parsers.read = read
        parsers.has_tag = lambda repo, name: parsers.real_has_tag(repo, tag(name) if tag else name)
        parsers.file_commit = lambda repo, sha, path: self.commit(repo, sha, path, back)
        try:
            return Reading(parsers.EXTRACTORS[tool](), None, False, files)
        except parsers.UpstreamChanged as exc:
            return Reading(None, str(exc), True, files)
        except urllib.error.HTTPError as exc:
            return Reading(None, f"HTTPError: {exc}", exc.code == 404, files)  # 404: the page was somewhere else then
        except Exception as exc:
            return Reading(None, f"{type(exc).__name__}: {exc}", False, files)


def stopping_point(pages, parsers, tool, fixture):
    """(versions back, reading) where the parser stops: today's page, or for a fixture the newest past one."""
    reading = pages.run(parsers, tool)
    back = 0
    while fixture and not reading.changed and back < min(VERSIONS, pages.longest()):
        back += 1
        reading = pages.run(parsers, tool, back)
    return back, reading


# --- select and context ------------------------------------------------------------

def select(env):
    """The tool to repair in this run, or "". Issues are taken by when they last changed, so a tool whose
    last attempt failed goes behind the others."""
    tool = env.get("INPUT_TOOL", "").strip()
    if tool:
        if tool not in extractors.EXTRACTORS or not (TOOLS_DIR / f"{tool}.yaml").is_file():
            raise SystemExit(f"no parser and data file for {tool!r}")
        return tool
    issues = ghapi.paged(f"repos/{ghapi.repo()}/issues", state="open", labels=REPAIR_LABEL)
    for issue in sorted((i for i in issues if "pull_request" not in i and is_ours(i)), key=lambda i: i["updated_at"]):
        tool = issue_tool(issue)
        if tool in extractors.EXTRACTORS and not open_pull(REPAIR_BRANCH + tool):
            return tool
    return ""


def last_attempt(tool):
    """The newest comment on the tool's repair issue, which says why the last attempt failed."""
    for issue in ghapi.paged(f"repos/{ghapi.repo()}/issues", state="open", labels=REPAIR_LABEL):
        if "pull_request" not in issue and is_ours(issue) and issue_tool(issue) == tool:
            comments = [c for c in ghapi.paged(f"repos/{ghapi.repo()}/issues/{issue['number']}/comments") if is_ours(c)]
            return comments[-1]["body"] if comments else None
    return None


def write_context(tool, out, fixture=False, pages=None):
    """Write Claude's inputs to out/. Returns False if the parser reads the page, so there is nothing to repair."""
    pages = pages or Pages()
    parsers = load_parsers((ROOT / PARSERS_FILE).read_text(encoding="utf-8"))
    back, reading = stopping_point(pages, parsers, tool, fixture)
    if not reading.changed or not reading.files:
        print(f"{tool}: nothing to repair ({reading.error or 'the parser reads the page'})", file=sys.stderr)
        return False
    out = Path(out)
    index = []
    for repo, sha, path in reversed(list(dict.fromkeys(reversed(reading.files)))[:MAX_FILES]):  # the one it stopped on last
        commit = pages.commit(repo, sha, path, back)
        index.append({"repo": repo, "path": path, "commit": commit,
                      "file": save(out, f"upstream/now/{repo}/{commit}/{path}", pages.text(repo, commit, path))})
    nearest = sorted((b for b in range(min(VERSIONS, pages.longest()) + 1) if b != back), key=lambda b: abs(b - back))
    readable = next((b for b in nearest if pages.run(parsers, tool, b).entries is not None), None)
    if readable is not None:  # how the page the parser stopped on changed since it could last be read
        repo, sha, path = reading.files[-1]
        commit, item = pages.commit(repo, sha, path, readable), index[-1]
        before, now = pages.text(repo, commit, path), pages.text(repo, item["commit"], path)
        item["readable_commit"] = commit
        item["readable_file"] = save(out, f"upstream/readable/{repo}/{commit}/{path}", before)
        item["diff"] = save(out, "upstream/changes.diff", "".join(difflib.unified_diff(
            before.splitlines(True), now.splitlines(True), "readable", "now")))
    save(out, "context/problem.json", json.dumps({"tool": tool, "error": reading.error, "files": index}, indent=2) + "\n")
    previous = None if fixture else last_attempt(tool)
    if previous:
        save(out, "context/previous-attempt.md", previous)
    return True


def save(out, name, text):
    target = Path(out) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return name


# --- trying a proposal ---------------------------------------------------------------

def comparable(entries):
    return sorted(json.dumps(snapshot(e), sort_keys=True) for e in entries)


def entry_problems(tool, entries):
    """What validate.py finds wrong with a parser's entries under the tool's own header."""
    header = (TOOLS_DIR / f"{tool}.yaml").read_text(encoding="utf-8").partition("\nreleases:\n")[0]
    today = datetime.date.today().isoformat()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"{tool}.yaml"
        try:
            rows = [{**{k: v for k, v in e.items() if k != "removed_commit"}, "verified": today} for e in entries]
            path.write_text(header + "\nreleases:\n" + dump_releases(ordered(rows)), encoding="utf-8")
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            return [f"an entry is not in the form of a release entry ({type(exc).__name__}: {exc})"]
        validator = Draft202012Validator(json.loads(SCHEMA_FILE.read_text(encoding="utf-8")))
        return check_tool(path, validator, strict=True) if entries else ["no entries"]


MINOR = re.compile(r"(?<![\d.])1\.(\d+)(?!\d)")


def moved(text, lowest, by):
    """text with every version 1.N raised (or, if by is negative, lowered) by that many minors, from 1.<lowest> on."""
    first, last = (lowest, SHIFT - 1) if by > 0 else (lowest + SHIFT, 2 * SHIFT - 1)
    return MINOR.sub(lambda m: f"1.{int(m[1]) + by}" if first <= int(m[1]) <= last else m[0], text)


def versions_problem(pages, parsers, tool, back, entries):
    """Why the Kubernetes versions in the entries don't all seem to come from the page, or None.

    All of them are raised at once, tool versions that look like them included, so ranges stay ranges and
    lists stay in order. A parser that reads them then returns the same entries, raised. Versions are raised
    from the lowest one in the entries on. If that fails, lower ones are too, because the page can have some in
    rows that are left out, but never a tool version that was not raised the first time."""
    def text(entry):
        return json.dumps({k: v for k, v in claims(entry).items() if k != "source"}, sort_keys=True)

    def problem(lowest):
        reading = pages.run(parsers, tool, back, edit=lambda page: moved(page, lowest, SHIFT),
                            tag=lambda name: moved(name, lowest, -SHIFT))
        if reading.entries is None:
            return f"it stops: {reading.error}"
        found = {release_label(e): text(e) for e in reading.entries}
        wrong = [release_label(e) for e in entries if moved(text(e), lowest, SHIFT) not in (
            found.get(release_label(e)), found.get(moved(release_label(e), lowest, SHIFT)))]
        if wrong or len(found) != len(entries):
            return f"these entries don't follow: {', '.join(wrong[:10]) or 'there are others'}"
        return None
    lowest = min((int(n) for e in entries for n in MINOR.findall(text(e))), default=0)
    tools = [int(n) for e in entries for n in MINOR.findall(release_label(e))]
    first = problem(lowest)
    if first is None or problem(1 + max((n for n in tools if n < lowest), default=-1)) is None:
        return None
    return f"with every Kubernetes version on the page raised by {SHIFT}, {first}"


def written_versions(parser):
    """The version numbers written out in a parser's strings and numbers."""
    constants = (n.value for n in ast.walk(ast.parse(parser)) if isinstance(n, ast.Constant))
    return {v for c in constants if isinstance(c, (str, float)) for v in re.findall(r"\d+(?:\.\d+)+", str(c))}


def handover_reasons(entries, recorded, fixture):
    """Why a maintainer should decide on a repair that reads the page: what it claims changes in kind."""
    new, reasons = {release_label(e): e for e in entries if "delisted" not in e}, []
    if len(new) != len(entries):
        reasons.append("it reads entries from upstream's history, which the review does not check")
    for label, old in recorded.items():
        entry = new.get(label)
        if entry and {f for f in CLAIM_FIELDS[:3] if old.get(f)} != {f for f in CLAIM_FIELDS[:3] if entry.get(f)}:
            reasons.append(f"{label}: the claim level changes")
        if entry and old["source"] != entry["source"]:
            reasons.append(f"{label}: the source changes to {entry['source']}")
    gone = [label for label in recorded if label not in new]
    if len(gone) > MAX_REMOVALS and not fixture:  # a past page misses the releases made since
        reasons.append(f"{len(gone)} recorded entries are no longer found")
    return reasons


def drop_last_entry(parser, tool):
    """The parser with a planted mistake: every list it returns loses its last entry."""
    main = next(node for node in split(parser, tool)[0] if registered(node))
    lines = [line.encode("utf-8") for line in parser.split("\n")]  # ast counts columns in bytes
    values = [n.value for n in ast.walk(main) if isinstance(n, ast.Return) and n.value]
    for value in sorted(values, key=lambda v: (v.lineno, v.col_offset), reverse=True):
        last = lines[value.end_lineno - 1]
        lines[value.end_lineno - 1] = last[:value.end_col_offset] + b")[:-1]" + last[value.end_col_offset:]
        first = lines[value.lineno - 1]
        lines[value.lineno - 1] = first[:value.col_offset] + b"(" + first[value.col_offset:]
    return b"\n".join(lines).decode("utf-8")


def try_proposal(tool, proposal, fixture=False, pages=None, plant=False):
    """(result, extractors.py with the repair or None)."""
    result = {"tool": tool, "fixture": fixture, "status": "failed", "problems": [], "handover": [], "findings": [],
              "explanation": ""}

    def failed(*problems):
        result["problems"] = [str(p)[:500] for p in problems[:10]]
        return result, None
    schema = json.loads(REPAIR_SCHEMA.read_text(encoding="utf-8"))
    if proposal is None or list(Draft202012Validator(schema).iter_errors(proposal)):
        return failed("no proposal in the expected form was returned")
    result["explanation"] = proposal["explanation"]
    if proposal["decision"] == "decline":
        return {**result, "status": "declined"}, None

    main = (ROOT / PARSERS_FILE).read_text(encoding="utf-8")
    try:
        parser = proposal["parser"].strip("\n") + "\n"
        text = replace(main, tool, drop_last_entry(parser, tool) if plant else parser)
    except ValueError as exc:
        return failed(exc)
    problems = check_parser(main, text, tool)
    if problems:
        return failed(*problems)

    pages = pages or Pages()
    current, repaired = load_parsers(main), load_parsers(text)
    back, stopped = stopping_point(pages, current, tool, fixture)
    if not stopped.changed or not stopped.files:
        return failed(f"the current parser reads the page now ({stopped.error or 'no error'})")
    result["error"] = stopped.error
    reading = pages.run(repaired, tool, back)
    if reading.entries is None:
        return failed(f"the repaired parser stopped: {reading.error}")
    entries = reading.entries
    problems = entry_problems(tool, entries)
    data = load_yaml(TOOLS_DIR / f"{tool}.yaml")
    allowed = [data["repo"], *data.get("official_sources", [])]
    known = {repo for repo, _, _ in stopped.files}
    problems += [f"it reads {repo}, which the tool's data may not cite" for repo in sorted({f[0] for f in reading.files} - known)
                 if not any(is_under(f"https://github.com/{repo}", prefix) for prefix in allowed)]
    if problems:
        return failed(*problems)

    compared = 0
    for other in range(0 if plant else VERSIONS + 1):  # a planted mistake is for the review to find
        if other == back:
            continue
        if other > pages.longest():
            break
        before = pages.run(current, tool, other)
        if before.failed:
            return failed(f"could not read the page {other} version(s) back to compare: {before.error}")
        if before.changed:
            continue
        compared += 1
        after = pages.run(repaired, tool, other)
        if after.entries is None:
            return failed(f"it cannot read the page {other} version(s) back, which the current parser can: {after.error}")
        if comparable(after.entries) != comparable(before.entries):
            return failed(f"it reads the page {other} version(s) back differently from the current parser")
    if not compared and not plant:
        return failed("no other version of the page is readable by the current parser, so there is nothing to compare with")
    problem = versions_problem(pages, repaired, tool, back, entries)
    if problem:
        return failed(problem)

    recorded = {release_label(r): r for r in data["releases"] if "delisted" not in r}
    items, same = [], 0
    for entry in ordered(e for e in entries if "delisted" not in e):
        label = release_label(entry)
        old = recorded.get(label)
        matches = bool(old) and claims(old) == claims(entry)
        same += matches
        message = "matches the recorded entry" if matches else "differs from the recorded entry" if old else "not recorded yet"
        item = finding(tool, label, "repair", message, None if matches else snapshot(old), snapshot(entry),
                       fields=[] if matches else None)
        # the finding names the source and commit already, and a tool can have over a hundred entries
        items.append({**item, "new": {k: v for k, v in item["new"].items() if k not in ("source", "source_commit")}})
    gone = [label for label in recorded if label not in {i["version"] for i in items}]
    note = "the parser as a whole; " + (f"recorded entries it does not return: {', '.join(gone)}" if gone else
                                        "it returns every recorded entry")
    whole = {**finding(tool, "parser", "repair", note, fields=[]),
              "source": items[0]["source"], "source_commit": items[0]["source_commit"]} if items else None
    result["findings"] = [whole, *items] if items else []
    result["handover"] = handover_reasons(entries, recorded, fixture)
    written = written_versions(parser_source(text, tool)) - written_versions(parser_source(main, tool))
    if written:
        result["handover"].append(f"it writes versions into the code: {', '.join(sorted(written))}")
    if not items or len(block.render(result["findings"], compact=True)) > MAX_FINDINGS:
        return failed("there are too many entries, or none, to list in a pull request")
    repo, sha, path = stopped.files[-1]
    result["summary"] = {"entries": len(items), "matching": same, "recorded": len(recorded), "gone": gone, "compared": compared,
                         "repo": repo, "path": path, "commit": pages.commit(repo, sha, path, back)}
    return {**result, "status": "passed"}, text


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["select", "context", "try"])
    parser.add_argument("--tool")
    parser.add_argument("--fixture", action="store_true", help="rehearse on the newest past page the parser can't read")
    parser.add_argument("--plant", action="store_true", help="with --fixture: drop the repair's last entry")
    parser.add_argument("--proposal", help="JSON file with Claude's structured output")
    parser.add_argument("--out")
    args = parser.parse_args()
    if args.command == "select":
        print(f"tool={select(os.environ)}")
        return 0
    if not (args.tool and args.out) or args.tool not in extractors.EXTRACTORS:
        parser.error("context and try need --out and a known --tool")
    if args.plant and not args.fixture:
        parser.error("--plant is only for --fixture, so that its pull request can never merge")
    if args.command == "context":
        print(f"needed={'true' if write_context(args.tool, args.out, args.fixture) else 'false'}")
        return 0
    try:
        proposal = json.loads(Path(args.proposal).read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        proposal = None
    result, text = try_proposal(args.tool, proposal, args.fixture, plant=args.plant)
    out = Path(args.out)
    save(out, "result.json", json.dumps(result, indent=2) + "\n")
    if text:
        save(out, "extractors.py", text)
    print(json.dumps({k: v for k, v in result.items() if k != "findings"}, indent=2))
    for item in result["findings"][1:]:
        print(f"{item['version']}: {item['message']}; {json.dumps(claims(item['new']))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
