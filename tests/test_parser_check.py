"""Unit tests for parser_check.py: what an automated repair may change in extractors.py."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from parser_check import check_parser, parser_source, replace  # noqa: E402

PARSERS = (ROOT / "scripts/extractors.py").read_text(encoding="utf-8")
TOOLS = re.findall(r'^@extractor\("([^"]+)"\)', PARSERS, re.M)


def velero(body, before="", signature="velero()"):
    return f'{before}@extractor("velero")\ndef {signature}:\n' + "".join(f"    {line}\n" for line in body.split("\n"))


class CurrentParsersTest(unittest.TestCase):
    def test_every_current_parser_is_allowed(self):
        self.assertEqual(sorted(TOOLS), sorted(p.stem for p in (ROOT / "data/tools").glob("*.yaml")))
        for tool in TOOLS:
            with self.subTest(tool):
                self.assertEqual(check_parser(PARSERS, PARSERS, tool), [])

    def test_a_parser_comes_with_what_is_named_after_it(self):
        text = ('DEMO_WORDING = "a"\n\n\ndef demo_rows(text):\n    return text\n\n\ndef demonstrate():\n    return 1\n\n\n'
                '@extractor("demo")\ndef demo():\n    return demo_rows(DEMO_WORDING)\n\n\n'
                'def demo_x_rows():\n    return 2\n\n\n@extractor("demo-x")\ndef demo_x():\n    return demo_x_rows()\n')
        self.assertEqual(parser_source(text, "demo"),
                         'DEMO_WORDING = "a"\n\n\ndef demo_rows(text):\n    return text\n\n\n'
                         '@extractor("demo")\ndef demo():\n    return demo_rows(DEMO_WORDING)\n')
        self.assertIn("def demo_x_rows", parser_source(text, "demo-x"))

    def test_putting_a_parser_back_changes_nothing_else(self):
        for tool in TOOLS:
            with self.subTest(tool):
                text = replace(PARSERS, tool, parser_source(PARSERS, tool))
                self.assertEqual(check_parser(PARSERS, text, tool), [])
                compile(text, "extractors.py", "exec")


class ReplacementTest(unittest.TestCase):
    def check(self, proposal, tool="velero"):
        return check_parser(PARSERS, replace(PARSERS, tool, proposal), tool)

    def test_an_ordinary_change_is_allowed(self):
        self.assertEqual(self.check(velero('rows = velero_rows(read("o/r", commit_sha("o/r"), "README.md"))\n'
                                           'need(rows, VELERO_TITLE)\nreturn [r for r in rows if r]',
                                           before='VELERO_TITLE = "Title"\n\n\ndef velero_rows(text):\n'
                                                  '    return [m.group(1) for m in re.finditer("a(b)", text)]\n\n\n')), [])

    def test_code_outside_the_allowed_subset_is_refused(self):
        refused = {
            "import": "import os\nreturn []",
            "import from": "from os import environ\nreturn []",
            "open": 'return open("/etc/passwd")',
            "eval": 'return eval("1")',
            "getattr": 'return getattr(re, "x")',
            "dunder attribute": "return ().__class__",
            "environment": "return re.os.environ",
            "network": 'return urllib.request.urlopen("https://example.com")',
            "unsafe yaml": 'return yaml.load("", Loader=yaml.UnsafeLoader)',
            "format": 'return "{0}".format(re)',
            "global": "global EXTRACTORS\nreturn []",
            "another parser's registration": 'extractor("rook")(len)\nreturn []',
            "the registry": "EXTRACTORS.clear()\nreturn []",
            "the request cache": "return _cache",
            "the API directly": 'return api("user")',
            "attribute assignment": "read.error = 1\nreturn []",
            "class": "class A: pass\nreturn []",
            "bare except": "try:\n    return []\nexcept:\n    return []",
            "broad except": "try:\n    return []\nexcept Exception:\n    return []",
            "hiding a changed page": "try:\n    return []\nexcept UpstreamChanged:\n    return []",
            "finally": "try:\n    return []\nfinally:\n    return []",
            "another exception": 'raise ValueError("x")',
            "a name that is local only elsewhere": "def velero_inner():\n    os = 1\n    return os\nreturn os",
            "its own need": "def need(a, b):\n    return None\nreturn []",
            "need as a variable": "need = max\nreturn []",
            "need as an argument": "return [(lambda need: need(1))(str)]",
            "need as a loop variable": "return [need for need in [max]]",
            "need as a caught error": "try:\n    return []\nexcept yaml.YAMLError as need:\n    return []",
            "UpstreamChanged as a variable": "UpstreamChanged = str\nreturn []",
            "read in an expression": "return [(read := 1)]",
            "annotation": "def inner(a: read(1, 2, 3)): return a\nreturn []",
            "power": "return 9 ** 9 ** 9",
            "invisible characters": 'return "a\u202eb"',
            "too long": "\n".join(["x = 1"] * 160) + "\nreturn []",
        }
        for case, body in refused.items():
            with self.subTest(case):
                self.assertNotEqual(self.check(velero(body)), [])

    def test_nothing_may_run_when_the_file_is_loaded(self):
        for case, proposal in {
            "constant": velero("return []", before='VELERO_TEXT = read("o/r", "HEAD", "x")\n'),
            "default argument": velero("return []", signature='velero(text=read("o/r", "HEAD", "x"))'),
            "decorator": velero("return []", before='@need\ndef velero_rows():\n    return []\n\n\n'),
        }.items():
            with self.subTest(case):
                self.assertNotEqual(self.check(proposal), [])

    def test_a_proposal_holds_only_the_parser(self):
        for case, proposal in {
            "import": "import os\n" + velero("return []"),
            "import on the same line": velero("return []", before="VELERO_A = 1; import os\n"),
            "a decorator that does more": '@extractor("velero", x=read("o/r", "HEAD", "x"))\ndef velero():\n    return []\n',
            "a shared helper": velero("return []", before="def need(a, b):\n    pass\n\n\n"),
            "another parser": velero("return []") + '\n\n@extractor("rook")\ndef rook():\n    return []\n',
            "another tool": '@extractor("rook")\ndef rook():\n    return []\n',
            "not Python": velero("return ["),
            "nothing": "",
        }.items():
            with self.subTest(case), self.assertRaises(ValueError):
                replace(PARSERS, "velero", proposal)

    def test_changes_elsewhere_in_the_file_are_found(self):
        for case, (old, new) in {
            "a shared helper": ("def need(condition, message):\n    if not condition:", "def need(condition, message):\n    if False:"),
            "another parser": ("def rook():\n", "def rook():\n    return []\n"),
            "a comment": ("# --- networking", "# --- Networking"),
            "an import": ("import yaml\n", "import yaml\nimport socket\n"),
            "an import after a constant": ("EXTRACTORS = {}\n", "EXTRACTORS = {}; import socket\n"),
        }.items():
            with self.subTest(case):
                self.assertEqual(PARSERS.count(old), 1)
                self.assertIn("something other than the velero parser changed",
                              " ".join(check_parser(PARSERS, PARSERS.replace(old, new), "velero")))


if __name__ == "__main__":
    unittest.main()
