---
description: "Pick the Kubernetes version you're moving to and the tools you run, and see what each tool's maintainers have stated about it, with links to the upstream source."
hide:
  - toc
---

# Upgrade check

Pick the Kubernetes version you're moving to and the tools you run, and optionally the version of each, to see what their maintainers have stated. The data is the same as in the [compatibility matrix](matrix.md).

<ul class="k8s-key"><li><span class="k8s-level k8s-tested">tested</span> they tested it</li><li><span class="k8s-level k8s-stated">stated</span> supported or expected to work, but not said to be tested</li><li><span class="k8s-level k8s-from">stated from</span> stated, but only from the tool's patch release shown, such as patch 1.14.6</li><li><span class="k8s-level k8s-minimum">minimum only</span> they gave only the lowest version, such as 1.16+, and did not name this Kubernetes version</li><li><span class="k8s-level k8s-unsupported">unsupported</span> not supported or does not work</li><li><span class="k8s-level k8s-outside">above / below range</span> the range they state ends before, or starts after, this Kubernetes version, which does not mean unsupported</li><li><span class="k8s-level k8s-unknown">unknown</span> no claim recorded, which does not mean incompatible</li></ul>

[How to read this](how-to-read.md) explains each label in full. A project may have added a Kubernetes version in a later patch release, so use the newest patch release of your version.

<!-- docs/javascripts/upgrade-check.js builds the page here from data/v2/index.json. The key above is a copy of
     level_key() in scripts/generate.py; tests/test_upgrade_check.py checks that the two stay the same. -->
<div id="k8s-upgrade" class="k8s-upgrade"></div>

<noscript><p>This page needs JavaScript to pick tools. The <a href="../matrix/">compatibility matrix</a> shows the same data without it.</p></noscript>
