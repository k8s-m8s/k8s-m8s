// Tests for docs/javascripts/last-checked.js. Run with Node's built-in test runner, no packages:
//   node --test tests/js/last_checked.test.js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const FILE = path.join(__dirname, "..", "..", "docs", "javascripts", "last-checked.js");
const core = require(FILE);

const at = (iso) => Date.parse(iso);

test("the age counts whole days in UTC", () => {
  assert.equal(core.ageInDays("2026-12-28", at("2026-12-28T05:47:00Z")), 0);
  assert.equal(core.ageInDays("2026-12-28", at("2026-12-31T23:59:59Z")), 3);
  assert.equal(core.ageInDays("2026-12-28", at("2027-01-01T00:00:00Z")), 4);
  assert.equal(core.ageInDays("2027-02-27", at("2027-03-02T12:00:00Z")), 3);
});

test("it warns only once the date is more than three days old", () => {
  assert.equal(core.MAX_AGE_DAYS, 3);
  assert.equal(core.staleText("2026-12-28", at("2026-12-31T23:59:59Z")), "");
  assert.equal(core.staleText("2026-12-28", at("2027-01-01T00:00:00Z")),
    "The daily check last finished 4 days ago, on 2026-12-28, so upstream may have changed since.");
  assert.equal(core.staleText("2027-01-05", at("2027-01-01T00:00:00Z")), "");  // a clock that is behind
  assert.equal(core.staleText("", at("2027-01-01T00:00:00Z")), "");  // no date to read
  assert.equal(core.staleText(null, at("2027-01-01T00:00:00Z")), "");
});

// Just enough of a page: boxes that hold one marked date each.
function fakePage(...boxes) {
  const made = boxes.map(({ kind, date }) => {
    const classes = new Set(["admonition", kind]);
    const box = { classes, lines: [], append(line) { box.lines.push(line.textContent); },
      classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c) } };
    return { box, time: { getAttribute: (name) => name === "datetime" ? date : null,
      closest: (selector) => selector === ".admonition" ? box : null } };
  });
  return { boxes: made.map((m) => m.box),
    document: { readyState: "complete", createElement: () => ({ textContent: "" }),
      querySelectorAll: (selector) => selector === "time.k8s-checked" ? made.map((m) => m.time) : [] } };
}

// The script as the browser runs it, on a page and at a time.
function run(page, now) {
  const window = {};
  vm.runInNewContext(fs.readFileSync(FILE, "utf8"), { document: page.document, window: window,
    Date: { parse: Date.parse, now: () => at(now) } });
  return window;
}

test("on a page, an old date makes its box a warning that says how old it is", () => {
  const page = fakePage({ kind: "info", date: "2026-12-28" });
  run(page, "2027-01-02T09:00:00Z");
  assert.deepEqual([...page.boxes[0].classes], ["admonition", "warning"]);
  assert.deepEqual(page.boxes[0].lines, ["The daily check last finished 5 days ago, on 2026-12-28, so upstream may have changed since."]);
});

test("on a page, a recent date changes nothing", () => {
  const page = fakePage({ kind: "info", date: "2026-12-28" }, { kind: "warning", date: "2026-12-29" });
  run(page, "2026-12-31T09:00:00Z");
  assert.deepEqual(page.boxes.map((b) => [...b.classes].join(" ")), ["admonition info", "admonition warning"]);
  assert.deepEqual(page.boxes.map((b) => b.lines), [[], []]);
});

test("a box that is a warning already, for a tool that is behind, gets the sentence too", () => {
  const page = fakePage({ kind: "warning", date: "2026-12-28" });
  run(page, "2027-01-02T09:00:00Z");
  assert.deepEqual([...page.boxes[0].classes], ["admonition", "warning"]);
  assert.equal(page.boxes[0].lines.length, 1);
});

test("the upgrade check can have the box it builds checked", () => {
  const page = fakePage();
  const window = run(page, "2027-01-02T09:00:00Z");
  const built = fakePage({ kind: "info", date: "2026-12-28" });
  window.k8sLastChecked.mark(built.document, at("2027-01-02T09:00:00Z"));
  assert.ok(built.boxes[0].classes.has("warning"));
});
