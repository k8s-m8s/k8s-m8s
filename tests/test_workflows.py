"""Static checks on .github/workflows/*.yml: the workflow rules in docs/maintainers/automation.md."""

import json
import re
import shlex
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import session_check  # noqa: E402
from test_fixture import KINDS  # noqa: E402

WORKFLOWS =sorted((ROOT / ".github" / "workflows").glob("*.yml"))
SECRET_ENVIRONMENTS = {"automation", "review"}
SAFE_TRIGGERS = {"schedule", "workflow_dispatch", "workflow_run", "issue_comment"}
PINNED = re.compile(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}")
# actions any job may use
ALLOWED = {"actions/checkout", "actions/setup-python", "actions/upload-artifact", "actions/download-artifact",
           "actions/create-github-app-token", "anthropics/claude-code-action",
           "actions/configure-pages", "actions/upload-pages-artifact", "actions/deploy-pages",
           "github/codeql-action/init", "github/codeql-action/analyze"}
# codeql.yml may also upload its results; it holds no secrets and runs no repository code
PULL_REQUEST_PERMISSIONS = {"codeql.yml": {"contents": "read", "security-events": "write"}}
# what a workflow's own token may write (rule 6)
OWN_TOKEN_WRITES = {"codeql.yml": {"security-events"}, "pages.yml": {"pages", "id-token"}, "stale-data.yml": {"issues"}}
# actions a job holding a token or secret may use (rule 4)
ALLOWED_WITH_SECRETS = {"actions/checkout", "actions/setup-python", "actions/create-github-app-token",
                        "anthropics/claude-code-action", "actions/download-artifact"}
APP_TOKEN = "actions/create-github-app-token"
CLAUDE = "anthropics/claude-code-action"


def load(path):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["on"] = data.pop(True, data.get("on"))  # YAML 1.1 reads the key `on` as true
    return data


def triggers(workflow):
    on = workflow["on"]
    return {on} if isinstance(on, str) else set(on)


def environment(job):
    env = job.get("environment")
    return env.get("name") if isinstance(env, dict) else env


def action(step):
    return step["uses"].split("@")[0] if "uses" in step else None


def holds_secrets(job):
    text = json.dumps(job)
    return environment(job) in SECRET_ENVIRONMENTS or "secrets." in text or any(
        action(s) in (APP_TOKEN, CLAUDE) for s in job.get("steps", []))


def every_job():
    for path in WORKFLOWS:
        workflow = load(path)
        for name, job in workflow["jobs"].items():
            yield path.name, workflow, name, job


