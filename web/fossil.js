"use strict";
/* Fossil Web demo — labelled simulation over embedded example fossils.
   A static page cannot run the Python store; resolution, diffs and byte
   counts below are computed in the browser from the embedded data only. */

var data = JSON.parse(document.getElementById("fossil-data").textContent);
var fossils = data.fossils;
var current = fossils.length - 1;

function $(id) { return document.getElementById(id); }
function byteLength(text) { return new TextEncoder().encode(text).length; }
function dateOnly(iso) { return iso.slice(0, 10); }
function shortHash(hash) { return hash ? hash.slice(0, 12) + "…" : "(none — first fossil)"; }

/* Line diff (LCS) between two fossil contents. Returns rows of
   {kind: "same"|"added"|"removed", text}. */
function diffLines(before, after) {
  var a = before === "" ? [] : before.replace(/\n$/, "").split("\n");
  var b = after === "" ? [] : after.replace(/\n$/, "").split("\n");
  var m = a.length, n = b.length, i, j;
  var lcs = [];
  for (i = 0; i <= m; i++) { lcs.push(new Array(n + 1).fill(0)); }
  for (i = m - 1; i >= 0; i--) {
    for (j = n - 1; j >= 0; j--) {
      lcs[i][j] = a[i] === b[j] ? lcs[i + 1][j + 1] + 1
                                : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
    }
  }
  var rows = [];
  i = 0; j = 0;
  while (i < m && j < n) {
    if (a[i] === b[j]) { rows.push({ kind: "same", text: a[i] }); i++; j++; }
    else if (lcs[i + 1][j] >= lcs[i][j + 1]) { rows.push({ kind: "removed", text: a[i] }); i++; }
    else { rows.push({ kind: "added", text: b[j] }); j++; }
  }
  while (i < m) { rows.push({ kind: "removed", text: a[i] }); i++; }
  while (j < n) { rows.push({ kind: "added", text: b[j] }); j++; }
  return rows;
}

function renderDiff(index) {
  var view = $("diff-view");
  var summary = $("diff-summary");
  view.textContent = "";
  if (index === 0) {
    summary.textContent = "First fossil — there is no previous fossil to diff against.";
    view.textContent = "(no previous fossil)";
    return;
  }
  var prev = fossils[index - 1], cur = fossils[index];
  var rows = diffLines(prev.content, cur.content);
  var added = rows.filter(function (r) { return r.kind === "added"; }).length;
  var removed = rows.filter(function (r) { return r.kind === "removed"; }).length;
  summary.textContent =
    "Compared with the previous fossil (" + dateOnly(prev.timestamp) + ", seq " +
    prev.seq + "): " + added + " line" + (added === 1 ? "" : "s") + " added, " +
    removed + " line" + (removed === 1 ? "" : "s") + " removed.";
  rows.forEach(function (row) {
    var line = document.createElement("span");
    line.className = "diff-line " + row.kind;
    var tag = document.createElement("span");
    tag.className = "tag";
    tag.textContent = row.kind === "added" ? "+ added   "
                    : row.kind === "removed" ? "− removed " : "  same    ";
    line.appendChild(tag);
    line.appendChild(document.createTextNode(row.text));
    view.appendChild(line);
  });
  if (cur.tombstone) {
    var note = document.createElement("span");
    note.className = "diff-line";
    note.textContent = "This fossil is a tombstone: the content above was withdrawn, not edited away. Earlier fossils still resolve.";
    view.appendChild(note);
  }
}

function render(index, announce) {
  current = Math.max(0, Math.min(fossils.length - 1, index));
  var f = fossils[current];
  $("timeline").value = String(current);
  $("timeline").setAttribute("aria-valuetext",
    "Fossil " + (current + 1) + " of " + fossils.length + ", dated " + dateOnly(f.timestamp) +
    (f.tombstone ? ", tombstone" : ""));
  $("prev-fossil").disabled = current === 0;
  $("next-fossil").disabled = current === fossils.length - 1;

  $("fossil-date").textContent = dateOnly(f.timestamp);
  $("fossil-position").textContent =
    "Fossil " + (current + 1) + " of " + fossils.length;
  var badge = $("fossil-status");
  badge.textContent = f.tombstone
    ? "Status: tombstone — page withdrawn"
    : "Status: live fossil — page as served then";
  badge.className = "badge" + (f.tombstone ? " tombstone" : "");

  var frame = $("fossil-frame");
  var stone = $("tombstone-panel");
  if (f.tombstone) {
    frame.hidden = true;
    frame.removeAttribute("srcdoc");
    stone.hidden = false;
    $("tombstone-reason").textContent = f.reason;
    $("tombstone-date").textContent =
      "Withdrawn on " + dateOnly(f.timestamp) + ". Resolving this address at or after " +
      "that date returns this tombstone; resolving an earlier date still returns the " +
      "fossil that was live then. History is not rewritten.";
  } else {
    stone.hidden = true;
    frame.hidden = false;
    frame.title = "Rendered fossil of " + f.url + " as of " + dateOnly(f.timestamp) +
                  " (sandboxed preview)";
    frame.srcdoc = f.content;
  }

  $("meta-seq").textContent = String(f.seq);
  $("meta-timestamp").textContent = f.timestamp + " (UTC)";
  $("meta-address").textContent = f.url + "@" + dateOnly(f.timestamp);
  $("meta-bytes").textContent = f.tombstone
    ? "0 bytes of content (tombstone)"
    : byteLength(f.content) + " bytes, " +
      f.content.replace(/\n$/, "").split("\n").length + " lines, " + f.content_type;
  $("meta-content-hash").textContent = shortHash(f.content_hash);
  $("meta-content-hash").title = f.content_hash;
  $("meta-prev-hash").textContent = shortHash(f.prev_hash);
  $("meta-prev-hash").title = f.prev_hash || "No previous fossil";
  $("meta-fossil-hash").textContent = shortHash(f.fossil_hash);
  $("meta-fossil-hash").title = f.fossil_hash;

  renderDiff(current);
  if (announce) {
    $("scrub-announcer").textContent =
      "Now showing fossil " + (current + 1) + " of " + fossils.length +
      ", dated " + dateOnly(f.timestamp) +
      (f.tombstone ? ", a tombstone." : ".");
  }
}

