#!/usr/bin/env python3
"""Publish a verify.py report as pull requests and issues. Run only from main, in the publish job.

Usage:
    python scripts/publish_findings.py detect --report R --data-dir D --base SHA
    python scripts/publish_findings.py bookkeeping --report R --data-dir D --base SHA
    python scripts/publish_findings.py pending --report R      # prints "true" if publishing is needed
    python scripts/publish_findings.py repair --result F --parsers P --base SHA

`D` holds the data files the read-only job wrote (D/data/...), and `SHA` is the
main commit they were computed from. Commits are made through the GitHub API
on top of SHA, so no git credentials are stored. GH_TOKEN is the automation
App's token, minted for this step only.

detect:
  - claim findings: one pull request per tool from automated/claim/<tool>,
    labelled claim-change, and human-merge if check_diff.py's claim check
    (merge gate 4) would refuse it. The branch is only rewritten when the
    findings change, or when the pull request can no longer be merged, so a
    review stays valid between runs. A claim pull request whose tool now
    matches upstream is closed.
  - window findings: a pull request from automated/window, labelled
    window-change, and human-merge if check_diff.py's window check would
    refuse it.
  - needs-human findings: one issue per tool and reason, closed with a comment
    on the first run where the problem is gone. A page whose format changed is
    labelled parser-repair instead, because repair.yml works on it. It becomes
    needs-human after REPAIR_DAYS without a repair pull request, or when a
    repair is closed by hand. A repair whose parser reads the page again is closed.
  - automated/claim/*, automated/repair/* and automated/window branches without
    an open pull request (one closed by hand) are deleted.
bookkeeping: one pull request from automated/bookkeeping with every changed
  data file, after check_diff.py's bookkeeping check passes on them. Tools
  with a claim change or a problem waiting (in the report, or in an open claim
  pull request) are left out: refreshing their file would conflict with that
  pull request, and their older date shows on the site until it is resolved.
repair: what repair.py try made of a proposed parser. One that passed becomes a
  pull request from automated/repair/<tool>, changing only scripts/extractors.py.
  Otherwise the tool's issue gets a comment saying why, and becomes needs-human
  if Claude declined.
"""

import argparse
import base64
import datetime
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import findings as block  # noqa: E402
import ghapi  # noqa: E402
from check_diff import KUBERNETES_FILE, TOOL_FILE, check_bookkeeping, check_claim, check_window  # noqa: E402
from parser_check import PARSERS_FILE, check_parser  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LABELS = {
    "claim-change": ("1d76db", "Upstream changed a compatibility claim"),
    "window-change": ("5319e7", "The Kubernetes window changed"),
    "bookkeeping": ("c5def5", "Only verified dates and source commits moved"),
    "human-merge": ("d93f0b", "Needs a maintainer to review and merge"),
    "needs-human": ("b60205", "Automation could not read or resolve an upstream statement"),
    "parser-repair": ("fbca04", "An upstream page changed format; automation is repairing its parser"),
}
ALLOWED_PATHS = ("data/tools/", "data/kubernetes.yaml")
REPAIR_LABEL = "parser-repair"
REPAIR_BRANCH = "automated/repair/"
REPAIRABLE = "statement changed shape"  # the reason verify.py gives when a parser stops
REPAIR_DAYS = 3


# --- GitHub operations --------------------------------------------------------

def ensure_labels():
    existing = {label["name"] for label in ghapi.paged(f"repos/{ghapi.repo()}/labels")}
    for name, (color, description) in LABELS.items():
        if name not in existing:
            ghapi.call("POST", f"repos/{ghapi.repo()}/labels", {"name": name, "color": color, "description": description})


def commit_files(base, files, message, allowed=ALLOWED_PATHS):
    """A commit on top of base that sets each path to its text. Returns its SHA."""
    for path in files:
        if not path.startswith(allowed):
            raise SystemExit(f"refusing to commit {path}: not one of {', '.join(allowed)}")
    repo = ghapi.repo()
    base_tree = ghapi.get(f"repos/{repo}/git/commits/{base}")["tree"]["sha"]
    tree = []
    for path, text in sorted(files.items()):
        blob = ghapi.call("POST", f"repos/{repo}/git/blobs", {
            "content": base64.b64encode(text.encode("utf-8")).decode("ascii"), "encoding": "base64"})
        tree.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
    new_tree = ghapi.call("POST", f"repos/{repo}/git/trees", {"base_tree": base_tree, "tree": tree})["sha"]
    return ghapi.call("POST", f"repos/{repo}/git/commits", {"message": message, "tree": new_tree, "parents": [base]})["sha"]


