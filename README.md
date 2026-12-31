# k8s-m8s

**Kubernetes mates.** Which versions of popular Kubernetes tools work with which Kubernetes versions, with the receipts.

For every tool version, k8s-m8s records what the maintainers actually claimed, links to where they said it, and shows when it was last checked. Nothing is inferred: if upstream is silent, the answer is unknown.

Browse it at <https://docs.k8s-m8s.io/>, or [download it as JSON](https://docs.k8s-m8s.io/downloads/). The [Upgrade check](https://docs.k8s-m8s.io/upgrade-check/) shows just the tools you run, on the Kubernetes version you're moving to.

## How to read the data

| Level | What the maintainers state |
|---|---|
| **tested** | They tested this tool version on this Kubernetes version. |
| **stated** | It is supported or expected to work, without saying it was tested. |
| **stated from** | The same, but only from a given patch release of the tool on. |
| **minimum only** | Only the lowest Kubernetes version it works with, such as "1.16 or later". |
| **unsupported** | It does not work or is not supported. |
| **above / below range** | A range of Kubernetes versions that ends before this one, or starts after it. |
| **unknown** | Nothing that covers this combination. |

## What's here

- `data/`: one YAML file per tool, the source of truth, and the Kubernetes window (the latest four minor versions).
- `schema/`: the JSON Schemas the data is validated against.
- `scripts/`: validate the data, generate the site's pages and JSON, and check the data against upstream.
- `docs/` and `zensical.toml`: the site, built with [Zensical](https://zensical.org).

## Using it locally

Needs Python 3.11 or newer.

```bash
pip install -r requirements.in
python scripts/validate.py --strict   # check the data files
python scripts/generate.py            # write the site's generated pages and JSON
python -m unittest discover tests
python scripts/verify.py              # compare the data with upstream (set GITHUB_TOKEN to avoid rate limits)

pip install -r requirements-site.in
zensical serve                        # preview the site
```

## How the data stays current

A daily workflow re-reads each tool's upstream statement and opens a pull request when a claim has changed. Claude, an AI model, checks each change against the upstream source. A change it confirms is published without a person checking it; maintainers see only what is flagged. [docs/maintainers/automation.md](docs/maintainers/automation.md) has the details.

## Corrections

If you maintain a listed tool, or spot an error, open an issue or pull request with a link to the upstream statement. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Disclaimer

k8s-m8s is an independent project. It is not affiliated with or endorsed by the Kubernetes project, the Cloud Native Computing Foundation, the Linux Foundation, or any listed tool. Listed projects have not reviewed this data unless stated. Kubernetes is a registered trademark of The Linux Foundation.

The data is provided as is. Always check the linked upstream source and test before upgrading a cluster or a tool.

## License

- Code (scripts, schema, workflows): [Apache-2.0](LICENSE)
- Data and documentation (`data/`, `docs/`): [CC BY 4.0](LICENSE-DATA). To credit it, cite "k8s-m8s contributors" with a link to <https://docs.k8s-m8s.io/>.
