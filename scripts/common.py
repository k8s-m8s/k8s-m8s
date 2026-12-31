"""Shared helpers for k8s-m8s scripts."""

import html
import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = ROOT / "data" / "tools"
KUBERNETES_FILE = ROOT / "data" / "kubernetes.yaml"
SCHEMA_FILE = ROOT / "schema" / "tool.schema.json"
KUBERNETES_SCHEMA_FILE = ROOT / "schema" / "kubernetes.schema.json"


class _Loader(yaml.SafeLoader):
    """SafeLoader that keeps dates as plain strings."""


_Loader.yaml_implicit_resolvers = {
    key: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:timestamp"]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


if yaml.__with_libyaml__:
    class _FastLoader(yaml.CSafeLoader):
        """_Loader on libyaml: the same resolvers, so the same result, several times faster."""

    _FastLoader.yaml_implicit_resolvers = _Loader.yaml_implicit_resolvers
else:
    _FastLoader = _Loader


def load_yaml(path):
    with open(path, encoding="utf-8") as handle:
        return yaml.load(handle, Loader=_Loader)


def parse_yaml(text):
    """YAML text as load_yaml reads a file (dates stay plain strings), for reading many files from the history."""
    return yaml.load(text, Loader=_FastLoader)


def version_key(version):
    """Sort key for dotted numeric versions such as '1.37' or '1.37.1'."""
    return tuple(int(part) for part in version.split("."))


def minor_of(patch):
    return ".".join(patch.split(".")[:2])


def tool_files():
    return sorted(TOOLS_DIR.glob("*.yaml"))


def load_window():
    data = load_yaml(KUBERNETES_FILE)
    return sorted(data["window"], key=version_key, reverse=True)


def in_range(minor, rng, newest):
    """True if a Kubernetes minor falls in a {min?, max} range; 'latest' means newest."""
    upper = newest if rng["max"] == "latest" else rng["max"]
    if version_key(minor) > version_key(upper):
        return False
    return "min" not in rng or version_key(rng["min"]) <= version_key(minor)


def is_unsupported(release, minor, newest):
    for item in release.get("unsupported", []):
        if item == minor or (isinstance(item, dict) and in_range(minor, item, newest)):
            return True
    return False


def format_range(rng):
    if "min" not in rng:
        return f"up to {rng['max']}"
    if rng["min"] == rng["max"]:
        return rng["min"]
    return f"{rng['min']} to {rng['max']}"


def patch_conditions(stated):
    """[(Kubernetes minor, patch release)] for the minors upstream states only from a patch release of the entry's
    version on, oldest minor first. They are not in the range, because upstream states them for only part of the
    release line."""
    return sorted(stated.get("from_patch", {}).items(), key=lambda item: version_key(item[0]))


def format_stated(stated):
    """A stated range with its patch conditions, as a list: ["1.33 to 1.36", "from patch 1.14.1 also 1.37"]."""
    return [format_range(stated), *(f"from patch {patch} also {minor}" for minor, patch in patch_conditions(stated))]


def release_label(release):
    """Display name of a release entry: its version, or its band of versions."""
    if "version" in release:
        return release["version"]
    band = release["version_range"]
    if "min" in band and "max" in band:
        return f"{band['min']} to {band['max']}"
    if "min" in band:
        return f"{band['min']} and later"
    return f"{band['max']} and earlier"


def version_cell(release):
    """How a page names an entry: its release_label, except that a band of one release line (min equals max)
    reads as that line, not "2.4 to 2.4". release_label stays the entry's key for verify and check_diff."""
    band = release.get("version_range", {})
    if "min" in band and band["min"] == band.get("max"):
        return band["min"]
    return release_label(release)


def is_patch(release):
    return "version" in release and len(release["version"].split(".")) >= 3


def replaced(release, releases):
    """A delisted patch release that a newer patch release of the same minor outlived: one still listed, or one
    delisted later. Upstream still covers that minor, so the page shows it as an earlier patch release, not as a
    claim upstream withdrew. It keeps its own last values; nothing is carried over from the newer patch."""
    if not is_patch(release) or "delisted" not in release:
        return False
    minor, key, gone = minor_of(release["version"]), version_key(release["version"]), str(release["delisted"])
    return any(
        is_patch(other) and minor_of(other["version"]) == minor and version_key(other["version"]) > key
        and ("delisted" not in other or str(other["delisted"]) > gone)
        for other in releases
    )


def release_key(release):
    """Sort key: a band sorts by its upper bound, an open-ended band last."""
    if "version" in release:
        return version_key(release["version"])
    band = release["version_range"]
    return version_key(band["max"]) if "max" in band else (float("inf"),)


# What the site's Markdown gives a meaning. A backslash stops the basic characters. The others belong to extensions
# that Zensical turns on by default (tables, autolinks, emoji, math, keys, highlights), and only a character
# reference stops all of those.
MARKUP = re.compile(r"[\\`*_\[\]<>&{}|~^=+$@#!]|:(?=\S)|(?<=www)\.", re.I)


def md(text):
    """Text from the data as Markdown that shows it as it is, also inside a table cell. Some of it is copied from
    upstream's pages, which anyone upstream can edit."""
    def escape(match):
        char = match[0]
        if char in "<>&":
            return html.escape(char)
        return f"\\{char}" if char in "\\`*_[]" else f"&#{ord(char)};"
    return MARKUP.sub(escape, text)


def ordered(releases):
    """Releases as the data files list them: current newest first, then delisted."""
    current = [r for r in releases if "delisted" not in r]
    delisted = [r for r in releases if "delisted" in r]
    return sorted(current, key=release_key, reverse=True) + sorted(delisted, key=release_key, reverse=True)


def _plain(value):
    """A string as a YAML scalar: unquoted when that is safe, otherwise double-quoted."""
    try:
        if yaml.safe_load(f"k: {value}") == {"k": value}:
            return value
    except yaml.YAMLError:
        pass
    return json.dumps(value, ensure_ascii=False)


def _quoted(version):
    return version if version == "latest" else f'"{version}"'


def _range_lines(rng, indent):
    lines = [f'{indent}min: "{rng["min"]}"'] if "min" in rng else []
    return lines + [f"{indent}max: {_quoted(rng['max'])}"]


RELEASE_FIELDS = {"version", "version_range", "tested", "stated", "unsupported", "source", "source_commit", "verified",
                  "delisted"}
STATED_FIELDS = {"min", "max", "from_patch", "wording"}


def dump_releases(releases):
    """The `releases:` block of a tool file, in the one layout every data file uses. Stops on a field it can't write:
    the daily check rewrites every file with this, and would otherwise drop such a field without a word."""
    lines = []
    for release in releases:
        unknown = (release.keys() - RELEASE_FIELDS) | ((release.get("stated") or {}).keys() - STATED_FIELDS)
        if unknown:
            raise ValueError(f"{release_label(release)}: no layout for {', '.join(sorted(unknown))}")
        if "version" in release:
            lines.append(f'  - version: "{release["version"]}"')
        else:
            lines.append("  - version_range:")
            lines += [f'      {bound}: "{release["version_range"][bound]}"' for bound in ("min", "max") if bound in release["version_range"]]
        if release.get("tested"):
            lines.append("    tested: [" + ", ".join(f'"{v}"' for v in release["tested"]) + "]")
        if release.get("stated"):
            lines.append("    stated:")
            lines += _range_lines(release["stated"], "      ")
            if release["stated"].get("from_patch"):
                lines.append("      from_patch:")
                lines += [f'        "{minor}": "{patch}"' for minor, patch in patch_conditions(release["stated"])]
            lines.append(f"      wording: {_plain(release['stated']['wording'])}")
        if release.get("unsupported"):
            lines.append("    unsupported:")
            for item in release["unsupported"]:
                if isinstance(item, str):
                    lines.append(f'      - "{item}"')
                else:
                    first, *rest = _range_lines(item, "        ")
                    lines += ["      - " + first.strip(), *rest]
        lines.append(f"    source: {release['source']}")
        if "source_commit" in release:
            lines.append(f"    source_commit: {release['source_commit']}")
        lines.append(f"    verified: {release['verified']}")
        if "delisted" in release:
            lines.append(f"    delisted: {release['delisted']}")
    return "\n".join(lines) + "\n"


def write_releases(path, releases):
    """Rewrite a tool file's releases, leaving its header and comments untouched."""
    head, marker, _ = path.read_text(encoding="utf-8").partition("\nreleases:\n")
    if not marker:
        raise ValueError(f"{path.name}: no 'releases:' line")
    path.write_text(head + marker + dump_releases(ordered(releases)), encoding="utf-8")


def cell(release, minor, window):
    """Return (level, detail) for one tool release on one Kubernetes minor.

    Levels, in order of precedence: tested, unsupported, stated, unknown.
    An open-ended stated range ('latest') covers up to the newest minor in the
    window and is never reported as tested.
    """
    tested = sorted(
        (p for p in release.get("tested", []) if minor_of(p) == minor),
        key=version_key,
    )
    if tested:
        return "tested", ", ".join(tested)
    newest = max(window, key=version_key)
    if is_unsupported(release, minor, newest):
        return "unsupported", ""
    stated = release.get("stated")
    if stated and in_range(minor, stated, newest):
        return "stated", ""
    return "unknown", ""


def minimum_only(release, minor, window):
    """The minimum behind a stated cell, if that is all upstream gave: "1.16 or later", read on 1.38.

    None for any other cell, and on the minimum itself, which is a version upstream did name."""
    if cell(release, minor, window)[0] != "stated":
        return None
    stated = release["stated"]
    return stated.get("min") if stated["max"] == "latest" and stated.get("min") != minor else None


def from_patch(release, minor, window):
    """The patch release from which on upstream states an unknown cell's minor: "1.14.6" for "✓ >= v1.14.6". None for
    any other cell. The level stays unknown, because upstream states the minor for only part of the release line."""
    if cell(release, minor, window)[0] != "unknown":
        return None
    return dict(patch_conditions(release.get("stated", {}))).get(minor)


def newest_tested(release, minor, window):
    """The newest Kubernetes minor upstream lists as tested, for an unknown cell of a newer minor. None for any other
    cell, and where upstream gives a range, whose end says more (outside_range). Not "tested up to": some upstreams
    list 1.34 and 1.36 without 1.35."""
    if release.get("stated") or not release.get("tested") or cell(release, minor, window)[0] != "unknown":
        return None
    newest = minor_of(max(release["tested"], key=version_key))
    return newest if version_key(newest) < version_key(minor) else None


def outside_range(release, minor, window):
    """The end of what upstream states that an unknown cell lies beyond: {"stated_max": "1.35"} if that ends before this
    minor, {"stated_min": "1.37"} if it starts after it, {} for any other cell. Minors stated only from a patch release
    on count too.

    This is upstream's own limit, not a claim that the tool does not work there."""
    stated = release.get("stated")
    if not stated or cell(release, minor, window)[0] != "unknown" or from_patch(release, minor, window):
        return {}
    highest = max([stated["max"], *stated.get("from_patch", {})], key=version_key) if stated["max"] != "latest" else None
    if highest and version_key(minor) > version_key(highest):
        return {"stated_max": highest}
    if "min" in stated and version_key(minor) < version_key(stated["min"]):
        return {"stated_min": stated["min"]}
    return {}
