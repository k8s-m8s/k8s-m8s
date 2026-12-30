"""Offline tests of the parsers in scripts/extractors.py, one Case for each tool.

Each parser reads a made-up page in the format its upstream uses today, and must stop when the page changes in a way
it doesn't know. An automated repair may change only the parser, and has to pass these tests. So a page that must be
read is in today's format, which a repair keeps reading, and a change that must stop the parser is nonsense that no
upstream would write.
"""

import dataclasses
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import extractors  # noqa: E402
from changes import claims  # noqa: E402
from common import TOOLS_DIR, load_yaml, release_label  # noqa: E402
from extractors import UpstreamChanged  # noqa: E402
from validate import is_under  # noqa: E402


@dataclasses.dataclass
class Case:
    """What a parser finds upstream, the entries it makes of it, and the changes it must stop on."""

    files: dict  # path: text
    entries: dict  # an entry's label: its claims, in the words changes.claims() uses
    stops: dict  # what changes: (text in the files, its replacement)


def run(tool, case):
    """The entries the tool's parser returns, reading the case's files instead of GitHub."""
    def read(repo, sha, path):
        if path not in case.files:
            raise urllib.error.HTTPError(path, 404, "Not Found", None, None)
        return case.files[path]
    with mock.patch.multiple(extractors, read=read, commit_sha=lambda repo, ref="HEAD": ref,
                             file_commit=lambda *_: "c" * 40):
        return extractors.EXTRACTORS[tool]()


def changed(case, change):
    old, new = change
    assert any(old in text for text in case.files.values()), f"no file has {old!r}"
    return dataclasses.replace(case, files={path: text.replace(old, new) for path, text in case.files.items()})


CASES = {
    "velero": Case(
        files={"README.md": """
| Velero version | Expected Kubernetes version compatibility | Tested on Kubernetes version |
|----------------|-------------------------------------------|------------------------------|
| 3.19           | 1.18-latest                               | 1.36.5 and 1.37.1            |
| 3.18           | 1.18-1.35                                 | 1.33.7, 1.34.1, and 1.35.0   |
"""},
        entries={
            "3.19": 'tested on 1.36.5 and 1.37.1; stated 1.18 to latest ("Expected Kubernetes version compatibility")',
            "3.18": 'tested on 1.33.7, 1.34.1 and 1.35.0; stated 1.18 to 1.35 ("Expected Kubernetes version compatibility")',
        },
        stops={
            "the expected column's header": ("Expected Kubernetes version compatibility", "<b>Nonsense</b>"),
            "the tested column's header": ("Tested on Kubernetes version", "Tested on nonsense"),
            "an unknown range": ("1.18-latest", "1.18 nonsense"),
        }),
    "metrics-server": Case(
        files={"README.md": """
Metrics Server | Metrics API group/version | Supported Kubernetes version
---------------|---------------------------|-----------------------------
3.9.x          | `metrics.k8s.io/v1beta1`  | 1.34+
3.5.x          | `metrics.k8s.io/v1beta1`  | *1.8+
3.3.x          | `metrics.k8s.io/v1beta1`  | 1.8-1.21
"""},
        entries={
            "3.9": 'stated 1.34 to latest ("Supported Kubernetes version")',
            "3.5": 'stated 1.8 to latest ("Supported Kubernetes version")',
            "3.3": 'stated 1.8 to 1.21 ("Supported Kubernetes version")',
        },
        stops={
            "the Kubernetes column's header": ("Supported Kubernetes version", "<b>Nonsense</b>"),
            "an unknown range": ("1.34+", "1.34 nonsense"),
        }),
    "cert-manager": Case(
        files={"content/docs/releases/README.md": """
## Currently supported releases

| Release  | Release Date | End of Life     | [Supported Kubernetes / OpenShift Versions][s] | [Tested Kubernetes Versions][test] |
|:--------:|:------------:|:---------------:|:----------------------------------------------:|:----------------------------------:|
| [3.22][] | Dec 17, 2026 | Release of 3.24 | 1.34 → 1.38 / 4.21 → 5.0                       | 1.34 → 1.37                        |

## Upcoming releases

| Release  | Release Date | End of Life     | [Supported Kubernetes / OpenShift Versions][s] | [Tested Kubernetes Versions][test] |
|:--------:|:------------:|:---------------:|:----------------------------------------------:|:----------------------------------:|
| 3.23     | ~Apr 2027    | Release of 3.25 | TBD                                            | TBD                                |

## Long Term Support Releases

| Release      | Vendor   | End of Life |
|:------------:|:--------:|:-----------:|
| 3.17 LTS     | [Demo][] | Feb 03 2027 |

## Old cert-manager releases

| Release      | Release Date | EOL          | Compatible Kubernetes versions | Compatible OpenShift versions |
|--------------|:------------:|:------------:|:------------------------------:|:-----------------------------:|
| [3.20][]     | Mar 10, 2026 | Dec 17, 2026 | 1.32 → 1.35                    | 4.19 → 4.21                   |
| [3.12 LTS][] | May 19, 2023 | May 19, 2025 | 1.22 → 1.32                    | 4.9 → 4.16                    |
"""},
        entries={
            "3.22": 'tested on 1.34, 1.35, 1.36 and 1.37; stated 1.34 to 1.38 ("Supported Kubernetes / OpenShift Versions")',
            "3.20": 'stated 1.32 to 1.35 ("Compatible Kubernetes versions")',
            "3.12": 'stated 1.22 to 1.32 ("Compatible Kubernetes versions")',
        },
        stops={
            "the supported column's header": ("Supported Kubernetes / OpenShift Versions", "Nonsense"),
            "an unknown range": ("1.32 → 1.35", "1.32 nonsense"),
        }),
}


class ParserTest(unittest.TestCase):
    def test_each_parser_reads_todays_format(self):
        for tool, case in CASES.items():
            with self.subTest(tool):
                releases = run(tool, case)
                self.assertEqual([(release_label(r), claims(r)) for r in releases], list(case.entries.items()))
                data = load_yaml(TOOLS_DIR / f"{tool}.yaml")
                allowed = [data["repo"], *data.get("official_sources", [])]
                self.assertTrue(all(any(is_under(r["source"], prefix) for prefix in allowed) for r in releases))

    def test_each_parser_stops_on_what_it_does_not_know(self):
        for tool, case in CASES.items():
            for what, change in case.stops.items():
                with self.subTest(tool=tool, change=what), self.assertRaises(UpstreamChanged):
                    run(tool, changed(case, change))


if __name__ == "__main__":
    unittest.main()
