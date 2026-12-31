// Tests for the core of docs/javascripts/upgrade-check.js. Run with Node's built-in test runner, no packages:
//   node --test tests/js/upgrade_check.test.js
// The fixture is tests/fixtures/upgrade-check/index.json (tests/test_upgrade_check.py checks it against the schema).
// Where the site's data has been built (python scripts/generate.py, as in CI), the checks marked "built index"
// also run on docs/data/v2/index.json.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const core = require("../../docs/javascripts/upgrade-check.js");

const FIXTURE = path.join(__dirname, "..", "fixtures", "upgrade-check", "index.json");
const BUILT = path.join(__dirname, "..", "..", "docs", "data", "v2", "index.json");

function load(file) {
  return JSON.parse(fs.readFileSync(file, "utf8"));
}

const index = load(FIXTURE);

function tool(name) {
  return index.tools.find((t) => t.name === name);
}

function result(name, label, minor) {
  return core.toolResult(index, { name: name, label: label || "" }, minor || "1.37");
}

// The first row, in the index's order, whose cell on minor has this label: worked out here independently. The label is
// the level, except that a stated cell with a minimum is "minimum only", and that a claim which starts at a patch release
// counts as stated.
function firstWith(t, minor, label) {
  for (const row of t.matrix) {
    const cell = row.kubernetes[minor];
    if ((cell.minimum ? "minimum only" : cell.stated_from_patch ? "stated" : cell.level) === label) {
      return row;
    }
  }
  return null;
}

// A tool made up for one test: rows newest first, each with its cell on 1.37.
function madeUp(...cells) {
  const matrix = cells.map((cell, i) => ({ label: String(cells.length - i) + ".0", kubernetes: { "1.37": cell } }));
  return core.toolResult({ last_checked: "2026-12-13", tools: [{ name: "x", title: "X", last_checked: "2026-12-13", matrix }] },
    { name: "x", label: "" }, "1.37");
}

// Every cell the script shows for a picked version is the index's own object, and the newest rows are the first
// ones in the index's order with that level.
function checkLookups(idx) {
  for (const t of idx.tools) {
    for (const minor of idx.kubernetes.window) {
      for (const row of t.matrix) {
        const r = core.toolResult(idx, { name: t.name, label: row.label }, minor);
        assert.equal(r.row, row, t.name + " " + row.label);
        assert.equal(r.cell, row.kubernetes[minor], t.name + " " + row.label + " on " + minor);
        assert.equal(r.missing, false);
      }
      const r = core.toolResult(idx, { name: t.name, label: "" }, minor);
      assert.equal(r.cell, null);
      const tested = firstWith(t, minor, "tested");
      const stated = firstWith(t, minor, "stated");
      assert.equal(r.newestTested, tested, t.name + " on " + minor);
      const newer = stated && (!tested || t.matrix.indexOf(stated) < t.matrix.indexOf(tested));
      assert.equal(r.newestStated, newer ? stated : null, t.name + " on " + minor);
      // a minimum only is offered for no version that a newer one could replace
      const minimum = firstWith(t, minor, "minimum only");
      const above = t.matrix.slice(0, t.matrix.indexOf(minimum));
      const offered = minimum && above.every((row) => row.kubernetes[minor].stated_min);
      assert.equal(r.newestMinimum, offered ? minimum : null, t.name + " on " + minor);
      assert.equal(core.nothingOffered(r, minor) === "", Boolean(tested || stated || offered), t.name + " on " + minor);
    }
  }
}

test("tools are grouped by the index's categories, in its order, sorted by title within each", () => {
  const groups = core.groupTools(index);
  assert.deepEqual(groups.map((g) => g.title), ["Backup, storage and data", "Networking and ingress", "something-new"]);
  assert.deepEqual(groups.map((g) => g.tools.map((t) => t.name)), [["alpha"], ["zeta", "beta", "gamma"], ["omega"]]);
  assert.deepEqual(core.siteOrder(index), ["alpha", "zeta", "beta", "gamma", "omega"]);
});

test("the filter matches part of a title or name, ignoring case", () => {
  assert.ok(core.matches(tool("beta"), "MESH"));
  assert.ok(core.matches(tool("zeta"), "zet"));
  assert.ok(core.matches(tool("zeta"), "  "));
  assert.ok(!core.matches(tool("beta"), "gamma"));
});

