// Prove that an addendum changed only what the addendum policy (Appendix F) lets it change.
// Usage: node verify_paper_integrity.js <paper.md> <base-ref> [paper.html]
//
// The body from Part I to the end of the previous addendum, and Appendices A-E, must match <base-ref>
// byte for byte. Earlier reader blocks and answer-key units must survive unchanged, Appendix F may only
// grow, and every front-matter line that changed must be quoted in the corrections table.
//
// Code walkthroughs ("How the code works", Appendix F) are a living layer between
// <!-- walkthrough:begin/end --> markers: stripped before any comparison, and each must be exactly
// what its source in paper_assets/walkthroughs/ generates, so none can be edited in the paper itself.
// Exercises (Appendix F) are a second living layer between <!-- exercises:begin/end -->: each Part's
// block must be exactly its paper_assets/exercises/<key>/exercises.html source; Appendix I is derived.
"use strict";
const { execFileSync } = require("child_process");
const fs = require("fs");
const path = require("path");

const [paperPath, baseRef, htmlPath] = process.argv.slice(2);
if (!paperPath || !baseRef) { console.error("usage: verify_paper_integrity.js <paper.md> <base-ref> [paper.html]"); process.exit(2); }

const abs = path.resolve(paperPath);
const root = execFileSync("git", ["rev-parse", "--show-toplevel"], { cwd: path.dirname(abs), encoding: "utf8" }).trim();
const rel = path.relative(root, abs).split(path.sep).join("/");
const base = execFileSync("git", ["show", `${baseRef}:${rel}`], { cwd: root, encoding: "utf8", maxBuffer: 1 << 28 }).replace(/\r\n/g, "\n");
const now = fs.readFileSync(abs, "utf8").replace(/\r\n/g, "\n");

const errors = [];
const blocks = (s, re) => s.match(re) || [];
const ENGAGE = /<!-- engage:begin -->[\s\S]*?<!-- engage:end -->/g;
const WALK = /<!-- walkthrough:begin -->\n\n([\s\S]*?)\n\n<!-- walkthrough:end -->/g;
const strip = (s) => s
  .replace(/\n*<!-- walkthrough:begin -->[\s\S]*?<!-- walkthrough:end -->\n*/g, "\n\n")
  .replace(/\n*<!-- exercises:begin -->[\s\S]*?<!-- exercises:end -->\n*/g, "\n\n")
  // A run of reader blocks separated only by blank lines (a further banner beneath a published one)
  // is one gap in the body, so it strips to one paragraph break, as a single block does.
  .replace(/(?:\n*<!-- engage:begin -->[\s\S]*?<!-- engage:end -->)+\n*/g, "\n\n")
  .replace(/\n*<!-- answer-key:begin -->[\s\S]*?<!-- answer-key:end -->\n*/g, "\n\n")
  .replace(/\n*<!-- references:begin -->[\s\S]*?<!-- references:end -->\n*/g, "\n\n");