def set_branch(branch, sha):
    repo = ghapi.repo()
    try:
        ghapi.call("PATCH", f"repos/{repo}/git/refs/heads/{branch}", {"sha": sha, "force": True})
    except ghapi.GitHubError as err:
        if err.status not in (404, 422):
            raise
        ghapi.call("POST", f"repos/{repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": sha})


def delete_branch(branch):
    try:
        ghapi.call("DELETE", f"repos/{ghapi.repo()}/git/refs/heads/{branch}")
    except ghapi.GitHubError as err:
        if err.status not in (404, 422):
            raise


def open_pull(branch):
    owner = ghapi.repo().split("/")[0]
    pulls = ghapi.get(f"repos/{ghapi.repo()}/pulls", state="open", head=f"{owner}:{branch}")
    return pulls[0] if pulls else None


def upsert_pull(branch, title, body, labels, rewrite, base, files, message, allowed=ALLOWED_PATHS):
    """Open or update the pull request from branch. Rewrites the branch only when asked to."""
    repo = ghapi.repo()
    pull = open_pull(branch)
    if pull and not rewrite:
        if pull["title"] != title or pull["body"] != body:
            ghapi.call("PATCH", f"repos/{repo}/pulls/{pull['number']}", {"title": title, "body": body})
        print(f"{branch}: unchanged, pull request #{pull['number']} kept")
        return pull["number"]
    set_branch(branch, commit_files(base, files, message, allowed))
    if pull:
        ghapi.call("PATCH", f"repos/{repo}/pulls/{pull['number']}", {"title": title, "body": body})
        number = pull["number"]
        print(f"{branch}: rewritten, pull request #{number} updated")
    else:
        default = ghapi.get(f"repos/{repo}")["default_branch"]
        number = ghapi.call("POST", f"repos/{repo}/pulls", {"title": title, "head": branch, "base": default, "body": body})["number"]
        print(f"{branch}: pull request #{number} opened")
    ghapi.call("POST", f"repos/{repo}/issues/{number}/labels", {"labels": labels})
    return number


def is_ours(item):
    """Opened by the automation App, so automation may close it."""
    return item["user"]["login"] == os.environ.get("AUTOMATION_LOGIN", "k8s-m8s-automation[bot]")


def close_pull(pull, comment):
    repo = ghapi.repo()
    ghapi.call("POST", f"repos/{repo}/issues/{pull['number']}/comments", {"body": comment})
    ghapi.call("PATCH", f"repos/{repo}/pulls/{pull['number']}", {"state": "closed"})
    delete_branch(pull["head"]["ref"])
    print(f"{pull['head']['ref']}: closed #{pull['number']}")


# --- pull request text --------------------------------------------------------

def permalink(item, commit=None):
    """The finding's source at its recorded commit (or at commit), where the source is a file in a GitHub repository."""
    source, commit = item.get("source") or "", commit or item.get("source_commit")
    if commit and "/blob/" in source:
        parts = source.split("/blob/", 1)
        return f"{parts[0]}/blob/{commit}/{parts[1].split('/', 1)[1]}"
    if commit and source.startswith("https://github.com/") and "#" in source and source.count("/") == 4:
        repo, anchor = source.split("#", 1)
        return f"{repo}/blob/{commit}/README.md#{anchor}"
    return source


def value(entry, field):
    if not entry or field not in entry:
        return "–"
    return "`" + json.dumps(entry[field], sort_keys=True).replace("|", "\\|").replace("`", "'") + "`"


def source_links(item):
    links = f"[at {str(item.get('source_commit') or '')[:7]}]({permalink(item)})"
    if item.get("removed_commit"):
        links += f", gone [at {item['removed_commit'][:7]}]({permalink(item, item['removed_commit'])})"
    elif "removed_commit" in item:
        links += ", no commit read today shows the removal"
    return links


def change_table(items):
    lines = ["| Entry | Field | Old | New | Source |", "|---|---|---|---|---|"]
    for item in items:
        fields = item["fields"] or ["(entry)"]
        for field in fields:
            lines.append(f"| {item['version']} | {field} | {value(item['old'], field)} | {value(item['new'], field)} | "
                         f"{source_links(item)} |")
    return "\n".join(lines)


