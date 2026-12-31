---
description: "The k8s-m8s compatibility data as JSON: every tool's recorded claims, the Kubernetes window and a ready-made matrix, with schemas."
---

# Data downloads

The data behind this site as JSON, rebuilt every time the data changes, including after each daily check.

- [`data/v2/index.json`](data/v2/index.json), schema [`index.schema.json`](schema/v2/index.schema.json)<br>
  Every tool, with its title, category, data file, page and "last checked" date, plus a matrix: each current version's level on each Kubernetes version in the window.
- `data/v2/tools/<name>.json`, for example [`velero.json`](data/v2/tools/velero.json), schema [`tool.schema.json`](schema/v2/tool.schema.json)<br>
  One tool's data file, converted from its YAML one to one: every recorded version, what upstream states, the source at the recorded commit, and history.
- [`data/v2/kubernetes.json`](data/v2/kubernetes.json), schema [`kubernetes.schema.json`](schema/v2/kubernetes.schema.json)<br>
  The Kubernetes window: the latest four minor versions, newest first, and where they were read from.

All URLs are under `https://docs.k8s-m8s.io/`. The files have no build timestamps and their keys are sorted, so a file changes only when its data does.

## The matrix in `index.json`

Each tool's `matrix` lists its current versions, newest first. A row has:

- the `version` or `version_range` of the entry in the tool's data file, and the `label` this site shows for it
- one cell per Kubernetes minor in the window. Its `level` is `tested`, `unsupported`, `stated` or `unknown`, in that order of precedence (see [how to read this](how-to-read.md)). A `tested` cell also lists the Kubernetes versions upstream states it tested. A `stated` cell has a `minimum` if that is all upstream gave ("1.16 or later") and it did not name this Kubernetes version; this site shows it as "minimum only". An `unknown` cell has a `stated_from_patch` if upstream states this Kubernetes version, but only from that patch release on; this site shows it as "stated from patch 1.14.6". It has a `stated_max` if what upstream stated ends before this Kubernetes version, or a `stated_min` if it starts after it; this site shows it as "above range" or "below range". That is the end of upstream's range, not a claim that the tool does not work. If upstream gives no range and only lists versions it tested, the cell has a `tested_max` where the newest of them is older than this Kubernetes version.
- a `source_url`: the link to its upstream statement at the recorded commit, as on the tool's page

The matrix is computed by the same code as this site's pages. It also covers versions that would read `unknown` on every minor, which the matrix page leaves out. The top-level `categories` lists each category's `name` and `title`, in the site's order.

For example, every tool version stated as unsupported on the newest Kubernetes minor:

```bash
curl -s https://docs.k8s-m8s.io/data/v2/index.json | jq -r '
  .kubernetes.window[0] as $k
  | .tools[] | .title as $t
  | .matrix[] | select(.kubernetes[$k].level == "unsupported")
  | "\($t) \(.label)"'
```

## Versions

The `v2` in each path is the version of this format. Within `v2`, changes are additive only: new optional fields and new category values. Removing, renaming or retyping a field, or changing what a field means, starts `v3` at new paths. The previous version is then still published for at least six months.

Validate against the schemas rather than assuming a fixed set of categories or fields.

`v2` replaced `v1` in December 2026. `v1` is still published until at least 2027-06-30, at `data/v1/` with its schemas at `schema/v1/`. It is the same data, except that `kubernetes.window` and each matrix row's `kubernetes` list only the newest three minors, that a cell has only its `level` and `tested`, and that a tool file has no `stated.from_patch`. To move to `v2`, change `v1` to `v2` in each URL, including `$schema`, and allow a fourth minor.

## License

The data is licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). To credit it, cite "k8s-m8s contributors" with a link to <https://docs.k8s-m8s.io/>. `index.json` repeats this in its `license` and `attribution` fields.