/* Time addressing: site@date resolves to the newest fossil at or before
   the requested moment. A bare date means end of that day, UTC — the same
   rule as the Python store's parse_address. Before the first fossil the
   honest answer is "not found": the past is never invented. */
function parseRequested(text) {
  var at = text.lastIndexOf("@");
  if (at < 0) { return { error: "No @date in that address. Try " + data.site + "@" + dateOnly(fossils[2].timestamp) + "." }; }
  var site = text.slice(0, at).trim();
  var when = text.slice(at + 1).trim();
  if (site !== data.site && site !== data.site.replace(/\/$/, "")) {
    return { error: "Not found: this simulation only holds fossils of " + data.site +
             " — there is nothing here for “" + site + "”." };
  }
  var ms;
  if (/^\d{4}-\d{2}-\d{2}$/.test(when)) {
    ms = Date.parse(when + "T23:59:59.999Z");
  } else {
    ms = Date.parse(when);
  }
  if (isNaN(ms)) {
    return { error: "Could not read “" + when + "” as a date. Use YYYY-MM-DD, for example " +
             data.site + "@" + dateOnly(fossils[2].timestamp) + "." };
  }
  return { site: site, when: when, ms: ms };
}

function resolveAddress(text) {
  var result = $("address-result");
  var parsed = parseRequested(text);
  if (parsed.error) {
    result.innerHTML = "";
    var err = document.createElement("span");
    err.className = "not-found";
    err.textContent = parsed.error;
    result.appendChild(err);
    return;
  }
  var best = -1;
  fossils.forEach(function (f, i) {
    if (Date.parse(f.timestamp) <= parsed.ms) { best = i; }
  });
  if (best < 0) {
    result.innerHTML = "";
    var nf = document.createElement("span");
    nf.className = "not-found";
    nf.textContent =
      "Not found: no fossil of " + data.site + " exists at or before " + parsed.when +
      ". The first fossil is dated " + dateOnly(fossils[0].timestamp) +
      ". Nothing is invented for the time before that.";
    result.appendChild(nf);
    return;
  }
  var f = fossils[best];
  var exact = Date.parse(f.timestamp) === parsed.ms;
  render(best, true);
  result.textContent =
    "Resolved " + data.site + "@" + parsed.when + " → fossil seq " + f.seq +
    " dated " + dateOnly(f.timestamp) +
    (exact ? " (exact match for the requested moment)."
           : " (the newest fossil at or before the requested moment; no fossil was made at that exact moment).") +
    (f.tombstone ? " That fossil is a tombstone: the page had been withdrawn by then." : "");
}

function renderStats() {
  var snapshotBytes = fossils.reduce(function (sum, f) { return sum + byteLength(f.content); }, 0);
  var tombstones = fossils.filter(function (f) { return f.tombstone; }).length;
  $("stat-fossils").textContent = String(fossils.length);
  $("stat-bytes").textContent = snapshotBytes.toLocaleString("en-GB") + " bytes";
  $("stat-range").textContent =
    dateOnly(fossils[0].timestamp) + " → " + dateOnly(fossils[fossils.length - 1].timestamp);
  $("stat-tombstones").textContent = String(tombstones);
}

function init() {
  var slider = $("timeline");
  slider.min = "0";
  slider.max = String(fossils.length - 1);
  slider.step = "1";
  $("tick-first").textContent = dateOnly(fossils[0].timestamp);
  $("tick-last").textContent = dateOnly(fossils[fossils.length - 1].timestamp) + " (tombstone)";
  $("address-input").value = data.site + "@" + dateOnly(fossils[fossils.length - 2].timestamp);

  slider.addEventListener("input", function () { render(Number(slider.value), true); });
  $("prev-fossil").addEventListener("click", function () { render(current - 1, true); });
  $("next-fossil").addEventListener("click", function () { render(current + 1, true); });
  $("address-form").addEventListener("submit", function (event) {
    event.preventDefault();
    resolveAddress($("address-input").value);
  });
  document.addEventListener("keydown", function (event) {
    var tag = (event.target && event.target.tagName) || "";
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") { return; }
    if (event.key === "ArrowLeft") { render(current - 1, true); }
    else if (event.key === "ArrowRight") { render(current + 1, true); }
    else if (event.key === "Home") { render(0, true); }
    else if (event.key === "End") { render(fossils.length - 1, true); }
    else { return; }
    event.preventDefault();
  });

  renderStats();
  render(fossils.length - 2, false); /* open on the last live fossil */
  $("loading").hidden = true;
  $("app").hidden = false;
}

/* Loading state first, then reveal. No artificial wait under reduced motion. */
var reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", function () {
    setTimeout(init, reducedMotion ? 0 : 350);
  });
} else {
  setTimeout(init, reducedMotion ? 0 : 350);
}
