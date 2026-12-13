# k8s-m8s

Which versions of popular Kubernetes tools work with which Kubernetes versions, with the receipts.

For every tool version, k8s-m8s records what the maintainers actually claimed, links to where they said it, and shows when it was last checked. Nothing is inferred.

- [Compatibility matrix](matrix.md): every tool against the latest three Kubernetes versions.
- [Upgrade check](upgrade-check.md): pick the Kubernetes version you're moving to and the tools you run, and see what their maintainers have stated.
- [How to read this](how-to-read.md): what tested, stated, unsupported and unknown mean.
- Each tool has its own page, listed by category in the navigation, with every recorded version and a link to the upstream source at the recorded commit.
- [Tools not listed](not-listed.md): widely used tools that are not in the matrix, and why.
- [Data downloads](downloads.md): the same data as JSON, for scripts and dashboards.
- [Recent changes](changes.md): tool versions added, claims changed and rows upstream no longer lists, newest first, also as an [Atom feed](feed.xml).

The data behind these pages is one YAML file per tool, checked against a published [JSON Schema](schema/v1/tool.schema.json) and verified daily against each tool's own repository. Each change is checked by an automated review against the upstream source at the recorded commit before it's published. Maintainers review anything the review or the checks flag.

To suggest a tool or report a correction, [open an issue](https://github.com/k8s-m8s/k8s-m8s/issues/new/choose) with a link to the maintainers' own statement. A tool can be added once its maintainers publish which of its versions work with which Kubernetes versions. See [CONTRIBUTING.md](https://github.com/k8s-m8s/k8s-m8s/blob/main/CONTRIBUTING.md).

k8s-m8s is an independent project. It is not affiliated with or endorsed by the Kubernetes project, the Cloud Native Computing Foundation, the Linux Foundation, or any listed tool. Always check the linked upstream source and test before upgrading a cluster or a tool.
