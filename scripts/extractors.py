"""Read each tool's upstream compatibility statement.

One function per tool, registered in EXTRACTORS under the tool's name. Each
returns the release entries upstream currently publishes, in the same shape as
data/tools/<tool>.yaml (without `verified`). Sources are read through the
GitHub API at a specific commit, never from rendered pages. The commit
recorded for an entry is the one that last changed its source file, so it
only moves when upstream edits the statement.

When upstream only ever names its current release, an extractor may also read
the source's git history and return the rows upstream has since removed. Each
such row carries its last known values, a permalink to the last commit that
listed it, `delisted`: the date of the commit that removed it, and
`removed_commit`: that commit, for the review (it is never written to data).

An extractor raises UpstreamChanged when the statement no longer looks the way
it did when the parser was written. That is a prompt to re-read the source, not
something to work around: a repair, by hand or by repair.yml, must read the new
page and still stop on anything it doesn't recognise.
"""

import base64
import datetime
import http.client
import io
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import yaml

from common import version_key

API = "https://api.github.com/"
EXTRACTORS = {}
_cache = {}


class UpstreamChanged(Exception):
    """The upstream statement could not be read the way the parser expects."""


def extractor(name):
    def register(func):
        EXTRACTORS[name] = func
        return func
    return register


# --- GitHub access -----------------------------------------------------------

def api(path, accept="application/vnd.github+json"):
    """GET a GitHub API path. Returns parsed JSON, or text for raw/sha media types.

    The cache holds the response's text, which is parsed again on every call. So each caller gets objects of
    its own, and a parser that edits them can't change what a later one reads."""
    key = (path, accept)
    if key not in _cache:
        headers = {"Accept": accept, "User-Agent": "k8s-m8s-verify"}
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        _cache[key] = _fetch(API + path, headers)
    return json.loads(_cache[key]) if accept.endswith("+json") else _cache[key]


def _fetch(url, headers):
    """Read a response body, retrying once on a network error, a cut-off body or a server error."""
    for attempt in (1, 2):
        try:
            return _get(url, headers)
        except urllib.error.HTTPError as err:
            if err.code < 500 or attempt == 2:
                raise
        except (OSError, http.client.HTTPException):
            if attempt == 2:
                raise
        time.sleep(5)


# One HTTPS connection per host, kept open between requests. urllib sends
# `Connection: close` on every request, and some proxies lose the end of a
# response when the server closes the connection after it.
_connections = {}
_REDIRECTS = (301, 302, 303, 307, 308)


def _connection(host):
    if host not in _connections:
        proxy = urllib.request.getproxies().get("https")
        if proxy and not urllib.request.proxy_bypass(host):
            parts = urllib.parse.urlsplit(proxy)
            conn = http.client.HTTPSConnection(parts.hostname, parts.port or 80, timeout=60)
            tunnel_headers = {}
            if parts.username is not None:
                credentials = f"{urllib.parse.unquote(parts.username)}:{urllib.parse.unquote(parts.password or '')}"
                tunnel_headers["Proxy-Authorization"] = "Basic " + base64.b64encode(credentials.encode()).decode()
            conn.set_tunnel(host, 443, headers=tunnel_headers)
        else:
            conn = http.client.HTTPSConnection(host, timeout=60)
        _connections[host] = conn
    return _connections[host]


def _drop(host):
    conn = _connections.pop(host, None)
    if conn is not None:
        conn.close()


def _get(url, headers, redirects=5):
    """One GET, following redirects; raises urllib.error.HTTPError on an error status."""
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname
    conn = _connection(host)
    try:
        conn.request("GET", parts.path + (f"?{parts.query}" if parts.query else ""), headers=headers)
        response = conn.getresponse()
        body = response.read()
    except BaseException:
        _drop(host)  # the next attempt opens a fresh connection
        raise
    if response.will_close:
        _drop(host)
    if response.status in _REDIRECTS and redirects and response.getheader("Location"):
        target = urllib.parse.urljoin(url, response.getheader("Location"))
        if urllib.parse.urlsplit(target).hostname != host:
            headers = {name: value for name, value in headers.items() if name != "Authorization"}
        return _get(target, headers, redirects - 1)
    if not 200 <= response.status < 300:
        raise urllib.error.HTTPError(url, response.status, response.reason, response.headers, io.BytesIO(body))
    return body.decode("utf-8")


def paged(path):
    items, page = [], 1
    while True:
        batch = api(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
        items += batch
        if len(batch) < 100:
            return items
        page += 1


def commit_sha(repo, ref="HEAD"):
    return api(f"repos/{repo}/commits/{urllib.parse.quote(ref, safe='')}", "application/vnd.github.sha").strip()


def file_commit(repo, sha, path):
    """The most recent commit, at or before sha, that changed the file at path."""
    history = api(f"repos/{repo}/commits?path={urllib.parse.quote(path)}&sha={sha}&per_page=1")
    need(history, f"no commit history for {path} in {repo}")
    return history[0]["sha"]


def read(repo, sha, path):
    return api(f"repos/{repo}/contents/{urllib.parse.quote(path)}?ref={sha}", "application/vnd.github.raw")


def listdir(repo, sha, path):
    return [item["name"] for item in api(f"repos/{repo}/contents/{urllib.parse.quote(path)}?ref={sha}")]


def has_tag(repo, tag):
    try:
        api(f"repos/{repo}/git/ref/tags/{tag}")
        return True
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return False
        raise


def released_branches(repo, pattern, tag_format, oldest):
    """(version, sha) for release branches at or after `oldest` whose .0 tag exists."""
    found = []
    for branch in paged(f"repos/{repo}/branches"):
        match = re.fullmatch(pattern, branch["name"])
        if not match or version_key(match.group(1)) < version_key(oldest):
            continue
        if has_tag(repo, tag_format.format(match.group(1))):
            found.append((match.group(1), branch["commit"]["sha"]))
    return sorted(found, key=lambda item: version_key(item[0]), reverse=True)


def stable_releases(repo):
    return [r for r in paged(f"repos/{repo}/releases") if not r["prerelease"] and not r["draft"]]


# --- parsing helpers ---------------------------------------------------------

def table_rows(text):
    """Cells of every Markdown table row in text, in order. Stops on a line that a table runs into without its
    leading pipe: Markdown shows it as a row all the same, and here it would go missing."""
    rows, inside = [], False
    for line in text.splitlines():
        line = line.strip()
        need(not inside or not line or line.startswith("|"), f"a line in a table has no leading pipe: '{line[:60]}'")
        inside = line.startswith("|")
        if inside:
            rows.append([cell.strip() for cell in line.strip("|").split("|")])
    return rows


def minor_range(low, high):
    return [f"1.{n}" for n in range(int(low.split(".")[1]), int(high.split(".")[1]) + 1)]


def contiguous(versions):
    return versions == minor_range(versions[0], versions[-1])


def need(condition, message):
    if not condition:
        raise UpstreamChanged(message)


def plain(cell):
    """Strip Markdown link, emphasis and code markup from a table cell."""
    cell = re.sub(r"\[([^\]]*)\]\[[^\]]*\]", r"\1", cell)
    cell = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cell)
    return re.sub(r"[*`]|<[^>]+>", "", cell).strip()


def tables_under(text, header):
    """The rows of every Markdown table whose header row is exactly `header`, markup aside.

    Stops on a line in such a table that is not a row with a cell for each column. A table ends at a blank line,
    and a row that one cuts off would go missing, so that stops too."""
    lines = [[cell.strip() for cell in line.strip().removeprefix("|").removesuffix("|").split("|")]
             for line in text.splitlines()]

    def delimiter(cells):
        return all(re.fullmatch(r":?-+:?", cell) for cell in cells)
    found = []
    for start, cells in enumerate(lines):
        if [plain(cell) for cell in cells] != header:
            continue
        end = next((i for i in range(start, len(lines)) if lines[i] == [""]), len(lines))
        rows, after = lines[start + 1:end], [cells for cells in lines[end:] if cells != [""]][:2]
        need(rows and delimiter(rows[0]) and all(len(row) == len(header) for row in rows),
             f"a line in the table headed {header[:2]} is not one of its rows")
        need(not after or len(after[0]) == 1 or delimiter(after[-1]), f"a row is cut off from the table headed {header[:2]}")
        found.append(rows[1:])
    return found


def table_under(text, header):
    """The rows of the one table with this header: see tables_under()."""
    found = tables_under(text, header)
    need(len(found) == 1 and found[0], f"expected one table headed {header}, found {len(found)}")
    return found[0]


def versioned(names, pattern):
    """{version: name} for the names in a folder of versioned docs that match pattern. Stops on another name with a
    number in it, unless it is a file: a version under a new kind of name would go missing."""
    found = {}
    for name in names:
        match = re.fullmatch(pattern, name)
        need(match or not re.search(r"\d", name) or re.search(r"\.[a-z]{2,}$", name), f"unexpected folder '{name}'")
        if match:
            found[match.group(1)] = name
    return found


def minor_list(text, prefix=""):
    """The Kubernetes minors in a list such as "1.37, 1.36", oldest first. Stops on an item that is not one."""
    items = [item.strip() for item in text.split(",")]
    need(all(re.fullmatch(prefix + r"1\.\d+", item) for item in items) and len(set(items)) == len(items),
         f"unexpected Kubernetes versions '{text}'")
    return sorted((item.removeprefix(prefix) for item in items), key=version_key)


# --- backup and storage ------------------------------------------------------

@extractor("velero")
def velero():
    """The README's compatibility matrix. An empty tested cell means that nothing is tested yet."""
    repo, path = "velero-io/velero", "README.md"
    sha = commit_sha(repo)
    wording = "Expected Kubernetes version compatibility"
    rows = table_under(read(repo, sha, path), ["Velero version", wording, "Tested on Kubernetes version"])
    commit = file_commit(repo, sha, path)
    releases = []
    for version, expected, tested in rows:
        span = re.fullmatch(r"(1\.\d+)-(latest|1\.\d+)", expected)
        listed = re.split(r", and |, | and ", tested) if tested else []
        need(re.fullmatch(r"\d+\.\d+", version) and span and all(re.fullmatch(r"1\.\d+(\.\d+)?", item) for item in listed),
             f"unexpected row {[version, expected, tested]}")
        releases.append({
            "version": version,
            **({"tested": listed} if listed else {}),
            "stated": {"min": span.group(1), "max": span.group(2), "wording": wording},
            "source": f"https://github.com/{repo}#velero-compatibility-matrix",
            "source_commit": commit,
        })
    return releases


