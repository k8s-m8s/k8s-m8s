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
sys.path.insert(0, str(Path(__file__).resolve().parent))

import extractors  # noqa: E402
from changes import claims  # noqa: E402
from common import TOOLS_DIR, load_yaml, release_label  # noqa: E402
from extractors import EXTRACTORS, UpstreamChanged, minor_list, table_rows, table_under, tables_under, versioned  # noqa: E402
from validate import is_under  # noqa: E402


@dataclasses.dataclass
class Case:
    """What a parser finds upstream, the entries it makes of it, and the changes it must stop on."""

    files: dict  # path: text, or "branch:path" for a file that differs between branches
    entries: dict  # an entry's label: its claims, in the words changes.claims() uses
    stops: dict  # what changes: (text upstream, its replacement), or the fields of the case to replace
    folders: dict = dataclasses.field(default_factory=dict)  # path: the names in that folder
    branches: list = dataclasses.field(default_factory=list)
    releases: list = dataclasses.field(default_factory=list)  # {"tag_name": ..., "body": ...}
    untagged: tuple = ()  # the tags that don't exist yet


def run(tool, case):
    """The entries the tool's parser returns, reading the case instead of GitHub."""
    def read(repo, sha, path):
        for name in (f"{sha}:{path}", path):
            if name in case.files:
                return case.files[name]
        raise urllib.error.HTTPError(path, 404, "Not Found", None, None)

    def paged(path):
        if path.endswith("/branches"):
            return [{"name": name, "commit": {"sha": name}} for name in case.branches]
        return [{"prerelease": False, "draft": False, **release} for release in case.releases]
    with mock.patch.multiple(extractors, read=read, paged=paged, commit_sha=lambda repo, ref="HEAD": ref,
                             file_commit=lambda *_: "c" * 40, has_tag=lambda repo, tag: tag not in case.untagged,
                             listdir=lambda repo, sha, path: case.folders[path]):
        return EXTRACTORS[tool]()


def changed(case, change):
    if isinstance(change, dict):
        return dataclasses.replace(case, **change)
    old, new = change
    bodies = [release.get("body", "") for release in case.releases]
    assert any(old in text for text in [*case.files.values(), *bodies]), f"nothing upstream has {old!r}"
    return dataclasses.replace(
        case, files={path: text.replace(old, new) for path, text in case.files.items()},
        releases=[{**release, "body": body.replace(old, new)} for release, body in zip(case.releases, bodies)])


