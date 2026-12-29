"""Unit tests for check_proposal.py: what a repair must pass before it leaves the job that holds the Claude token."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import repair  # noqa: E402
from check_proposal import FIELDS, WITHHELD  # noqa: E402
from parser_check import parser_source  # noqa: E402
from session_check import inside, looks_like_credential  # noqa: E402

WORKSPACE = "/home/runner/work/k8s-m8s/k8s-m8s"
TOKEN = "sk-ant-oat01-" + "x" * 50
PARSER = '@extractor("demo")\ndef demo():\n    # "é✓" \\n a=b<<EOF %0A ::error::\n    return []\n'
REPAIR = {"decision": "repair", "parser": PARSER, "explanation": f"The column was renamed at {'d' * 40}."}
DECLINE = {"decision": "decline", "parser": "", "explanation": "The page no longer makes the claim."}
READS = [("Read", {"file_path": f"{WORKSPACE}/claude-repair.md"}), ("Read", {"file_path": "context/problem.json"}),
         ("Grep", {"pattern": "^def ", "path": f"{WORKSPACE}/rules/scripts"}), ("Glob", {"pattern": "upstream/**"})]


def session(*calls, returned=REPAIR):
    """A session log as the Claude action writes it: every message in order, and the result last."""
    log = [{"type": "system", "subtype": "init", "tools": ["Glob", "Grep", "Read"]}]
    for name, args in [*READS, *calls, ("StructuredOutput", returned)]:
        log += [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "1", "name": name, "input": args}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "1", "content": "a page"}]}}]
    return [*log, {"type": "result", "subtype": "success", "is_error": False, "structured_output": returned}]


class CheckProposalTest(unittest.TestCase):
    def run_step(self, log):
        """(the proposal passed on or None, the job's log). log is text, a value to write as JSON, or None for no file."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "claude-execution-output.json"
            if log is not None:
                path.write_text(log if isinstance(log, str) else json.dumps(log), encoding="utf-8")
            # -S leaves out installed packages, because the job installs none
            command = [sys.executable, "-S", str(ROOT / "scripts/check_proposal.py"), "--execution-file", str(path)]
            result = subprocess.run(command, env={"GITHUB_WORKSPACE": WORKSPACE}, check=True, capture_output=True, text=True)
        if not result.stdout:
            return None, result.stderr
        self.assertRegex(result.stdout, r"\Aproposal=[^\n]+\n\Z")  # one line, so nothing in it can set another output
        return json.loads(result.stdout.removeprefix("proposal=")), result.stderr

    def assert_withheld(self, log, reason, *unquoted):
        """The fixed decline is passed on, and the job's log gives the reason without quoting Claude."""
        proposal, printed = self.run_step(log)
        self.assertEqual(proposal, WITHHELD)
        self.assertIn(f"proposal withheld: {reason}", printed)
        for text in (REPAIR["explanation"], "@extractor", *unquoted):
            self.assertNotIn(text, printed)

    def test_a_clean_proposal_passes_through_unchanged(self):
        for returned in (REPAIR, DECLINE):
            self.assertEqual(self.run_step(session(returned=returned)), (returned, ""))

    def test_a_session_that_read_outside_its_inputs_is_withheld(self):
        for name, args in (("Read", {"file_path": "/proc/self/environ"}), ("Read", {"file_path": "../x"}),
                           ("Read", {"file_path": f"{WORKSPACE}/context/../../x"}), ("Grep", {"pattern": "x", "path": "/home/runner"}),
                           ("Glob", {"pattern": "*", "path": ".."})):
            with self.subTest(args):
                self.assert_withheld(session((name, args)), f"Claude's {name} call reached outside the repair inputs",
                                     *(value for value in args.values() if len(value) > 3))

    def test_a_session_that_used_another_tool_is_withheld(self):
        self.assert_withheld(session(("Bash", {"command": "env"})), "Claude used a tool that is not allowed: Bash", "env")

    def test_a_made_up_tool_name_is_not_repeated(self):
        self.assert_withheld(session((TOKEN, {})), "Claude used a tool that is not allowed: (name not shown)", "sk-ant")

    def test_a_missing_or_unreadable_log_is_withheld(self):
        self.assert_withheld(None, "Claude's session log is missing")
        self.assert_withheld("", "Claude's session log is not JSON")
        self.assert_withheld(session(("Read", "/proc/self/environ")), "the session log could not be checked", "environ", "Traceback")

    def test_a_credential_is_withheld(self):
        for field in ("explanation", "parser"):
            for token in (TOKEN, "ghs_" + "x" * 36, "y" * 40):
                with self.subTest(field=field, token=token):
                    returned = {**REPAIR, field: f"{REPAIR[field]} {token}"}
                    self.assert_withheld(session(returned=returned), f"the {field} looks like it holds a credential", token)

    def test_nothing_is_passed_on_if_nothing_usable_was_returned(self):
        without = {key: REPAIR[key] for key in ("decision", "parser")}
        for returned in (None, {}, without, {**REPAIR, "note": TOKEN}, {**REPAIR, "decision": TOKEN}, {**REPAIR, "parser": [TOKEN]}):
            with self.subTest(returned):
                self.assertEqual(self.run_step(session(returned=returned)),
                                 (None, "Claude returned no proposal in the expected form\n"))
        self.assertIsNone(self.run_step(session()[:-1])[0])  # it ended without a result

    def test_repair_takes_the_withheld_proposal_as_a_decline(self):
        result, text = repair.try_proposal("demo", WITHHELD)
        self.assertEqual((result["status"], result["explanation"], text), ("declined", WITHHELD["explanation"], None))
        schema = json.loads((ROOT / "schema/repair.schema.json").read_text(encoding="utf-8"))
        self.assertEqual((FIELDS, FIELDS), (set(schema["required"]), set(schema["properties"])))


class SessionCheckTest(unittest.TestCase):
    def test_each_job_may_read_only_its_own_instructions(self):
        for path, instructions, allowed in (("claude-review.md", "claude-review.md", True), ("claude-repair.md", "claude-review.md", False),
                                            ("claude-repair.md", "claude-repair.md", True), ("claude-review.md", "claude-repair.md", False)):
            self.assertIs(inside(path, WORKSPACE, instructions), allowed, (path, instructions))

    def test_no_current_parser_looks_like_a_credential(self):
        """A repair keeps most of the parser it replaces, so this would withhold every repair of that parser."""
        parsers = (ROOT / "scripts/extractors.py").read_text(encoding="utf-8")
        for tool in re.findall(r'^@extractor\("([^"]+)"\)', parsers, re.M):
            with self.subTest(tool):
                self.assertFalse(looks_like_credential(parser_source(parsers, tool)))


if __name__ == "__main__":
    unittest.main()