@extractor("strimzi")
def strimzi():
    """The documentation's Kubernetes version attribute on each release branch, which the
    deployment docs use in "You can deploy Strimzi ... on Kubernetes {KubernetesVersion}"."""
    repo, path = "strimzi/strimzi-kafka-operator", "documentation/shared/attributes.adoc"
    releases = []
    for version, sha in released_branches(repo, r"release-(\d+\.\d+)\.x", "{}.0", "1.0"):
        text = read(repo, sha, path)
        need("// Kubernetes versions" in text, f"Kubernetes versions comment not found on release-{version}.x")
        match = re.search(r"^:KubernetesVersion: (1\.\d+) and later$", text, re.MULTILINE)
        need(match, f"KubernetesVersion attribute not found on release-{version}.x")
        releases.append({
            "version": version,
            "stated": {"min": match.group(1), "max": "latest", "wording": "Kubernetes versions"},
            "source": f"https://github.com/{repo}/blob/release-{version}.x/{path}",
            "source_commit": file_commit(repo, sha, path),
        })
    return releases


@extractor("zalando-postgres-operator")
def zalando_postgres_operator():
    """The README's "Supported Postgres & K8s versions" table: one row per listed release."""
    repo, path = "zalando/postgres-operator", "README.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    section = re.search(r"(?ms)^## (Supported Postgres & K8s versions)\n(.*?)(?=^## )", text)
    need(section, "Supported Postgres & K8s versions section not found")
    rows = table_rows(section.group(2))
    need(rows and rows[0][:3] == ["Release", "Postgres versions", "K8s versions"], "table header changed")
    commit = file_commit(repo, sha, path)
    releases = []
    for row in rows[2:]:
        version = re.fullmatch(r"v(\d+\.\d+\.\d+)", row[0])
        minimum = re.fullmatch(r"(1\.\d+)\+", row[2]) if len(row) > 2 else None
        need(version and minimum, f"unexpected row {row[:3]}")
        releases.append({
            "version": version.group(1),
            "stated": {"min": minimum.group(1), "max": "latest", "wording": section.group(1)},
            "source": f"https://github.com/{repo}#supported-postgres--k8s-versions",
            "source_commit": commit,
        })
    need(releases, "no rows in the table")
    return releases


@extractor("eck")
def eck():
    """The README's "Supported versions" list on each release branch: one Kubernetes range."""
    repo, path = "elastic/cloud-on-k8s", "README.md"
    releases = []
    for version, sha in released_branches(repo, r"(\d+\.\d+)", "v{}.0", "3.0"):
        _, phrase, after = read(repo, sha, path).partition("Supported versions:")
        need(phrase, f"Supported versions list not found on {version}")
        match = re.match(r"\s*\*\s+Kubernetes (1\.\d+)-(1\.\d+)\s*\n", after)
        need(match, f"Kubernetes range not found first under Supported versions on {version}")
        releases.append({
            "version": version,
            "stated": {"min": match.group(1), "max": match.group(2), "wording": "Supported versions"},
            "source": f"https://github.com/{repo}/blob/{version}/{path}",
            "source_commit": file_commit(repo, sha, path),
        })
    return releases


@extractor("rook")
def rook():
    repo = "rook/rook"
    path = "Documentation/Getting-Started/Prerequisites/prerequisites.md"
    releases = []
    for version, sha in released_branches(repo, r"release-(\d+\.\d+)", "v{}.0", "1.15"):
        match = re.search(
            r"Kubernetes versions \*\*v(1\.\d+)\*\* through \*\*v(1\.\d+)\*\* (are supported)",
            read(repo, sha, path),
        )
        need(match, f"supported-versions sentence not found on release-{version}")
        releases.append({
            "version": version,
            "stated": {"min": match.group(1), "max": match.group(2), "wording": match.group(3)},
            "source": f"https://github.com/{repo}/blob/release-{version}/{path}",
            "source_commit": file_commit(repo, sha, path),
        })
    return releases


@extractor("longhorn")
def longhorn():
    """The table under the sentence on tested versions, on the best practices page of each release from
    1.6 on; the pages of older releases have none. Documentation of a version that is not out is not read."""
    repo, docs = "longhorn/website", "content/docs"
    sha = commit_sha(repo)
    released = {r["tag_name"].lstrip("v") for r in stable_releases("longhorn/longhorn")}
    folders = [(name, f"{parent}/{name}") for parent in (docs, f"{docs}/archives")
               for name in versioned(listdir(repo, sha, parent), r"(\d+\.\d+\.\d+)")]
    releases = []
    for version, folder in folders:
        if version not in released or version_key(version) < version_key("1.6"):
            continue
        path = f"{folder}/best-practices.md"
        _, phrase, after = read(repo, sha, path).partition("have been tested with Longhorn v{{< current-version >}}")
        need(phrase, f"testing sentence not found for {version}")
        tested = [row[0] for row in table_under(after, ["Release", "Released", "End-of-life"])]
        need(all(re.fullmatch(r"1\.\d+", minor) for minor in tested), f"unexpected Kubernetes versions for {version}")
        releases.append({
            "version": version,
            "tested": tested,
            "source": f"https://github.com/{repo}/blob/master/{path}",
            "source_commit": file_commit(repo, sha, path),
        })
    need(releases, "no documentation of a released version found")
    return releases


# --- networking --------------------------------------------------------------

@extractor("cloudnative-pg")
def cloudnative_pg():
    repo, path = "cloudnative-pg/cloudnative-pg", "docs/src/supported_releases.md"
    sha = commit_sha(repo)
    return cloudnative_pg_rows(read(repo, sha, path), repo, path, file_commit(repo, sha, path))


def cloudnative_pg_rows(text, repo, path, commit):
    """Both release tables' "Supported Kubernetes versions" column. The current table's
    "Tested, but not supported" column is left out, and so are its release candidates,
    which its "Currently supported" column marks as a preview (see the tool's notes)."""
    wording, status = "Supported Kubernetes versions", "Currently supported"
    releases, header, tables = [], None, 0
    for row in table_rows(text):
        if row[0] == "Version":
            header = row if wording in row else None
            tables += header is not None
            need(header is None or tables > 1 or status in header, f"no '{status}' column in the current table")
            continue
        if not header or set(row[0]) <= set("-"):
            continue
        need(len(row) == len(header), f"unexpected row {row[:2]}")
        if row[0] == "main":
            continue  # development branch, no release
        if status in header and re.search(r"\b(preview|RC)\b", row[header.index(status)], re.I):
            continue  # release candidate, not released yet
        version = re.fullmatch(r"(\d+\.\d+)\.x", row[0])
        minors_listed = [m.strip() for m in row[header.index(wording)].split(",")]
        need(version and all(re.fullmatch(r"1\.\d+", m) for m in minors_listed), f"unexpected row {row[:2]}")
        supported = sorted(minors_listed, key=version_key)
        need(contiguous(supported), f"supported versions for {row[0]} are not one range")
        releases.append({
            "version": version.group(1),
            "stated": {"min": supported[0], "max": supported[-1], "wording": wording},
            "source": f"https://github.com/{repo}/blob/main/{path}",
            "source_commit": commit,
        })
    need(tables == 2, f"expected two tables with a '{wording}' column, found {tables}")
    return releases


@extractor("cilium")
def cilium():
    """The "k8s Version" column of the compatibility table on each release branch. The table has one row, written
    over several lines, so the column holds one list of versions and otherwise blanks."""
    repo = "cilium/cilium"
    path = "Documentation/network/kubernetes/compatibility.rst"
    releases = []
    for version, sha in released_branches(repo, r"v(\d+\.\d+)", "v{}.0", "1.15"):
        text = read(repo, sha, path)
        need("All Kubernetes versions listed are e2e tested" in text, f"testing sentence changed on v{version}")
        body = re.search(r"(?m)^\| k8s Version +\|.*\n\+[-+=]+\n((?:[|+].*\n)+)", text)
        need(body, f"compatibility table not found on v{version}")
        listed = [line.split("|")[1].strip() for line in body.group(1).splitlines() if line.startswith("|")]
        listed = [cell for cell in listed if cell]
        need(len(listed) == 1, f"expected one list of versions on v{version}, found {listed}")
        releases.append({
            "version": version,
            "tested": minor_list(listed[0]),
            "source": f"https://github.com/{repo}/blob/v{version}/{path}",
            "source_commit": file_commit(repo, sha, path),
        })
    return releases


@extractor("contour")
def contour():
    repo, path = "projectcontour/contour", "site/content/resources/compatibility-matrix.md"
    sha = commit_sha(repo)
    rows = table_under(read(repo, sha, path),
                 ["Contour Version", "Tested Envoy Version", "Tested Kubernetes Versions", "Gateway API Version"])
    commit = file_commit(repo, sha, path)
    releases = []
    for version, _, kubernetes, _ in rows:
        if version == "main":
            continue  # development branch, no release
        need(re.fullmatch(r"\d+\.\d+\.\d+", version), f"unexpected version '{version}'")
        releases.append({
            "version": version,
            "tested": minor_list(kubernetes),
            "source": f"https://github.com/{repo}/blob/main/{path}",
            "source_commit": commit,
        })
    return releases


@extractor("envoy-gateway")
def envoy_gateway():
    repo, path = "envoyproxy/gateway", "site/content/en/news/releases/matrix.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    need("the Kubernetes column, which lists a range of tested versions" in text, "testing sentence changed")
    rows = table_under(text, ["Envoy Gateway version", "Envoy Proxy version", "Rate Limit version", "Gateway API version",
                        "Kubernetes version", "End of Life"])
    commit = file_commit(repo, sha, path)
    releases = []
    for row in rows:
        if row[0] == "latest":
            continue  # development branch, no release
        version = re.fullmatch(r"v(\d+\.\d+)", row[0])
        need(version, f"unexpected version '{row[0]}'")
        releases.append({
            "version": version.group(1),
            "tested": minor_list(row[4], "v"),
            "source": f"https://github.com/{repo}/blob/main/{path}",
            "source_commit": commit,
        })
    return releases


