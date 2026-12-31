/* Upgrade check (docs/upgrade-check.md): what upstream states about the tools a reader runs, on the Kubernetes
   version they are moving to.

   Everything shown comes from data/v2/index.json, whose matrix scripts/generate.py builds with the same code as
   the matrix page. This script only looks levels up, filters, keeps the index's own order and displays: it never
   works out a level, and it never compares versions. tests/test_upgrade_check.py checks the source for that, and
   tests/js/upgrade_check.test.js tests the core below with Node's test runner (node --test).

   Plain JavaScript with no dependencies and no build step. It uses no template literals, so the source check can
   find every string. The state is in the query string, for example ?k=1.37&t=velero:1.18,cilium, where a version
   is the row's label as the site shows it. The last state is also kept in localStorage, used only when the
   address has none. */
(function () {
  "use strict";

  // The labels a cell can have, in the order of the key on the page (LEVEL_KEY in scripts/generate.py; a test checks
  // that they match). Used only to order the counts in the summary: every label shown comes from a cell in index.json.
  const LABELS = ["tested", "stated", "stated from", "minimum only", "unsupported", "above range", "below range", "unknown"];

  // ---- The core: no DOM, so it can be tested in Node. ----

  // As scripts/generate.py orders tools: by lowercased title, character by character.
  function byTitle(a, b) {
    const x = a.title.toLowerCase();
    const y = b.title.toLowerCase();
    return x < y ? -1 : x > y ? 1 : 0;
  }

  // [{name, title, tools}] in the site's category order, each group sorted by title, leaving out empty ones.
  // A category the index gives no title for is listed last, under its own name.
  function groupTools(index) {
    const groups = (index.categories || []).map(function (c) {
      return { name: c.name, title: c.title, tools: [] };
    });
    index.tools.forEach(function (tool) {
      let group = groups.find(function (g) { return g.name === tool.category; });
      if (!group) {
        group = { name: tool.category, title: tool.category, tools: [] };
        groups.push(group);
      }
      group.tools.push(tool);
    });
    groups.forEach(function (g) { g.tools.sort(byTitle); });
    return groups.filter(function (g) { return g.tools.length > 0; });
  }

  // Every tool's name, in the order the site lists them.
  function siteOrder(index) {
    return groupTools(index).flatMap(function (g) {
      return g.tools.map(function (t) { return t.name; });
    });
  }

  // Whether a tool matches the filter box: part of its title or name, ignoring case.
  function matches(tool, text) {
    const needle = text.trim().toLowerCase();
    return !needle || tool.title.toLowerCase().includes(needle) || tool.name.includes(needle);
  }

  function hasQuery(search) {
    const params = new URLSearchParams(search);
    return params.has("k") || params.has("t");
  }

  // The state a query string asks for. A Kubernetes version outside the window falls back to the newest, and a
  // tool the index doesn't have is left out; both are reported, so the page can say so.
  function parseQuery(search, index) {
    const params = new URLSearchParams(search);
    const minors = index.kubernetes.window;
    const state = { minor: minors[0], picks: [], badMinor: null, unknownTools: [] };
    const asked = params.get("k");
    if (asked) {
      if (minors.includes(asked)) {
        state.minor = asked;
      } else {
        state.badMinor = asked;
      }
    }
    const order = siteOrder(index);
    (params.get("t") || "").split(",").forEach(function (item) {
      const colon = item.indexOf(":");
      const name = (colon < 0 ? item : item.slice(0, colon)).trim();
      const label = colon < 0 ? "" : item.slice(colon + 1).trim();
      const seen = state.picks.some(function (p) { return p.name === name; }) || state.unknownTools.includes(name);
      if (!name || seen) {
        return;
      }
      if (order.includes(name)) {
        state.picks.push({ name: name, label: label });
      } else {
        state.unknownTools.push(name);
      }
    });
    state.picks.sort(function (a, b) { return order.indexOf(a.name) - order.indexOf(b.name); });
    return state;
  }

  function encode(text) {
    return encodeURIComponent(text).replace(/%20/g, "+");
  }

  // The query string for a state: empty for the default (newest minor, no tools).
  function buildQuery(state, index) {
    if (state.picks.length === 0 && state.minor === index.kubernetes.window[0]) {
      return "";
    }
    let query = "?k=" + encode(state.minor);
    if (state.picks.length > 0) {
      query += "&t=" + state.picks.map(function (p) {
        return encode(p.name) + (p.label ? ":" + encode(p.label) : "");
      }).join(",");
    }
    return query;
  }

  // What to show for one picked tool on one Kubernetes minor. Every cell is the index's own object, looked up.
  // The index lists each tool's rows newest first, so "newest" is the first row that fits.
  function toolResult(index, pick, minor) {
    const tool = index.tools.find(function (t) { return t.name === pick.name; });
    const rows = tool.matrix;
    const row = pick.label ? rows.find(function (r) { return r.label === pick.label; }) || null : null;
    const newestTested = rows.find(function (r) { return r.kubernetes[minor].level === "tested"; }) || null;
    const firstStated = rows.find(function (r) {
      const cell = r.kubernetes[minor];
      return cell.stated_from_patch || (cell.level === "stated" && !cell.minimum);
    }) || null;
    // A stated row older than the newest tested one would only be noise, so it is shown only when it is newer.
    const statedIsNewer = firstStated && (!newestTested || rows.indexOf(firstStated) < rows.indexOf(newestTested));
    // A minimum doesn't name this Kubernetes version, so an older version of the tool that gives only that is not worth
    // moving to. Only the newest version's is offered: the first row whose range doesn't start after this Kubernetes
    // version.
    const newest = rows.find(function (r) { return !r.kubernetes[minor].stated_min; });
    const newestMinimum = newest && newest.kubernetes[minor].minimum ? newest : null;
    return {
      tool: tool,
      label: pick.label,
      row: row,
      cell: row ? row.kubernetes[minor] : null,
      missing: Boolean(pick.label) && !row,
      newestTested: newestTested,
      newestStated: statedIsNewer ? firstStated : null,
      newestMinimum: newestMinimum,
      olderMinimum: !newestMinimum && rows.some(function (r) { return Boolean(r.kubernetes[minor].minimum); }),
      behind: tool.last_checked < index.last_checked,
    };
  }

  // Plain counts for the summary: how many picked versions have each label, in the key's order.
  function summarize(results) {
    const chosen = results.filter(function (r) { return r.cell; });
    return {
      chosen: chosen.length,
      counts: LABELS.map(function (label) {
        return { label: label, count: chosen.filter(function (r) { return shownLabel(r.cell) === label; }).length };
      }).filter(function (c) { return c.count > 0; }),
      unchosen: results.filter(function (r) { return !r.label; }).length,
      missing: results.filter(function (r) { return r.missing; }).length,
    };
  }

  function plural(n, one, many) {
    return n + " " + (n === 1 ? one : many);
  }

  function summaryText(summary, minor) {
    const parts = [];
    if (summary.chosen > 0) {
      parts.push("At the versions you run, on Kubernetes " + minor + ": " + summary.counts.map(function (c) {
        return c.count + " " + c.label + (c.label === "stated from" ? " a given patch release" : "");
      }).join(", ") + ".");
      if (summary.unchosen > 0) {
        parts.push(plural(summary.unchosen, "tool has", "tools have") + " no version chosen.");
      }
    } else {
      parts.push("Pick the version you run of each tool to see its level on Kubernetes " + minor + ".");
    }
    if (summary.missing > 0) {
      parts.push(plural(summary.missing, "version from the link is", "versions from the link are") + " not current.");
    }
    return parts.join(" ");
  }

  // The label of the button that leads from the tool picker to the results.
  function resultsLabel(n) {
    return "See results (" + plural(n, "tool", "tools") + ")";
  }

  // The label a cell shows, as shown() in scripts/generate.py: its level, unless the index says that upstream states this
  // Kubernetes version only from a patch release on, that a minimum is all it gave, or that its stated range ends before
  // this Kubernetes version or starts after it.
  function shownLabel(cell) {
    if (cell.stated_from_patch) {
      return "stated from";
    }
    if (cell.stated_max || cell.stated_min) {
      return cell.stated_max ? "above range" : "below range";
    }
    return cell.minimum ? "minimum only" : cell.level;
  }

  // The tested versions a cell shows: a bare minor is left out, because it only repeats the Kubernetes version.
  function shownTested(cell, minor) {
    return (cell.tested || []).filter(function (v) { return v !== minor; });
  }

  // What a cell shows next to its label, as shown() in scripts/generate.py: that patch release, the end of the stated
  // range, the minimum if that is all upstream gave, or the tested versions.
  function shownDetail(cell, minor) {
    if (cell.stated_from_patch) {
      return "patch " + cell.stated_from_patch;
    }
    if (cell.stated_max || cell.stated_min) {
      return cell.stated_max ? "(up to " + cell.stated_max + ")" : "(from " + cell.stated_min + ")";
    }
    return cell.minimum ? cell.minimum + "+" : shownTested(cell, minor).join(", ");
  }

  // What a label that is easy to misread does not mean, for the cell of the version the reader runs: the rest of a
  // sentence that starts with the label, or "" for the other labels.
  function caution(cell) {
    if (cell.stated_from_patch) {
      return " patch " + cell.stated_from_patch + " covers that release and later ones, and says nothing about earlier ones.";
    }
    if (cell.stated_max || cell.stated_min) {
      return " does not mean unsupported. It means the range upstream states " +
        (cell.stated_max ? "ends at " + cell.stated_max : "starts at " + cell.stated_min) +
        "; the upstream source may say more.";
    }
    if (cell.level !== "unknown") {
      return "";
    }
    return " does not mean incompatible. It means no claim is recorded for this combination; the upstream source may say more." +
      (cell.tested_max ? " The newest Kubernetes version it lists as tested is " + cell.tested_max + "." : "");
  }

  // What a result says when it has no version to offer, or "". That an older version gives a minimum is left out if the
  // reader runs one that does: its own cell says so.
  function nothingOffered(result, minor) {
    if (result.newestTested || result.newestStated || result.newestMinimum) {
      return "";
    }
    const older = result.olderMinimum && !(result.cell && result.cell.minimum);
    return "No current version of " + result.tool.title + " has a tested or stated claim for " + minor + "." +
      (older ? " An older version gives only a minimum and doesn't name " + minor + ", so it is not offered." : "");
  }

  const core = {
    LABELS: LABELS,
    buildQuery: buildQuery,
    caution: caution,
    groupTools: groupTools,
    hasQuery: hasQuery,
    matches: matches,
    nothingOffered: nothingOffered,
    parseQuery: parseQuery,
    resultsLabel: resultsLabel,
    shownDetail: shownDetail,
    shownLabel: shownLabel,
    shownTested: shownTested,
    siteOrder: siteOrder,
    summarize: summarize,
    summaryText: summaryText,
    toolResult: toolResult,
  };

  if (typeof module === "object" && module.exports) {
    module.exports = core;
  }
  if (typeof document === "undefined") {
    return;
  }

  // ---- The page. ----

  // The CSS class of each label that is not its level's name, as LABEL_CLASSES in scripts/generate.py.
  const LABEL_CLASSES = { "stated from": "from", "minimum only": "minimum", "above range": "outside", "below range": "outside" };
  const STORAGE_KEY = "k8s-m8s/upgrade-check";
  // Captured now: currentScript is only set while the script first runs. Paths are relative to this file,
  // javascripts/upgrade-check.js, so they work at any page address.
  const scriptUrl = document.currentScript ? document.currentScript.src : null;

  function sitePath(path) {
    return new URL(path, scriptUrl).href;
  }

  // An element with attributes and children. Text goes in as text, never as HTML.
  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (key) {
      const value = attrs[key];
      if (value === null || value === undefined || value === false) {
        return;
      }
      if (key === "text") {
        node.textContent = value;
      } else if (key === "class") {
        node.className = value;
      } else {
        node.setAttribute(key, value === true ? "" : value);
      }
    });
    (children || []).forEach(function (child) {
      if (child !== null && child !== undefined && child !== false) {
        node.append(child);
      }
    });
    return node;
  }

  function link(href, text, attrs) {
    return el("a", Object.assign({ href: href, text: text }, attrs || {}));
  }

  // A cell as the site shows it: its label (docs/stylesheets/extra.css), and what goes next to it.
  function claim(cell, minor) {
    const label = shownLabel(cell);
    const detail = shownDetail(cell, minor);
    return el("span", { class: "k8s-upgrade-claim" }, [
      el("span", { class: "k8s-level k8s-" + (LABEL_CLASSES[label] || label), text: label }),
      detail ? " " : null,
      detail ? el("span", { class: "k8s-detail", text: detail }) : null,
    ]);
  }

  function sourceLink(tool, row) {
    if (!row.source_url) {
      return null;
    }
    return link(row.source_url, "upstream source", {
      class: "k8s-upgrade-source",
      "aria-label": "Upstream source for " + tool.title + " " + row.label,
    });
  }

  // The tool's page on this site: the index's page_url, at this site's address (so a local preview stays local).
  function pageLink(tool, text) {
    return link(new URL(tool.page_url).pathname, text);
  }

  // A box styled like the theme's admonitions (the matrix page's "Upstream last checked" box). No title if null.
  function admonition(kind, title, paragraphs) {
    return el("div", { class: "admonition " + kind }, [title ? el("p", { class: "admonition-title" }, title) : null]
      .concat(paragraphs.map(function (p) { return el("p", {}, p); })));
  }

  // The "Upstream last checked" box, with its date marked as on the other pages, so that last-checked.js can turn it
  // into a warning.
  function checkedBox(date) {
    return admonition("info", ["Upstream last checked on ", el("time", { class: "k8s-checked", datetime: date, text: date })], [[
      "Every current entry was compared with its upstream source on this date, unless a tool's result below " +
      "says otherwise.",
    ]]);
  }

  function boot() {
    const mount = document.getElementById("k8s-upgrade");
    if (!mount || !scriptUrl) {
      return;
    }
    mount.replaceChildren(el("p", { class: "k8s-upgrade-loading", text: "Loading the data…" }));
    fetch(sitePath("../data/v2/index.json"))
      .then(function (response) {
        if (!response.ok) {
          throw new Error("index.json: HTTP " + response.status);
        }
        return response.json();
      })
      .then(function (index) { start(mount, index); })
      .catch(function (error) {
        console.error(error);
        mount.replaceChildren(el("p", {}, [
          "The data could not be loaded. The ",
          link(sitePath("../matrix/"), "compatibility matrix"),
          " shows the same data.",
        ]));
      });
  }

  function start(mount, index) {
    let search = window.location.search;
    if (!hasQuery(search)) {
      try {
        const stored = window.localStorage.getItem(STORAGE_KEY);
        if (stored && hasQuery(stored)) {
          search = stored;
          window.history.replaceState(null, "", stored);
        }
      } catch (e) {
        // no localStorage (private mode, blocked): start from the defaults
      }
    }
    const state = parseQuery(search, index);
    const groups = groupTools(index);
    const minors = index.kubernetes.window;

    // What was in the link but can't be shown.
    const notices = [];
    if (state.badMinor) {
      notices.push(["Kubernetes " + state.badMinor + " from the link is not one of the versions this site covers (" +
        minors.join(", ") + "), so Kubernetes " + state.minor + " is shown."]);
    }
    if (state.unknownTools.length) {
      notices.push(["The link names a tool this site doesn't list: " + state.unknownTools.join(", ") + "."]);
    }

    // Kubernetes version
    const target = el("fieldset", { class: "k8s-upgrade-target" }, [
      el("legend", { text: "Kubernetes version you're moving to" }),
    ].concat(minors.map(function (minor) {
      return el("label", {}, [
        el("input", { type: "radio", name: "k8s-upgrade-minor", value: minor, checked: minor === state.minor }),
        " " + minor,
      ]);
    })));

    // Tools
    const pickerSummary = el("summary");
    const filter = el("input", { type: "search", id: "k8s-upgrade-filter", autocomplete: "off", spellcheck: "false" });
    const filterCount = el("span", { class: "k8s-upgrade-count", role: "status" });
    const noMatch = el("p", { class: "k8s-upgrade-nomatch", hidden: true });
    const clear = el("button", { type: "button", class: "k8s-upgrade-button", text: "Clear selection" });
    // The way to the results, which start below the list. The styles keep it in view while the list scrolls.
    const seeResults = el("button", { type: "button" });
    const bar = el("div", { class: "k8s-upgrade-bar" }, [seeResults]);
    const boxes = {};
    const groupNodes = groups.map(function (group) {
      const items = group.tools.map(function (tool) {
        const box = el("input", { type: "checkbox", value: tool.name });
        boxes[tool.name] = box;
        return el("li", {}, [el("label", {}, [box, " " + tool.title])]);
      });
      return { group: group, items: items, node: el("fieldset", { class: "k8s-upgrade-group" }, [
        el("legend", { text: group.title }),
        el("ul", {}, items),
      ]) };
    });
    const picker = el("details", { class: "k8s-upgrade-picker" }, [
      pickerSummary,
      el("div", { class: "k8s-upgrade-filter" }, [
        el("label", { for: "k8s-upgrade-filter", text: "Filter tools" }), filter, filterCount,
      ]),
      noMatch,
    ].concat(groupNodes.map(function (g) { return g.node; }), [el("p", {}, [clear]), bar]));
    picker.open = state.picks.length === 0;

    // Results
    const heading = el("h2", { id: "k8s-upgrade-results", tabindex: "-1" });
    const summary = el("p", { class: "k8s-upgrade-summary", role: "status" });
    const empty = el("p", { class: "k8s-upgrade-empty" });
    const hint = el("p", {
      class: "k8s-upgrade-hint",
      text: "Only versions upstream currently lists are offered. If yours isn't, the tool's page lists every " +
        "recorded version.",
    });
    const cards = el("div", { class: "k8s-upgrade-cards" });

    mount.replaceChildren.apply(mount, [
      checkedBox(index.last_checked),
    ].concat(notices.length ? [admonition("warning", null, notices)] : [], [
      target,
      picker,
      heading,
      summary,
      empty,
      hint,
      cards,
      el("p", {
        class: "k8s-upgrade-footer",
        text: "The address of this page keeps your choices, so you can bookmark or share it. Always check the " +
          "linked upstream source and test before upgrading a cluster or a tool.",
      }),
    ]));
    if (window.k8sLastChecked) {
      window.k8sLastChecked.mark(mount, Date.now());
    }

    function save() {
      const query = buildQuery(state, index);
      window.history.replaceState(null, "", query || window.location.pathname);
      try {
        window.localStorage.setItem(STORAGE_KEY, query);
      } catch (e) {
        // not kept: the address still holds the state
      }
    }

    function card(result) {
      const tool = result.tool;
      const id = "k8s-upgrade-version-" + tool.name;
      const select = el("select", { id: id }, [el("option", { value: "", text: "Not chosen" })]
        .concat(tool.matrix.map(function (row) {
          return el("option", { value: row.label, text: row.label, selected: row.label === result.label });
        })));
      select.addEventListener("change", function () {
        state.picks.find(function (p) { return p.name === tool.name; }).label = select.value;
        update();
      });
      const remove = el("button", { type: "button", class: "k8s-upgrade-button", text: "Remove",
        "aria-label": "Remove " + tool.title });
      remove.addEventListener("click", function () {
        state.picks = state.picks.filter(function (p) { return p.name !== tool.name; });
        boxes[tool.name].checked = false;
        update();
        heading.focus();
      });

      const lines = [el("dt", {}, [el("label", { for: id, text: "Version you run" })]), el("dd", {}, [select])];
      if (result.cell) {
        lines.push(el("dt", { text: result.row.label + " on Kubernetes " + state.minor }));
        lines.push(el("dd", {}, [
          claim(result.cell, state.minor),
          sourceLink(tool, result.row),
          caution(result.cell) ? el("p", { class: "k8s-upgrade-note" }, [
            el("strong", { text: shownLabel(result.cell) }),
            caution(result.cell),
          ]) : null,
        ]));
      }
      [["Newest version with a tested claim for " + state.minor, result.newestTested],
       ["Newest version with a stated claim for " + state.minor, result.newestStated],
       ["Newest version for " + state.minor + ", minimum only", result.newestMinimum]].forEach(function (pair) {
        const row = pair[1];
        if (!row) {
          return;
        }
        lines.push(el("dt", { text: pair[0] }));
        lines.push(el("dd", {}, [
          row.label + " ",
          claim(row.kubernetes[state.minor], state.minor),
          row === result.row ? " (the version you run)" : null,
          sourceLink(tool, row),
        ]));
      });

      return el("section", { class: "k8s-upgrade-card", "aria-labelledby": "k8s-upgrade-card-" + tool.name }, [
        el("div", { class: "k8s-upgrade-card-head" }, [
          el("h3", { id: "k8s-upgrade-card-" + tool.name, text: tool.title }),
          remove,
        ]),
        result.missing ? el("p", { class: "k8s-upgrade-missing" }, [
          "“" + result.label + "” from the link is not a current version of " + tool.title +
          ". Upstream may no longer list it; the ",
          pageLink(tool, tool.title + " page"),
          " keeps rows upstream stopped listing.",
        ]) : null,
        el("dl", {}, lines),
        nothingOffered(result, state.minor) ? el("p", { text: nothingOffered(result, state.minor) }) : null,
        result.behind ? el("p", { class: "k8s-upgrade-behind" }, [
          el("strong", { text: "Upstream last checked on " + tool.last_checked }),
          ": this tool's upstream statement changed or could not be read since.",
        ]) : null,
        el("p", { class: "k8s-upgrade-links" }, [pageLink(tool, tool.title + " page")]),
      ]);
    }

    function update() {
      const focused = document.activeElement && document.activeElement.id;
      const results = state.picks.map(function (pick) { return toolResult(index, pick, state.minor); });
      const n = state.picks.length;
      pickerSummary.textContent = "Tools you run (" + (n ? n + " selected" : "none selected") + ")";
      clear.hidden = n === 0;
      bar.hidden = n === 0;
      seeResults.textContent = resultsLabel(n);
      heading.textContent = "What upstream states for Kubernetes " + state.minor;
      summary.textContent = n ? summaryText(summarize(results), state.minor) : "";
      empty.hidden = n > 0;
      empty.textContent = "Pick the tools you run to see what their maintainers have stated about Kubernetes " +
        state.minor + ".";
      hint.hidden = n === 0;
      cards.replaceChildren.apply(cards, results.map(card));
      if (focused && focused.indexOf("k8s-upgrade-version-") === 0 && document.getElementById(focused)) {
        document.getElementById(focused).focus();
      }
      save();
    }

    function applyFilter() {
      const text = filter.value;
      let shown = 0;
      groupNodes.forEach(function (g) {
        let inGroup = 0;
        g.group.tools.forEach(function (tool, i) {
          const match = matches(tool, text);
          g.items[i].hidden = !match;
          inGroup += match ? 1 : 0;
        });
        g.node.hidden = inGroup === 0;
        shown += inGroup;
      });
      filterCount.textContent = text.trim() ? shown + " of " + index.tools.length + " tools shown" : "";
      noMatch.hidden = shown > 0;
      noMatch.replaceChildren("No tool matches “" + text.trim() + "”. ",
        link(sitePath("../not-listed/"), "Tools not listed"),
        " names widely used tools that are not in the matrix, and why.");
    }

    target.addEventListener("change", function (event) {
      state.minor = event.target.value;
      update();
    });
    Object.keys(boxes).forEach(function (name) {
      boxes[name].checked = state.picks.some(function (p) { return p.name === name; });
      boxes[name].addEventListener("change", function () {
        if (boxes[name].checked) {
          state.picks.push({ name: name, label: "" });
          const order = siteOrder(index);
          state.picks.sort(function (a, b) { return order.indexOf(a.name) - order.indexOf(b.name); });
        } else {
          state.picks = state.picks.filter(function (p) { return p.name !== name; });
        }
        update();
      });
    });
    filter.addEventListener("input", applyFilter);
    clear.addEventListener("click", function () {
      state.picks = [];
      Object.keys(boxes).forEach(function (name) { boxes[name].checked = false; });
      update();
      filter.focus();
    });
    seeResults.addEventListener("click", function () {
      picker.open = false;
      heading.scrollIntoView();
      heading.focus({ preventScroll: true });
    });
    // The theme's "Back to top" pill floats where the bar sticks, so the styles hide it while the bar is on screen.
    new IntersectionObserver(function (entries) {
      document.body.classList.toggle("k8s-upgrade-bar-shown", entries[entries.length - 1].isIntersecting);
    }).observe(bar);

    applyFilter();
    update();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