def claim_body(tool, items, test=False, problems=()):
    note = ("**Test fixture.** This pull request contains a deliberate mistake, to check that the review "
            "marks it `mismatch` and that it is not merged. Close it once checked.\n\n") if test else ""
    return (
        f"{note}Opened by `detect.yml`: upstream's statement for **{tool}** no longer matches the recorded data.\n\n"
        + change_table(items) + "\n\n"
        + (f"This change needs a maintainer to review and merge it: {'; '.join(problems)}.\n\n" if problems
           else "An automated review checks each change against the source at the linked commit. "
                "It merges only if every gate in `docs/maintainers/automation.md` passes.\n\n")
        + block.render(items)
    )


# --- commands -------------------------------------------------------------------

def read_data(data_dir, path):
    return (Path(data_dir) / path).read_text(encoding="utf-8")


def gate_problems(check, path, data_dir, items):
    """What a check_diff.py check would refuse in the change to path, compared with main as the merge gates compare it."""
    def read_main(p):
        return (ROOT / p).read_text(encoding="utf-8") if (ROOT / p).is_file() else None
    return check(read_main, lambda p: read_data(data_dir, p) if p == path else read_main(p), [path], items)


def group(items, key):
    groups = {}
    for item in items:
        groups.setdefault(key(item), []).append(item)
    return groups


def issue_title(item):
    return f"{item['tool']}: {item.get('reason') or 'unresolved'}"


def issue_tool(issue):
    return issue["title"].removeprefix("[needs-human] ").split(":", 1)[0]


def publish_claims(report, data_dir, base):
    claims = group([f for f in report["findings"] if f["class"] == "claim"], lambda f: f["tool"])
    for tool, items in sorted(claims.items()):
        branch = f"automated/claim/{tool}"
        path = f"data/tools/{tool}.yaml"
        if not TOOL_FILE.fullmatch(path):
            raise SystemExit(f"unexpected tool name {tool!r}")
        test = bool(report.get("test_fixture"))
        title = f"{'[test fixture] ' if test else ''}{tool}: upstream claim change ({len(items)} entr{'y' if len(items) == 1 else 'ies'})"
        problems = gate_problems(check_claim, path, data_dir, items)
        body = claim_body(tool, items, test, problems)
        labels = ["claim-change"] + (["human-merge"] if problems else [])
        pull = open_pull(branch)
        rewrite = True
        if pull:
            try:
                same = block.comparable(block.parse(pull["body"])) == block.comparable(items)
            except ValueError:
                same = False
            state = ghapi.get(f"repos/{ghapi.repo()}/pulls/{pull['number']}").get("mergeable_state")
            rewrite = not same or state == "dirty"
        upsert_pull(branch, title, body, labels, rewrite, base, {path: read_data(data_dir, path)},
                    f"{tool}: take over upstream's changed claims\n\nOpened by detect.yml. See the pull request for sources.")
    for tool in report["checked"]:
        if tool in claims or tool == "kubernetes":
            continue
        pull = open_pull(f"automated/claim/{tool}")
        if pull and is_ours(pull) and pull["head"]["repo"]["full_name"] == ghapi.repo():
            close_pull(pull, "Upstream now matches the recorded data for this tool, so this change is no longer needed.")


def publish_window(report, data_dir, base):
    items = [f for f in report["findings"] if f["class"] == "window"]
    if not items:
        if "kubernetes" in report["checked"]:
            pull = open_pull("automated/window")
            if pull and is_ours(pull):
                close_pull(pull, "The recorded Kubernetes window matches upstream again.")
        return
    pull = open_pull("automated/window")
    rewrite = True
    if pull:
        try:
            rewrite = block.comparable(block.parse(pull["body"])) != block.comparable(items)
        except ValueError:
            pass
    problems = gate_problems(check_window, KUBERNETES_FILE, data_dir, items)
    body = (
        "Opened by `detect.yml`: the latest four Kubernetes minors changed.\n\n"
        + change_table(items) + "\n\n"
        + (f"This change needs a maintainer: {'; '.join(problems)}. Follow the window roll runbook in `CONTRIBUTING.md`.\n\n"
           if problems else
           "It merges automatically once Kubernetes publishes the new minor's release and every gate in "
           "`docs/maintainers/automation.md` passes.\n\n")
        + block.render(items)
    )
    upsert_pull("automated/window", f"Kubernetes window: {', '.join(items[0]['new']['window'])}", body,
                ["window-change"] + (["human-merge"] if problems else []), rewrite, base,
                {KUBERNETES_FILE: read_data(data_dir, KUBERNETES_FILE)},
                "Update the Kubernetes window\n\nOpened by detect.yml.")