// The slice from one heading to the next, or null if a heading is missing. Headings are matched at the
// start of a line, so a mention in running text cannot move a boundary.
function slice(s, from, to) {
  const start = s.search(from);
  if (start < 0) return null;
  const rest = s.slice(start);
  const end = rest.search(to);
  return end < 0 ? null : rest.slice(0, end);
}
const baseText = strip(base), nowText = strip(now);
// The new addenda are the sections numbered past the base's last. One edition may publish several
// (§113–§115 were written at once on separate branches, 2026-12-08), but they must run consecutively
// from the next number, once each and in order, all before Appendix A. The first starts the new text.
const sectionHeads = (s) => [...s.matchAll(/^## §(\d+)\. /gm)].map((m) => ({ n: Number(m[1]), at: m.index }));
const baseLast = Math.max(...sectionHeads(baseText).map((h) => h.n));
const newHeads = sectionHeads(nowText).filter((h) => h.n > baseLast);
const newSection = baseLast + 1;
const newSections = newHeads.length ? newHeads.map((h) => h.n) : [newSection];
const NEW_IDS = newSections.join("|");
const PART_I = /^# PART I — /m, ADDENDUM = new RegExp(`^## §${newSection}\\. `, "m"), APP_A = /^## Appendix A — /m, APP_F = /^## Appendix F — /m;

function checkNewHeads(heads, appA) {
  const order = heads.map((h) => `§${h.n}`).join(", ");
  if (heads.some((h, i) => h.n !== newSection + i)) errors.push(`new addenda must run from §${newSection} consecutively, once each and in order; found ${order}`);
  if (heads.some((h) => appA < 0 || h.at > appA)) errors.push(`new addenda must all come before Appendix A; found ${order}`);
}
checkNewHeads(newHeads, nowText.search(APP_A));

function sameRegion(name, a, b) {
  if (a === null || b === null) { errors.push(`${name}: a boundary heading is missing`); return; }
  if (a === b) return;
  const al = a.split("\n"), bl = b.split("\n");
  const i = al.findIndex((l, n) => l !== bl[n]);
  errors.push(`${name}: differs from the base. First difference:\n    base: ${String(al[i]).slice(0, 140)}\n    now:  ${String(bl[i]).slice(0, 140)}`);
}
// An edition may add no addendum (a walkthrough-only edition): then the body runs to Appendix A.
const bodyEnd = ADDENDUM.test(nowText) ? ADDENDUM : APP_A;
sameRegion("frozen body", slice(baseText, PART_I, APP_A), slice(nowText, PART_I, bodyEnd));

// Every walkthrough block is exactly its source file's body, and every source file is spliced once.
const wtDir = path.join(path.dirname(abs), "paper_assets", "walkthroughs");
const sources = fs.existsSync(wtDir) ? fs.readdirSync(wtDir).filter((f) => f.endsWith(".md")).map((f) =>
  fs.readFileSync(path.join(wtDir, f), "utf8").replace(/\r\n/g, "\n").trim().replace(/^<!-- WALKTHROUGH in: .+? -->\n/, "").trim()
  // The splicer folds runs of blank lines across the whole paper; compare like with like.
  .replace(/\n{3,}/g, "\n\n")) : [];
const spliced = [...now.matchAll(WALK)].map((m) => m[1].trim());
for (const w of spliced) if (!sources.includes(w)) errors.push(`walkthrough edited in the paper, not in its source: ${w.slice(0, 80).replace(/\n/g, " ")}`);
for (const w of sources) if (spliced.filter((x) => x === w).length !== 1) errors.push(`walkthrough source not spliced exactly once: ${w.slice(0, 80).replace(/\n/g, " ")}`);
// Every exercises block is exactly its source, and every source is spliced once.
const exRoot = path.join(path.dirname(abs), "paper_assets", "exercises");
const exSources = fs.existsSync(exRoot) ? fs.readdirSync(exRoot).filter((d) => fs.existsSync(path.join(exRoot, d, "exercises.html"))).map((d) => {
  const m = fs.readFileSync(path.join(exRoot, d, "exercises.html"), "utf8").replace(/\r\n/g, "\n").match(new RegExp(`<!-- EXERCISES ${d} -->\\n([\\s\\S]*?)\\n<!-- END -->`));
  if (!m) errors.push(`exercises/${d}: no EXERCISES ${d} block`);
  return m ? m[1].replace(/\n{3,}/g, "\n\n") : null;
}).filter(Boolean) : [];
const exSpliced = [...now.matchAll(/<!-- exercises:begin -->\n([\s\S]*?)\n<!-- exercises:end -->/g)].map((m) => m[1]).filter((b) => !b.includes("## Appendix I — "));
for (const b of exSpliced) if (!exSources.includes(b)) errors.push(`exercises edited in the paper, not in their source: ${b.slice(0, 80).replace(/\n/g, " ")}`);
for (const b of exSources) if (exSpliced.filter((x) => x === b).length !== 1) errors.push(`exercises source not spliced exactly once: ${b.slice(0, 80).replace(/\n/g, " ")}`);
sameRegion("Appendices A-E", slice(baseText, APP_A, APP_F), slice(nowText, APP_A, APP_F));

// Appendix F may only grow: the old lines must survive in order.
const fOld = slice(baseText, APP_F, /^\*\*Report prepared /m), fNew = slice(nowText, APP_F, /^\*\*Report prepared /m);
if (fOld === null || fNew === null) errors.push("Appendix F: a boundary heading is missing");
else {
  const newLines = fNew.split("\n");
  let at = 0;
  for (const line of fOld.split("\n")) {
    if (!line.trim()) continue;
    const found = newLines.indexOf(line, at);
    if (found < 0) { errors.push(`Appendix F: a line was changed or moved: ${line.slice(0, 120)}`); break; }
    at = found + 1;
  }
}

// Every earlier reader block must survive verbatim. The only new ones are banners and the addendum's own.
const baseBlocks = blocks(base, ENGAGE), nowBlocks = blocks(now, ENGAGE);
const nowSet = new Set(nowBlocks), baseSet = new Set(baseBlocks);
for (const b of baseBlocks) if (!nowSet.has(b)) errors.push(`reader block changed or lost: ${b.slice(21, 130).replace(/\n/g, " ")}`);
const added = nowBlocks.filter((b) => !baseSet.has(b));
for (const b of added) {
  if (!new RegExp(`correction-note|-(?:${NEW_IDS})\\b|-(?:${NEW_IDS})-|-s(?:${NEW_IDS})|§(?:${NEW_IDS})`).test(b)) errors.push(`unexpected new reader block: ${b.slice(21, 130).replace(/\n/g, " ")}`);
}

// Earlier answer-key units must survive verbatim too, or a reader's answers would quietly change.
const UNIT = /<div class="answer-key-unit" id="ak-[^"]+">[\s\S]*?\n<\/div>(?=\n<div class="answer-key-unit"|\n<\/details>)/g;
const nowUnits = new Set(blocks(now, UNIT));
const baseUnits = blocks(base, UNIT);
if (!baseUnits.length) errors.push("answer key: no units found in the base");
for (const u of baseUnits) if (!nowUnits.has(u)) errors.push(`answer-key unit changed: ${u.slice(0, 60)}`);

// A front-matter line may change only if the addendum quotes the original, so nothing is lost.
const front = (s) => s.slice(0, s.search(PART_I)).split("\n");
const addendum = slice(nowText, ADDENDUM, APP_A) || "";
const squash = (s) => s.replace(/\s+/g, " ").trim();
const nowFront = new Set(front(nowText));
for (const line of front(baseText)) {
  if (!line.trim() || nowFront.has(line)) continue;
  const words = squash(line.replace(/^>\s*/, ""));
  if (!squash(addendum).includes(words)) errors.push(`front matter changed without being quoted in §${newSections.join("/§")}: ${words.slice(0, 120)}`);
}

// Rendered check: every banner link and citation must resolve to a real id in the built page.
if (htmlPath) {
  const html = fs.readFileSync(htmlPath, "utf8");
  const ids = new Set([...html.matchAll(/\bid="([^"]+)"/g)].map((m) => m[1]));
  const targets = [...html.matchAll(/<aside class="correction-note"[\s\S]*?<\/aside>/g)].flatMap((m) => [...m[0].matchAll(/href="#([^"]+)"/g)].map((x) => x[1]));
  const cites = [...html.matchAll(/href="#(ref-[^"]+)"/g)].map((m) => m[1]);
  if (!targets.length) errors.push("html: no correction banners rendered");
  for (const t of [...targets, ...cites]) if (!ids.has(t)) errors.push(`html: dangling link #${t}`);
  console.log(`html: ${targets.length} banner links and ${cites.length} citation links resolve`);
}

if (errors.length) {
  console.error(`INTEGRITY FAILED against ${baseRef}:\n  ${errors.join("\n  ")}`);
  process.exit(1);
}
console.log(`integrity ok against ${baseRef}: frozen body and Appendices A-E identical, ${baseBlocks.length} earlier reader blocks and ${baseUnits.length} answer-key units preserved, ${added.length} blocks added, ${spliced.length} code walkthroughs and ${exSpliced.length} exercise blocks match their sources`);