class WorkflowRulesTest(unittest.TestCase):
    def test_every_workflow_has_empty_top_level_permissions(self):
        for path in WORKFLOWS:
            self.assertEqual(load(path).get("permissions"), {}, path.name)

    def test_every_action_is_pinned_and_allowlisted(self):
        for file, _, name, job in every_job():
            for step in job.get("steps", []):
                if "uses" in step:
                    self.assertRegex(step["uses"], PINNED, f"{file}:{name}")
                    self.assertIn(action(step), ALLOWED, f"{file}:{name}")

    def test_secret_holding_jobs_run_only_from_main(self):
        for file, workflow, name, job in every_job():
            if holds_secrets(job):
                unsafe = triggers(workflow) - SAFE_TRIGGERS
                self.assertFalse(unsafe, f"{file}:{name} holds secrets but runs on {sorted(unsafe)}")

    def test_secret_holding_jobs_use_only_the_rule_4_actions(self):
        for file, _, name, job in every_job():
            if holds_secrets(job) and environment(job) != "github-pages":
                for step in job.get("steps", []):
                    if "uses" in step:
                        self.assertIn(action(step), ALLOWED_WITH_SECRETS, f"{file}:{name}")
                    if action(step) == CLAUDE:
                        self.assertEqual(environment(job), "review", f"{file}:{name}")

    def test_every_job_installs_only_the_hash_pinned_files(self):
        """Never a package by name, and never a file from the pull request (pr/)."""
        installs = [(f"{file}:{name}", command) for file, _, name, job in every_job() for step in job.get("steps", [])
                    for command in re.findall(r"^.*\bpip3? .*$", step.get("run", ""), re.M)]
        self.assertGreaterEqual({where.split(":")[0] for where, _ in installs},
                                {"validate.yml", "pages.yml", "detect.yml", "repair.yml", "review.yml", "automerge.yml"})
        for where, command in installs:
            self.assertRegex(command.strip(), r"^pip install --require-hashes -r (rules/)?requirements(-site)?\.txt$", where)

    def test_nothing_under_pr_is_run(self):
        for file, _, name, job in every_job():
            if not holds_secrets(job):
                continue
            for step in job.get("steps", []):
                script = step.get("run", "")
                self.assertNotEqual(step.get("working-directory", "").strip("./"), "pr", f"{file}:{name}")
                self.assertNotRegex(script, r"(?<![\w-])\.?/?pr/", f"{file}:{name}: refers to a path under pr/")
                self.assertNotRegex(script, r"\bcd\s+pr\b", f"{file}:{name}")

    def test_secret_holding_jobs_never_load_the_parsers(self):
        scripts = {name for _, _, _, job in every_job() if holds_secrets(job)
                   for step in job.get("steps", []) for name in re.findall(r"scripts/(\w+)\.py", step.get("run", ""))}
        self.assertLessEqual({"automerge", "check_proposal", "publish_findings", "review_context"}, scripts)
        for name in sorted(scripts):
            code = f"import sys; sys.path.insert(0, 'scripts'); import {name}; print('extractors' in sys.modules)"
            result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True, capture_output=True, text=True)
            self.assertEqual(result.stdout.strip(), "False", f"{name}.py loads extractors.py")

    def test_detect_offers_every_kind_of_rehearsal(self):
        inputs = load(ROOT / ".github/workflows/detect.yml")["on"]["workflow_dispatch"]["inputs"]
        self.assertEqual(inputs["fixture_kind"]["options"], list(KINDS))

    def test_app_tokens_live_only_in_the_minting_and_next_step(self):
        for file, workflow, name, job in every_job():
            self.assertNotIn("secrets.", json.dumps(job.get("env", {})), f"{file}:{name} job env")
            self.assertNotIn("secrets.", json.dumps(workflow.get("env", {})), f"{file} workflow env")
            steps = job.get("steps", [])
            for index, step in enumerate(steps):
                if holds_secrets(job):
                    self.assertNotIn("GITHUB_ENV", step.get("run", ""), f"{file}:{name}")
                if action(step) != APP_TOKEN:
                    continue
                self.assertTrue(step.get("id"), f"{file}:{name}: token step needs an id")
                self.assertNotIn("owner", step.get("with", {}), f"{file}:{name}: token must be for this repo only")
                self.assertNotIn("repositories", step.get("with", {}), f"{file}:{name}")
                self.assertTrue(any(k.startswith("permission-") for k in step["with"]), f"{file}:{name}: no permission inputs")
                self.assertNotIn("permission-workflows", step["with"], f"{file}:{name}")
                self.assertIn("client-id", step["with"], f"{file}:{name}: identify the App by its client ID")
                self.assertNotIn("app-id", step["with"], f"{file}:{name}: app-id is deprecated")
                reference = f"steps.{step['id']}.outputs.token"
                users = [i for i, s in enumerate(steps) if reference in json.dumps(s)]
                self.assertEqual(users, [index + 1], f"{file}:{name}: the token must be used by the next step only")
                self.assertNotIn(reference, json.dumps(job.get("outputs", {})), f"{file}:{name}")

    def test_pull_request_runs_get_no_secrets_and_read_only_access(self):
        for file, workflow, name, job in every_job():
            if triggers(workflow) & {"pull_request", "pull_request_target", "push"} and file != "pages.yml":
                self.assertFalse(holds_secrets(job), f"{file}:{name}")
                self.assertIsNone(environment(job), f"{file}:{name}")
                expected = PULL_REQUEST_PERMISSIONS.get(file, {"contents": "read"})
                self.assertEqual(job.get("permissions"), expected, f"{file}:{name}")
            self.assertNotIn("pull_request_target", triggers(workflow), file)

    def test_a_workflows_own_token_writes_only_what_rule_6_lists(self):
        for file, _, name, job in every_job():
            writes = {scope for scope, access in job.get("permissions", {}).items() if access != "read"}
            self.assertLessEqual(writes, OWN_TOKEN_WRITES.get(file, set()), f"{file}:{name}")

    def test_the_stale_data_alarm_does_not_depend_on_the_dispatch_scheduler(self):
        workflow = load(ROOT / ".github/workflows/stale-data.yml")
        self.assertEqual(triggers(workflow), {"schedule", "workflow_dispatch"})
        ((name, job),) = workflow["jobs"].items()
        self.assertFalse(holds_secrets(job), name)
        self.assertEqual(job["permissions"], {"contents": "read", "issues": "write"})

    def test_codeql_skips_data_only_pull_requests_and_builds_nothing(self):
        workflow = load(ROOT / ".github/workflows/codeql.yml")
        self.assertEqual(workflow["on"]["pull_request"]["paths-ignore"], ["data/**"])
        self.assertNotIn("paths", workflow["on"]["pull_request"])
        self.assertFalse({"paths", "paths-ignore"} & set(workflow["on"]["push"]))  # push runs stay complete
        for job in workflow["jobs"].values():
            init = next(s for s in job["steps"] if action(s) == "github/codeql-action/init")
            self.assertEqual(init["with"]["build-mode"], "none")
            self.assertNotIn("config-file", init["with"])  # no configuration read from the checkout

    def test_pages_runs_no_pull_request_code(self):
        workflow = load(ROOT / ".github/workflows/pages.yml")
        self.assertEqual(triggers(workflow), {"push", "workflow_dispatch"})
        self.assertEqual(workflow["on"]["push"], {"branches": ["main"]})

    def test_pages_builds_the_changes_page_from_the_full_history(self):
        steps = load(ROOT / ".github/workflows/pages.yml")["jobs"]["build"]["steps"]
        checkout = next(s for s in steps if action(s) == "actions/checkout")
        self.assertEqual(checkout["with"]["fetch-depth"], 0)
        self.assertIn("python scripts/generate.py --require-history", [s.get("run") for s in steps])