def has_label(item, name):
    return any(label["name"] == name for label in item.get("labels", []))


def open_issues():
    """Open issues labelled needs-human or parser-repair, by title."""
    found = {}
    for label in ("needs-human", REPAIR_LABEL):
        for issue in ghapi.paged(f"repos/{ghapi.repo()}/issues", state="open", labels=label):
            if "pull_request" not in issue:
                found[issue["title"].removeprefix("[needs-human] ")] = issue
    return found


def issue_body(items, repairing):
    return (("Opened by `detect.yml`. Nothing was changed for this tool. `repair.yml` tries to repair its parser once a "
             f"day; after {REPAIR_DAYS} days without a repair, this issue is labelled `needs-human`.\n\n" if repairing else
             "Opened by `detect.yml`. Nothing was changed for this tool; a maintainer needs to look.\n\n")
            + "\n".join(f"- {i['message']}" for i in items)
            + "\n\nThis issue closes itself on the first daily run where the problem is gone.\n")


def comment_on(issue, body):
    ghapi.call("POST", f"repos/{ghapi.repo()}/issues/{issue['number']}/comments", {"body": body})


def hand_over(issue, comment):
    """Pass a parser-repair issue to a maintainer. needs-human goes on first, so a failure never leaves it unlabelled."""
    repo = ghapi.repo()
    ghapi.call("POST", f"repos/{repo}/issues/{issue['number']}/labels", {"labels": ["needs-human"]})
    ghapi.call("DELETE", f"repos/{repo}/issues/{issue['number']}/labels/{REPAIR_LABEL}")
    comment_on(issue, comment)
    print(f"issue #{issue['number']} needs a maintainer: {issue['title']}")


def why_hand_over(issue, tool, now):
    """Why automation should stop repairing a tool's parser, or None. An open repair pull request goes on."""
    if open_pull(REPAIR_BRANCH + tool):
        return None
    owner = ghapi.repo().split("/")[0]
    closed = ghapi.get(f"repos/{ghapi.repo()}/pulls", state="closed", head=f"{owner}:{REPAIR_BRANCH}{tool}")
    if any(not p["merged_at"] and p["created_at"] > issue["created_at"] and not p["title"].startswith("[test fixture]")
           for p in closed):
        return "A repair was closed without merging, so automation stops here. This needs a maintainer."
    opened = datetime.datetime.fromisoformat(issue["created_at"].replace("Z", "+00:00"))
    if now - opened > datetime.timedelta(days=REPAIR_DAYS):
        return f"No repair passed its checks in {REPAIR_DAYS} days. This needs a maintainer."
    return None


def publish_issues(report, now=None):
    repo = ghapi.repo()
    now = now or datetime.datetime.now(datetime.timezone.utc)
    wanted = group([f for f in report["findings"] if f["class"] == "needs-human"], issue_title)
    attempted = set(report["checked"]) | {f["tool"] for f in report["findings"] if f["class"] == "needs-human"}
    existing = open_issues()
    for title, items in sorted(wanted.items()):
        issue, tool = existing.get(title), items[0]["tool"]
        if issue:
            repairing = has_label(issue, REPAIR_LABEL) and not has_label(issue, "needs-human")
            reason = why_hand_over(issue, tool, now) if repairing and is_ours(issue) else None
            if reason:
                hand_over(issue, reason)
                repairing = False
            body = issue_body(items, repairing)
            if issue["body"] != body:
                ghapi.call("PATCH", f"repos/{repo}/issues/{issue['number']}", {"body": body})
            print(f"issue kept: {title}")
        else:
            repairing = items[0].get("reason") == REPAIRABLE and tool != "kubernetes"  # the window's reader is no tool's parser
            number = ghapi.call("POST", f"repos/{repo}/issues", {
                "title": title, "body": issue_body(items, repairing),
                "labels": [REPAIR_LABEL if repairing else "needs-human"]})["number"]
            print(f"issue #{number} opened: {title}")
    for title, issue in existing.items():
        if title not in wanted and issue_tool(issue) in attempted and is_ours(issue):
            comment_on(issue, "The daily run no longer reports this problem, so this issue is closed.")
            ghapi.call("PATCH", f"repos/{repo}/issues/{issue['number']}", {"state": "closed", "state_reason": "completed"})
            print(f"issue #{issue['number']} closed: {title}")


# --- parser repairs ---------------------------------------------------------------