test("no query: the newest minor and no tools", () => {
  const state = core.parseQuery("", index);
  assert.equal(state.minor, "1.37");
  assert.deepEqual(state.picks, []);
  assert.equal(core.buildQuery(state, index), "");
  assert.ok(!core.hasQuery(""));
  assert.ok(core.hasQuery("?k=1.36"));
  assert.ok(core.hasQuery("?t=alpha"));
});

test("a query is read back in the site's order, with labels as the site shows them", () => {
  const state = core.parseQuery("?k=1.36&t=gamma:3.0,beta:0.18+and+later,alpha", index);
  assert.equal(state.minor, "1.36");
  assert.deepEqual(state.picks, [
    { name: "alpha", label: "" },
    { name: "beta", label: "0.18 and later" },
    { name: "gamma", label: "3.0" },
  ]);
  assert.equal(state.badMinor, null);
  assert.deepEqual(state.unknownTools, []);
  const query = core.buildQuery(state, index);
  assert.equal(query, "?k=1.36&t=alpha,beta:0.18+and+later,gamma:3.0");
  assert.deepEqual(core.parseQuery(query, index), state);
});

test("percent-encoding in a query is read too", () => {
  const state = core.parseQuery("?k=1.37&t=beta%3A0.18%20and%20later%2Cgamma", index);
  assert.deepEqual(state.picks, [{ name: "beta", label: "0.18 and later" }, { name: "gamma", label: "" }]);
});

test("a Kubernetes version outside the window falls back to the newest, and is reported", () => {
  const state = core.parseQuery("?k=1.20&t=alpha", index);
  assert.equal(state.minor, "1.37");
  assert.equal(state.badMinor, "1.20");
});

test("a tool the index doesn't have is left out and reported; repeats are ignored", () => {
  const state = core.parseQuery("?t=nope,alpha:2.0,alpha:1.9,nope", index);
  assert.deepEqual(state.picks, [{ name: "alpha", label: "2.0" }]);
  assert.deepEqual(state.unknownTools, ["nope"]);
});

test("a version the index no longer lists is missing, with no cell", () => {
  const r = result("alpha", "1.4");
  assert.equal(r.missing, true);
  assert.equal(r.row, null);
  assert.equal(r.cell, null);
  assert.equal(core.buildQuery({ minor: "1.37", picks: [{ name: "alpha", label: "1.4" }] }, index), "?k=1.37&t=alpha:1.4");
});

test("every level shown is the index's own cell object (fixture)", () => {
  checkLookups(index);
});

test("newest tested and stated rows, the stated one only when newer", () => {
  const alpha = result("alpha");
  assert.equal(alpha.newestTested.label, "2.0");
  assert.equal(alpha.newestStated.label, "2.1");
  const gamma = result("gamma");
  assert.equal(gamma.newestTested.label, "3.0");
  assert.equal(gamma.newestStated, null);  // 2.9 is stated on 1.37, but older than 3.0
  const zeta = result("zeta");
  assert.equal(zeta.newestTested, null);
  assert.equal(zeta.newestStated, null);
});

test("a minimum only is offered for the newest version, and is never called stated", () => {
  const beta = result("beta");
  assert.equal(beta.newestStated, null);
  assert.equal(beta.newestMinimum.label, "0.18 and later");
  assert.equal(core.nothingOffered(beta, "1.37"), "");
  assert.equal(result("beta", "", "1.34").newestStated.label, "0.18 and later");  // upstream names 1.34 itself
  // next to an older version with a tested claim, both are shown
  const both = madeUp({ level: "stated", minimum: "1.18" }, { level: "tested", tested: ["1.37"] });
  assert.deepEqual([both.newestMinimum.label, both.newestTested.label], ["2.0", "1.0"]);
});

test("an older version is not offered for a minimum only, whatever the newer ones say", () => {
  const minimum = { level: "stated", minimum: "1.16" };
  for (const newer of [{ level: "unknown" }, { level: "unknown", stated_max: "1.35" }, { level: "unsupported" }]) {
    const r = madeUp(newer, minimum);
    assert.deepEqual([r.newestTested, r.newestStated, r.newestMinimum], [null, null, null]);
    assert.equal(core.nothingOffered(r, "1.37"), "No current version of X has a tested or stated claim for 1.37. " +
      "An older version gives only a minimum and doesn't name 1.37, so it is not offered.");
    // not said of the version the reader runs, whose own cell says "minimum only"
    const own = Object.assign({}, r, { label: "1.0", row: r.tool.matrix[1], cell: r.tool.matrix[1].kubernetes["1.37"] });
    assert.equal(core.nothingOffered(own, "1.37"), "No current version of X has a tested or stated claim for 1.37.");
  }
  const tested = madeUp({ level: "tested", tested: ["1.37"] }, minimum);
  assert.equal(tested.newestMinimum, null);
  assert.equal(core.nothingOffered(tested, "1.37"), "");
  assert.equal(core.nothingOffered(result("zeta"), "1.37"), "No current version of ant proxy has a tested or stated claim for 1.37.");
});