CASES = {
    "velero": Case(
        files={"README.md": """
| Velero version | Expected Kubernetes version compatibility | Tested on Kubernetes version |
|----------------|-------------------------------------------|------------------------------|
| 3.20           | 1.18-latest                               |                              |
| 3.19           | 1.18-latest                               | 1.36.5 and 1.37.1            |
| 3.18           | 1.18-1.35                                 | 1.33.7, 1.34, and 1.35.0     |
"""},
        entries={
            "3.20": 'stated 1.18 to latest ("Expected Kubernetes version compatibility")',
            "3.19": 'tested on 1.36.5 and 1.37.1; stated 1.18 to latest ("Expected Kubernetes version compatibility")',
            "3.18": 'tested on 1.33.7, 1.34 and 1.35.0; stated 1.18 to 1.35 ("Expected Kubernetes version compatibility")',
        },
        stops={
            "the expected column's header": ("Expected Kubernetes version compatibility", "<b>Nonsense</b>"),
            "the tested column's header": ("Tested on Kubernetes version", "Tested on nonsense"),
            "an unknown version": ("| 3.19 ", "| 3.19 nonsense "),
            "an unknown range": ("1.18-1.35", "1.18 nonsense"),
            "an unknown tested version": ("1.36.5 and 1.37.1", "1.36.5 and 1.37.1 (nonsense)"),
        }),
    "strimzi": Case(
        files={f"release-{branch}.x:documentation/shared/attributes.adoc": f"""
// Kubernetes versions
:KubernetesVersion: {minimum} and later

// Something else
""" for branch, minimum in (("3.1", "1.30"), ("3.10", "1.32"))},
        branches=["main", "release-0.46.x", "release-3.1.x", "release-3.10.x", "release-3.11.x"],
        untagged=("3.11.0",),
        entries={"3.10": 'stated 1.32 to latest ("Kubernetes versions")', "3.1": 'stated 1.30 to latest ("Kubernetes versions")'},
        stops={
            "the comment above the attribute": ("// Kubernetes versions", "// Nonsense"),
            "the attribute": (":KubernetesVersion:", ":Nonsense:"),
            "an unknown version": ("1.32 and later", "1.32 nonsense"),
        }),
    "zalando-postgres-operator": Case(
        files={"README.md": """
## Supported Postgres & K8s versions

| Release   | Postgres versions | K8s versions      | Golang  |
| :-------- | :---------------: | :---------------: | :-----: |
| v3.10.0   | 14 &rarr; 18      | 1.29+             | 1.26.4  |
| v3.9.1    | 13 &rarr; 17      | 1.27+             | 1.25.3  |

## Getting started
"""},
        entries={"3.10.0": 'stated 1.29 to latest ("Supported Postgres & K8s versions")',
                 "3.9.1": 'stated 1.27 to latest ("Supported Postgres & K8s versions")'},
        stops={
            "the section's heading": ("## Supported Postgres & K8s versions", "## Nonsense"),
            "the header": ("| K8s versions ", "| Nonsense "),
            "an unknown version": ("| v3.10.0 ", "| nonsense "),
            "an unknown Kubernetes version": ("1.29+", "1.29+ nonsense"),
            "a row without its leading pipe": ("| v3.9.1 ", "v3.9.1 "),
        }),
    "eck": Case(
        files={f"{branch}:README.md": f"""
Supported versions:

* Kubernetes {versions}
* OpenShift 4.16-4.22
""" for branch, versions in (("3.9", "1.31-1.35"), ("3.10", "1.32-1.36"))},
        branches=["main", "2.16", "3.9", "3.10", "3.11"],
        untagged=("v3.11.0",),
        entries={"3.10": 'stated 1.32 to 1.36 ("Supported versions")', "3.9": 'stated 1.31 to 1.35 ("Supported versions")'},
        stops={
            "the line above the list": ("Supported versions:", "Nonsense:"),
            "an unknown range": ("1.32-1.36", "1.32-1.36 (nonsense)"),
            "something else first": ("* Kubernetes 1.32", "* Nonsense\n* Kubernetes 1.32"),
        }),
    "rook": Case(
        files={f"release-{branch}:Documentation/Getting-Started/Prerequisites/prerequisites.md":
               f"\nKubernetes versions **v{low}** through **v{high}** are supported.\n"
               for branch, low, high in (("1.30", "1.31", "1.36"), ("3.0", "1.32", "1.37"))},
        branches=["master", "release-1.14", "release-1.30", "release-3.0", "release-3.1"],
        untagged=("v3.1.0",),
        entries={"3.0": 'stated 1.32 to 1.37 ("are supported")', "1.30": 'stated 1.31 to 1.36 ("are supported")'},
        stops={
            "the sentence": ("are supported", "are nonsense"),
            "an unknown version": ("**v1.37**", "**v1.37** (nonsense)"),
        }),
    "longhorn": Case(
        files={f"content/docs/{folder}/best-practices.md": f"""
The following versions have been tested with Longhorn v{{{{< current-version >}}}}.

| Release | Released     | End-of-life
|---------|--------------| -----------
| {newest}    | 17 Dec 2025  | 28 Feb 2027
| 1.33    | 11 Dec 2024  | 28 Feb 2026

Referenced to nothing.
""" for folder, newest in (("3.13.1", "1.35"), ("3.14.0", "1.36"), ("archives/3.12.0", "1.34"))},
        folders={"content/docs": ["3.13.1", "3.14.0", "_index.md", "archives"],
                 "content/docs/archives": ["1.5.0", "3.12.0", "_index.md"]},
        releases=[{"tag_name": tag} for tag in ("v3.13.1", "v3.12.0", "v1.5.0")],  # 3.14.0 is not out, 1.5.0 has no page
        entries={"3.13.1": "tested on 1.33 and 1.35", "3.12.0": "tested on 1.33 and 1.34"},
        stops={
            "the sentence on tested versions": ("have been tested with", "are nonsense with"),
            "the header": ("| Release |", "| Nonsense |"),
            "an unknown Kubernetes version": ("| 1.33 ", "| 1.33 (nonsense) "),
            "a folder with another kind of name": {"folders": {"content/docs": ["3.13.1", "nonsense-3.15"], "content/docs/archives": []}},
            "no documentation of a release": {"folders": {"content/docs": ["nonsense"], "content/docs/archives": []}},
        }),
    "cilium": Case(
        files={f"v{branch}:Documentation/network/kubernetes/compatibility.rst": f"""
All Kubernetes versions listed are e2e tested.

+------------------------+---------------------------+----------------------------------+
| k8s Version            | k8s NetworkPolicy API     | CiliumNetworkPolicy              |
+------------------------+---------------------------+----------------------------------+
|                        |                           | ``demo`` has a                   |
| {versions} | * `demo`_                 | :term:`Demo`                     |
+------------------------+---------------------------+----------------------------------+

Something else.
""" for branch, versions in (("1.30", "1.34, 1.35, 1.36, 1.37"), ("3.0", "1.35, 1.36, 1.37      "))},
        branches=["main", "v1.14", "v1.30", "v3.0", "v3.1"],
        untagged=("v3.1.0",),
        entries={"3.0": "tested on 1.35, 1.36 and 1.37", "1.30": "tested on 1.34, 1.35, 1.36 and 1.37"},
        stops={
            "the sentence on tested versions": ("are e2e tested", "are nonsense"),
            "the header": ("| k8s Version ", "| Nonsense "),
            "an unknown version": ("1.35, 1.36, 1.37 ", "1.35, 1.36, nonsense "),
            "a second row": ("\n\nSomething else.", "\n| 1.38                   | * `demo`_                 |                                  |\n\n"),
            "a list that goes on in the next line": ("|                        |", "| 1.33,                  |"),
        }),
    "contour": Case(
        files={"site/content/resources/compatibility-matrix.md": """
| Contour Version | Tested Envoy Version | Tested Kubernetes Versions | Gateway API Version |
| --------------- | :------------------- | -------------------------- | --------------------|
| main            | [1.41.0][86]         | 1.38, 1.37, 1.36    | [1.3.0][113]        |
| 3.34.0          | [1.40.2][85]         | 1.37, 1.36, 1.35    | [1.3.0][113]        |
| 3.9.1           | [1.15.1][2]          | 1.18, 1.17, 1.16    | N/A                 |
"""},
        entries={"3.34.0": "tested on 1.35, 1.36 and 1.37", "3.9.1": "tested on 1.16, 1.17 and 1.18"},
        stops={
            "the header": ("Tested Kubernetes Versions", "Nonsense"),
            "an unknown version": ("| 3.34.0 ", "| 3.34 nonsense "),
            "an unknown Kubernetes version": ("1.37, 1.36, 1.35", "1.37 (nonsense), 1.36, 1.35"),
        }),
    "envoy-gateway": Case(
        files={"site/content/en/news/releases/matrix.md": """
This is unlike the Kubernetes column, which lists a range of tested versions.

| Envoy Gateway version | Envoy Proxy version         | Rate Limit version | Gateway API version | Kubernetes version  | End of Life |
| --------------------- | --------------------------- | ------------------ | ------------------- | ------------------- | ----------- |
| latest                | **dev-latest**              | **master**         | **v1.7.0**          | v1.36, v1.37, v1.38 | n/a         |
| v3.10                 | **distroless-v1.40.x**      | **5ae0682e**       | **v1.6.1**          | v1.35, v1.36, v1.37 | 2027/05/05  |
| v3.2                  | **v1.23-latest**            |                    | **v0.5.1**          | v1.24               | 2023/04/20  |
"""},
        entries={"3.10": "tested on 1.35, 1.36 and 1.37", "3.2": "tested on 1.24"},
        stops={
            "the sentence on tested versions": ("a range of tested versions", "nonsense"),
            "the header": ("| Kubernetes version ", "| Nonsense "),
            "an unknown version": ("| v3.10 ", "| nonsense "),
            "an unknown Kubernetes version": ("v1.35, v1.36, v1.37", "v1.35, v1.36, v1.37 (nonsense)"),
        }),
    "nginx-gateway-fabric": Case(
        files={"README.md": """
## Technical Specifications

The following table lists the software versions NGINX Gateway Fabric supports. Only the latest patch release for each minor version is shown.

| NGINX Gateway Fabric | Gateway API | Kubernetes | NGINX OSS  |
|----------------------|-------------|------------|------------|
| Edge                 | 1.7.1       | 1.33+      | 1.31.11    |
| 3.10.2               | 1.7.0       | 1.32+      | 1.31.11    |
| 3.9.1                | 1.6.3       | 1.25+      | 1.31.7     |

## Something else
"""},
        entries={"3.10.2": 'stated 1.32 to latest ("software versions NGINX Gateway Fabric supports")',
                 "3.9.1": 'stated 1.25 to latest ("software versions NGINX Gateway Fabric supports")'},
        stops={
            "the section's heading": ("## Technical Specifications", "## Nonsense"),
            "the sentence above the table": ("lists the software versions", "lists the nonsense"),
            "the header": ("| Kubernetes |", "| Nonsense   |"),
            "an unknown version": ("| 3.10.2 ", "| 3.10 nonsense "),
            "an unknown Kubernetes version": ("| 1.32+ ", "| 1.32+ nonsense "),
            "a row cut short": ("| 3.9.1                | 1.6.3       | 1.25+      | 1.31.7     |", "| 3.9.1 |"),
            "a row without its leading pipe": ("| 3.9.1 ", "3.9.1 "),
        }),
    "external-dns": Case(
        files={"README.md": """
## Kubernetes version compatibility

| ExternalDNS                  |      ≤ 3.9.x       | ≥ 3.10.x and ≤ 3.17.x |      ≥ 3.18.x      |
| ---------------------------- | :----------------: | :-------------------: | :----------------: |
| Kubernetes ≤ 1.18            | :white_check_mark: |          :x:          |        :x:         |
| Kubernetes 1.19 and 1.20     | :white_check_mark: |  :white_check_mark:   |        :x:         |
| Kubernetes 1.21              | :white_check_mark: |  :white_check_mark:   | :white_check_mark: |
| Kubernetes ≥ 1.22 and ≤ 1.32 |        :x:         |  :white_check_mark:   | :white_check_mark: |
| Kubernetes ≥ 1.33            |        :x:         |          :x:          | :white_check_mark: |

## Contributing
"""},
        entries={
            "3.9 and earlier": 'stated up to 1.21 ("Kubernetes version compatibility"); unsupported on 1.22 to latest',
            "3.10 to 3.17": 'stated 1.19 to 1.32 ("Kubernetes version compatibility"); unsupported on up to 1.18 and 1.33 to latest',
            "3.18 and later": 'stated 1.21 to latest ("Kubernetes version compatibility"); unsupported on up to 1.20',
        },
        stops={
            "the section's heading": ("## Kubernetes version compatibility", "## Nonsense"),
            "the header": ("| ExternalDNS ", "| Nonsense "),
            "an unknown band": ("≥ 3.18.x", "≥ 3.18.x (nonsense)"),
            "an unknown mark": (":x:", ":nonsense:"),
            "an unknown row": ("| Kubernetes 1.21 ", "| Nonsense 1.21 "),
            "an unknown Kubernetes band": ("Kubernetes 1.21 ", "Kubernetes 1.21 nonsense "),
            "Kubernetes rows with a gap between them": ("Kubernetes 1.21 ", "Kubernetes 1.99 "),
            "a pair with a gap in it": ("1.19 and 1.20", "1.19 and 1.99"),
            "two compatible ranges": ("1.21              | :white_check_mark: |  :white_check_mark: ",
                                      "1.21              | :white_check_mark: |          :x:         "),
        }),
    "istio": Case(
        files={"layouts/shortcodes/support_status_table.html": "<th>Supported Kubernetes Versions</th>",
               "data/compatibility/supportStatus.yml": """
- version: "master"
  supported: "No, development only"
  k8sVersions: ["1.35", "1.36", "1.37"]
- version: "3.32"
  supported: "Yes"
  k8sVersions: ["1.33", "1.34", "1.35"]
  testedK8sVersions: ["1.28"]
- version: "3.30"
  supported: "No"
  k8sVersions: ["1.32"]
"""},
        entries={"3.32": 'stated 1.33 to 1.35 ("Supported Kubernetes Versions")',
                 "3.30": 'stated 1.32 ("Supported Kubernetes Versions")'},
        stops={
            "the column's heading": ("Supported Kubernetes Versions", "Nonsense"),
            "an unknown version": ('"3.32"', '"3.32 nonsense"'),
            "a version without quotes, read as 3.3": ('"3.30"', "3.30"),
            "no Kubernetes versions": ('["1.32"]', "[]"),
            "an unknown Kubernetes version": ('"1.33"', '"1.33 nonsense"'),
            "a gap in the Kubernetes versions": ('"1.34"', '"1.99"'),
            "something other than a list": ('- version: "master"', 'nonsense:\n- version: "master"'),
        }),
    "linkerd": Case(
        files={"linkerd.io/content/docs/reference/k8s-versions.md": """---
title: Supported Kubernetes Versions
---

| Linkerd Version | Minimum Kubernetes Version | Maximum Kubernetes Version |
| --------------- | -------------------------- | -------------------------- |
| `2.90`          | `1.29`                     | `1.34`                     |
| `2.91`          | `1.31`                     | `1.36`                     |
"""},
        entries={"2.90": 'stated 1.29 to 1.34 ("Supported Kubernetes Versions")',
                 "2.91": 'stated 1.31 to 1.36 ("Supported Kubernetes Versions")'},
        stops={
            "the page's title": ("title: Supported Kubernetes Versions", "title: Nonsense"),
            "the header": ("Maximum Kubernetes Version", "Nonsense"),
            "an unknown version": ("`2.91`", "`2.91` nonsense"),
            "an unknown Kubernetes version": ("`1.36`", "`1.36` nonsense"),
            "a range that runs backwards": ("`1.36`", "`1.1`"),
            "a row without its leading pipe": ("| `2.91` ", "`2.91` "),
        }),
    "calico": Case(
        files={f"calico_versioned_docs/version-{version}/_includes/partials/_system-requirements.mdx": f"""
#### Supported versions

We test $[prodname] $[version] against the following Kubernetes versions. Other versions may work.

* 1.34
* {newest}
{too_old}
#### CNI plug-in enabled

* something else
""" for version, newest, too_old in (
            ("3.31", "1.35", "\nDue to changes, $[prodname] will not work\non Kubernetes v1.20 or below. v1.21 may work.\n"),
            ("3.32", "1.36", "\nNewer versions may also work.\n"), ("3.33", "1.37", ""))},
        folders={"calico_versioned_docs": [".gitkeep", "version-3.31", "version-3.32", "version-3.33"]},
        untagged=("v3.33.0",),
        entries={"3.31": "tested on 1.34 and 1.35; unsupported on up to 1.20", "3.32": "tested on 1.34 and 1.36"},
        stops={
            "the sentence on tested versions": ("We test $[prodname]", "Nonsense $[prodname]"),
            "an unknown Kubernetes version": ("* 1.36", "* 1.36 (nonsense)"),
            "an item with another bullet": ("* 1.36", "- 1.36"),
            "an item cut off from the list": ("* 1.36", "\n* 1.36"),
            "no list": ("* 1.34\n* 1.36\n", ""),
            "what it will not work on": ("v1.20 or below", "nonsense"),
            "a folder with another kind of name": {"folders": {"calico_versioned_docs": ["version-3.32", "nonsense-3.34"]}},
        }),
    "aws-load-balancer-controller": Case(
        files={"docs/deploy/installation.md": """
## Supported Kubernetes versions
* AWS Load Balancer Controller v3.0.0~v3.1.3 requires Kubernetes 1.15-1.21
* AWS Load Balancer Controller v3.4.0+ requires Kubernetes 1.19+
* AWS Load Balancer Controller v3.6.0+ requires Kubernetes 1.22+

## Deployment considerations
"""},
        entries={"3.6 and later": 'stated 1.22 to latest ("Supported Kubernetes versions")',
                 "3.4 to 3.5": 'stated 1.19 to latest ("Supported Kubernetes versions")',
                 "3.0.0 to 3.1.3": 'stated 1.15 to 1.21 ("Supported Kubernetes versions")'},
        stops={
            "the section's heading": ("## Supported Kubernetes versions", "## Nonsense"),
            "an unknown line": ("v3.6.0+ requires", "v3.6.0+ nonsense"),
            "an unknown Kubernetes version": ("1.22+", "1.22+ (nonsense)"),
            "a line with another bullet": ("* AWS Load Balancer Controller v3.6.0+", "- AWS Load Balancer Controller v3.6.0+"),
            "lines out of order": ("v3.6.0+", "v3.2.0+"),
        }),
    "haproxy-kubernetes-ingress": Case(
        files={"documentation/lifecycle.md": """
| Version | GA | EOL | HAProxy | *k8s min | *k8s max |
| -:|:-:|:-:|:-:|:-:|:-:|
| **4.2** | 2027-06 | 2028-07 | 4.2 | 1.36 | 1.38 |
| **4.0** | 2026-11 | 2028-01 | 4.0 | 1.35 | 1.37 |
| **3.9** | 2025-12 | 2027-01 | 3.9 | 1.32 | 1.33 |

> for specific version of controller, only k8s versions that are thoroughly tested with that version are listed
"""},
        untagged=("v4.2.0",),
        entries={"4.0": "tested on 1.35, 1.36 and 1.37", "3.9": "tested on 1.32 and 1.33"},
        stops={
            "the note on tested versions": ("thoroughly tested", "nonsense"),
            "the header": ("*k8s max", "nonsense"),
            "an unknown version": ("**4.0**", "**4.0** nonsense"),
            "an unknown Kubernetes version": ("| 1.37 |", "| 1.37 nonsense |"),
            "a row cut short": ("| 3.9 | 1.32 | 1.33 |", "| 3.9 | 1.32 |"),
            "a row without its leading pipe": ("| **3.9**", "**3.9**"),
        }),
    "kong-ingress-controller": Case(
        files={"app/kubernetes-ingress-controller/version-compatibility.md": """
### General

The following table presents the general compatibility of {{site.kic_product_name}} with specific Kubernetes versions.

{% version_compatibility_table %}
product: "Demo"
versions:
  - "3.90"
  - "3.91"
  - "3.92"
compatible_product: Kubernetes
compatible_versions:
  "1.36": ["3.91", "3.92"]
  "1.35": ["3.90", "3.91"]
  "1.34": ["3.90"]
{% endversion_compatibility_table %}

### Something else
"""},
        untagged=("v3.92.0",),
        entries={"3.91": 'stated 1.35 to 1.36 ("general compatibility")', "3.90": 'stated 1.34 to 1.35 ("general compatibility")'},
        stops={
            "the section's heading": ("### General", "### Nonsense"),
            "the sentence above the table": ("presents the general compatibility", "presents nonsense"),
            "the table's tags": ("{% version_compatibility_table %}", "{% nonsense %}"),
            "a table for something else": ("compatible_product: Kubernetes", "compatible_product: Nonsense"),
            "an unknown Kubernetes version": ('"1.36":', '"1.36 nonsense":'),
            "an unknown version": ('- "3.91"', '- "3.91 nonsense"'),
            "a version missing from the list of versions": ('["3.91", "3.92"]', '["3.91", "3.92", "3.99"]'),
            "a gap in the Kubernetes versions": ('"1.35":', '"1.99":'),
        }),
    "helm": Case(
        files={"docs/topics/version_skew.mdx": """
| Helm Version | Supported Kubernetes Versions |
|--------------|-------------------------------|
| 4.9.x        | 1.37.x - 1.34.x               |
""", "versioned_docs/version-3/topics/version_skew.md": """
| Helm Version | Supported Kubernetes Versions |
|--------------|-------------------------------|
| 3.99.x       | 1.37.x - 1.34.x               |
| 2.99.x       | 1.16.x - 1.15.x               |
"""},
        entries={"4.9": 'stated 1.34 to 1.37 ("Supported Kubernetes Versions")',
                 "3.99": 'stated 1.34 to 1.37 ("Supported Kubernetes Versions")',
                 "2.99": 'stated 1.15 to 1.16 ("Supported Kubernetes Versions")'},
        stops={
            "the header": ("Supported Kubernetes Versions", "Nonsense"),
            "an unknown version": ("| 4.9.x ", "| 4.9.x nonsense "),
            "an unknown range": ("1.16.x - 1.15.x", "1.16.x nonsense"),
            "a range that runs backwards": ("1.16.x - 1.15.x", "1.15.x - 1.16.x"),
            "a version that is listed twice": ("| 3.99.x ", "| 4.9.x "),
            "a row without its leading pipe": ("| 2.99.x ", "2.99.x "),
        }),
    "argo-cd": Case(
        files={f"release-{branch}:docs/operator-manual/tested-kubernetes-versions.md": f"""
| Argo CD version | Kubernetes versions |
|-----------------|---------------------|
| {branch} | {versions} |
| 2.14 | v1.31, v1.30 |
""" for branch, versions in (("3.10", "v1.37, v1.36, v1.35"), ("3.0", "v1.32, v1.31"))},
        branches=["master", "release-2.14", "release-3.0", "release-3.10", "release-3.11"],
        untagged=("v3.11.0",),
        entries={"3.10": "tested on 1.35, 1.36 and 1.37", "3.0": "tested on 1.31 and 1.32"},
        stops={
            "the header": ("Kubernetes versions", "Nonsense"),
            "no row of its own": ("| 3.10 |", "| 3.99 |"),
            "an unknown version": ("| 2.14 |", "| nonsense |"),
            "an unknown Kubernetes version": ("v1.37, v1.36", "v1.37 (nonsense), v1.36"),
        }),
    "flux": Case(
        files={},
        releases=[{"tag_name": tag, "body": body} for tag, body in (
            ("v3.0.0", """
This release is compatible with the following Kubernetes versions:

| Kubernetes version | Minimum required |
|--------------------|------------------|
| `v1.36`            | `>= 1.36.1`      |
| `v1.37`            | `>= 1.37.0`      |

| Type | Project |
|------|---------|
| Demo | Demo    |
"""),
            ("v2.10.1", "A patch release."), ("v2.10.0", """
This release is compatible with the following Kubernetes versions:

| Kubernetes version | Minimum required |
|--------------------|------------------|
| `v1.33`            | `>= 1.32.0`      |
| `v1.34`            | `>= 1.34.1`      |
| `v1.35`            | `>= 1.35.0`      |
"""), ("v2.0.0-rc.5", "A release candidate."), ("v0.41.0", "Older."))],
        entries={"3.0": 'stated 1.36 to 1.37 ("compatible with the following Kubernetes versions")',
                 "2.10": 'stated 1.33 to 1.35 ("compatible with the following Kubernetes versions")'},
        stops={
            "the sentence before the table": ("compatible with the following", "nonsense with the following"),
            "the header": ("Kubernetes version |", "Nonsense |"),
            "an unknown Kubernetes version": ("`v1.37` ", "`v1.37` nonsense "),
            "an unknown minimum": ("`>= 1.37.0`", "nonsense"),
            "a gap in the Kubernetes versions": ("`v1.34` ", "`v1.99` "),
            "an unknown release tag": {"releases": [{"tag_name": "nonsense-3.1.0", "body": ""}]},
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

## OpenShift

| OpenShift versions | Kubernetes version |
|:------------------:|--------------------|
| 4.21               | 1.34               |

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
            "the tested column's header": ("Tested Kubernetes Versions", "Nonsense"),
            "the old releases' header": ("Compatible Kubernetes versions", "Nonsense"),
            "a table of releases with another header": ("| Vendor   |", "| Nonsense |"),
            "an unknown current version": ("[3.22][]", "[3.22][] nonsense"),
            "an unknown supported range": ("1.34 → 1.38 / 4.21 → 5.0", "1.34 → 1.38 nonsense / 4.21 → 5.0"),
            "an unknown tested range": ("| 1.34 → 1.37 ", "| 1.34 → 1.37 nonsense "),
            "an upcoming release with only one range": ("TBD                                            |", "1.35 → 1.38 / 4.21 → 5.0 |"),
            "an unknown old version": ("[3.20][]", "[3.20][] nonsense"),
            "an unknown old range": ("1.32 → 1.35", "1.32 nonsense"),
        }),
    "external-secrets": Case(
        files={"docs/introduction/stability-support.md": """
| ESO Version | Kubernetes Version | Release Date | End of Life    |
|-------------|--------------------|--------------|----------------|
| 3.10        | 1.37               | Dec 18, 2026 | Next release   |
| 3.8         | 1.35-1.36          | Jul 18, 2026 | Aug 07, 2026   |
| 3.4.1       | 1.34-1.35          | Apr 28, 2026 | May 15, 2026   |
| 3.3.x       | 1.19 → 1.31        | Jan 21, 2025 | Feb 4, 2025    |

| Provider | Stability |
|----------|----------:|
| Demo     |    stable |
"""},
        entries={"3.10": 'stated 1.37 ("Kubernetes Version")', "3.8": 'stated 1.35 to 1.36 ("Kubernetes Version")',
                 "3.4.1": 'stated 1.34 to 1.35 ("Kubernetes Version")', "3.3": 'stated 1.19 to 1.31 ("Kubernetes Version")'},
        stops={
            "the header": ("| Kubernetes Version ", "| Nonsense "),
            "an unknown version": ("| 3.8 ", "| 3.8 nonsense "),
            "an unknown range": ("1.35-1.36", "1.35 nonsense"),
            "a row cut off from the table": ("| 3.4.1 ", "\n| 3.4.1 "),
        }),
    "vault-secrets-operator": Case(
        files={"CHANGELOG.md": """
## 3.7.0 (January 3rd, 2027)

Build:
* Test with K8s 1.38.0

## 3.6.0 (September 23rd, 2026)

Build:
* Test with Vault 2.1.1, 1.21.11
* Test with K8s 1.37.0, 1.36.4, 1.35.8

## 3.5.1 (August 11th, 2026)

Build:
* Test with Vault 2.0.4

## 3.5.0 (July 23rd, 2026)

Build:
* Test with K8s 1.36.1, 1.35.5

## 3.2.0 (January 12th, 2026)

* CI: test against k8s 1.35 + update changelog
"""},
        untagged=("v3.7.0",),
        entries={"3.6.0": "tested on 1.35.8, 1.36.4 and 1.37.0", "3.5.0": "tested on 1.35.5 and 1.36.1"},  # the others have no such line
        stops={
            "an unknown Kubernetes version": ("1.37.0, 1.36.4", "1.37.0 (nonsense), 1.36.4"),
            "other words for the same line": ("* Test with K8s 1.37.0", "* Tested nonsense on Kubernetes 1.37.0"),
            "the line under another heading": ("Build:", "Nonsense:"),
            "the line twice": ("* Test with Vault 2.1.1, 1.21.11", "* Test with K8s 1.33.1"),
            "an unknown heading": ("## 3.6.0 (September 23rd, 2026)", "## 3.6.0 nonsense"),
            "no such line in any release": ("Test with K8s", "Nonsense"),
        }),
    "keda": Case(
        files={f"content/docs/{folder}/operate/cluster.md": f"""
This compatibility matrix shows the Kubernetes versions tested for each KEDA version:

| KEDA  | Kubernetes    |
| ----- | ------------- |
{own}| v3.10 | v1.34 - v1.36 |
| v3.9  | v1.33 - v1.35 |

| Deployment | CPU |
| ---------- | --- |
| Demo       | 1   |
""" for folder, own in (("3.11", "| v3.11 | TBD |\n"), ("3.10", ""), ("3.9", "nonsense that is never read"))},
        folders={"content/docs": ["3.9", "3.10", "3.11", "_index.md"]},  # the row for 3.11 is not filled in yet
        entries={"3.10": "tested on 1.34, 1.35 and 1.36", "3.9": "tested on 1.33, 1.34 and 1.35"},
        stops={
            "the sentence on tested versions": ("versions tested for each", "nonsense for each"),
            "the header": ("| KEDA  |", "| Nonsense |"),
            "an unknown version": ("| v3.9 ", "| nonsense "),
            "an unknown range": ("v1.33 - v1.35", "v1.33 to nonsense"),
            "a folder with another kind of name": {"folders": {"content/docs": ["3.10", "nonsense-3.12"]}},
            "no row that is filled in": {"folders": {"content/docs": ["3.11"]}},
        }),
    "opentelemetry-operator": Case(
        files={"docs/getting-started/compatibility.md": """
The matrix below precisely shows the supported Kubernetes versions for each operator release.

| OpenTelemetry Operator | Kubernetes     | Cert-Manager | Prometheus-Operator   |
|------------------------|----------------|--------------|-----------------------|
| v3.165.0               | v1.25 to v1.37 | v1           | v0.94.2               |
| v3.120.0               | N/A            | v1           | v0.76.0               |
| v3.99.0                | v1.23 to v1.29 | v1           | v0.71.2               |

[demo]: https://demo.example
"""},
        entries={"3.165.0": 'stated 1.25 to 1.37 ("supported Kubernetes versions")',
                 "3.99.0": 'stated 1.23 to 1.29 ("supported Kubernetes versions")'},
        stops={
            "the sentence above the matrix": ("precisely shows", "nonsense"),
            "the header": ("| Kubernetes     |", "| Nonsense       |"),
            "an unknown version": ("| v3.165.0 ", "| nonsense "),
            "an unknown range": ("v1.25 to v1.37", "v1.25 to v1.37 (nonsense)"),
            "a range that runs backwards": ("v1.25 to v1.37", "v1.37 to v1.25"),
            "a row cut short": ("| v1           | v0.71.2               |", "|"),
            "a row without its leading pipe": ("| v3.99.0 ", "v3.99.0 "),
        }),
    "metrics-server": Case(
        files={"README.md": """
Metrics Server | Metrics API group/version | Supported Kubernetes version
---------------|---------------------------|-----------------------------
3.9.x          | `metrics.k8s.io/v1beta1`  | 1.34+
3.5.x          | `metrics.k8s.io/v1beta1`  | *1.8+
3.3.x          | `metrics.k8s.io/v1beta1`  | 1.8-1.21

*Kubernetes versions lower than v1.16 require passing a flag

Quantity | Cluster threshold
---------|------------------
#Nodes   | 100
"""},
        entries={
            "3.9": 'stated 1.34 to latest ("Supported Kubernetes version")',
            "3.5": 'stated 1.8 to latest ("Supported Kubernetes version")',
            "3.3": 'stated 1.8 to 1.21 ("Supported Kubernetes version")',
        },
        stops={
            "the Kubernetes column's header": ("Supported Kubernetes version", "<b>Nonsense</b>"),
            "an unknown version": ("3.9.x ", "3.9 nonsense "),
            "an unknown range": ("1.34+", "1.34+ nonsense"),
            "the footnote on marked versions": ("*Kubernetes versions lower than", "*Nonsense lower than"),
        }),
    "prometheus-operator": Case(
        files={"Documentation/getting-started/compatibility.md": """
## Kubernetes

Due to something, prometheus-operator >= v0.84.0 requires Kubernetes >= v1.25.0 (or v1.23.0 with a feature gate).

Releases before v0.84.0 require Kubernetes >= v1.16.0.

Something else about Kubernetes.

## Prometheus
"""},
        entries={"0.84 and later": 'stated 1.25 to latest ("requires Kubernetes")',
                 "0.83 and earlier": 'stated 1.16 to latest ("require Kubernetes")'},
        stops={
            "the section's heading": ("## Kubernetes", "## Nonsense"),
            "the sentence on current releases": ("prometheus-operator >= v0.84.0", "prometheus-operator >= v0.99.0"),
            "the sentence on earlier releases": ("Releases before v0.84.0", "Releases before nonsense"),
            "an unknown Kubernetes version": (">= v1.16.0.", ">= nonsense."),
            "a sentence on other releases": ("Something else about", "Version 99 requires"),
        }),
    "tekton-pipelines": Case(
        files={"README.md": """
### Required Kubernetes Version

- Starting from the v3.24.x release of Tekton: **Kubernetes version 1.18 or later**
- Starting from the v3.27.x release of Tekton: **Kubernetes version 1.19 or later**

### Read the docs
"""},
        entries={"3.27 and later": 'stated 1.19 to latest ("Required Kubernetes Version")',
                 "3.24 to 3.26": 'stated 1.18 to latest ("Required Kubernetes Version")'},
        stops={
            "the section's heading": ("### Required Kubernetes Version", "### Nonsense"),
            "an unknown line": ("- Starting from the v3.27.x release", "- Nonsense from the v3.27.x release"),
            "an unknown Kubernetes version": ("1.19 or later", "1.19 or nonsense"),
            "a line with another bullet": ("- Starting from the v3.27.x", "* Starting from the v3.27.x"),
            "lines out of order": ("v3.27.x", "v3.9.x"),
        }),
    "kube-prometheus": Case(
        files={"README.md": """
## Compatibility

The following Kubernetes versions are supported and work as we test against these versions in their respective branches.

| kube-prometheus stack                      | Kubernetes 1.35 | Kubernetes 1.36 | Kubernetes 1.37 |
|--------------------------------------------|-----------------|-----------------|-----------------|
| [`release-3.18`](https://demo.example/318) | ✔               | ✔               | x               |
| [`release-3.19`](https://demo.example/319) | x               | ✔               | ✔               |
| [`main`](https://demo.example/main)        | x               | x               | ✔               |

## Quickstart
"""},
        entries={"3.18": 'stated 1.35 to 1.36 ("Compatibility")', "3.19": 'stated 1.36 to 1.37 ("Compatibility")'},
        stops={
            "the section's heading": ("## Compatibility", "## Nonsense"),
            "the sentence above the grid": ("are supported and work", "are nonsense"),
            "the first column's header": ("| kube-prometheus stack ", "| Nonsense "),
            "an unknown column": ("Kubernetes 1.37", "Nonsense"),
            "an unknown version": ("`release-3.19`", "`release-3.19 nonsense`"),
            "an unknown mark": ("| x               | ✔               | ✔               |", "| nonsense        | ✔               | ✔               |"),
            "a gap in the ticks": ("| ✔               | ✔               | x               |", "| ✔               | x               | ✔               |"),
            "a row without its leading pipe": ("| [`release-3.19`]", "[`release-3.19`]"),
        }),
    "cluster-autoscaler": Case(
        files={"cluster-autoscaler/README.md": """
The below combinations have been tested on GCP.

| Kubernetes Version | CA Version               | Chart Version |
|--------------------|--------------------------|---------------|
| 1.37.x             | 1.37.x                   |9.60.0+        |
| 1.29.X             | 1.29.X                   |               |
| 1.7.X              | 0.6.X                    |               |
| 1.6.X              | 0.5.X, 0.6.X<sup>*</sup> |               |

<sup>*</sup>A footnote.
"""},
        entries={"1.37": "tested on 1.37", "1.29": "tested on 1.29", "0.6": "tested on 1.6 and 1.7", "0.5": "tested on 1.6"},
        stops={
            "the sentence on tested combinations": ("have been tested on GCP", "are nonsense"),
            "the header": ("| CA Version ", "| Nonsense "),
            "an unknown Kubernetes version": ("| 1.37.x ", "| 1.37 nonsense "),
            "an unknown version": ("| 0.6.X ", "| 0.6 nonsense "),
            "a second version with the footnote": ("| 0.6.X ", "| 0.6.X<sup>*</sup> "),
        }),
    "vertical-pod-autoscaler": Case(
        files={"vertical-pod-autoscaler/docs/installation.md": """
## Compatibility

| VPA version     | Kubernetes version |
| --------------- | ------------------ |
| 3.8.x           | 1.36 – 1.38        |
| 3.7.x           | 1.35 – 1.37        |

## Something else
"""},
        entries={"3.8": 'stated 1.36 to 1.38 ("Compatibility")', "3.7": 'stated 1.35 to 1.37 ("Compatibility")'},
        stops={
            "the section's heading": ("## Compatibility", "## Nonsense"),
            "the header": ("| Kubernetes version ", "| Nonsense "),
            "an unknown version": ("| 3.8.x ", "| 3.8.x nonsense "),
            "an unknown range": ("1.36 – 1.38", "1.36 – 1.38 (nonsense)"),
            "a row without its leading pipe": ("| 3.7.x ", "3.7.x "),
        }),
    "argo-workflows": Case(
        files={f"release-{branch}:docs/tested-kubernetes-versions.md": f"""# Tested Kubernetes Versions

This version is tested under Kubernetes {versions}.
""" for branch, versions in (("3.6", "v1.28.13 and v1.31.0"), ("4.10", "v1.34.9 and v1.36.2"))},
        branches=["main", "release-3.5", "release-3.6", "release-4.10", "release-4.11"],
        untagged=("v4.11.0",),
        entries={"4.10": "tested on 1.34.9 and 1.36.2", "3.6": "tested on 1.28.13 and 1.31.0"},
        stops={
            "the sentence": ("is tested under", "is nonsense under"),
            "an unknown version": ("v1.36.2.", "v1.36.2 (nonsense)."),
            "a third version": ("v1.34.9 and", "v1.34.9, v1.35.1 and"),
        }),
    "cluster-api": Case(
        files={"docs/book/src/reference/versions.md": """
### Core provider (`cluster-api-controller`)

The following table defines the support matrix for the Cluster API core provider.

|                  | v3.13, _Maintenance Mode_ | v3.14             |
|------------------|---------------------------|-------------------|
| Kubernetes v1.34 | ✓ (only workload)         |                   |
| Kubernetes v1.35 | ✓                         | ✓ (only workload) |
| Kubernetes v1.36 | ✓                         | ✓                 |
| Kubernetes v1.37 | ✓ >= v3.13.6              | ✓                 |

### Something else
"""},
        entries={"3.13": 'stated 1.35 to 1.36, from patch 3.13.6 also 1.37 ("support matrix")',
                 "3.14": 'stated 1.36 to 1.37 ("support matrix")'},
        stops={
            "the section's heading": ("### Core provider", "### Nonsense"),
            "the sentence above the matrix": ("defines the support matrix", "defines nonsense"),
            "the first column's header": ("|                  | v3.13", "| Nonsense         | v3.13"),
            "an unknown column": ("| v3.14 ", "| v3.14 nonsense "),
            "an unknown row": ("| Kubernetes v1.36 |", "| Nonsense v1.36   |"),
            "an unknown cell": ("✓ (only workload)", "✓ (nonsense)"),
            "a patch release of another version": ("✓ >= v3.13.6", "✓ >= v3.12.6"),
            "a patch release for an older Kubernetes": ("| Kubernetes v1.34 | ✓ (only workload)         |", "| Kubernetes v1.34 | ✓ >= v3.13.6              |"),
            "a version with only a patch release": ("| Kubernetes v1.35 | ✓                         | ✓ (only workload) |\n| Kubernetes v1.36 | ✓                         |", "| Kubernetes v1.36 | ✓ >= v3.13.5              |"),
            "a gap in the ticks": ("| Kubernetes v1.36 |", "| Kubernetes v1.99 |"),
            "a row without its leading pipe": ("| Kubernetes v1.37 ", "Kubernetes v1.37 "),
        }),
    "kubevirt": Case(
        files={"releases/k8s-support-matrix.md": """# KubeVirt to Kubernetes version support matrix

| KubeVirt version | 1.36               | 1.35               | 1.34<sup>EOL</sup> |
|------------------|--------------------|--------------------|--------------------|
|              3.9 | ✓                  | ✓                  | -                  |
|              3.8 | -                  | ✓                  | EOL                |

Note: _EOL_ means that the Kubernetes version was supported by KubeVirt but has reached end of life.
"""},
        entries={"3.9": 'stated 1.35 to 1.36 ("KubeVirt to Kubernetes version support matrix")',
                 "3.8": 'stated 1.34 to 1.35 ("KubeVirt to Kubernetes version support matrix")'},
        stops={
            "the page's title": ("# KubeVirt to Kubernetes version support matrix", "# Nonsense"),
            "the note on EOL": ("was supported by KubeVirt", "was nonsense"),
            "the first column's header": ("| KubeVirt version |", "| Nonsense         |"),
            "an unknown column": ("| 1.35 ", "| 1.35 nonsense "),
            "an unknown version": ("|              3.9 |", "|     3.9 nonsense |"),
            "an unknown mark": ("| EOL                |", "| nonsense           |"),
            "a gap in the ticks": ("|              3.8 | -                  | ✓                  |", "|              3.8 | ✓                  | -                  |"),
            "a row without its leading pipe": ("|              3.8 |", "3.8 |"),
        }),
    "node-feature-discovery": Case(
        files={f"release-{branch}:docs/reference/versions.md": f"""
## Kubernetes compatibility

Node Feature Discovery is compatible with Kubernetes v{minimum} and later.
""" for branch, minimum in (("0.16", "1.21"), ("3.20", "1.24"))},
        branches=["master", "release-0.15", "release-0.16", "release-3.20", "release-3.21"],
        untagged=("v3.21.0",),
        entries={"3.20": 'stated 1.24 to latest ("Kubernetes compatibility")', "0.16": 'stated 1.21 to latest ("Kubernetes compatibility")'},
        stops={
            "the section's heading": ("## Kubernetes compatibility", "## Nonsense"),
            "the sentence": ("is compatible with", "is nonsense with"),
            "an unknown version": ("v1.24 and later.", "v1.24 and later (nonsense)."),
        }),
    "gpu-operator": Case(
        files={"repo.toml": """
project = "container-toolkit"
version = "9.9"

project = "gpu-operator"
name = "Demo"
version = "36.7"  # a comment
""", **{f"{branch}:gpu-operator/platform-support.rst": f"""
Supported Operating Systems and Kubernetes Platforms
****************************************************

The GPU Operator has been validated with the following operating systems and Kubernetes platforms:

.. list-table::
    :header-rows: 1

    * - | Operating
        | System
      - Kubernetes |fn1|_
      - K3s

    * - Demo Linux 26.04
      - {versions}
      - 1.30---1.31

    * - Demo Linux 24.04 |fn2|_
      - {versions}
      -

    * - Demo CoreOS
      -
      -

.. _something-else:
""" for branch, versions in (("HEAD", "1.33---1.37"), ("release-36.3", "1.32---1.36"))},
               "release-35.10:gpu-operator/platform-support.rst": """
Supported Operating Systems and Kubernetes Platforms
----------------------------------------------------

.. _fn1: #kubernetes-version
.. |fn1| replace:: :sup:`1`
.. _fn4: #k8s-version
.. |fn4| replace:: :sup:`4`

The GPU Operator has been validated in the following scenarios:

.. tab-set::

  .. tab-item:: Bare Metal

    .. list-table::
       :header-rows: 1

       * - | Operating
           | System
         - Kubernetes |fn1|_, |fn4|_
         - | Demo
           | K8s |fn4|_

       * - Demo Linux 24.04
         - 1.30---1.35
         - 1.33---1.35

       * - Demo CoreOS
         -
         -

    .. _kubernetes-version:

    :sup:`1`
    The Kubernetes community only supports the last three minor releases.

    .. _k8s-version:

    :sup:`4`
    Kubernetes v1.35 support was added in v35.10.1 and later.

    .. note::

      Something else.

  .. tab-item:: Cloud Service Providers

    Kubernetes v1.35 support was added in v35.10.1 and later.
"""},
        branches=["main", "release-25.3", "release-35.10", "release-36.3", "release-36.8"],
        untagged=("v36.8.0",),
        entries={"36.7": 'stated 1.33 to 1.37 ("validated")', "36.3": 'stated 1.32 to 1.36 ("validated")',
                 "35.10": 'stated 1.30 to 1.34, from patch 35.10.1 also 1.35 ("validated")'},
        stops={
            "the section's heading": ("Supported Operating Systems and", "Nonsense and"),
            "the sentence above the table": ("has been validated", "is nonsense"),
            "the Kubernetes column": ("- Kubernetes |fn1|_", "- Nonsense |fn1|_"),
            "another footnote on that column": ("- Kubernetes |fn1|_", "- Kubernetes |fn9|_"),
            "an unknown range": ("1.33---1.37", "1.33 nonsense"),
            "different ranges": ("26.04\n      - 1.33---1.37", "26.04\n      - 1.33---1.99"),
            "the version main documents": ('project = "gpu-operator"', 'project = "nonsense"'),
            "a column before the Kubernetes one": ("- Kubernetes |fn1|_, ", "- Nonsense\n         - Kubernetes |fn1|_, "),
            "more in that column's header": ("|fn1|_, |fn4|_", "|fn1|_, |fn4|_\n           | (nonsense)"),
            "a third footnote on that column": ("|fn1|_, |fn4|_", "|fn1|_, |fn4|_, |fn9|_"),
            "a footnote without a link": (".. _fn4: #k8s-version", ".. nonsense"),
            "a footnote's link to nothing": (".. _fn4: #k8s-version", ".. _fn4: #nonsense"),
            "another sentence in the footnote": (":sup:`4`\n    Kubernetes v1.35 support was", ":sup:`4`\n    Kubernetes v1.35 nonsense was"),
            "more in the footnote": ("v35.10.1 and later.\n\n    .. note::", "v35.10.1 and later.\n\n    Nonsense.\n\n    .. note::"),
            "another version's patch release": ("v35.10.1", "v35.9.1"),
            "a first release, which is no condition": ("v35.10.1", "v35.10.0"),
            "a Kubernetes version inside the range": ("Kubernetes v1.35 support", "Kubernetes v1.34 support"),
            "a Kubernetes version beyond the range": ("Kubernetes v1.35 support", "Kubernetes v1.36 support"),
            "a range of that version alone": ("- 1.30---1.35", "- 1.35---1.35"),
        }),
    "spark-operator": Case(
        files={"README.md": """
## Version Matrix

| Operator Version | API Version | Kubernetes Version | Base Spark Version |
| ---------------- | ----------- | ------------------ | ------------------ |
| `v2.90.x`        | `v1beta2`   | 1.33 - 1.35        | `4.2.1`            |
| `v2.1.x`         | `v1beta2`   | 1.31 - 1.32        | `3.5.3`            |
| `v2.0.x`         | `v1beta2`   | 1.16+              | `3.5.2`            |

For `v2.1.x` and later, the Kubernetes Version column lists the versions that the end-to-end tests ran against for that release. `v2.0.x` predates the end-to-end test matrix, so its row shows the minimum version documented at the time.

## Something else
"""},
        entries={"2.90": "tested on 1.33, 1.34 and 1.35", "2.1": "tested on 1.31 and 1.32",
                 "2.0": 'stated 1.16 to latest ("Kubernetes Version")'},
        stops={
            "the section's heading": ("## Version Matrix", "## Nonsense"),
            "the sentence on tested versions": ("the end-to-end tests ran against", "nonsense"),
            "the sentence on the oldest row": ("shows the minimum version", "shows nonsense"),
            "the header": ("| Kubernetes Version ", "| Nonsense "),
            "an unknown version": ("`v2.90.x`", "`v2.90.x` nonsense"),
            "an unknown range": ("1.33 - 1.35", "1.33 - 1.35 (nonsense)"),
            "only a minimum for a later version": ("1.31 - 1.32", "1.31+"),
            "a row without its leading pipe": ("| `v2.1.x` ", "`v2.1.x` "),
        }),
    "kserve": Case(
        files={f"versioned_docs/version-{folder}/admin-guide/kubernetes-deployment.md": f"""
KServe has the following minimum requirements:

- **Kubernetes**: Version {minimum}+
- **Cert Manager**: Version 1.15.0+
""" for folder, minimum in (("3.9", "1.31"), ("3.10", "1.32"), ("3.11", "1.33"))},
        folders={"versioned_docs": ["version-3.9", "version-3.10", "version-3.11"]},
        untagged=("v3.11.0",),
        entries={"3.9": 'stated 1.31 to latest ("minimum requirements")', "3.10": 'stated 1.32 to latest ("minimum requirements")'},
        stops={
            "the line above the list": ("has the following minimum requirements", "has nonsense"),
            "an unknown version": ("Version 1.32+", "Version 1.32+ (nonsense)"),
            "something else first": ("- **Kubernetes**", "- **Nonsense**"),
            "a folder with another kind of name": {"folders": {"versioned_docs": ["version-3.10", "nonsense-3.12"]}},
        }),
    "volcano": Case(
        files={"README.md": """
## Kubernetes compatibility
|                       | Kubernetes 1.37 | Kubernetes 1.36 | Kubernetes 1.35 |
|-----------------------|-----------------|-----------------|-----------------|
| Volcano HEAD (master) | ✓               | ✓               | ✓               |
| Volcano v3.16         | -               | ✓               | ✓               |
| Volcano v3.15         | -               | -               | ✓               |

Key:
* `✓` Volcano and the Kubernetes version are exactly compatible.
""", "docs/user-guide/version-compatibility-archive.md": """
## Complete Compatibility Matrix

|                       | Kubernetes 1.35 | Kubernetes 1.34 | Kubernetes 1.33 |
|-----------------------|-----------------|-----------------|-----------------|
| Volcano v3.15         | ✓               | ✓               | ✓               |
| Volcano v3.14         | +               | ✓               | ✓               |

**Key:**
* `✓` Volcano and the Kubernetes version are exactly compatible.
"""},
        entries={"3.16": 'stated 1.35 to 1.36 ("exactly compatible")', "3.15": 'stated 1.35 ("exactly compatible")',
                 "3.14": 'stated 1.33 to 1.34 ("exactly compatible")'},  # the README's row for 3.15, not the archive's
        stops={
            "the README's heading": ("## Kubernetes compatibility", "## Nonsense"),
            "the archive's heading": ("## Complete Compatibility Matrix", "## Nonsense"),
            "the key": ("are exactly compatible", "are nonsense"),
            "an unknown column": ("Kubernetes 1.36", "Nonsense"),
            "an unknown row": ("| Volcano v3.14 ", "| Nonsense v3.14 "),
            "an unknown mark": ("| +               |", "| nonsense        |"),
            "a gap in the ticks": ("| Volcano v3.16         | -               | ✓               | ✓               |",
                                   "| Volcano v3.16         | ✓               | -               | ✓               |"),
            "a row without its leading pipe": ("| Volcano v3.14 ", "Volcano v3.14 "),
        }),
    "kueue": Case(
        files={f"site/content/en/v{folder}/docs/getting-started/installation.md":
               f"\n- A Kubernetes cluster is running; Version {minimum} or newer version is recommended as only such versions "
               "are officially supported and tested. Something else.\n"
               for folder, minimum in (("3.20", "1.34"), ("3.21", "1.35"), ("3.22", "1.36"))},
        folders={"site/content/en": ["docs", "v3.20", "v3.21", "v3.22"]},
        untagged=("v3.22.0",),
        entries={"3.20": 'stated 1.34 to latest ("officially supported and tested")',
                 "3.21": 'stated 1.35 to latest ("officially supported and tested")'},
        stops={
            "the sentence": ("are officially supported and tested", "are nonsense"),
            "an unknown version": ("1.35 or newer", "1.35 (nonsense) or newer"),
            "a folder with another kind of name": {"folders": {"site/content/en": ["docs", "v3.20", "nonsense-3.23"]}},
        }),
    "talos": Case(
        files={f"public/talos/v{folder}/getting-started/support-matrix.mdx": f"""
| Talos Version | {folder}             | 3.1        |
| ------------- | ---------------- | ---------- |
| Release Date  | 2026-12-15       | 2026-04-30 |
| Kubernetes    | {versions} | 1.33, 1.32 |
| etcd          | 3.6              | 3.5        |
""" for folder, versions in (("3.10", "1.37, 1.36, 1.35"), ("3.11", "1.38, 1.37, 1.36"), ("3.12", "1.38, 1.37, 1.36"))},
        folders={"public/talos": ["overview", "v1.9", "v3.10", "v3.11", "v3.12"]},
        untagged=("v3.12.0",),
        entries={"3.10": 'stated 1.35 to 1.37 ("Support Matrix")', "3.11": 'stated 1.36 to 1.38 ("Support Matrix")'},
        stops={
            "another version in the first column": ("| 3.11             |", "| 3.99             |"),
            "no Kubernetes row": ("| Kubernetes ", "| Nonsense "),
            "a second Kubernetes row": ("| etcd          | 3.6 ", "| Kubernetes    | 1.31 "),
            "an unknown Kubernetes version": ("1.37, 1.36, 1.35", "1.37 (nonsense), 1.36, 1.35"),
            "a gap in the Kubernetes versions": ("1.37, 1.36, 1.35", "1.37, 1.99, 1.35"),
            "a row without its leading pipe": ("| Kubernetes ", "Kubernetes "),
            "a folder with another kind of name": {"folders": {"public/talos": ["v3.10", "nonsense-3.13"]}},
        }),
    "karmada": Case(
        files={"README.md": """
## Kubernetes compatibility

The following table shows compatibility test results for each Karmada version against 3 Kubernetes versions:

|                       | Kubernetes 1.37 | Kubernetes 1.36 | Kubernetes 1.35 |
|-----------------------|-----------------|-----------------|-----------------|
| Karmada v3.18         |                 | +               | ✓               |
| Karmada v3.19         | -               | ✓               | ✓               |
| Karmada HEAD (master) | ✓               | ✓               | ✓               |

Key:
* `✓` Karmada and the Kubernetes version are exactly compatible.

## Meeting
"""},
        entries={"3.18": "tested on 1.35", "3.19": "tested on 1.35 and 1.36"},
        stops={
            "the section's heading": ("## Kubernetes compatibility", "## Nonsense"),
            "the sentence on test results": ("shows compatibility test results", "shows nonsense"),
            "the key": ("are exactly compatible", "are nonsense"),
            "an unknown column": ("Kubernetes 1.36", "Nonsense"),
            "an unknown row": ("| Karmada v3.19 ", "| Nonsense v3.19 "),
            "an unknown mark": ("| +               |", "| nonsense        |"),
            "a row without its leading pipe": ("| Karmada v3.19 ", "Karmada v3.19 "),
        }),
}