def close_unneeded_repairs(report):
    """Close the repair of a parser that reads its page again, because upstream or a maintainer changed it."""
    for pull in ghapi.paged(f"repos/{ghapi.repo()}/pulls", state="open"):
        tool = pull["head"]["ref"].removeprefix(REPAIR_BRANCH)
        if pull["head"]["ref"].startswith(REPAIR_BRANCH) and tool in report["checked"] and is_ours(pull):
            close_pull(pull, "The current parser reads the page again, so this repair is no longer needed.")


def code_block(text):
    """Text that GitHub shows as it is, so it can't make links, mentions or markers."""
    text = re.sub(r"k8s-m8s-(findings|review|automerge)", r"k8s-m8s \1", text)
    fence = "`" * max(3, 1 + max((len(run) for run in re.findall("`+", text)), default=0))
    return f"{fence}text\n{text}\n{fence}"


def repair_body(result, issue, handover):
    done, tool = result["summary"], result["tool"]
    page = f"https://github.com/{done['repo']}/blob/{done['commit']}/{done['path']}"
    note = "**Test fixture.** A rehearsal on a past version of the page. Close it once checked.\n\n" if result["fixture"] else ""
    return (
        f"{note}Opened by `repair.yml`{f', for #{issue}' if issue else ''}: [{tool}'s upstream page]({page}) changed format, "
        f"and its parser stopped. This changes that one parser in `{PARSERS_FILE}`, and no data.\n\n"
        f"Where the parser stopped:\n\n{code_block(result['error'])}\n\nWhat the repair does, in Claude's words:\n\n"
        f"{code_block(result['explanation'])}\n\n"
        f"- It reads {done['entries']} entries, of which {done['matching']} match the {done['recorded']} recorded current ones.\n"
        f"- On {done['compared']} other version(s) of the page, it returns the same entries as the current parser.\n"
        "- With every Kubernetes version on the page raised by the same number, its entries follow, so it takes them from the page.\n"
        f"- Recorded entries it does not return: {', '.join(done['gone']) or 'none'}.\n\n"
        + ("This repair needs a maintainer to review and merge it:\n\n" + "\n".join(f"- {h}" for h in handover) + "\n\n"
           if handover else "A second review by Claude checks every entry against the page, and then the parser. It merges only if "
           "every gate in `docs/maintainers/automation.md` passes.\n\n")
        + "Once it is merged, the next daily run reads the page, closes the issue, and proposes any changed claims as usual.\n\n"
        + block.render(result["findings"], compact=True)
    )


def publish_repair(result, parsers, base):
    """Open the repair's pull request, or say on the tool's issue why there is none."""
    tool = result["tool"]
    issue = open_issues().get(f"{tool}: {REPAIRABLE}")
    issue = issue if issue and is_ours(issue) and not result["fixture"] else None
    if result["status"] == "passed":
        before, after = (ROOT / PARSERS_FILE).read_text(encoding="utf-8"), Path(parsers).read_text(encoding="utf-8")
        problems = check_parser(before, after, tool)  # again, here, because the file comes from the job that ran it
        if problems:
            raise SystemExit("refusing to publish the repair:\n" + "\n".join(problems))
        handover = result["handover"]
        upsert_pull(REPAIR_BRANCH + tool, f"{'[test fixture] ' if result['fixture'] else ''}{tool}: repair the parser",
                    repair_body(result, issue and issue["number"], handover),
                    [REPAIR_LABEL] + (["human-merge"] if handover else []), True, base, {PARSERS_FILE: after},
                    f"{tool}: repair the parser\n\nThe upstream page changed format. Opened by repair.yml.", (PARSERS_FILE,))
        return
    why = result["explanation"] if result["status"] == "declined" else "\n".join(result["problems"])
    print(f"{tool}: {result['status']}: {why}")
    if not issue:
        return
    if result["status"] == "declined":
        hand_over(issue, f"Claude left this repair to a maintainer:\n\n{code_block(why)}")
    else:
        comment_on(issue, f"Today's repair did not pass its checks:\n\n{code_block(why)}")


def waiting_tools(report):
    """Tools with a claim change or a problem waiting: in the report, or in an open claim pull request."""
    tools = {f["tool"] for f in report["findings"] if f["class"] in ("claim", "needs-human")}
    for pull in ghapi.paged(f"repos/{ghapi.repo()}/pulls", state="open"):
        if pull["head"]["ref"].startswith("automated/claim/"):
            tools.add(pull["head"]["ref"].removeprefix("automated/claim/"))
    return tools


