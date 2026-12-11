---
description: "What tested, stated, unsupported and unknown mean in the k8s-m8s compatibility matrix, and where the data comes from."
---

# How to read this

Each cell answers one question: what have this tool's maintainers said about running this version on this Kubernetes version?

| Level | Meaning |
|---|---|
| <span class="k8s-level k8s-tested">tested</span> | The maintainers state they tested this combination. The Kubernetes versions they tested are shown next to the label, as precisely as they state them: a patch version where one is given, otherwise the minor. |
| <span class="k8s-level k8s-stated">stated</span> | The maintainers state it is supported or expected to work, but do not say they tested it. |
| <span class="k8s-level k8s-unsupported">unsupported</span> | The maintainers explicitly state it does not work or is not supported. |
| <span class="k8s-level k8s-unknown">unknown</span> | The maintainers say nothing that covers this combination. |

## What this means in practice

- **tested** is the strongest evidence available from upstream. It still refers to specific patch versions, which may not be yours, or to a minor without saying which patch.
- **stated** is a claim, not a test result. Many projects publish a wide range such as "1.18 to latest" alongside a much shorter tested list. Treat these combinations as likely to work but unverified, and test them yourself.
- **unknown** does not mean incompatible. It means there is no upstream statement to point to.

## Rows and versions

- The [compatibility matrix](matrix.md) lists only tool versions that have an upstream statement covering one of the Kubernetes versions shown. The first table on a tool's page does the same, and the table below it lists every recorded version, including older ones, with what upstream stated for each.
- Most rows are a release line such as 1.19. Where a project publishes its statement for each patch release, the rows are patch releases such as 1.33.8, because the claims can differ between them.
- A row such as "0.18 and later" or "1.13 to 1.14" is a band of versions. It is used when the project states one claim for a whole band and not for each version.
- On tool pages, "Stated range" is the range of Kubernetes versions the project says is supported or expected to work, and "Stated unsupported" is the range it explicitly says is not. "up to 1.20" means the project gave no lower bound; "latest" means it left the range open-ended.
- Each tool page starts with a short note on how that project publishes its statement, including anything that could not be recorded.
- A tool is in the matrix only if an upstream statement naming its versions and Kubernetes versions has been found. [Tools not listed](not-listed.md) names some widely used tools without one, and what was found for each.

## Where the data comes from

Only from each tool's own repository, documentation or release notes. Every row on a tool page links to the upstream statement at the recorded commit, and the top of each tool page shows when upstream was last checked. The recorded commit is the one that last changed the upstream file (for release notes, the commit the release tag points to), so it only moves when the project edits that file. The link is permanent, so it keeps matching the row even after the project edits its page; follow it to GitHub to see the current version. Nothing is inferred from dependency versions, CI configuration or other people's data sets.

The data is checked daily against each tool's own repository. When a project changes its statement, the change is proposed with links to the source. An automated review checks it against the upstream file at the recorded commit before it is published, including rows a project has removed. A new Kubernetes version is added to the matrix once Kubernetes has published its release. Maintainers review anything the review or the checks flag. The matrix page shows when upstream was last checked, and names any tool that is behind because its upstream statement changed or could not be read since.

## History

Projects often drop older versions from their compatibility tables. When that happens the row is kept on the tool's page, with the last values that were published:

- Under "Earlier patch releases", when the project replaced it with a newer patch release of the same minor version. Many projects list only the latest patch of each minor, so this happens with every patch release. The project still lists that minor, under its newer patch; the older row shows only what was stated for it.
- Under "No longer listed upstream", when the project stopped listing that version altogether.

History starts when k8s-m8s started tracking a tool. Where earlier rows were recovered from the project's own history, the note at the top of the tool's page says so.

## Corrections

If something is wrong or out of date, [open a data correction issue](https://github.com/k8s-m8s/k8s-m8s/issues/new/choose) or a pull request on the [repository](https://github.com/k8s-m8s/k8s-m8s), with a link to the upstream statement.