@extractor("nginx-gateway-fabric")
def nginx_gateway_fabric():
    """The README's technical specifications table: one row per minor, naming its latest patch."""
    repo, path = "nginx/nginx-gateway-fabric", "README.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    section = re.search(r"(?ms)^## Technical Specifications\n(.*?)(?=^#{2,3} )", text)
    need(section, "technical specifications section not found")
    wording = "software versions NGINX Gateway Fabric supports"
    need(f"lists the {wording}. Only the latest patch release for each minor version is shown." in section.group(1),
         "the sentence introducing the table changed")
    rows = table_rows(section.group(1))
    need(rows and rows[0][:3] == ["NGINX Gateway Fabric", "Gateway API", "Kubernetes"], "table header changed")
    commit = file_commit(repo, sha, path)
    releases = []
    for row in rows[2:]:
        need(len(row) == len(rows[0]), f"unexpected row {row[:3]}")
        if row[0] == "Edge":
            continue  # unreleased main branch
        version = re.fullmatch(r"\d+\.\d+\.\d+", row[0])
        minimum = re.fullmatch(r"(1\.\d+)\+", row[2])
        need(version and minimum, f"unexpected row {row[:3]}")
        releases.append({
            "version": row[0],
            "stated": {"min": minimum.group(1), "max": "latest", "wording": wording},
            "source": f"https://github.com/{repo}#technical-specifications",
            "source_commit": commit,
        })
    return releases


def external_dns_bounds(text):
    """(low, high) of a band in the table's own words, with None where it is open."""
    for words, low, high in (("≤ V", None, 1), ("≥ V", 1, None), ("≥ V and ≤ V", 1, 2), ("V and V", 1, 2), ("V", 1, 1)):
        match = re.fullmatch(words.replace("V", r"(\d+\.\d+)(?:\.x)?"), text)
        if match:
            low, high = low and match.group(low), high and match.group(high)
            need(words != "V and V" or external_dns_joined(low, high), f"'{text}' leaves out what is in between")
            return low, high
    raise UpstreamChanged(f"unexpected versions '{text}'")


def external_dns_joined(high, low):
    """Whether a band that starts at low follows one that ends at high with nothing in between."""
    return bool(high and low) and version_key(low) == (version_key(high)[0], version_key(high)[1] + 1)


@extractor("external-dns")
def external_dns():
    """The README's grid of ExternalDNS bands and Kubernetes bands. Rows with the same mark are merged,
    so each row must start where the one before it ends."""
    repo, path = "kubernetes-sigs/external-dns", "README.md"
    sha = commit_sha(repo)
    wording = "Kubernetes version compatibility"
    section = re.search(rf"(?ms)^## {wording}\n(.*?)(?=^## )", read(repo, sha, path))
    need(section, f"{wording} section not found")
    header = next((row for row in table_rows(section.group(1)) if row[0] == "ExternalDNS"), None)
    need(header, "table not found")
    body = table_under(section.group(1), header)
    need(all(row[0].startswith("Kubernetes ") for row in body), "a row that is not for Kubernetes")
    kubernetes = [external_dns_bounds(row[0].removeprefix("Kubernetes ")) for row in body]
    need(all(external_dns_joined(above[1], below[0]) for above, below in zip(kubernetes, kubernetes[1:])),
         "the Kubernetes rows do not follow on from each other")
    commit = file_commit(repo, sha, path)
    releases = []
    for column in range(1, len(header)):
        runs = []  # consecutive Kubernetes rows with the same mark, merged
        for row, (low, high) in zip(body, kubernetes):
            mark = {":white_check_mark:": True, ":x:": False}.get(row[column])
            need(mark is not None, f"unexpected mark '{row[column]}'")
            if runs and runs[-1][0] == mark:
                runs[-1][2] = high
            else:
                runs.append([mark, low, high])
        need(sum(run[0] for run in runs) == 1, f"expected one compatible range for column '{header[column]}'")

        def k8s_range(run):
            return {**({"min": run[1]} if run[1] else {}), "max": run[2] or "latest"}
        low, high = external_dns_bounds(header[column])
        releases.append({
            "version_range": {**({"min": low} if low else {}), **({"max": high} if high else {})},
            "stated": {**k8s_range(next(run for run in runs if run[0])), "wording": wording},
            "unsupported": [k8s_range(run) for run in runs if not run[0]],
            "source": f"https://github.com/{repo}#kubernetes-version-compatibility",
            "source_commit": commit,
        })
    return releases


@extractor("istio")
def istio():
    repo, path = "istio/istio.io", "data/compatibility/supportStatus.yml"
    sha = commit_sha(repo)
    wording = "Supported Kubernetes Versions"
    need(wording in read(repo, sha, "layouts/shortcodes/support_status_table.html"), "column heading changed")
    data = yaml.safe_load(read(repo, sha, path))
    need(isinstance(data, list) and all(isinstance(entry, dict) for entry in data), "the file is not a list of releases")
    commit = file_commit(repo, sha, path)
    releases = []
    for entry in data:
        version, supported = entry.get("version"), entry.get("k8sVersions")
        if version == "master":
            continue  # development branch, no release
        # strings only: without its quotes, 1.30 would be read as 1.3
        need(isinstance(version, str) and re.fullmatch(r"\d+\.\d+", version) and isinstance(supported, list) and supported
             and all(isinstance(minor, str) and re.fullmatch(r"1\.\d+", minor) for minor in supported),
             f"unexpected release {version!r} with Kubernetes versions {supported!r}")
        supported = sorted(supported, key=version_key)
        need(contiguous(supported), f"supported versions for {version} are not one range")
        releases.append({
            "version": version,
            "stated": {"min": supported[0], "max": supported[-1], "wording": wording},
            "source": f"https://github.com/{repo}/blob/master/{path}",
            "source_commit": commit,
        })
    return releases


@extractor("linkerd")
def linkerd():
    """The current docs' table of minimum and maximum Kubernetes versions per Linkerd version."""
    repo, path = "linkerd/website", "linkerd.io/content/docs/reference/k8s-versions.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    title = re.search(r"(?m)^title: (.+)$", text)
    need(title and title.group(1).strip() == "Supported Kubernetes Versions", "page title changed")
    rows = [[plain(cell) for cell in row] for row in table_rows(text)]
    need(rows and rows[0] == ["Linkerd Version", "Minimum Kubernetes Version", "Maximum Kubernetes Version"],
         "table header changed")
    commit = file_commit(repo, sha, path)
    releases = []
    for row in rows[2:]:
        need(len(row) == 3 and re.fullmatch(r"2\.\d+", row[0]) and all(re.fullmatch(r"1\.\d+", c) for c in row[1:]),
             f"unexpected row {row}")
        need(version_key(row[1]) <= version_key(row[2]), f"range for {row[0]} runs backwards")
        releases.append({
            "version": row[0],
            "stated": {"min": row[1], "max": row[2], "wording": title.group(1).strip()},
            "source": f"https://github.com/{repo}/blob/main/{path}",
            "source_commit": commit,
        })
    return releases


@extractor("consul-k8s")
def consul_k8s():
    """The Kubernetes compatibility table that the newest Consul docs include, per consul-k8s
    release. Rows are keyed by Consul version. A cell can list several consul-k8s releases, each
    with its own Kubernetes range or all with one. A release with a different range for each
    Consul version is left out, because no one claim covers it (see the tool's notes), and so
    is one whose .0 release is not tagged yet."""
    repo, file = "hashicorp/web-unified-docs", "tables/compatibility/k8s/version.mdx"
    sha = commit_sha(repo)
    docs = [name for name in listdir(repo, sha, "content/consul") if name != "global"]
    need(docs and all(re.fullmatch(r"v\d+\.\d+\.x", name) for name in docs), "the Consul docs folders changed")
    latest = max(docs, key=lambda name: version_key(name[1:-2]))
    text = read(repo, sha, f"content/consul/{latest}/content/docs/upgrade/k8s/compatibility.mdx")
    included = re.findall(rf"(?m)^@include '(.*){re.escape(file)}'$", text)
    folders = {"": f"content/consul/{latest}/content/partials/",
               "../../../global/partials/": "content/consul/global/partials/"}
    need(len(included) == 1 and included[0] in folders, "the page no longer includes the table")
    path = folders[included[0]] + file
    rows = [[cell.replace("`", "") for cell in row] for row in table_rows(read(repo, sha, path))]
    wording = "Compatible Kubernetes versions"
    need(rows and rows[0][:3] == ["Consul version", "Compatible consul-k8s versions", wording], "table header changed")
    found = {}
    for row in rows[2:]:
        need(len(row) == len(rows[0]) and re.fullmatch(r"\d+\.\d+\.x( CE)?", row[0]), f"unexpected row {row[:3]}")
        versions = [re.fullmatch(r"(\d+\.\d+)\.x", version.strip()) for version in row[1].split("<br />")]
        ranges = [re.fullmatch(r"(1\.\d+)\.x - (1\.\d+)\.x", span.strip()) for span in row[2].split("<br />")]
        need(all(versions) and all(ranges) and len(ranges) in (1, len(versions)), f"unexpected row {row[:3]}")
        for index, version in enumerate(versions):
            low, high = ranges[index if len(ranges) > 1 else 0].groups()
            need(version_key(low) <= version_key(high), f"a range for Consul {row[0]} runs backwards")
            found.setdefault(version.group(1), set()).add((low, high))
    commit = file_commit(repo, sha, path)
    return [
        {
            "version": version,
            "stated": {"min": low, "max": high, "wording": wording},
            "source": f"https://github.com/{repo}/blob/main/{path}",
            "source_commit": commit,
        }
        for version, spans in found.items() if len(spans) == 1 and has_tag("hashicorp/consul-k8s", f"v{version}.0")
        for low, high in spans
    ]


@extractor("calico")
def calico():
    """The list under the sentence on tested versions, on each Calico version's system requirements page, and
    the old Kubernetes version that some of these pages say it will not work on."""
    repo = "tigera/docs"
    sha = commit_sha(repo)
    releases = []
    for version, folder in versioned(listdir(repo, sha, "calico_versioned_docs"), r"version-(\d+\.\d+)").items():
        if not has_tag("projectcalico/calico", f"v{version}.0"):
            continue  # not released yet
        path = f"calico_versioned_docs/{folder}/_includes/partials/_system-requirements.mdx"
        _, phrase, after = read(repo, sha, path).partition(
            "We test $[prodname] $[version] against the following Kubernetes versions."
        )
        need(phrase, f"testing sentence not found for {version}")
        section = after.partition("\n#")[0]
        _, listed, *others = re.split(r"\n\s*\n", section + "\n\n")
        tested = [re.fullmatch(r"\* (1\.\d+)", line.strip()) for line in listed.splitlines()]
        need(tested and all(tested) and not any(re.match(r"\s*[*-] ", other) for other in others),
             f"the list of tested versions changed for {version}")
        entry = {"version": version, "tested": [item.group(1) for item in tested]}
        too_old = re.search(r"will not work\s+on Kubernetes v(1\.\d+) or below\.", section)
        need(too_old or "will not work" not in section, f"what {version} will not work on changed")
        if too_old:
            entry["unsupported"] = [{"max": too_old.group(1)}]
        releases.append({**entry, "source": f"https://github.com/{repo}/blob/main/{path}", "source_commit": file_commit(repo, sha, path)})
    return releases