def publish_bookkeeping(report, data_dir, base):
    waiting = waiting_tools(report)
    files, left_out = {}, []
    for file in sorted((Path(data_dir) / "data").rglob("*.yaml")):
        path = file.relative_to(data_dir).as_posix()
        tool = TOOL_FILE.fullmatch(path)
        if tool and tool.group(1) in waiting:
            left_out.append(tool.group(1))
            continue
        before = (ROOT / path).read_text(encoding="utf-8") if (ROOT / path).is_file() else None
        text = file.read_text(encoding="utf-8")
        if before != text:
            files[path] = text
    if not files:
        print("bookkeeping: nothing changed")
        return
    problems = check_bookkeeping(lambda p: (ROOT / p).read_text(encoding="utf-8") if (ROOT / p).is_file() else None,
                                 lambda p: files.get(p), sorted(files))
    if problems:
        raise SystemExit("bookkeeping changes failed the check:\n" + "\n".join(problems))
    moved = [f for f in report["findings"] if f["class"] == "bookkeeping" and f["tool"] not in waiting]
    body = (
        "Opened by `detect.yml`: every entry that still matches upstream gets today's `verified` date, "
        "and `source_commit` where upstream edited the file without changing the claim.\n\n"
        f"{len(files)} file(s) changed, {len(moved)} source commit(s) moved. "
        + (f"Left out until their change or problem is resolved: {', '.join(left_out)}. " if left_out else "")
        + "`automerge.yml` merges this after `scripts/check_diff.py bookkeeping` passes on the pull request.\n"
    )
    upsert_pull("automated/bookkeeping", f"Bookkeeping: verified {report['date']}", body, ["bookkeeping"], True,
                base, files, f"Refresh verified dates ({report['date']})\n\nOpened by detect.yml.")


def stale_branches():
    """automated/claim/*, automated/repair/* and automated/window branches with no open pull request (one closed by hand)."""
    repo = ghapi.repo()
    refs = ghapi.get(f"repos/{repo}/git/matching-refs/heads/automated/")
    branches = [r["ref"].removeprefix("refs/heads/") for r in refs]
    branches = [b for b in branches if b.startswith(("automated/claim/", REPAIR_BRANCH)) or b == "automated/window"]
    open_heads = {p["head"]["ref"] for p in ghapi.paged(f"repos/{repo}/pulls", state="open")}
    return [b for b in branches if b not in open_heads]


def prune_branches():
    for branch in stale_branches():
        delete_branch(branch)
        print(f"{branch}: deleted, no open pull request")


def pending(report):
    """Whether the publish job has anything to do: something to open, or something open to close."""
    if any(f["class"] in ("claim", "window", "needs-human") for f in report["findings"]):
        return True
    repo = ghapi.repo()
    if any(ghapi.get(f"repos/{repo}/issues", state="open", labels=label, per_page=1) for label in ("needs-human", REPAIR_LABEL)):
        return True
    if any(p["head"]["ref"].startswith(("automated/claim/", REPAIR_BRANCH, "automated/window"))
           for p in ghapi.paged(f"repos/{repo}/pulls", state="open")):
        return True
    return bool(stale_branches())


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["detect", "bookkeeping", "pending", "repair"])
    parser.add_argument("--report")
    parser.add_argument("--data-dir")
    parser.add_argument("--base", help="the main commit the data files were computed from")
    parser.add_argument("--result", help="repair: result.json from repair.py try")
    parser.add_argument("--parsers", help="repair: the repaired extractors.py, if it passed")
    args = parser.parse_args()
    if args.command == "repair":
        if not (args.result and args.parsers and args.base):
            parser.error("repair needs --result, --parsers and --base")
        ensure_labels()
        publish_repair(json.loads(Path(args.result).read_text(encoding="utf-8")), args.parsers, args.base)
        return 0
    if not args.report:
        parser.error(f"{args.command} needs --report")
    with open(args.report, encoding="utf-8") as handle:
        report = json.load(handle)

    if args.command == "pending":
        print("true" if pending(report) else "false")
        return 0
    if not (args.data_dir and args.base):
        parser.error("detect and bookkeeping need --data-dir and --base")
    ensure_labels()
    if args.command == "detect":
        publish_claims(report, args.data_dir, args.base)
        publish_window(report, args.data_dir, args.base)
        publish_issues(report)
        close_unneeded_repairs(report)
        prune_branches()
    else:
        publish_bookkeeping(report, args.data_dir, args.base)
    return 0


if __name__ == "__main__":
    sys.exit(main())