# These have tests of their own.
ELSEWHERE = {"cloudnative-pg": "test_extractors.CloudNativePGTest", "consul-k8s": "test_extractors.ConsulTest",
             "karpenter": "test_extractors.KarpenterTest", "kyverno": "test_logic.KyvernoStatementTest"}


class ParserTest(unittest.TestCase):
    def test_every_parser_has_tests(self):
        self.assertEqual(sorted([*CASES, *ELSEWHERE]), sorted(EXTRACTORS), "add a Case for a new parser")
        for tool, case in CASES.items():
            self.assertTrue(case.entries and len(case.stops) > 1, tool)
        for tool, name in ELSEWHERE.items():
            self.assertGreater(unittest.defaultTestLoader.loadTestsFromName(name).countTestCases(), 1, tool)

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

    def test_a_longhorn_page_that_cannot_be_read_is_not_skipped(self):
        """Skipping it would make every entry of that release look like one upstream removed."""
        case = CASES["longhorn"]
        gone = dataclasses.replace(case, files={path: text for path, text in case.files.items() if "3.13.1" not in path})
        with self.assertRaises(urllib.error.HTTPError):
            run("longhorn", gone)


class TableTest(unittest.TestCase):
    """The helpers that read one table and nothing else, and every row of it."""

    PAGE = """
| Other | B |
|---|---|
| x | y |

| [A][1] | `B` |
|:---|---:|
| 1 | |
| 2 | 3 |

Text.
"""

    def test_the_rows_of_the_table_with_that_header(self):
        self.assertEqual(table_under(self.PAGE, ["A", "B"]), [["1", ""], ["2", "3"]])
        self.assertEqual(table_under("A | B\n--|--\n1 | 2", ["A", "B"]), [["1", "2"]])  # GitHub needs no outer pipes
        self.assertEqual(tables_under(self.PAGE * 2, ["A", "B"]), [[["1", ""], ["2", "3"]]] * 2)
        self.assertEqual(tables_under(self.PAGE, ["A", "C"]), [])

    def test_anything_but_whole_rows_stops(self):
        for case, text in {
            "no such table": self.PAGE.replace("[A][1]", "C"),
            "two such tables": self.PAGE * 2,
            "no rows": "| A | B |\n|---|---|\n",
            "no delimiter": self.PAGE.replace("|:---|---:|\n", ""),
            "a short row": self.PAGE.replace("| 2 | 3 |", "| 2 |"),
            "a long row": self.PAGE.replace("| 2 | 3 |", "| 2 | 3 | 4 |"),
            "text that runs on": self.PAGE.replace("| 2 | 3 |\n\n", "| 2 | 3 |\n"),
            "a row cut off by a blank line": self.PAGE.replace("| 2 | 3 |", "\n| 2 | 3 |"),
        }.items():
            with self.subTest(case), self.assertRaises(UpstreamChanged):
                table_under(text, ["A", "B"])

    def test_table_rows_stops_on_a_line_without_its_leading_pipe(self):
        self.assertEqual(table_rows("text\n| 1 | |\n|2|3|\n\ntext | with a pipe\n"), [["1", ""], ["2", "3"]])
        for text in ("| 1 | 2 |\n3 | 4 |\n", "| 1 | 2 |\ntext that runs on\n"):
            with self.subTest(text), self.assertRaises(UpstreamChanged):
                table_rows(text)

    def test_every_item_of_a_list_is_a_minor(self):
        self.assertEqual(minor_list("1.10, 1.9,1.11"), ["1.9", "1.10", "1.11"])
        self.assertEqual(minor_list("v1.37", "v"), ["1.37"])
        for text in ("", "1.37,", "1.37 (preview)", "1.37.1", "v1.37", "2.0", "1.37, 1.37", "1.37 1.36"):
            with self.subTest(text), self.assertRaises(UpstreamChanged):
                minor_list(text)

    def test_a_version_folder_with_another_kind_of_name_stops(self):
        names = [".gitkeep", "_index.md", "archives", "logo-2.png", "v1.9", "v1.10"]
        self.assertEqual(versioned(names, r"v(\d+\.\d+)"), {"1.9": "v1.9", "1.10": "v1.10"})
        for name in ("1.11", "v1.11.x", "version-1.11", "v2"):
            with self.subTest(name), self.assertRaises(UpstreamChanged):
                versioned([*names, name], r"v(\d+\.\d+)")


if __name__ == "__main__":
    unittest.main()