@extractor("aws-load-balancer-controller")
def aws_load_balancer_controller():
    """The installation guide's "Supported Kubernetes versions" lines. A closed line
    ("v2.0.0~v2.1.3") is recorded as that band of releases. Lines that start at "vX.Y.0+" overlap
    the later ones, so each is cut at the release line before the next such line starts
    (CONTRIBUTING.md rule 7); the last is open-ended."""
    repo, path = "kubernetes-sigs/aws-load-balancer-controller", "docs/deploy/installation.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    section = re.search(r"(?ms)^## (Supported Kubernetes versions)\n(.*?)(?=^#)", text)
    need(section, "Supported Kubernetes versions section not found")
    lines = [re.fullmatch(r"\* AWS Load Balancer Controller v(\d+\.\d+\.\d+)(?:~v(\d+\.\d+\.\d+)|\+) "
                          r"requires Kubernetes (1\.\d+)(?:-(1\.\d+)|\+)", line)
             for line in section.group(2).splitlines() if line.strip()]
    need(lines and all(lines), "a line under Supported Kubernetes versions changed")
    open_starts = [version_key(m.group(1)) for m in lines if not m.group(2)]
    need(open_starts == sorted(set(open_starts)) and all(key[2] == 0 for key in open_starts),
         "the vX.Y.0+ lines are not in increasing order")
    commit = file_commit(repo, sha, path)
    releases = []
    for match in lines:
        low, high, k_min, k_max = match.groups()
        if high:
            band = {"min": low, "max": high}
        else:
            major, minor, _ = version_key(low)
            band = {"min": f"{major}.{minor}"}
            later = [key for key in open_starts if key > version_key(low)]
            if later:
                need(later[0][0] == major and later[0][1] > minor, f"cannot end the band before v{'.'.join(map(str, later[0]))}")
                band["max"] = f"{major}.{later[0][1] - 1}"
        releases.append({
            "version_range": band,
            "stated": {"min": k_min, "max": k_max or "latest", "wording": section.group(1)},
            "source": f"https://github.com/{repo}/blob/main/{path}#supported-kubernetes-versions",
            "source_commit": commit,
        })
    return releases[::-1]


@extractor("haproxy-kubernetes-ingress")
def haproxy_kubernetes_ingress():
    """The lifecycle table's "*k8s min" and "*k8s max" columns, which its note says list only
    the Kubernetes versions thoroughly tested with each release line. A row is read once its
    .0 release is tagged. The GA, EOL and HAProxy columns are not recorded."""
    repo, path = "haproxytech/kubernetes-ingress", "documentation/lifecycle.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    need("for specific version of controller, only k8s versions that are thoroughly tested with that version are listed"
         in text, "the note on tested versions changed")
    rows = table_rows(text)
    need(rows and rows[0] == ["Version", "GA", "EOL", "HAProxy", "*k8s min", "*k8s max"], "table header changed")
    commit = file_commit(repo, sha, path)
    releases = []
    for row in rows[2:]:
        version = re.fullmatch(r"\d+\.\d+", plain(row[0]))
        need(version and len(row) == 6 and all(re.fullmatch(r"1\.\d+", cell) for cell in row[4:]),
             f"unexpected row {row[:1] + row[4:]}")
        if not has_tag(repo, f"v{version.group(0)}.0"):
            continue  # announced, not released yet
        releases.append({
            "version": version.group(0),
            "tested": minor_range(row[4], row[5]),
            "source": f"https://github.com/{repo}/blob/master/{path}",
            "source_commit": commit,
        })
    return releases


@extractor("kong-ingress-controller")
def kong_ingress_controller():
    """The "General" Kubernetes compatibility table on the version compatibility page of Kong's
    documentation repository: per Kubernetes minor, the controller release lines compatible with
    it. A release line's minors must be contiguous. A line is read once its .0 release is tagged
    in the controller's repository. The Gateway API, Kong Gateway and Istio tables are not read."""
    repo, path = "Kong/developer.konghq.com", "app/kubernetes-ingress-controller/version-compatibility.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    section = re.search(r"(?ms)^### General\n(.*?)(?=^##)", text)
    need(section, "General section under Kubernetes not found")
    need("presents the general compatibility of {{site.kic_product_name}} with specific Kubernetes versions"
         in section.group(1), "the sentence introducing the table changed")
    table = re.search(r"(?s)\{% version_compatibility_table %\}(.*?)\{% endversion_compatibility_table %\}",
                      section.group(1))
    need(table, "compatibility table not found")
    data = yaml.safe_load(table.group(1))
    need(isinstance(data, dict) and data.get("compatible_product") == "Kubernetes", "the table is not for Kubernetes")
    grid = data.get("compatible_versions")
    need(isinstance(grid, dict) and all(isinstance(k, str) and re.fullmatch(r"1\.\d+", k) for k in grid)
         and all(isinstance(v, str) and re.fullmatch(r"\d+\.\d+", v) for v in data.get("versions", []))
         and all(isinstance(lines, list) and set(lines) <= set(data["versions"]) for lines in grid.values()),
         "unexpected table contents")
    commit = file_commit(repo, sha, path)
    releases = []
    for version in data["versions"]:
        ticked = sorted((minor for minor, lines in grid.items() if version in lines), key=version_key)
        if not ticked:
            continue
        need(contiguous(ticked), f"Kubernetes versions for {version} are not one range")
        if not has_tag("Kong/kubernetes-ingress-controller", f"v{version}.0"):
            continue  # not released yet
        releases.append({
            "version": version,
            "stated": {"min": ticked[0], "max": ticked[-1], "wording": "general compatibility"},
            "source": f"https://github.com/{repo}/blob/main/{path}",
            "source_commit": commit,
        })
    return releases[::-1]


# --- GitOps and delivery -----------------------------------------------------

@extractor("helm")
def helm():
    """Helm 4 rows from the current docs, Helm 3 and 2 rows from the version-3 docs."""
    repo = "helm/helm-www"
    sha = commit_sha(repo)
    releases = []
    for path in ("docs/topics/version_skew.mdx", "versioned_docs/version-3/topics/version_skew.md"):
        rows = table_rows(read(repo, sha, path))
        need(rows and rows[0] == ["Helm Version", "Supported Kubernetes Versions"], f"table header changed in {path}")
        commit = file_commit(repo, sha, path)
        for row in rows[2:]:
            version = re.fullmatch(r"(\d+\.\d+)\.x", row[0])
            supported = re.fullmatch(r"(1\.\d+)\.x - (1\.\d+)\.x", row[1]) if len(row) == 2 else None
            need(version and supported, f"unexpected row {row} in {path}")
            high, low = supported.groups()
            need(version_key(low) <= version_key(high), f"range for {version.group(1)} runs backwards")
            releases.append({
                "version": version.group(1),
                "stated": {"min": low, "max": high, "wording": rows[0][1]},
                "source": f"https://github.com/{repo}/blob/main/{path}",
                "source_commit": commit,
            })
    versions = [r["version"] for r in releases]
    need(len(versions) == len(set(versions)), "a Helm version is listed twice")
    return releases


@extractor("argo-cd")
def argo_cd():
    repo, path = "argoproj/argo-cd", "docs/operator-manual/tested-kubernetes-versions.md"
    releases = []
    for version, sha in released_branches(repo, r"release-(\d+\.\d+)", "v{}.0", "3.0"):
        rows = table_under(read(repo, sha, path), ["Argo CD version", "Kubernetes versions"])
        need(all(re.fullmatch(r"\d+\.\d+", row[0]) for row in rows), f"unexpected version in the table on release-{version}")
        tested = {row[0]: minor_list(row[1], "v") for row in rows}
        need(version in tested and len(tested) == len(rows), f"no one row for {version} on its release branch")
        releases.append({
            "version": version,
            "tested": tested[version],
            "source": f"https://github.com/{repo}/blob/release-{version}/{path}",
            "source_commit": file_commit(repo, sha, path),
        })
    return releases


@extractor("flux")
def flux():
    """The table of compatible Kubernetes versions in the release notes of each minor from 2.0 on."""
    repo = "fluxcd/flux2"
    wording = "compatible with the following Kubernetes versions"
    releases = []
    for release in stable_releases(repo):
        tag = re.fullmatch(r"v(\d+\.\d+)\.(\d+)(-[a-z]+\.\d+)?", release["tag_name"])
        need(tag, f"unexpected release tag {release['tag_name']!r}")
        if tag.group(2) != "0" or tag.group(3) or version_key(tag.group(1)) < version_key("2.0"):
            continue  # a patch release, a pre-release, or older than Flux 2.0
        _, phrase, after = (release["body"] or "").partition(wording)
        need(phrase, f"compatibility statement not found in {release['tag_name']} release notes")
        rows = table_under(after, ["Kubernetes version", "Minimum required"])
        versions = [re.fullmatch(r"`v(1\.\d+)`", row[0]) for row in rows]
        need(all(versions) and all(re.fullmatch(r"`>= 1\.\d+\.\d+`", row[1]) for row in rows),
             f"unexpected Kubernetes version in {release['tag_name']} release notes")
        versions = sorted((version.group(1) for version in versions), key=version_key)
        need(contiguous(versions), f"the Kubernetes versions in {release['tag_name']} are not one range")
        releases.append({
            "version": tag.group(1),
            "stated": {"min": versions[0], "max": versions[-1], "wording": wording},
            "source": f"https://github.com/{repo}/releases/tag/{release['tag_name']}",
            "source_commit": commit_sha(repo, release["tag_name"]),
        })
    return releases


# --- security ----------------------------------------------------------------

