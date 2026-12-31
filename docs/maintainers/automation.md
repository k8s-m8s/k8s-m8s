---
description: "How k8s-m8s checks its data against upstream daily: the workflows, the automated review and the merge gates."
---

# Automation

How k8s-m8s keeps its data in step with upstream without routine maintainer work, and the rules that keep that safe. Every claim change is still checked against its upstream source before it is published. A script proposes the change, Claude checks it in CI with no GitHub write access, and deterministic scripts post the verdict and merge. Maintainers handle only what the automation refuses or can't read.

## Workflows

| Workflow | Runs | What it does |
|---|---|---|
| `detect.yml`<br>Detect upstream changes | Dispatched daily at 05:43 UTC, manual | The only workflow that reads every upstream source: each tool's compatibility statement and Kubernetes' release schedule (`verify.py --claims-only`). Opens one claim pull request per tool, a window pull request, and `needs-human` issues, and closes them when they no longer apply. From the same reading it opens one bookkeeping pull request, which refreshes `verified` and moved `source_commit` values on entries that still match. |
| `validate.yml`<br>Validate data | Every pull request, push to `main`, manual | Validates the data, runs the tests (including the site's JavaScript, with `node --test`) and builds the site. No secrets, read-only. The only workflow that runs pull request code. |
| `review.yml`<br>Review claim changes | After `validate.yml` on `automated/claim/**` and `automated/repair/**`, daily at 07:13 UTC, manual | Claude checks each claim change, and each entry a repaired parser reads, against the upstream file at the recorded commit; `k8s-m8s-reviewer[bot]` posts the verdict. |
| `repair.yml`<br>Repair parsers | After `detect.yml`, manual | When an upstream page changed format, Claude proposes a new version of the one parser that stopped, and scripts test it: see [Parser repairs](#parser-repairs). Does nothing on other days. |
| `automerge.yml`<br>Merge automated pull requests | After `validate.yml` or `review.yml`, on reviewer comments, dispatched at 08:15, 14:15 and 20:15 UTC, manual | Checks the [merge gates](#merge-gates), then merges, comments, or labels the pull request `human-merge`. |
| `pages.yml`<br>Deploy site | Push to `main`, manual | Builds and deploys the site. Each day's bookkeeping merge deploys that day's "Upstream last checked" date. |
| `stale-data.yml`<br>Notice a stopped daily check | Daily at 09:37 UTC, manual | Opens a `needs-human` issue when the data is more than three days old, and closes it once the data is current again. No secrets: it uses the workflow's own token. |
| `codeql.yml`<br>CodeQL | Pull requests unless every change is under `data/`, push to `main`, weekly, manual | Code scanning of the Python scripts, the site's JavaScript and the workflows. No secrets; it can read the code and upload results. Builds and runs nothing (build-mode none). |

The [dispatch scheduler](#the-dispatch-scheduler), outside GitHub, starts the dispatched runs.

Upstream is read once a day, and everything comes from that reading:

```
detect.yml reads every upstream source once
  ├─ a tool's claim changed           → claim pull request       (automated/claim/<tool>)
  ├─ Kubernetes released a new minor  → window pull request      (automated/window)
  ├─ everything else still matches    → bookkeeping pull request (automated/bookkeeping): "checked today" dates
  ├─ a page changed format            → parser-repair issue, then repair.yml (automated/repair/<tool>)
  └─ something else couldn't be read  → needs-human issue
```

The review and the merge gates make only a few requests of their own, about the pull request in front of them.

Labels: `claim-change`, `window-change`, `bookkeeping`, `human-merge`, `needs-human`, `parser-repair`. `publish_findings.py` creates any that are missing.

## Who checks what

A claim change passes three separate checks before it can merge. Each one catches mistakes the others can't.

| | Detect (a parser) | Review (Claude) | Merge gates (scripts) |
|---|---|---|---|
| Checks | What changed upstream | Whether upstream says it | Whether the change is well-formed and in scope |
| Reads upstream | With fixed patterns | In full, in context | Not at all |
| Reliable at | Doing the same thing daily, at no cost | Meaning: tables, footnotes, headings, tested vs stated | Mechanical rules, exactly |
| Blind spot | Anything its patterns don't anticipate | Not reproducible run to run, so it never changes data itself | Meaning |

**Detect** has a hand-written parser for each tool in `scripts/extractors.py`. If upstream changes so much that the parser can't read it, it raises an error, which becomes an issue and starts a [repair](#parser-repairs). A subtler change can give a tidy, plausible change that is wrong, with no error at all. For example:

- the table gains a column, and the parser reads the wrong one;
- a footnote says a version was not tested, and the parser ignores footnotes;
- the heading changes from "Tested on" to "Expected to work with", so the claim should now be `stated`, not `tested`;
- the parser's pattern picks up versions from another table on the page.

**The review** never sees the parser's logic. It reads the proposed change, the tool's notes and the upstream file at the recorded commit, and answers one question for each change: does upstream actually say this? It returns `confirmed`, `mismatch` or `ambiguous`, and it cannot change data or write to GitHub.

Claude checks changes; it doesn't detect them. Detection has to be reproducible, so a change can be traced and re-run, and it covers every tool every day, while the review runs only when something changed.

## Identities and secrets

| Identity | Kind and permissions | Used by | Can do |
|---|---|---|---|
| `k8s-m8s-automation[bot]` | GitHub App. Contents, Pull requests and Issues read and write; Actions, Checks and Metadata read. **No Workflows permission**, so it can't change files under `.github/workflows/` | The publish steps of `detect.yml` and `repair.yml`, and the act step of `automerge.yml` | Push `automated/*` branches, open pull requests and issues, label, comment, close, merge. |
| `k8s-m8s-reviewer[bot]` | GitHub App. Pull requests read and write, and Metadata read; nothing else | The post step of `review.yml` | Comment on pull requests. |
| `k8s-m8s-dispatch[bot]` | GitHub App. Actions read and write, and Metadata read; **nothing else** | The [dispatch scheduler](#the-dispatch-scheduler), outside GitHub | Start `detect.yml` and `automerge.yml` on `main` with `workflow_dispatch`. The same permission also lets it cancel and re-run runs, enable and disable workflows, and delete run logs, artifacts and caches. It can't read or change code, data, pull requests, issues, secrets or variables. |
| `github-actions[bot]` | The workflow's own token. Contents read, and Issues read and write | `stale-data.yml` | Open, comment on and close its one issue. |
| Claude | `anthropics/claude-code-action`, authenticated with a Claude Code OAuth token | The review step of `review.yml`, and the propose step of `repair.yml` | Read files in the job workspace. Returns its verdict or proposal as structured output. No GitHub writes. |
| Maintainers | People | Everything else | Everything except bypassing the `main` and `automated` rulesets. |

| Environment | Secrets | Variables | Deployment branches |
|---|---|---|---|
| `automation` | `AUTOMATION_APP_PRIVATE_KEY` | `AUTOMATION_APP_CLIENT_ID` (the App's client ID) | `main` only |
| `review` | `CLAUDE_CODE_OAUTH_TOKEN`, `REVIEWER_APP_PRIVATE_KEY` | `REVIEWER_APP_CLIENT_ID` (the App's client ID) | `main` only |

One credential lives outside GitHub: the dispatch App's private key, held by the [dispatch scheduler](#the-dispatch-scheduler).

| Repository variable | Value |
|---|---|
| `REVIEWER_LOGIN` | `k8s-m8s-reviewer[bot]` |
| `AUTOMATION_LOGIN` | `k8s-m8s-automation[bot]` |
| `AUTOMERGE_ENABLED` | `true` |
| `AUTOMERGE_DRY_RUN` | `false` (see [dry run](#dry-run)) |
| `REPAIR_AUTOMERGE` | `true` to merge [parser repairs](#parser-repairs) automatically. With any other value, or none, they stay in dry run |

## Repository configuration

The automation also depends on these settings, which live in GitHub rather than in the repository's files. `tests/test_workflows.py` can't check them, so rerun the rehearsal (under [Routine operations](#routine-operations)) after changing any of them.

**GitHub Apps.** All three are installed on this repository only, with webhooks off. Their permissions are under [Identities and secrets](#identities-and-secrets).

**Environments.** `automation` and `review` have no required reviewers, so scheduled runs don't wait. GitHub creates an environment the first time a workflow names it, without the restriction to `main`. So an environment must exist before any workflow that uses it is merged.

**Rulesets.**

- `default`, on `main`: requires a pull request, with stale approvals dismissed on new pushes; requires the `validate` check on an up-to-date branch; requires linear history; blocks force pushes and deletion. The required approval count is set to fit the maintainer team, because GitHub doesn't let anyone approve their own pull request.
- `automated`, on `automated/**`: restricts creations, updates and deletions, and blocks force pushes.
- The automation App is the only bypass actor on both rulesets.

**Code owners.** `.github/CODEOWNERS` names the `@k8s-m8s/maintainers` team rather than a personal account. GitHub ignores a code owner team that is secret or lacks write access.

**Code scanning.** CodeQL default setup is off; `codeql.yml` is the configuration (advanced setup). Default setup has no path filters, so it can't skip pull requests that only change data. GitHub rejects a workflow's CodeQL results while default setup is on, so leave it off.

### The dispatch scheduler

Since late November 2026, GitHub has started this repository's scheduled runs hours late, and occasionally not at all, while runs started with `workflow_dispatch` start at once. So a scheduler outside GitHub starts the scheduled work, as `k8s-m8s-dispatch[bot]`: `detect.yml` daily at 05:43 UTC, and `automerge.yml` at 08:15, 14:15 and 20:15 UTC. By 08:15, claim pull requests opened by the morning's check have passed gate 8 (open for 2 hours).

- **No GitHub schedule.** `detect.yml` and `automerge.yml` have no `schedule` trigger: a late scheduled run would only repeat the dispatched one. So if the scheduler stops, the daily check doesn't run at all, and automerge runs only on events (reviewer comments, finished `validate.yml` and `review.yml` runs). `review.yml`, `codeql.yml` and `stale-data.yml` are on GitHub's schedule.
- **Dispatched runs start from `main`'s workflow files.** A dispatch on any other ref would get no secrets, because the `automation` and `review` environments allow deployments from `main` only.
- **Checking it.** `gh run list --workflow detect.yml --event workflow_dispatch` should show a run by `k8s-m8s-dispatch[bot]` shortly after 05:43 each day. If the data gets more than three days old, `stale-data.yml` opens an issue, and "Upstream last checked" on the site becomes a warning in the reader's browser (`docs/javascripts/last-checked.js`). Until the scheduler is fixed, start the run by hand (`gh workflow run detect.yml`). A second run on the same day is harmless: runs share the `detect` concurrency group, and a later reading only records what upstream says by then.
- **Why not a fix within GitHub.** A second schedule, or a workflow that starts the missing run, is delayed the same way. So is `stale-data.yml`, but it only has to notice that the data is old, where a day more or less doesn't matter. Dispatching from an event such as a push to `main` would be circular, because on a quiet day the only push to `main` is the daily check's own bookkeeping merge.
- **Why it has its own App.** Its key lives outside GitHub, so it carries only Actions: write. Giving that permission to the automation App instead would put a key that can push branches, merge and bypass the rulesets outside GitHub.

### The actions allowlist

The allowlist decides which actions may run at all. The workflow files decide which version runs: every action there is pinned to a full commit SHA, which the repository setting below and `tests/test_workflows.py` both enforce. An upgrade is therefore a reviewed change to a workflow file, not a settings change.

The settings are under **Settings → Actions → General → Actions permissions**. They can also be set at organization level, which caps what each repository may allow:

- **Allow k8s-m8s, and select non-k8s-m8s, actions and reusable workflows**, with **Allow actions created by GitHub** ticked and **Allow actions by Marketplace verified creators** unticked. Actions created by GitHub include `github/codeql-action`, which `codeql.yml` uses.
- **Allow specified actions and reusable workflows**:
  ```
  anthropics/claude-code-action@*,
  oven-sh/setup-bun@*,
  ```
- **Require actions to be pinned to a full-length commit SHA**: on.

`oven-sh/setup-bun` is on the list because `claude-code-action` runs it internally (pinned by SHA inside the action), and the allowlist applies to nested actions too. A workflow that uses an action missing from the list fails at startup ("This run likely failed because of a workflow file issue") before any job runs. Add a new third-party action to the list only after deciding to trust its publisher, and add it to the allowlists in `tests/test_workflows.py` in the same pull request.

## Workflow rules

`tests/test_workflows.py` enforces these; it fails if a workflow breaks one.

1. **Jobs that hold secrets run from `main`.** A job that uses environment `automation` or `review`, mints an App token or reads a secret may be triggered only by `schedule`, `workflow_dispatch`, `workflow_run` or `issue_comment`. GitHub takes those workflow definitions from the default branch. No workflow uses `pull_request_target`. `validate.yml` runs on `pull_request` with no secrets and `contents: read`. `codeql.yml` also runs on `pull_request`, with no secrets, `contents: read`, and `security-events: write` to upload its results. It builds and runs nothing from the pull request and reads no configuration from it.
2. **Pull request content is data, never code.** In a job that holds secrets, every script runs from a `main` checkout (the workspace root, or `rules/` in the jobs that run Claude). The pull request is checked out at its head SHA into `pr/` with `persist-credentials: false` and read with git, or read with `git show` from the `main` checkout. Nothing under `pr/` is executed, imported, sourced, installed or used as configuration. The parsers in `scripts/extractors.py`, which read upstream's pages, are not loaded in these jobs either. `review.yml` deletes `pr/` before Claude starts.
3. **An App token exists only in the step that mints it and the next step.** It is minted with `actions/create-github-app-token` directly before the step that uses it, with `permission-*` inputs and no `owner` or `repositories` (so it covers this repository only). It never reaches `GITHUB_ENV`, job `env` or job outputs.
4. **Jobs that hold tokens are kept small.** They use only `actions/checkout`, `actions/setup-python`, `actions/create-github-app-token`, `actions/download-artifact`, `anthropics/claude-code-action` (only in the `review` environment) and repository scripts run from `main`. Every action is pinned by commit SHA. The repository's Actions policy also blocks other third-party actions: see [the actions allowlist](#the-actions-allowlist).
5. **Dependencies are hash-pinned.** Every job installs with `pip install --require-hashes`: `requirements.txt` for the scripts, or `requirements-site.txt` where the site is built. Jobs that hold secrets take the file from `main`. Both files are compiled with Python 3.13 from the version ranges in `requirements.in` and `requirements-site.in`, which suit other Python versions too, so use those locally. Dependabot recompiles them when it updates a package. After changing a range, do it by hand, with `requirements.txt` first and then the same for `requirements-site`: `pip-compile --generate-hashes --allow-unsafe --strip-extras --no-emit-index-url --output-file=requirements.txt requirements.in`.
6. **Permissions are explicit.** Every workflow sets `permissions: {}` and grants permissions per job. The workflow's own token can write only issues in `stale-data.yml`, scan results in `codeql.yml` and the site's deployment in `pages.yml`.
7. **No checkout keeps credentials** (`persist-credentials: false` everywhere). Commits are made through the GitHub API, so no git credentials are ever written.

## The review

`review.yml` runs for a pull request only if it is open, its head branch is `automated/claim/*` or `automated/repair/*` in this repository, its author is `AUTOMATION_LOGIN`, it has no `human-merge` label, and `validate.yml` passed on its head.

1. `main` is checked out to `rules/` and the pull request head to `pr/`.
2. `review_context.py` writes `context/findings.json` (from the pull request body's findings block), `context/diff.patch`, `context/pr.json` and `context/tool.json` (the tool's name, title, `repo`, `official_sources` and notes, from `main`). It stops the review if the head moved, if the diff and the findings disagree, or if `main` has no file for the tool.
3. `fetch_sources.py` downloads each finding's source at `source_commit` into `upstream/<tool>/<commit>/<path>` and writes `upstream/index.json`. For a removal it also downloads the source at `removed_commit`, where the row is gone, records that commit's date, and saves the diff between the two copies. It only fetches sources under the tool's `repo` or `official_sources` as `main` records them, contacts only `raw.githubusercontent.com` and `api.github.com`, and skips files over 2 MB.
4. `pr/` is deleted, and `docs/maintainers/claude-review.md` is copied to the workspace root.
5. Claude runs with `--permission-mode default`, `--restricted`, `--tools "Read,Glob,Grep"`, the same three in `--allowedTools`, a deny list that covers Bash, file writes, web tools, subagents and every MCP tool, `--max-turns 40`, a pinned model, and the read-only `github.token`. It returns its verdict through `--json-schema`, which is the same schema as `schema/review.schema.json`.
6. `post_review.py render` reads the verdict from Claude's session log. It accepts it only if it matches the schema with exactly one row per finding, no reason contains a marker or looks like a credential, and the log shows only Read, Glob, Grep and the structured output tool, reading only `context/`, `upstream/`, `rules/` or the instructions file. If the log fails that check, or something looks like a credential, the comment gives the problem and quotes nothing Claude wrote. The head SHA in the marker comes from `context/pr.json`, never from Claude. Reasons are HTML-escaped.
7. Only then is the reviewer App's token minted, with `permission-pull-requests: write`, and `post_review.py post` posts the comment.

## Parser repairs

When a page changes format, `detect.yml` opens an issue labelled `parser-repair`, and `repair.yml` starts as soon as that run ends. It takes one tool per run, the one that has waited longest:

1. **prepare** (no secrets) runs the parser again, and collects the error, the page, and the nearest version of it that the parser can read.
2. **propose**: Claude, with the same tools as [the review](#the-review), follows [claude-repair.md](claude-repair.md). It returns a new version of the parser, or declines. Before that leaves the job, `check_proposal.py` checks the session log as the review does, and that neither the explanation nor the parser looks like it holds a credential. If a check fails, the proposal is withheld: a decline with fixed wording takes its place, and the job's log names the check.
3. **try** (no secrets) is the only job in this workflow that runs the proposed code. A repair passes only if:
    - only that tool's parser changes: its function, and the functions and constants named after it;
    - the code stays within what `scripts/parser_check.py` allows, checked before any of it runs: no imports, files, environment or network beyond the shared helpers, and no way to hide a changed page;
    - it reads the page and returns valid entries;
    - on every other version of the page, up to 20 back, that the current parser can read, it returns the same entries;
    - with every Kubernetes version on the page raised by 60, it returns the same entries raised by 60, so it takes them from the page and none is written into the code.
4. **publish** checks the code again without running it, and opens a pull request that changes only `scripts/extractors.py`. It is labelled `human-merge` if a recorded claim would change level or source, or if more than 2 recorded entries are no longer found. `validate.yml` then also tries the new parser on the made-up page in `tests/test_parsers.py`: it must still read the format from before the change, and stop on nonsense.
5. **The review** checks every entry the new parser returns against the page, then the parser itself: that it misses nothing, and stops on what it doesn't recognise. The [merge gates](#merge-gates) decide the rest.

A repair that fails is explained in a comment on the issue, and tried again after the next daily run. The issue is relabelled `needs-human` if Claude declines or its proposal is withheld, if a repair is closed by hand, or after 3 days without a repair pull request. If the parser reads the page again in the meantime, the daily run closes the issue and any open repair.

A maintainer decides on a repair that writes a version number into the code. Two parsers always go to a maintainer: Flux's reads release notes, which have no history to test on, and Kyverno's reads the page's own history.

A repair changes no data. Once it is merged, the next daily run reads the page with it, closes the issue, and opens a claim pull request if any claim changed.

## Merge gates

`automerge.yml` checks `AUTOMERGE_ENABLED` first. The gates run with the read-only workflow token, from the `main` checkout, reading the pull request with `git fetch` and `git show`. The automation App's token is minted only if there is something to do.

Every automated pull request needs every check on its head commit to have passed: `validate.yml`, which must have run, and any other check run or commit status (only the newest run of each check counts, so a re-run can replace a failure). While a check is running the pull request waits. If one finished any other way than success, neutral or skipped, it is labelled `human-merge` with a comment naming the check: re-run it, and once it passes remove the label.

**Bookkeeping (`automated/bookkeeping`)** merges, even in dry run, when the author is `AUTOMATION_LOGIN`, every check passed on the head, and `check_diff.py bookkeeping` passes. That check passes only if the only differences are `verified` and `source_commit` values on existing entries of `data/tools/*.yaml` and in `data/kubernetes.yaml`. A failure adds `human-merge`.

**Claim changes (`automated/claim/*`)** merge only when every gate passes:

1. The author is `AUTOMATION_LOGIN` (a Bot account), and the head branch is `automated/claim/*` in this repository, not a fork.
2. There is no `human-merge` label.
3. Every check passed on the head commit, including `validate.yml`.
4. `check_diff.py claim` passes:
    - exactly one `data/tools/<tool>.yaml` changed, and nothing else (so nothing under `.github/`, `scripts/`, `schema/`, `docs/`, `.claude/`, `CLAUDE.md`, `zensical.toml` or `requirements*`);
    - the file's header (name, repo, `official_sources`, notes) is unchanged;
    - no entry was deleted, and at most 10 entries changed;
    - no recorded entry gains a claim level (`tested`, `stated` or `unsupported`). The site would then say something new about a version it lists already, so a maintainer decides. A new entry, a change within the same levels, and a level that upstream no longer states can merge;
    - an entry becomes delisted (a removal) only if its finding names a full `removed_commit`, the upstream commit where the row is gone. A plain removal changes nothing but `delisted`; a row read from upstream's history may also take the last values upstream listed. At most 2 removals per pull request, and at least one current entry must remain;
    - no entry that is already delisted changes, and no entry is added already delisted;
    - every changed entry has a source under the tool's `repo` or `official_sources` (as `main` records them) and a full `source_commit`;
    - the changed entries are exactly the findings block's, with its old and new values;
    - the releases block is in the exact layout the writer produces, so nothing hides in comments.
5. The newest comment by `REVIEWER_LOGIN` (account type `Bot`) is unedited, and contains exactly one `<!-- k8s-m8s-review head=<sha> verdict=confirmed -->` marker, with `<sha>` equal to the current head.
6. That comment has a `confirmed` row for every finding id, and no other rows.
7. The head commit is older than that comment.
8. The pull request has been open for at least 2 hours.
9. It is not a `[test fixture]` pull request. This is checked last, so a rehearsal still shows the review's own verdict.

**Parser repairs (`automated/repair/*`)** merge only if `REPAIR_AUTOMERGE` is `true`, and when the same gates pass, with two differences:

- Gate 1 expects `automated/repair/*`.
- Gate 4 is `check_diff.py repair`: only `scripts/extractors.py` changed, in it only the parser of the one tool the findings name, and that parser uses only the code `scripts/parser_check.py` allows. The findings are the entries the parser returned, and the parser itself.

**Window changes (`automated/window`)** merge only when every gate passes:

1. The author is `AUTOMATION_LOGIN` (a Bot account), and the head branch is `automated/window` in this repository.
2. There is no `human-merge` label.
3. Every check passed on the head commit, including `validate.yml`.
4. `check_diff.py window` passes: only `data/kubernetes.yaml` changed, and only its `window`, `source_commit` and `verified`; the new window is the old one rolled forward by exactly one minor (`["1.39", "1.38", "1.37", "1.36"]` after `["1.38", "1.37", "1.36", "1.35"]`); `source_commit` is a full commit; and the one `kubernetes/window` finding has the diff's old and new values.
5. Kubernetes has published the new minor's first release: the `kubernetes/kubernetes` GitHub release `v<minor>.0` exists and is not a draft or a pre-release. Until then the pull request waits. This is a second source: the window itself comes from the release schedule data, where `verify.py` counts a minor only once its `releaseDate` has come.
6. The pull request has been open for at least 2 hours.

When every gate passes, the job squash-merges at the checked head SHA, comments (with a link to the review, or to the Kubernetes release), and deletes the branch. If a gate that needs a maintainer fails (a failed check, gate 4, an edited or invalid review, a `rejected` verdict or missing rows, commits after the review, a fixture), it adds `human-merge` and comments once with the reason. A pull request that is waiting (checks running, no review for this head yet, release not published, under 2 hours old) is left alone for up to 24 hours after its head commit. After that it is labelled `human-merge`, with a comment saying what it is still waiting for, so a review that never comes (for example because the Claude token expired) or a check that never finishes doesn't go unnoticed. Pull requests opened by people are never merged automatically.

A claim or window pull request that gate 4 or the window check would refuse is labelled `human-merge` when it is opened, with the reason in its description, so it is not reviewed or merged automatically.

### Dry run

With `AUTOMERGE_DRY_RUN=true`, claim, repair and window pull requests get a "Would merge" or "Would not merge, reason: …" comment instead of a merge, and are still labelled `human-merge` on refusal. Bookkeeping pull requests merge either way. Dry run was on until late November 2026, while maintainers merged by hand and compared with the comments; they never disagreed. Turn it on again to watch a change to the gates without merging. Repairs have their own switch, `REPAIR_AUTOMERGE`, and stay in dry run until it is `true`.

## Routine operations

**Pause all automation.** Set `AUTOMERGE_ENABLED` to `false`, which stops every automated merge. Then disable `review.yml` and `repair.yml` (and, if needed, `detect.yml`) in the Actions tab. A disabled workflow can't be dispatched either, so the dispatch scheduler's runs then fail harmlessly. For a pause of more than three days, disable `stale-data.yml` too, or it opens an issue.

**Revert a bad merge.** Revert the squash commit through a pull request. If upstream still says the same thing, the next daily run opens the claim pull request again, and it goes through the review again.

**A `needs-human` issue.** Fix the extractor or the data in a pull request, as for any other change. The issue closes itself on the first daily run where the problem is gone. An issue labelled only `parser-repair` needs nothing yet. To have Claude try again, run `repair.yml` with the tool's name. If Claude's proposal was withheld, first see why in the log of the `propose` job, and check the upstream page for planted instructions.

**A pull request labelled `human-merge`.** Its comment or description gives the reason. For a window pull request, follow the window roll runbook in `CONTRIBUTING.md`. For a removal, check both linked commits: the row is listed at the first and gone at the second. For a gained claim level, check at the linked commit that upstream makes that claim now, then merge. The other changes to that tool wait in the same pull request. If the reason is "still waiting after 24 hours", fix what it waits for: re-run the review (`review.yml` with the pull request number) or the check, or renew the token, then remove the label. For a parser repair, read the new parser next to the linked page, and check that no entry is missing.

**Renew tokens.**

- `CLAUDE_CODE_OAUTH_TOKEN` is a long-lived Claude Code OAuth token, created with `claude setup-token`. Run it again before the expiry it showed, and replace the secret in the `review` environment.
- App private keys don't expire. Rotate a key by generating a new one in the App's settings, replacing the environment secret, then deleting the old key. For the dispatch App, replace the key held by the dispatch scheduler.

**Rehearse end to end.** Run `detect.yml` manually with the `fixture` input set to a tool name, for example `velero`, which fits every kind. It opens a `[test fixture]` claim pull request with one mistake in the tool's newest entry. `fixture_kind` chooses the mistake:

- `claim` adds a `tested` patch version upstream does not state (`<newest minor>.99`). The entry must have a `tested` list already, because gate 4 would send a gained level to a maintainer before the review.
- `removal` marks the entry delisted, naming as the commit where the row is gone a commit that still lists it.
- `drop` removes the `tested` list, which upstream still states. The entry must have another claim level too, because one without a claim is not valid.

The run fails if the tool's newest entry doesn't fit. Nothing tells the review that this is a rehearsal. It must mark the finding `mismatch` because of the planted mistake, and `automerge.yml` must say "Not merging" (or "Would not merge" in dry run) and add `human-merge`. If the reason it gives is a failed check, the review never ran, and the rehearsal doesn't count. Gate 9 refuses a fixture even if the review were wrong. Close the pull request afterwards. The next `detect.yml` run deletes its branch, as it does for any automated branch whose pull request was closed by hand.

**Rehearse a repair.** Run `repair.yml` with a tool's name and `fixture` on. It goes back to the newest version of the tool's page that today's parser can't read, and has Claude repair the parser for it. With `publish` off it stops after the tests, with the result in the `try` job's log. Otherwise it opens a `[test fixture]` pull request, which goes through the review and which gate 9 refuses. With `plant` on as well, the repair drops its last entry, and the review must reject it. Close the pull request afterwards.

**Update the actions.** Dependabot proposes action and pip updates once a month, in one pull request. It never merges automatically. Review updates to `anthropics/claude-code-action`, `actions/create-github-app-token` and Zensical line by line. For `claude-code-action`, check the release notes for changes to permission modes, `allowed_bots`, `structured_output` and `execution_file`. An update can also bring a newer Claude Code (`claudeCodeVersion` in the action's `src/entrypoints/run.ts`), so check Claude Code's own changelog for changes to `--tools` and `--restricted`. Then re-run both rehearsals.

## Design notes

Why some parts work the way they do:

- **Claude returns structured output and has no Write tool.** A deny on `Edit` also covers `Write` in Claude Code, and structured output needs no file access at all.
- **Claude's working directory is the workspace root.** `claude-code-action` has no working-directory input. So `main` is checked out to `rules/`, and `pr/` is deleted before Claude starts. The workspace then holds only `main`'s files (which carry no Claude configuration) and the review inputs.
- **`--permission-mode default` is passed explicitly.** Newer versions of the action default to auto mode, which can approve calls that `--allowedTools` doesn't cover.
- **What Claude can use is limited during the session, not only checked after it.** `--tools` names the only built-in tools it has; Claude Code adds the structured output tool itself, for `--json-schema`. `--allowedTools` would not do that: it only lets tools run without asking. Nor would a longer deny list: the other tools change with the Claude Code version and the model, and one call to any of them gets the whole session rejected. `--tools` doesn't cover MCP tools, so the deny list has `mcp__*`. `--restricted` keeps the file tools inside the workspace.
- **`allowed_bots` names the automation App.** Agent mode refuses runs started by a bot, and a `workflow_run` after the automation App's push counts as one.
- **The reviewer token is minted by `create-github-app-token`.** A script can't sign the App's JWT with the standard library alone. So `post_review.py` is split into `render` (no token) and `post`, with the token minted between them.
- **Claim pull requests are written with `verify.py --claims-only`.** `--apply` refreshes `verified` on every entry, which would make a claim pull request touch the whole file and change every day. So `detect.yml` writes its one reading two ways: the claim changes, and with `--bookkeeping-out` what `--write` would make of it. A second reading would double the run's GitHub API requests, against the 1,000 an hour the workflow token allows.
- **Bookkeeping leaves out tools with a change or problem waiting.** Refreshing a tool's file while its claim pull request is open would conflict with it: the claim pull request would be rebuilt and reviewed again every day, and might never merge. Those tools keep their older date, which the site shows as a warning. A failed bookkeeping step never stops the claim changes; that day's dates are just not refreshed.
- **"Upstream last checked" comes from the data.** Each tool page shows the newest `verified` date of its current entries. That date covers the whole page: an entry only gets one from a complete, successful read of its tool, in which every other entry matched too or was changed by the same claim change. A change that only delists rows dates no current entry, so its tool catches up on the next daily check. The matrix shows the date most tools share, which is the latest daily check that completed, and names up to three tools behind it (more are only counted). It is not the newest date of any tool: a claim change merged on a day whose bookkeeping did not would otherwise make every other tool look behind.
- **Automated pull requests contain only data files,** except a repair, which contains only `scripts/extractors.py`. The generated pages (`docs/matrix.md`, `docs/tools/`), the JSON downloads (`docs/data/`) and the published schemas (`docs/schema/`) are not committed.
- **The changes page and its feed come from the git history, not from a committed changelog,** which the merge gates would refuse, because they allow only data files. `docs/changes.md` and `docs/feed.xml` are generated by comparing the data before and after each commit on `main`. Bookkeeping commits list nothing. `pages.yml` checks out the full history and builds with `--require-history`, so it fails rather than publishing an empty page. `validate.yml` keeps its shallow checkout: there the page only says the history is missing.
- **A repair may only use the code the parsers already use.** Its author reads a page anyone upstream can edit, and the result runs every day, also on maintainers' machines. An allowlist of names, methods and statements is stricter than looking for dangerous ones, and every hand-written parser fits it.
- **`repair.yml` gets Claude's proposal as a job output,** because jobs that hold secrets may not upload artifacts (rule 4).
- **What Claude returned is read from its session log,** not from the action's output. The runner prints a step's script and `env` in the public log before the step runs, so a step that was given the output would publish it unchecked. With debug logging on, the runner prints the outputs too, so both jobs then stop before Claude starts. The other jobs can be re-run with it on their own.
- **Findings have one id per entry,** `<tool>/<version>`.
- **The review reads the tool's notes.** They say which part of the source the data records and how upstream publishes it. For example, a table may show only the latest patch release of each minor, so an older patch row disappears when a newer one arrives. Without them, the review can't tell a superseded row from one that moved. They state what the data should hold, not how the parser reads it, so the review stays independent of the parser and can still catch one that reads the wrong table. They come from `main`, and gate 4 keeps a claim pull request from changing them.
- **A removal names the commit where the row is gone.** `removed_commit` is the commit at which upstream's statement was read without the row (for a row read from upstream's history, the commit that replaced it). It is evidence for the review, never written to the data. When no commit read that day shows the removal (for example, the whole source file is gone), it is empty and gate 4 leaves the change to a maintainer.
- **Window changes have no Claude review.** The question is mechanical (is the minor released, and is the window the latest four), so it is checked twice by scripts, against the release schedule data and against Kubernetes' own release record.