class ClaudeJobRules:
    """What holds for every job that runs Claude. Subclasses name the workflow, the job and the output schema."""

    def setUp(self):
        self.job = load(ROOT / ".github/workflows" / self.workflow)["jobs"][self.name]
        self.claude = next(s for s in self.job["steps"] if action(s) == CLAUDE)

    def args(self):
        return shlex.split(self.claude["with"]["claude_args"])

    def option(self, flag):
        args = self.args()
        self.assertEqual(args.count(flag), 1, f"{flag} must be given exactly once")
        return args[args.index(flag) + 1]

    def test_claude_has_no_write_access(self):
        self.assertEqual(self.claude["with"]["github_token"], "${{ github.token }}")
        self.assertNotIn("id-token", self.job["permissions"])
        self.assertTrue(all(v == "read" for v in self.job["permissions"].values()))

    def test_claude_has_no_shell_network_or_file_writes(self):
        self.assertEqual(self.option("--permission-mode"), "default")
        self.assertIn("--restricted", self.args())  # keeps its file tools inside the workspace
        tools = session_check.ALLOWED_TOOLS - {"StructuredOutput"}  # which Claude Code adds itself, for --json-schema
        for flag in ("--tools", "--allowedTools"):  # the tools it has, and the ones it may use without asking
            self.assertEqual(set(self.option(flag).split(",")), tools, flag)
        denied = set(self.option("--disallowedTools").split(","))
        self.assertLessEqual({"Bash", "Edit", "Write", "WebFetch", "WebSearch", "NotebookEdit", "mcp__*"}, denied)
        self.assertIn("--model", self.args())
        self.assertIn("--max-turns", self.args())

    def test_no_step_is_given_what_claude_returned(self):
        """The runner prints a step's script and env in the public log before the step runs, so before any check.
        A step may only learn whether there is something, and read it from the session log."""
        for step in self.job["steps"]:
            text = re.sub(r"steps\.claude\.outputs\.(execution_file\b|structured_output [!=]= '')", "", json.dumps(step))
            self.assertNotIn("steps.claude", text, step.get("name"))

    def test_claude_never_starts_with_debug_logging_on(self):
        """The runner then prints every step's outputs, and so Claude's answer, before it is checked."""
        stop = self.job["steps"][0]
        self.assertEqual(stop["if"], "runner.debug == '1'")
        self.assertEqual(stop["run"].splitlines()[-1], "exit 1")
        self.assertNotIn("continue-on-error", stop)
        self.assertNotIn("if", self.claude)  # so it does not run after a failed step

    def test_claude_s_step_prints_only_a_summary(self):
        self.assertEqual(self.claude["with"]["show_full_output"], "false")
        self.assertEqual(self.claude["with"]["display_report"], "false")
        # the action reads this one too, whatever show_full_output says
        self.assertNotIn("ACTIONS_STEP_DEBUG", (ROOT / ".github/workflows" / self.workflow).read_text(encoding="utf-8"))

    def test_the_inline_schema_is_the_published_one(self):
        schema = json.loads((ROOT / "schema" / self.schema).read_text())
        for key in ("$schema", "$id", "title"):
            schema.pop(key)
        self.assertEqual(json.loads(self.option("--json-schema")), schema)