@extractor("cert-manager")
def cert_manager():
    """The tables of current, upcoming and old releases. A table of releases with any other header stops
    the parser, except the one of long term support that vendors sell."""
    repo, path = "cert-manager/website", "content/docs/releases/README.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    supported, compatible = "Supported Kubernetes / OpenShift Versions", "Compatible Kubernetes versions"
    current = tables_under(text, ["Release", "Release Date", "End of Life", supported, "Tested Kubernetes Versions"])
    old = tables_under(text, ["Release", "Release Date", "EOL", compatible, "Compatible OpenShift versions"])
    vendors = tables_under(text, ["Release", "Vendor", "End of Life"])
    need(current and old and len(current + old + vendors) == len(re.findall(r"(?m)^\|\s*Release\s*\|", text)),
         "the tables of releases changed")
    release, minors_, openshift = r"(\d+\.\d+)(?: LTS)?", r"(1\.\d+) → (1\.\d+)", r"\s*/\s*\d+\.\d+ → \d+\.\d+"
    entries = []
    for row in [row for rows in current for row in rows]:
        version = re.fullmatch(release, plain(row[0]))
        if version and row[3] == row[4] == "TBD":
            continue  # upcoming release
        stated, tested = re.fullmatch(minors_ + openshift, row[3]), re.fullmatch(minors_, row[4])
        need(version and stated and tested, f"unexpected row {row}")
        entries.append({"version": version.group(1), "tested": minor_range(*tested.groups()),
                        "stated": {"min": stated.group(1), "max": stated.group(2), "wording": supported}})
    for row in [row for rows in old for row in rows]:
        version, stated = re.fullmatch(release, plain(row[0])), re.fullmatch(minors_, row[3])
        need(version and stated, f"unexpected row {row}")
        entries.append({"version": version.group(1),
                        "stated": {"min": stated.group(1), "max": stated.group(2), "wording": compatible}})
    source, commit = f"https://github.com/{repo}/blob/master/{path}", file_commit(repo, sha, path)
    return [{**entry, "source": source, "source_commit": commit} for entry in entries]


@extractor("external-secrets")
def external_secrets():
    repo, path = "external-secrets/external-secrets", "docs/introduction/stability-support.md"
    sha = commit_sha(repo)
    wording = "Kubernetes Version"
    rows = table_under(read(repo, sha, path), ["ESO Version", wording, "Release Date", "End of Life"])
    commit = file_commit(repo, sha, path)
    releases = []
    for name, kubernetes, _, _ in rows:
        version = re.fullmatch(r"(\d+\.\d+(?:\.\d+)?)(?:\.x)?", name)
        span = re.fullmatch(r"(1\.\d+)(?:\s*(?:-|→)\s*(1\.\d+))?", kubernetes)
        need(version and span, f"unexpected row {[name, kubernetes]}")
        releases.append({
            "version": version.group(1),
            "stated": {"min": span.group(1), "max": span.group(2) or span.group(1), "wording": wording},
            "source": f"https://github.com/{repo}/blob/main/{path}",
            "source_commit": commit,
        })
    return releases


@extractor("vault-secrets-operator")
def vault_secrets_operator():
    """The "Test with K8s ..." line under "Build:" in each release's changelog section. Only
    releases whose section has the line, and whose tag exists, are recorded."""
    repo, path = "hashicorp/vault-secrets-operator", "CHANGELOG.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    sections = re.split(r"^## ", text, flags=re.MULTILINE)[1:]
    need(sections, "no release sections in the changelog")
    commit = file_commit(repo, sha, path)
    releases = []
    for section in sections:
        heading, _, body = section.partition("\n")
        version = re.fullmatch(r"(\d+\.\d+\.\d+) \([A-Z][a-z]+ \d+[a-z]{2}, \d{4}\)", heading.strip())
        # also a line with other words: anything about tests that gives Kubernetes patch versions
        lines = [line for line in body.splitlines()
                 if re.search(r"test with k8s|\btest\w*\b.*\b(k8s|kubernetes)\b.*\b1\.\d+\.\d+", line, re.I)]
        if not lines:
            continue
        need(version and len(lines) == 1, f"unexpected Kubernetes test line in section {heading.strip()!r}")
        build = re.search(r"^Build:\n((?:\* .*\n)+)", body + "\n", re.MULTILINE)
        tested = re.fullmatch(r"\* Test with K8s ((?:1\.\d+\.\d+, )*1\.\d+\.\d+)", lines[0].strip())
        need(build and lines[0] in build.group(1) and tested,
             f"the Kubernetes test line under Build: changed for {version.group(1)}")
        if not has_tag(repo, f"v{version.group(1)}"):
            continue  # not released yet
        releases.append({
            "version": version.group(1),
            "tested": sorted(tested.group(1).split(", "), key=version_key),
            "source": f"https://github.com/{repo}/blob/main/{path}",
            "source_commit": commit,
        })
    need(releases, "no release lists the Kubernetes versions it was tested with")
    return releases


# --- observability, policy and scaling ---------------------------------------

@extractor("keda")
def keda():
    """The table of tested versions in the newest documentation whose own row is filled in."""
    repo = "kedacore/keda-docs"
    sha = commit_sha(repo)
    for folder in sorted(versioned(listdir(repo, sha, "content/docs"), r"(\d+\.\d+)"), key=version_key, reverse=True):
        path = f"content/docs/{folder}/operate/cluster.md"
        text = read(repo, sha, path)
        need("shows the Kubernetes versions tested for each KEDA version" in text, "testing sentence changed")
        ranges = {}
        for version, kubernetes in table_under(text, ["KEDA", "Kubernetes"]):
            span = re.fullmatch(r"v(1\.\d+) - v(1\.\d+)", kubernetes)
            need(re.fullmatch(r"v\d+\.\d+", version) and version[1:] not in ranges and (span or kubernetes == "TBD"),
                 f"unexpected row {[version, kubernetes]}")
            ranges[version[1:]] = span
        if ranges.get(folder):
            break
    else:
        raise UpstreamChanged("no documentation version with a filled-in row")
    commit = file_commit(repo, sha, path)
    return [
        {
            "version": version,
            "tested": minor_range(*span.groups()),
            "source": f"https://github.com/{repo}/blob/main/{path}",
            "source_commit": commit,
        }
        for version, span in ranges.items() if span
    ]


KYVERNO_WORDING = "Kubernetes Versions Supported"


def kyverno_statement(text):
    """(version, min, max) from one revision of the releases page, or None if it has no statement."""
    version = re.search(r"\*\*(?:Supported|Latest) Release:\*\*\s*\|\s*v(\d+\.\d+)", text)
    span = re.search(rf"\*\*{KYVERNO_WORDING}:\*\*\s*\|\s*v(1\.\d+) - v(1\.\d+)", text)
    if not version and not span:
        return None
    need(version and span, "supported release table changed")
    return version.group(1), span.group(1), span.group(2)


@extractor("opentelemetry-operator")
def opentelemetry_operator():
    """The compatibility matrix: a supported Kubernetes range for each operator release."""
    repo, path = "open-telemetry/opentelemetry-operator", "docs/getting-started/compatibility.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    wording = "supported Kubernetes versions"
    need(f"precisely shows the {wording} for each operator release" in text, "sentence introducing the matrix changed")
    rows = table_rows(text)
    start = next((i for i, r in enumerate(rows) if r[:2] == ["OpenTelemetry Operator", "Kubernetes"]), None)
    need(start is not None, "compatibility matrix not found")
    commit = file_commit(repo, sha, path)
    releases = []
    for row in rows[start + 2:]:
        need(len(row) == 4, f"unexpected row {row}")
        if row[1] == "N/A":
            continue  # upstream makes no claim for this release
        version = re.fullmatch(r"v(\d+\.\d+\.\d+)", row[0])
        supported = re.fullmatch(r"v(1\.\d+) to v(1\.\d+)", row[1])
        need(version and supported, f"unexpected row {row[:2]}")
        low, high = supported.groups()
        need(version_key(low) <= version_key(high), f"range for {row[0]} runs backwards")
        releases.append({
            "version": version.group(1),
            "stated": {"min": low, "max": high, "wording": wording},
            "source": f"https://github.com/{repo}/blob/main/{path}#compatibility-matrix",
            "source_commit": commit,
        })
    return releases


@extractor("kyverno")
def kyverno():
    # The page names only the one supported release, so earlier releases are
    # read from its git history: each from the last commit that named it, and
    # delisted on the date of the commit that replaced it.
    repo, path = "kyverno/website", "src/content/docs/docs/installation/releases.md"
    sha = commit_sha(repo)
    history = paged(f"repos/{repo}/commits?path={urllib.parse.quote(path)}&sha={sha}")  # newest first
    need(history, f"no commit history for {path} in {repo}")
    releases, seen, newer = [], set(), None
    for commit in history:
        statement = kyverno_statement(read(repo, commit["sha"], path))
        if newer is None:
            need(statement, "supported release table not found")
        if statement and statement[0] not in seen:
            version, low, high = statement
            seen.add(version)
            entry = {
                "version": version,
                "stated": {"min": low, "max": high, "wording": KYVERNO_WORDING},
                "source": f"https://github.com/{repo}/blob/{'main' if newer is None else commit['sha']}/{path}",
                "source_commit": commit["sha"],
            }
            if newer is not None:
                entry["delisted"] = newer["commit"]["committer"]["date"][:10]
                entry["removed_commit"] = newer["sha"]
            releases.append(entry)
        newer = commit
    return releases


@extractor("metrics-server")
def metrics_server():
    repo, path = "kubernetes-sigs/metrics-server", "README.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    wording = "Supported Kubernetes version"
    rows = table_under(text, ["Metrics Server", "Metrics API group/version", wording])
    need("\n*Kubernetes versions lower than v1.16 require passing" in text or not any("*" in row[2] for row in rows),
         "the footnote on marked versions changed")
    commit = file_commit(repo, sha, path)
    releases = []
    for name, _, kubernetes in rows:
        version, span = re.fullmatch(r"(\d+\.\d+)\.x", name), re.fullmatch(r"\*?(1\.\d+)(?:\+|-(1\.\d+))", kubernetes)
        need(version and span, f"unexpected row {[name, kubernetes]}")
        releases.append({
            "version": version.group(1),
            "stated": {"min": span.group(1), "max": span.group(2) or "latest", "wording": wording},
            "source": f"https://github.com/{repo}#compatibility-matrix",
            "source_commit": commit,
        })
    return releases