test("a claim that starts at a patch release is offered, named with that release, and counted apart", () => {
  const cell = { level: "unknown", stated_from_patch: "2.0.1" };
  const r = madeUp(cell, { level: "stated" });
  assert.equal(r.newestStated.label, "2.0");
  assert.equal(core.shownLabel(cell) + " " + core.shownDetail(cell, "1.37"), "stated from patch 2.0.1");
  assert.equal(core.caution(cell), " patch 2.0.1 covers that release and later ones, and says nothing about earlier ones.");
  assert.equal(core.nothingOffered(r, "1.37"), "");
  const chosen = [cell, { level: "stated" }, { level: "unknown" }].map((c) => ({ label: "2.0", cell: c, missing: false }));
  assert.equal(core.summaryText(core.summarize(chosen), "1.37"),
    "At the versions you run, on Kubernetes 1.37: 1 stated, 1 stated from a given patch release, 1 unknown.");
});

test("versions that need a newer Kubernetes don't stand in the way of an older one's minimum", () => {
  const r = madeUp({ level: "unknown", stated_min: "1.39" }, { level: "unknown", stated_min: "1.38" },
    { level: "stated", minimum: "1.36" }, { level: "stated", minimum: "1.35" });
  assert.equal(r.newestMinimum.label, "2.0");
});

test("a tool checked before the site's date is behind", () => {
  assert.equal(result("beta").behind, true);
  assert.equal(result("alpha").behind, false);
});

test("tested versions are shown as on the site: a bare minor is left out", () => {
  assert.deepEqual(core.shownTested(tool("alpha").matrix[1].kubernetes["1.37"], "1.37"), ["1.37.1"]);
  assert.deepEqual(core.shownTested(tool("gamma").matrix[0].kubernetes["1.37"], "1.37"), []);
  assert.deepEqual(core.shownTested(tool("alpha").matrix[0].kubernetes["1.36"], "1.36"), ["1.36.2"]);
  assert.deepEqual(core.shownTested(tool("alpha").matrix[0].kubernetes["1.37"], "1.37"), []);
});

test("a cell shows its tested versions, or the minimum if that is all upstream gave", () => {
  const later = tool("beta").matrix[0].kubernetes;
  assert.equal(core.shownDetail(later["1.37"], "1.37"), "1.34+");
  assert.equal(core.shownDetail(later["1.34"], "1.34"), "");  // upstream names the minimum itself
  assert.equal(core.shownDetail(tool("alpha").matrix[1].kubernetes["1.37"], "1.37"), "1.37.1");
  assert.equal(core.shownDetail(tool("gamma").matrix[1].kubernetes["1.37"], "1.37"), "");
});

test("a cell has its level's label, unless a minimum or the end of a range is all upstream gave", () => {
  const above = tool("omega").matrix[0].kubernetes["1.37"];
  assert.equal(core.shownLabel(above), "above range");
  assert.equal(core.shownDetail(above, "1.37"), "(up to 1.36)");
  const below = { level: "unknown", stated_min: "1.38" };
  assert.equal(core.shownLabel(below), "below range");
  assert.equal(core.shownDetail(below, "1.37"), "(from 1.38)");
  for (const cell of tool("alpha").matrix.map((row) => row.kubernetes["1.37"])) {
    assert.equal(core.shownLabel(cell), cell.level);
  }
  assert.equal(core.shownLabel(tool("beta").matrix[0].kubernetes["1.37"]), "minimum only");
  assert.equal(core.shownLabel(tool("beta").matrix[0].kubernetes["1.34"]), "stated");  // upstream names 1.34 itself
});