class RepairWorkflowTest(ClaudeJobRules, unittest.TestCase):
    workflow, name, schema = "repair.yml", "propose", "repair.schema.json"

    def test_a_proposed_parser_runs_only_without_secrets_and_with_read_access(self):
        runs = [(file, job) for file, _, _, job in every_job() for step in job.get("steps", [])
                if "repair.py try" in step.get("run", "")]
        self.assertEqual([file for file, _ in runs], ["repair.yml"])
        self.assertFalse(holds_secrets(runs[0][1]))
        self.assertEqual(runs[0][1]["permissions"], {"contents": "read"})

    def test_the_proposal_leaves_the_job_only_through_the_check(self):
        *_, before, check = self.job["steps"]
        self.assertIs(before, self.claude)
        self.assertEqual(check["run"], 'python3 rules/scripts/check_proposal.py --execution-file "$EXECUTION_FILE" >> "$GITHUB_OUTPUT"')
        self.assertEqual(self.job["outputs"], {"proposal": "${{ steps.%s.outputs.proposal }}" % check["id"]})
        # with no always() or !cancelled(), it is skipped after a failed step, and nothing is passed on
        self.assertEqual(check["if"], "steps.claude.outputs.structured_output != ''")
        self.assertNotIn("continue-on-error", self.claude)

    def test_every_job_has_a_time_limit(self):
        for name, job in load(ROOT / ".github/workflows/repair.yml")["jobs"].items():
            self.assertLessEqual(job["timeout-minutes"], 20, name)


class ReviewJobTest(ClaudeJobRules, unittest.TestCase):
    workflow, name, schema = "review.yml", "review", "review.schema.json"

    def test_the_pull_request_is_deleted_before_claude_runs(self):
        steps = self.job["steps"]
        claude_at = steps.index(self.claude)
        self.assertTrue(any("rm -rf pr" in s.get("run", "") for s in steps[:claude_at]))
        checkout_pr = next(s for s in steps if action(s) == "actions/checkout" and s["with"].get("path") == "pr")
        self.assertIs(checkout_pr["with"]["persist-credentials"], False)

    def test_a_verdict_counts_only_if_claude_s_step_returned_it(self):
        render = next(s for s in self.job["steps"] if "post_review.py render" in s.get("run", ""))
        self.assertEqual(render["env"]["NO_VERDICT"], "${{ steps.claude.outputs.structured_output == '' && '--no-verdict' || '' }}")
        self.assertIn(" $NO_VERDICT ", render["run"])

    def test_secret_steps_run_only_after_the_inputs_succeeded(self):
        for step in self.job["steps"][self.job["steps"].index(self.claude) + 1:]:
            self.assertIn("steps.context.outcome == 'success'", step.get("if", ""), step.get("name") or step.get("id"))


class RequirementsTest(unittest.TestCase):
    """requirements.txt and requirements-site.txt are what pip-compile makes of the .in files."""

    def pins(self, name):
        """{package: version}, after checking that each has a hash."""
        found = {}
        for entry in re.split(r"\n(?=\w)", re.sub(r"(?m)^ *#.*\n?", "", (ROOT / name).read_text(encoding="utf-8"))):
            match = re.fullmatch(r"([\w.-]+)==(\S+)((?: \\\n +--hash=sha256:[0-9a-f]{64})+)\n?", entry)
            self.assertTrue(match, f"{name}: {entry[:60]!r}")
            found[match.group(1)] = match.group(2)
        return found

    def test_each_range_is_pinned_and_both_files_agree(self):
        scripts, site = self.pins("requirements.txt"), self.pins("requirements-site.txt")
        self.assertLessEqual(scripts.items(), site.items())
        for name, pins in (("requirements.in", scripts), ("requirements-site.in", site)):
            packages = re.findall(r"^[A-Za-z][\w.-]*", (ROOT / name).read_text(encoding="utf-8"), re.M)
            self.assertTrue(packages, name)
            self.assertLessEqual({p.lower() for p in packages}, pins.keys(), name)

    def test_they_are_compiled_for_the_python_the_workflows_use(self):
        (version,) = {step["with"]["python-version"] for _, _, _, job in every_job() for step in job.get("steps", [])
                      if action(step) == "actions/setup-python"}
        for name in ("requirements.txt", "requirements-site.txt"):
            self.assertIn(f"autogenerated by pip-compile with Python {version}\n", (ROOT / name).read_text(encoding="utf-8"), name)


class CheckoutTest(unittest.TestCase):
    def test_no_checkout_keeps_credentials(self):
        for file, _, name, job in every_job():
            for step in job.get("steps", []):
                if action(step) == "actions/checkout":
                    self.assertIs(step.get("with", {}).get("persist-credentials"), False, f"{file}:{name}")


if __name__ == "__main__":
    unittest.main()
