---
description: "Pick the Kubernetes version you're moving to and the tools you run, and see what each tool's maintainers have stated about it, with links to the upstream source."
hide:
  - toc
---

# Upgrade check

Pick the Kubernetes version you're moving to and the tools you run, and optionally the version of each. This page shows what their maintainers have stated about those combinations, from the same data as the [compatibility matrix](matrix.md).

Each result shows what the tool's maintainers have stated:

<ul class="k8s-key"><li><span class="k8s-level k8s-tested">tested</span> they state they tested it</li><li><span class="k8s-level k8s-stated">stated</span> they state it is supported or expected to work, without saying they tested it</li><li><span class="k8s-level k8s-unsupported">unsupported</span> they state it does not work or is not supported</li><li><span class="k8s-level k8s-unknown">unknown</span> they say nothing that covers it, which does not mean it is incompatible</li></ul>

[How to read this](how-to-read.md) explains each level in full.

<!-- docs/javascripts/upgrade-check.js builds the page here from data/v1/index.json. The key above is a copy of
     level_key() in scripts/generate.py; tests/test_upgrade_check.py checks that the two stay the same. -->
<div id="k8s-upgrade" class="k8s-upgrade"></div>

<noscript><p>This page needs JavaScript to pick tools. The <a href="../matrix/">compatibility matrix</a> shows the same data without it.</p></noscript>