test("a label that is easy to misread comes with what it does not mean", () => {
  assert.equal(core.caution({ level: "unknown", stated_max: "1.36" }),
    " does not mean unsupported. It means the range upstream states ends at 1.36; the upstream source may say more.");
  assert.equal(core.caution({ level: "unknown", stated_min: "1.38" }),
    " does not mean unsupported. It means the range upstream states starts at 1.38; the upstream source may say more.");
  assert.equal(core.caution({ level: "unknown" }), " does not mean incompatible. It means no claim is recorded for " +
    "this combination; the upstream source may say more.");
  assert.equal(core.caution({ level: "unknown", tested_max: "1.36" }), " does not mean incompatible. It means no claim is " +
    "recorded for this combination; the upstream source may say more. The newest Kubernetes version it lists as tested is 1.36.");
  for (const cell of [{ level: "tested", tested: ["1.37"] }, { level: "stated" }, { level: "stated", minimum: "1.16" },
    { level: "unsupported" }]) {
    assert.equal(core.caution(cell), "");
  }
});

test("a minimum only is counted under its own label", () => {
  const summary = core.summarize([result("beta", "0.18 and later"), result("gamma", "2.9"), result("alpha", "2.0")]);
  assert.deepEqual(summary.counts, [
    { label: "tested", count: 1 },
    { label: "stated", count: 1 },
    { label: "minimum only", count: 1 },
  ]);
  assert.equal(core.summaryText(summary, "1.37"),
    "At the versions you run, on Kubernetes 1.37: 1 tested, 1 stated, 1 minimum only.");
});

test("the summary is plain counts per label, in the key's order", () => {
  const results = [
    result("alpha", "1.9"),            // unsupported
    result("beta", "0.10 to 0.17"),    // above its range
    result("gamma", "3.0"),            // tested
    result("omega", "5.2"),            // above its range
    result("zeta", "1.0"),             // unknown
    result("zeta"),                    // no version chosen
  ];
  const summary = core.summarize(results);
  assert.equal(summary.chosen, 5);
  assert.deepEqual(summary.counts, [
    { label: "tested", count: 1 },
    { label: "unsupported", count: 1 },
    { label: "above range", count: 2 },
    { label: "unknown", count: 1 },
  ]);
  assert.equal(summary.unchosen, 1);
  assert.equal(core.summaryText(summary, "1.37"), "At the versions you run, on Kubernetes 1.37: 1 tested, " +
    "1 unsupported, 2 above range, 1 unknown. 1 tool has no version chosen.");
});

test("the summary with no version chosen, and with versions from the link that are gone", () => {
  assert.equal(core.summaryText(core.summarize([result("alpha"), result("beta")]), "1.36"),
    "Pick the version you run of each tool to see its level on Kubernetes 1.36.");
  assert.equal(core.summaryText(core.summarize([result("alpha", "1.4"), result("beta", "0.1"), result("gamma", "2.9"),
    result("zeta"), result("omega")]), "1.37"),
    "At the versions you run, on Kubernetes 1.37: 1 stated. 2 tools have no version chosen. " +
    "2 versions from the link are not current.");
});

test("the button to the results counts the tools picked", () => {
  assert.equal(core.resultsLabel(1), "See results (1 tool)");
  assert.equal(core.resultsLabel(3), "See results (3 tools)");
});

test("built index: every level shown is the index's own cell object", (t) => {
  if (!fs.existsSync(BUILT)) {
    t.skip("docs/data/v2/index.json is not built; run python scripts/generate.py");
    return;
  }
  const built = load(BUILT);
  checkLookups(built);
  const cells = built.tools.flatMap((x) => x.matrix.flatMap((row) => Object.values(row.kubernetes)));
  assert.ok(cells.filter((c) => c.minimum).every((c) => c.level === "stated"));
  assert.ok(cells.filter((c) => c.stated_from_patch || c.stated_max || c.stated_min).every((c) => c.level === "unknown"));
  assert.ok(cells.every((c) => core.LABELS.includes(core.shownLabel(c))));
  const listed = core.groupTools(built).flatMap((g) => g.tools.map((x) => x.name));
  assert.deepEqual([...listed].sort(), built.tools.map((x) => x.name).sort());
  assert.equal(new Set(listed).size, listed.length);
  for (const x of built.tools) {
    for (const row of x.matrix) {
      const state = { minor: built.kubernetes.window[1], picks: [{ name: x.name, label: row.label }] };
      const back = core.parseQuery(core.buildQuery(state, built), built);
      assert.deepEqual(back.picks, state.picks, x.name + " " + row.label);
    }
  }
});
