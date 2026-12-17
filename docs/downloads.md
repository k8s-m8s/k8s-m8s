---
description: "The k8s-m8s compatibility data as JSON: every tool's recorded claims, the Kubernetes window and a ready-made matrix, with schemas."
---

# Data downloads

The data behind this site is published as JSON. It is rebuilt with the site every time the data changes, including after each daily check. Nothing needs cloning or parsing YAML.

- [`data/v2/index.json`](data/v2/index.json), schema [`index.schema.json`](schema/v2/index.schema.json)<br>
  Every tool, with its title, category, data file, page and "last checked" date, plus a matrix: each current version's level on each Kubernetes version in the window.
- `data/v2/tools/<name>.json`, for example [`velero.json`](data/v2/tools/velero.json), schema [`tool.schema.json`](schema/v2/tool.schema.json)<br>
  One tool's data file, converted from its YAML one to one: every recorded version, what upstream states, the source at the recorded commit, and history.
- [`data/v2/kubernetes.json`](data/v2/kubernetes.json), schema [`kubernetes.schema.json`](schema/v2/kubernetes.schema.json)<br>
  The Kubernetes window: the latest four minor versions, newest first, and where they were read from.

All URLs are under `https://docs.k8s-m8s.io/`. The files carry no build timestamps, and their keys are sorted, so a file changes only when its data does.

## The matrix in `index.json`

Each tool's `matrix` lists its current versions, newest first. A row has the `version` or `version_range` of the entry in the tool's data file, the `label` this site shows for it, and one cell per Kubernetes minor in the window. A cell's `level` is `tested`, `unsupported`, `stated` or `unknown`, in that order of precedence, as [how to read this](how-to-read.md) explains. A `tested` cell also lists the Kubernetes versions upstream states it tested.

The matrix is computed by the same code as the pages on this site, so the two always agree. It covers every current version, including those that would read `unknown` on every minor, which the matrix page leaves out.

Each row also has a `source_url`: the link to its upstream statement that the tool's page shows, at the recorded commit. The top-level `categories` lists each category's `name` and the `title` this site shows, in the site's order. The [upgrade check](upgrade-check.md) reads this file and nothing else.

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

`v2` started in December 2026, when the window grew from the latest three Kubernetes minors to the latest four. `v1` is still published, at `data/v1/` with its schemas at `schema/v1/`, until at least 2027-06-30. It is the same data with the window cut to the newest three minors: `kubernetes.window` and each matrix row's `kubernetes` list only those three. Nothing else differs, so moving to `v2` means changing `v1` to `v2` in each URL, including `$schema`, and allowing a fourth minor.

## License

The data is licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). To credit it, cite "k8s-m8s contributors" with a link to <https://docs.k8s-m8s.io/>. `index.json` repeats this in its `license` and `attribution` fields.

As with the rest of the site, the data is provided as is. Always check the linked upstream source and test before upgrading a cluster or a tool.