@extractor("prometheus-operator")
def prometheus_operator():
    """The two sentences under "Kubernetes" on the compatibility page: a minimum Kubernetes
    version for releases from v0.84.0 on, and one for releases before it. The feature-gate
    alternative and the client-go note are not recorded (see the tool's notes)."""
    repo, path = "prometheus-operator/prometheus-operator", "Documentation/getting-started/compatibility.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    section = re.search(r"(?ms)^## Kubernetes\n(.*?)(?=^## )", text)
    need(section, "Kubernetes section not found")
    current = re.search(r"prometheus-operator >= v0\.84\.0 (requires Kubernetes) >= v(1\.\d+)\.0 \(or v1\.\d+\.0 with",
                        section.group(1))
    earlier = re.search(r"Releases before v0\.84\.0 (require Kubernetes) >= v(1\.\d+)\.0\.", section.group(1))
    need(current and earlier and len(re.findall(r"requires? Kubernetes", section.group(1))) == 2,
         "the sentences giving the minimum Kubernetes versions changed")
    source = f"https://github.com/{repo}/blob/main/{path}#kubernetes"
    commit = file_commit(repo, sha, path)
    return [
        {
            "version_range": band,
            "stated": {"min": match.group(2), "max": "latest", "wording": match.group(1)},
            "source": source,
            "source_commit": commit,
        }
        for band, match in (({"min": "0.84"}, current), ({"max": "0.83"}, earlier))
    ]


@extractor("tekton-pipelines")
def tekton_pipelines():
    """The README's "Required Kubernetes Version" lines. Each line gives a minimum Kubernetes
    version "starting from" a release line, so each overlaps the lines after it; each is
    recorded as a band that ends at the release line before the next line starts (CONTRIBUTING.md
    rule 7). The last band is open-ended."""
    repo, path = "tektoncd/pipeline", "README.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    section = re.search(r"(?ms)^### (Required Kubernetes Version)\n(.*?)(?=^#)", text)
    need(section, "Required Kubernetes Version section not found")
    lines = [re.fullmatch(r"- Starting from the v(\d+)\.(\d+)\.x release of Tekton: "
                          r"\*\*Kubernetes version (1\.\d+) or later\*\*", line)
             for line in section.group(2).splitlines() if line.strip()]
    need(lines and all(lines), "a line under Required Kubernetes Version changed")
    starts = [(int(m.group(1)), int(m.group(2))) for m in lines]
    need(starts == sorted(set(starts)), "the starting release lines are not in increasing order")
    source = f"https://github.com/{repo}/blob/main/{path}#required-kubernetes-version"
    commit = file_commit(repo, sha, path)
    releases = []
    for index, match in enumerate(lines):
        band = {"min": f"{starts[index][0]}.{starts[index][1]}"}
        if index + 1 < len(starts):
            major, minor = starts[index + 1]
            need(major == starts[index][0] and minor > 0, f"cannot end the band before v{major}.{minor}.x")
            band["max"] = f"{major}.{minor - 1}"
        releases.append({
            "version_range": band,
            "stated": {"min": match.group(3), "max": "latest", "wording": section.group(1)},
            "source": source,
            "source_commit": commit,
        })
    return releases[::-1]


@extractor("kube-prometheus")
def kube_prometheus():
    """The README's compatibility grid, per release branch. A tick is recorded as stated;
    an x is not recorded, because upstream does not say those versions do not work."""
    repo, path = "prometheus-operator/kube-prometheus", "README.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    section = re.search(r"(?ms)^## Compatibility\n(.*?)(?=^## )", text)
    need(section, "compatibility section not found")
    need("The following Kubernetes versions are supported and work as we test against these versions in their "
         "respective branches." in section.group(1), "the sentence introducing the grid changed")
    rows = table_rows(section.group(1))
    need(rows and rows[0][0] == "kube-prometheus stack", "table header changed")
    columns = []
    for cell in rows[0][1:]:
        minor = re.fullmatch(r"Kubernetes (1\.\d+)", cell)
        need(minor, f"unexpected column '{cell}'")
        columns.append(minor.group(1))
    commit = file_commit(repo, sha, path)
    releases = []
    for row in rows[2:]:
        branch = plain(row[0])
        if branch == "main":
            continue  # development branch, no release
        version = re.fullmatch(r"release-(\d+\.\d+)", branch)
        need(version and len(row) == len(columns) + 1 and all(c in ("✔", "x") for c in row[1:]),
             f"unexpected row {row[:2]}")
        supported = [m for m, c in zip(columns, row[1:]) if c == "✔"]
        if not supported:
            continue
        need(contiguous(supported), f"supported versions for {branch} are not one range")
        releases.append({
            "version": version.group(1),
            "stated": {"min": supported[0], "max": supported[-1], "wording": "Compatibility"},
            "source": f"https://github.com/{repo}#compatibility",
            "source_commit": commit,
        })
    return releases


@extractor("cluster-autoscaler")
def cluster_autoscaler():
    """The README's table of Kubernetes and Cluster Autoscaler versions, with or without its chart column.
    One old version carries a footnote on how it was tested, and no other may."""
    repo, path = "kubernetes/autoscaler", "cluster-autoscaler/README.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    need("The below combinations have been tested on GCP" in text, "testing sentence changed")
    columns = ["Kubernetes Version", "CA Version"]
    rows = table_under(text, [*columns, "Chart Version"] if tables_under(text, [*columns, "Chart Version"]) else columns)
    need(text.count("<sup>*</sup>") == 2, "the footnote changed")  # its mark in the table, and the footnote itself
    tested = {}
    for row in rows:
        kubernetes = re.fullmatch(r"(\d+\.\d+)\.[xX]", row[0])
        versions = [re.fullmatch(r"(\d+\.\d+)\.[xX](?:<sup>\*</sup>)?", item.strip()) for item in row[1].split(",")]
        need(kubernetes and all(versions), f"unexpected row {row[:2]}")
        for version in versions:
            tested.setdefault(version.group(1), []).append(kubernetes.group(1))
    commit = file_commit(repo, sha, path)
    return [
        {
            "version": version,
            "tested": sorted(kubernetes, key=version_key),
            "source": f"https://github.com/{repo}/blob/master/{path}#releases",
            "source_commit": commit,
        }
        for version, kubernetes in tested.items()
    ]


@extractor("vertical-pod-autoscaler")
def vertical_pod_autoscaler():
    """The installation guide's Compatibility table: a Kubernetes range for each VPA release line."""
    repo, path = "kubernetes/autoscaler", "vertical-pod-autoscaler/docs/installation.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    section = re.search(r"(?ms)^## (Compatibility)\n(.*?)(?=^## )", text)
    need(section, "Compatibility section not found")
    rows = table_rows(section.group(2))
    need(rows and rows[0] == ["VPA version", "Kubernetes version"], "Compatibility table header changed")
    commit = file_commit(repo, sha, path)
    releases = []
    for row in rows[2:]:
        version = re.fullmatch(r"(\d+\.\d+)\.x", row[0])
        kubernetes = re.fullmatch(r"(1\.\d+)\s*[–-]\s*(1\.\d+)", row[1]) if len(row) == 2 else None
        need(version and kubernetes, f"unexpected Compatibility row {row}")
        releases.append({
            "version": version.group(1),
            "stated": {"min": kubernetes.group(1), "max": kubernetes.group(2), "wording": section.group(1)},
            "source": f"https://github.com/{repo}/blob/master/{path}#compatibility",
            "source_commit": commit,
        })
    need(releases, "no rows in the Compatibility table")
    return releases


@extractor("karpenter")
def karpenter():
    """The file upstream generates its published compatibility matrix from: the lowest and
    highest Kubernetes minor of each release line."""
    repo, path = "aws/karpenter-provider-aws", "hack/docs/compatibilitymatrix_gen/compatibility.yaml"
    sha = commit_sha(repo)
    return karpenter_rows(read(repo, sha, path), repo, path, file_commit(repo, sha, path),
                          lambda version: has_tag(repo, f"v{version}.0"))


def karpenter_rows(text, repo, path, commit, released):
    """One entry per row, newest first. Upstream lists some lines twice; identical rows count
    once. Upstream can add a line shortly before its release, so the newest lines are left out
    until released(version) says their .0 release exists."""
    try:
        data = yaml.load(text, Loader=yaml.BaseLoader)  # strings only: 1.30 must not become 1.3
    except yaml.YAMLError as err:
        raise UpstreamChanged(f"{path} is not valid YAML") from err
    wording = "compatibility"
    need(isinstance(data, dict) and set(data) == {"name", wording} and data["name"] == "karpenter",
         "top-level keys or name changed")
    rows = data[wording]
    need(isinstance(rows, list) and rows, f"no rows under '{wording}'")
    ranges = {}
    for row in rows:
        need(isinstance(row, dict) and set(row) == {"appVersion", "minK8sVersion", "maxK8sVersion"}
             and all(isinstance(value, str) for value in row.values()), f"unexpected row {row}")
        version = re.fullmatch(r"(\d+\.\d+)\.x|(\d+\.\d+\.\d+)", row["appVersion"])
        low, high = row["minK8sVersion"], row["maxK8sVersion"]
        need(version and re.fullmatch(r"1\.\d+", low) and re.fullmatch(r"1\.\d+", high)
             and version_key(low) <= version_key(high), f"unexpected row {row}")
        version = version.group(1) or version.group(2)
        need(ranges.setdefault(version, (low, high)) == (low, high), f"{version} is listed twice with different ranges")
    versions = sorted(ranges, key=version_key, reverse=True)
    while versions and not released(versions[0]):
        versions.pop(0)
    need(versions, "no released version listed")
    return [{
        "version": version,
        "stated": {"min": ranges[version][0], "max": ranges[version][1], "wording": wording},
        "source": f"https://github.com/{repo}/blob/main/{path}",
        "source_commit": commit,
    } for version in versions]


# --- workloads and runtimes --------------------------------------------------

@extractor("argo-workflows")
def argo_workflows():
    """The sentence naming the Kubernetes patch versions each release branch was tested under."""
    repo, path = "argoproj/argo-workflows", "docs/tested-kubernetes-versions.md"
    releases = []
    for version, sha in released_branches(repo, r"release-(\d+\.\d+)", "v{}.0", "3.6"):
        match = re.search(r"^This version is tested under Kubernetes v(1\.\d+\.\d+) and v(1\.\d+\.\d+)\.\s*$",
                          read(repo, sha, path), re.MULTILINE)
        need(match, f"tested versions sentence not found on release-{version}")
        releases.append({
            "version": version,
            "tested": list(match.groups()),
            "source": f"https://github.com/{repo}/blob/release-{version}/{path}",
            "source_commit": file_commit(repo, sha, path),
        })
    return releases


