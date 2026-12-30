"""Findings: how a difference from upstream is described, and the machine-readable block of them in
automated pull request bodies.

Kept apart from verify.py so that scripts in jobs that hold secrets can use it without loading the
parsers in extractors.py.
"""

import json
import re

from common import version_key

LEVELS = ("tested", "stated", "unsupported")
CLAIM_FIELDS = (*LEVELS, "source")
MARKER = "<!-- k8s-m8s-findings -->"
_BLOCK = re.compile(re.escape(MARKER) + r"\s*```json\n(.*?)\n```", re.S)


def claims(release):
    """The parts of a release entry that must match upstream, in comparable form."""
    result = {field: release.get(field) for field in CLAIM_FIELDS if release.get(field)}
    if "tested" in result:
        result["tested"] = sorted(result["tested"], key=version_key)
    return result


def snapshot(release):
    """An entry as a finding shows it: its key, claims, commit and delisted date."""
    if release is None:
        return None
    key = {"version": release["version"]} if "version" in release else {"version_range": release["version_range"]}
    extra = {k: release[k] for k in ("source_commit", "delisted") if k in release}
    return {**key, **claims(release), **extra}


def levels_gained(old, new):
    """The claim levels an entry did not have before. In a claim change, a maintainer decides on them (check_diff.py):
    the site then says something new about a version it lists already. A level that upstream no longer states just goes."""
    return [level for level in LEVELS if new.get(level) and not old.get(level)]


def level_change(old, new):
    """The claim levels an entry loses and gains, in words ("no longer tested"), or "" if it keeps the same ones.
    A maintainer decides on both in a parser repair (repair.py), because the new parser may be what lost a level."""
    lost = [f"no longer {level}" for level in LEVELS if old.get(level) and not new.get(level)]
    return ", ".join(lost + [f"now {level}" for level in levels_gained(old, new)])


def changed_fields(old, new):
    old, new = old or {}, new or {}
    return [f for f in (*CLAIM_FIELDS, "delisted") if old.get(f) != new.get(f)]


def finding(tool, label, cls, message, old=None, new=None, fields=None, reason=None, removal=False, removed_commit=None):
    """One classified finding. A removal (an entry becoming delisted) also names
    `removed_commit`: the upstream commit where the row is gone, or None if no
    commit read today shows it."""
    after = new or old or {}
    result = {
        "id": f"{tool}/{label}",
        "tool": tool,
        "version": label,
        "class": cls,
        "fields": fields if fields is not None else changed_fields(old, new),
        "source": after.get("source"),
        "source_commit": after.get("source_commit"),
        "old": old,
        "new": new,
        "message": message,
    }
    if removal:
        result["removed_commit"] = removed_commit
    if reason:
        result["reason"] = reason
    return result


def render(findings, compact=False):
    """The block for a pull request body. compact puts it on one line, for a repair's many entries."""
    form = {"separators": (",", ":")} if compact else {"indent": 2}
    return f"{MARKER}\n```json\n{json.dumps(findings, sort_keys=True, **form)}\n```\n"


def parse(body):
    """The findings list from a pull request body. Raises ValueError unless there is exactly one block."""
    blocks = _BLOCK.findall(body or "")
    if len(blocks) != 1:
        raise ValueError(f"expected one findings block, found {len(blocks)}")
    data = json.loads(blocks[0])
    if not isinstance(data, list) or not all(isinstance(item, dict) and isinstance(item.get("id"), str) for item in data):
        raise ValueError("findings block is not a list of findings with ids")
    return data


def comparable(findings):
    """Findings in a form that stays the same between daily runs while upstream does not change."""
    keep = ("id", "class", "fields", "source", "source_commit", "old", "new")
    return sorted((json.dumps({k: f.get(k) for k in keep}, sort_keys=True) for f in findings))
