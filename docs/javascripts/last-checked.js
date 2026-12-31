/* Turns the "Upstream last checked" box into a warning once the daily check has not finished for more than three days.

   The box shows a date from the data, and nothing rebuilds the site when the daily check stops, so only the reader's
   browser can tell that the date has become old. scripts/generate.py marks the date with <time class="k8s-checked">.
   It is always the site's date: a single tool can be days behind because its statement changed, and its page says so
   already. The upgrade check builds its box itself (upgrade-check.js), then calls mark() on it.

   Plain JavaScript with no dependencies and no build step, tested in tests/js/last_checked.test.js. */
(function () {
  "use strict";

  // As in scripts/stale_data.py, which opens an issue from the same day on (a test checks that they match).
  const MAX_AGE_DAYS = 3;

  // Whole days since a date such as 2026-12-31. In UTC, as the daily check dates the data.
  function ageInDays(date, now) {
    return Math.floor((now - Date.parse(date)) / (24 * 60 * 60 * 1000));
  }

  // What to add to the box, or "" while the date is recent.
  function staleText(date, now) {
    const age = ageInDays(date, now);
    return age > MAX_AGE_DAYS ? "The daily check last finished " + age + " days ago, on " + date +
      ", so upstream may have changed since." : "";
  }

  // Every marked box under a node.
  function mark(root, now) {
    root.querySelectorAll("time.k8s-checked").forEach(function (time) {
      const text = staleText(time.getAttribute("datetime"), now);
      const box = time.closest(".admonition");
      if (text && box) {
        const line = document.createElement("p");
        line.textContent = text;
        box.append(line);
        box.classList.remove("info");
        box.classList.add("warning");
      }
    });
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { MAX_AGE_DAYS: MAX_AGE_DAYS, ageInDays: ageInDays, mark: mark, staleText: staleText };
  }
  if (typeof document === "undefined") {
    return;
  }

  window.k8sLastChecked = { mark: mark };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { mark(document, Date.now()); });
  } else {
    mark(document, Date.now());
  }
})();