@extractor("cluster-api")
def cluster_api():
    """The core provider's support matrix (rows: Kubernetes minors, columns: Cluster API
    minors). Plain ticks are the range. A tick that applies from a given patch release on
    ("✓ >= v1.13.1") is recorded with that patch release. "(only workload)" cells are left
    out (see the tool's notes)."""
    repo, path = "kubernetes-sigs/cluster-api", "docs/book/src/reference/versions.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    section = re.search(r"(?ms)^### Core provider \(`cluster-api-controller`\)\n(.*?)(?=^### )", text)
    need(section, "core provider section not found")
    wording = "support matrix"
    need(f"defines the {wording} for the Cluster API core provider" in section.group(1),
         "the sentence introducing the matrix changed")
    rows = table_rows(section.group(1))
    need(rows and rows[0][0] == "", "matrix header changed")
    versions = []
    for cell in rows[0][1:]:
        version = re.fullmatch(r"v(\d+\.\d+)(, _Maintenance Mode_)?", cell)
        need(version, f"unexpected column '{cell}'")
        versions.append(version.group(1))
    supported, from_patch = {v: [] for v in versions}, {v: {} for v in versions}
    for row in rows[2:]:
        minor = re.fullmatch(r"Kubernetes v(1\.\d+)", row[0])
        need(minor and len(row) == len(versions) + 1, f"unexpected row {row[:2]}")
        for version, cell in zip(versions, row[1:]):
            condition = re.fullmatch(r"✓ >= v((\d+\.\d+)\.\d+)", cell)
            need(condition or cell in ("", "✓", "✓ (only workload)"), f"unexpected cell '{cell}'")
            if cell == "✓":
                supported[version].append(minor.group(1))
            elif condition:
                need(condition.group(2) == version, f"'{cell}' names a patch release of another version than {version}")
                from_patch[version][minor.group(1)] = condition.group(1)
    commit = file_commit(repo, sha, path)
    releases = []
    for version, minors_ in supported.items():
        if not minors_:
            need(not from_patch[version], f"{version} is supported only from a patch release on")
            continue
        minors_ = sorted(minors_, key=version_key)
        need(contiguous(minors_), f"supported versions for {version} are not one range")
        need(all(version_key(m) > version_key(minors_[-1]) for m in from_patch[version]),
             f"a patch release of {version} adds a Kubernetes version that is not newer than its range")
        conditions = {"from_patch": from_patch[version]} if from_patch[version] else {}
        releases.append({
            "version": version,
            "stated": {"min": minors_[0], "max": minors_[-1], **conditions, "wording": wording},
            "source": f"https://github.com/{repo}/blob/main/{path}#core-provider-cluster-api-controller",
            "source_commit": commit,
        })
    return releases


@extractor("kubevirt")
def kubevirt():
    """The sig-release support matrix. Upstream defines an EOL cell as a Kubernetes
    version that KubeVirt supported, now past its end of life, so it is a support
    claim like a tick."""
    repo, path = "kubevirt/sig-release", "releases/k8s-support-matrix.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    wording = "KubeVirt to Kubernetes version support matrix"
    need(text.lstrip().startswith(f"# {wording}"), "page title changed")
    need("_EOL_ means that the Kubernetes version was supported by KubeVirt but has reached end of life" in text,
         "the note defining EOL changed")
    rows = table_rows(text)
    need(rows and rows[0][0] == "KubeVirt version", "table header changed")
    columns = []
    for cell in rows[0][1:]:
        minor = re.fullmatch(r"(1\.\d+)(<sup>EOL</sup>)?", cell)
        need(minor, f"unexpected column '{cell}'")
        columns.append(minor.group(1))
    commit = file_commit(repo, sha, path)
    releases = []
    for row in rows[2:]:
        need(len(row) == len(columns) + 1 and re.fullmatch(r"\d+\.\d+", row[0]), f"unexpected row {row[:2]}")
        need(all(c in ("✓", "EOL", "-") for c in row[1:]), f"unexpected cell in row {row[0]}")
        supported = sorted((m for m, c in zip(columns, row[1:]) if c in ("✓", "EOL")), key=version_key)
        if not supported:
            continue
        need(contiguous(supported), f"supported versions for {row[0]} are not one range")
        releases.append({
            "version": row[0],
            "stated": {"min": supported[0], "max": supported[-1], "wording": wording},
            "source": f"https://github.com/{repo}/blob/main/{path}",
            "source_commit": commit,
        })
    return releases


@extractor("node-feature-discovery")
def node_feature_discovery():
    """The "Kubernetes compatibility" sentence on the versions page of each release branch,
    from release-0.16 (the first with the section). A branch is read once its .0 release is
    tagged; master documents the next release and is not read."""
    repo, path = "kubernetes-sigs/node-feature-discovery", "docs/reference/versions.md"
    wording = "Kubernetes compatibility"
    releases = []
    for version, sha in released_branches(repo, r"release-(\d+\.\d+)", "v{}.0", "0.16"):
        _, phrase, after = read(repo, sha, path).partition(f"## {wording}\n")
        need(phrase, f"{wording} section not found on release-{version}")
        match = re.match(r"\s*Node Feature Discovery is compatible with Kubernetes v(1\.\d+) and later\.(?:\n|$)", after)
        need(match, f"Kubernetes compatibility sentence changed on release-{version}")
        releases.append({
            "version": version,
            "stated": {"min": match.group(1), "max": "latest", "wording": wording},
            "source": f"https://github.com/{repo}/blob/release-{version}/{path}",
            "source_commit": file_commit(repo, sha, path),
        })
    return releases


def gpu_operator_footnote(lines, mark, version):
    """The text of the footnote that a mark such as |fn4|_ links to: ".. _fn4: #k8s-version" names
    its place, and the text runs from ".. _k8s-version:" to the next directive."""
    links = [link.group(1) for line in lines if (link := re.fullmatch(rf"\.\. _{mark}: #(\S+)", line.strip()))]
    places = [i for i, line in enumerate(lines) if line.strip() in [f".. _{link}:" for link in links]]
    need(len(links) == 1 and len(places) == 1, f"footnote {mark} not found for {version}")
    after = [line.strip() for line in lines[places[0] + 1:]]
    end = next((i for i, line in enumerate(after) if line.startswith("..")), len(after))
    return " ".join(line for line in after[:end] if line)


def gpu_operator_kubernetes(text, version):
    """The Kubernetes column of the platform support page's operating system table, as a stated range:
    one range, the same on every operating system row that has one. A footnote on the column may say
    that the newest version was added in a patch release ("Kubernetes v1.35 support was added in
    v25.10.1 and later."). The range then ends before it, because the page states it for only part of
    the release line."""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines)
                  if line.strip() == "Supported Operating Systems and Kubernetes Platforms"), None)
    need(start is not None, f"operating systems section not found for {version}")
    header = next((i for i in range(start, len(lines)) if re.match(r"\s*- Kubernetes\b", lines[i])), None)
    need(header is not None and "The GPU Operator has been validated" in "\n".join(lines[start:header]),
         f"the validated sentence or the Kubernetes column changed for {version}")
    first = next(i for i in range(header, start, -1) if re.match(r"\s*\* - ", lines[i]))
    indent = lines[first].index("*")
    rows = []
    for line in lines[first:]:
        if line.strip() and len(line) - len(line.lstrip()) < indent:
            break  # end of the table
        if line.startswith(" " * indent + "* -"):
            rows.append([line[indent + 3:].strip()])
        elif re.match(" " * indent + r"  -( |$)", line):
            rows[-1].append(line[indent + 3:].strip())
        elif line.strip() and rows:
            rows[-1][-1] = (rows[-1][-1] + " " + line.strip()).strip()
    column = re.fullmatch(r"Kubernetes \|fn1\|_(?:, \|(\w+)\|_)?", "".join(rows[0][1:2]))
    need(column, f"the Kubernetes column or its footnotes changed for {version}")
    ranges = {row[1] for row in rows[1:] if len(row) > 1 and row[1]}
    need(len(ranges) == 1, f"operating systems give different Kubernetes ranges for {version}: {sorted(ranges)}")
    span = re.fullmatch(r"(1\.\d+)---(1\.\d+)", ranges.pop())
    need(span, f"unexpected Kubernetes range for {version}")
    low, high = span.groups()
    if not column.group(1):  # only the general footnote, on Kubernetes' own support period
        return {"min": low, "max": high}
    added = re.fullmatch(r":sup:`\d+` Kubernetes v(1\.\d+) support was added in v((\d+\.\d+)\.[1-9]\d*) and later\.",
                         gpu_operator_footnote(lines, column.group(1), version))
    listed = minor_range(low, high)
    need(added and added.group(1) == high and added.group(3) == version and len(listed) > 1,
         f"unexpected footnote on the Kubernetes column for {version}")
    return {"min": low, "max": listed[-2], "from_patch": {high: added.group(2)}}


@extractor("gpu-operator")
def gpu_operator():
    """The Kubernetes column of the platform support page in NVIDIA's documentation repository, which
    says the operator "has been validated" with these operating systems and Kubernetes versions. The
    main branch documents the version its repo.toml names; release-X.Y branches document X.Y, from
    25.10 on. A version is read once its .0 release is tagged in NVIDIA/gpu-operator."""
    repo, path, code = "NVIDIA/cloud-native-docs", "gpu-operator/platform-support.rst", "NVIDIA/gpu-operator"
    sources = {}
    for branch in paged(f"repos/{repo}/branches"):
        match = re.fullmatch(r"release-(\d+\.\d+)", branch["name"])
        if match and version_key(match.group(1)) >= version_key("25.10"):
            sources[match.group(1)] = (branch["name"], branch["commit"]["sha"])
    sha = commit_sha(repo)
    current = re.search(r'^project = "gpu-operator"\n(?:(?!project = ).*\n)*?version = "(\d+\.\d+)"',
                        read(repo, sha, "repo.toml"), re.MULTILINE)
    need(current, "the gpu-operator version in repo.toml not found")
    sources.setdefault(current.group(1), ("main", sha))
    releases = []
    for version, (branch, ref) in sorted(sources.items(), key=lambda item: version_key(item[0]), reverse=True):
        if not has_tag(code, f"v{version}.0"):
            continue  # documents a release not out yet
        stated = gpu_operator_kubernetes(read(repo, ref, path), version)
        releases.append({
            "version": version,
            "stated": {**stated, "wording": "validated"},
            "source": f"https://github.com/{repo}/blob/{branch}/{path}",
            "source_commit": file_commit(repo, ref, path),
        })
    return releases


