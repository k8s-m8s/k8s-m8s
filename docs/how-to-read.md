---
description: "What each label in the k8s-m8s compatibility matrix means, from tested to unknown, and where the data comes from."
---

# How to read this

Each cell answers one question: what have this tool's maintainers said about running this version on this Kubernetes version?

| Label | Meaning |
|---|---|
| <span class="k8s-level k8s-tested">tested</span> | The maintainers state they tested this combination. Any patch versions they name are shown next to the label; the label alone means they named only the minor. |
| <span class="k8s-level k8s-stated">stated</span> | The maintainers state it is supported or expected to work, but do not say they tested it. |
| <span class="k8s-level k8s-from">stated from</span> | The maintainers state it is supported or expected to work, but only from the patch release of the tool shown next to the label: patch 1.14.6 covers 1.14.6 and later releases of 1.14, and says nothing about earlier ones. |
| <span class="k8s-level k8s-minimum">minimum only</span> | The maintainers gave only the lowest Kubernetes version it works with, shown next to the label: 1.16+ means "1.16 or later". They did not name this Kubernetes version. |
| <span class="k8s-level k8s-unsupported">unsupported</span> | The maintainers explicitly state it does not work or is not supported. |
| <span class="k8s-level k8s-outside">above / below range</span> | The maintainers state a range of Kubernetes versions that ends before this one, such as "(up to 1.35)", or starts after it, such as "(from 1.37)". |
| <span class="k8s-level k8s-unknown">unknown</span> | No claim is recorded for this combination. The maintainers say nothing that covers it, or only something a row can't hold, which the note on the tool's page explains. |

## What this means in practice

- **tested** is the strongest evidence available from upstream, but the patch version they tested may not be yours.
- **stated** is a claim, not a test result. Treat these combinations as likely to work but unverified, and test them yourself. For a release line such as 1.19, the maintainers may have added a Kubernetes version in a later patch release, so use the newest one.
- **minimum only** says the least. The statement may be older than the Kubernetes version, and some projects publish it alongside a much shorter tested list. The [upgrade check](upgrade-check.md) offers such a version only if it is the tool's newest, apart from ones that need a newer Kubernetes version.
- **above range** does not mean unsupported. It means the range upstream states ends at the version shown; the upstream source may say more. Often a newer version of the tool covers the newer Kubernetes version. **below range** is the same at the other end of the range.
- **unknown** does not mean incompatible. It means no claim is recorded for this combination; the upstream source may say more.

## Rows and versions

- The [compatibility matrix](matrix.md) and the first table on a tool's page list only versions with a statement covering the Kubernetes versions shown. The next table on a tool's page lists every recorded version, including older ones.
- Most rows are a release line such as 1.19. Where a project publishes its statement for each patch release, the rows are patch releases such as 1.33.8.
- A row such as "0.18 and later" or "1.13 to 1.14" is a band: the project states one claim for all of those versions.
- A row of the matrix that names several versions, such as "2.9.2, 2.8.1", is not a band. Each has a claim of its own, and they share the row only because they read the same.
- "Stated range" is what the project says is supported or expected to work, and "Stated unsupported" is what it says is not. "up to 1.20" means it gave no lower bound; "latest" means it left the range open-ended. "from patch 1.14.6 also 1.38" means that support for Kubernetes 1.38 starts with that patch release of the tool.
- The note under "What upstream states" says how the project publishes its statement, and what could not be recorded.
- A tool is listed only if a statement was found that names both its versions and Kubernetes versions. [Tools not listed](not-listed.md) covers widely used tools without one.

## Where the data comes from

Only from each tool's own repository, documentation or release notes, never from dependency versions, CI configuration or other people's data sets. Every row on a tool page links to the upstream statement at the recorded commit: the one that last changed the file or, for release notes, the one the release tag points to. The link is permanent, so it keeps matching the row after the project edits its page.

Every upstream statement is read again daily, and the matrix and tool pages show when that was last done, with a warning if it was more than three days ago. When a statement changes, Claude, an AI model, checks the change against the source. A change it confirms is published without a person checking it; maintainers see only what is flagged. A new Kubernetes version joins the matrix once Kubernetes has published its release.

## History

When a project drops a version from its statement, the row stays on the tool's page with the last values published:

- Under "Earlier patch releases", when a newer patch release of the same minor version replaced it.
- Under "No longer listed upstream", when the project stopped listing that version altogether.

History starts when k8s-m8s started tracking a tool, unless the tool's note says that earlier rows were recovered.

## Corrections

If something is wrong or out of date, [open a data correction issue](https://github.com/k8s-m8s/k8s-m8s/issues/new/choose) or a pull request, with a link to the upstream statement.