@extractor("spark-operator")
def spark_operator():
    """The README's Version Matrix. Upstream says the Kubernetes column lists the versions the
    end-to-end tests ran against from v2.1.x on (recorded as tested), and that the v2.0.x row
    shows the minimum version documented at the time (recorded as stated)."""
    repo, path = "kubeflow/spark-operator", "README.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    section = re.search(r"(?ms)^## Version Matrix\n(.*?)(?=^## )", text)
    need(section, "Version Matrix section not found")
    need("For `v2.1.x` and later, the Kubernetes Version column lists the versions that the end-to-end tests "
         "ran against for that release." in section.group(1), "the sentence about tested versions changed")
    need("`v2.0.x` predates the end-to-end test matrix, so its row shows the minimum version documented at the "
         "time." in section.group(1), "the sentence about the v2.0.x row changed")
    rows = table_rows(section.group(1))
    need(rows and rows[0][:3] == ["Operator Version", "API Version", "Kubernetes Version"], "table header changed")
    commit = file_commit(repo, sha, path)
    releases = []
    for row in rows[2:]:
        version = re.fullmatch(r"`v(\d+\.\d+)\.x`", row[0])
        need(version and len(row) > 2, f"unexpected row {row[:3]}")
        version = version.group(1)
        tested = re.fullmatch(r"(1\.\d+) - (1\.\d+)", row[2])
        minimum = re.fullmatch(r"(1\.\d+)\+", row[2])
        entry = {"version": version}
        if version_key(version) >= version_key("2.1"):
            need(tested, f"unexpected Kubernetes versions {row[2]!r} for {version}")
            entry["tested"] = minor_range(tested.group(1), tested.group(2))
        else:
            need(version == "2.0" and minimum, f"unexpected Kubernetes versions {row[2]!r} for {version}")
            entry["stated"] = {"min": minimum.group(1), "max": "latest", "wording": "Kubernetes Version"}
        releases.append({**entry, "source": f"https://github.com/{repo}#version-matrix", "source_commit": commit})
    return releases


@extractor("kserve")
def kserve():
    """The minimum Kubernetes version on the Standard-mode installation page of each versioned
    docs folder of the KServe website. A folder is read once its .0 release is tagged in
    kserve/kserve; the unversioned docs folder documents the next release and is not read."""
    repo, docs = "kserve/website", "versioned_docs"
    sha = commit_sha(repo)
    releases = []
    for version, folder in versioned(listdir(repo, sha, docs), r"version-(\d+\.\d+)").items():
        if not has_tag("kserve/kserve", f"v{version}.0"):
            continue
        path = f"{docs}/{folder}/admin-guide/kubernetes-deployment.md"
        _, phrase, after = read(repo, sha, path).partition("KServe has the following minimum requirements:")
        need(phrase, f"minimum requirements sentence not found for {version}")
        match = re.match(r"\s*- \*\*Kubernetes\*\*: Version (1\.\d+)\+\n", after)
        need(match, f"Kubernetes requirement not found first under minimum requirements for {version}")
        releases.append({
            "version": version,
            "stated": {"min": match.group(1), "max": "latest", "wording": "minimum requirements"},
            "source": f"https://github.com/{repo}/blob/main/{path}",
            "source_commit": file_commit(repo, sha, path),
        })
    return releases


@extractor("volcano")
def volcano():
    """The README's Kubernetes compatibility grid, and the archive page for releases the README
    no longer lists. A tick ("exactly compatible") is recorded as stated; "+" and "-" (partial
    compatibility) and the HEAD row are not recorded."""
    repo, sha = "volcano-sh/volcano", commit_sha("volcano-sh/volcano")
    wording = "exactly compatible"
    sources = [
        ("README.md", "## Kubernetes compatibility", f"https://github.com/{repo}#kubernetes-compatibility"),
        ("docs/user-guide/version-compatibility-archive.md", "## Complete Compatibility Matrix",
         f"https://github.com/{repo}/blob/master/docs/user-guide/version-compatibility-archive.md"),
    ]
    releases = {}
    for path, heading, source in sources:
        text = read(repo, sha, path)
        _, phrase, after = text.partition(heading)
        need(phrase, f"{heading!r} not found in {path}")
        need(f"* `✓` Volcano and the Kubernetes version are {wording}." in after, f"the key for ticks changed in {path}")
        rows = table_rows(after)
        need(rows, f"no grid in {path}")
        columns = []
        for cell in rows[0][1:]:
            minor = re.fullmatch(r"Kubernetes (1\.\d+)", cell)
            need(minor, f"unexpected column {cell!r} in {path}")
            columns.append(minor.group(1))
        commit = None
        for row in rows[2:]:
            if row[0] == "Volcano HEAD (master)":
                continue  # development branch, no release
            version = re.fullmatch(r"Volcano v(\d+\.\d+)", row[0])
            need(version and len(row) == len(columns) + 1 and all(c in ("✓", "+", "-", "") for c in row[1:]),
                 f"unexpected row {row[:2]} in {path}")
            if version.group(1) in releases:
                continue  # the README's row takes precedence over the archive's
            ticked = sorted((m for m, c in zip(columns, row[1:]) if c == "✓"), key=version_key)
            if not ticked:
                continue
            need(contiguous(ticked), f"ticked versions for {row[0]} are not one range")
            commit = commit or file_commit(repo, sha, path)
            releases[version.group(1)] = {
                "version": version.group(1),
                "stated": {"min": ticked[0], "max": ticked[-1], "wording": wording},
                "source": source,
                "source_commit": commit,
            }
    return list(releases.values())


@extractor("kueue")
def kueue():
    """The installation page's prerequisite sentence in each versioned docs folder. The
    unversioned folder documents the next release and is not read."""
    repo, docs = "kubernetes-sigs/kueue", "site/content/en"
    sha = commit_sha(repo)
    releases = []
    for version, folder in versioned(listdir(repo, sha, docs), r"v(\d+\.\d+)").items():
        if not has_tag(repo, f"{folder}.0"):
            continue
        path = f"{docs}/{folder}/docs/getting-started/installation.md"
        match = re.search(r"A Kubernetes cluster is running; Version (1\.\d+) or newer version is recommended as "
                          r"only such versions are (officially supported and tested)\.", read(repo, sha, path))
        need(match, f"Kubernetes prerequisite sentence not found for {version}")
        releases.append({
            "version": version,
            "stated": {"min": match.group(1), "max": "latest", "wording": match.group(2)},
            "source": f"https://github.com/{repo}/blob/main/{path}",
            "source_commit": file_commit(repo, sha, path),
        })
    return releases


@extractor("talos")
def talos():
    """The Kubernetes row of each Talos version's support matrix, in the documentation
    repository, read from that version's own column. A folder is read once the version's
    .0 release is tagged in siderolabs/talos (the newest folder documents the next release)."""
    repo, docs = "siderolabs/docs", "public/talos"
    sha = commit_sha(repo)
    releases = []
    for version, folder in versioned(listdir(repo, sha, docs), r"v(\d+\.\d+)").items():
        if version_key(version) < version_key("1.10") or not has_tag("siderolabs/talos", f"v{version}.0"):
            continue
        path = f"{docs}/{folder}/getting-started/support-matrix.mdx"
        rows = table_rows(read(repo, sha, path))
        own, kubernetes = ([row[1:] for row in rows if row[0] == name] for name in ("Talos Version", "Kubernetes"))
        need(len(own) == 1 and own[0][:1] == [version], f"the first column of the {version} support matrix is not {version}")
        need(len(kubernetes) == 1 and kubernetes[0], f"no one Kubernetes row in the {version} support matrix")
        listed = minor_list(kubernetes[0][0])
        need(contiguous(listed), f"Kubernetes versions for {version} are not one range")
        releases.append({
            "version": version,
            "stated": {"min": listed[0], "max": listed[-1], "wording": "Support Matrix"},
            "source": f"https://github.com/{repo}/blob/main/{path}",
            "source_commit": file_commit(repo, sha, path),
        })
    return releases


@extractor("karmada")
def karmada():
    """The README's grid of "compatibility test results": a tick is recorded as tested. Blank,
    "+" and "-" cells and the HEAD row are not recorded."""
    repo, path = "karmada-io/karmada", "README.md"
    sha = commit_sha(repo)
    text = read(repo, sha, path)
    section = re.search(r"(?ms)^## Kubernetes compatibility\n(.*?)(?=^## )", text)
    need(section, "Kubernetes compatibility section not found")
    need("The following table shows compatibility test results for each Karmada version" in section.group(1),
         "the sentence introducing the table changed")
    need("* `✓` Karmada and the Kubernetes version are exactly compatible." in section.group(1), "the key changed")
    rows = table_rows(section.group(1))
    need(rows, "table not found")
    columns = []
    for cell in rows[0][1:]:
        minor = re.fullmatch(r"Kubernetes (1\.\d+)", cell)
        need(minor, f"unexpected column {cell!r}")
        columns.append(minor.group(1))
    commit = file_commit(repo, sha, path)
    releases = []
    for row in rows[2:]:
        if row[0] == "Karmada HEAD (master)":
            continue  # development branch, no release
        version = re.fullmatch(r"Karmada v(\d+\.\d+)", row[0])
        need(version and len(row) == len(columns) + 1 and all(c in ("✓", "+", "-", "") for c in row[1:]),
             f"unexpected row {row[:2]}")
        tested = sorted((m for m, c in zip(columns, row[1:]) if c == "✓"), key=version_key)
        if tested:
            releases.append({
                "version": version.group(1),
                "tested": tested,
                "source": f"https://github.com/{repo}#kubernetes-compatibility",
                "source_commit": commit,
            })
    return releases


# --- Kubernetes window -------------------------------------------------------

def kubernetes_window():
    """(latest four Kubernetes minors, commit) from the release schedule data."""
    repo = "kubernetes/website"
    sha = commit_sha(repo)
    window = window_from_schedule(read(repo, sha, "data/releases/schedule.yaml"))
    return window, file_commit(repo, sha, "data/releases/schedule.yaml")


def window_from_schedule(text, today=None):
    """The latest four released minors in the release schedule data: a minor
    counts once its releaseDate has come, not while it is only scheduled."""
    today = today or datetime.date.today().isoformat()
    schedule = yaml.safe_load(text)
    released = []
    for entry in schedule["schedules"]:
        date = str(entry.get("releaseDate") or "")
        need(re.fullmatch(r"\d{4}-\d{2}-\d{2}", date), f"no releaseDate for {entry.get('release')}")
        if date <= today:
            released.append(str(entry["release"]))
    released.sort(key=version_key, reverse=True)
    need(len(released) >= 4, "release schedule lists fewer than four released minors")
    return released[:4]
