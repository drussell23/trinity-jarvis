// Splice engagement blocks into the O+V paper and build Appendix G (answer key).
// Usage: node splice.js <paper.md> <engageDir>   (idempotent: strips prior splices first)
"use strict";
const fs = require("fs");
const path = require("path");

const [paperPath, dir] = process.argv.slice(2);
const UNITS = [
  ["part-i", /^# PART II —/], ["part-ii", /^# PART III —/], ["part-iii", /^# PART IV —/],
  ["part-iv", /^# PART V —/], ["part-v", /^# PART VI —/], ["part-vi", /^# PART VII —/],
  ["part-vii", /^# PART VIII —/], ["part-viii", /^# PART IX —/], ["part-ix", /^# PART X —/],
  ["part-x", /^# PART XI —/], ["part-xi", /^# PART XII —/], ["part-xii", /^# PART XIII —/],
  ["part-xiii", /^# PART XIV —/], ["part-xiv", /^# PART XV —/], ["part-xv", /^## §92\. /],
  ["s92", /^## §93\. /], ["s93", /^## §94. /], ["s94", /^## §95. /],
  ["s95", /^## §96\. /], ["s96", /^## §97\. /], ["s97", /^## §98\. /], ["s98", /^## §99\. /], ["s99", /^## §100\. /], ["s100", /^## §101\. /], ["s101", /^## §102\. /], ["s102", /^## §103\. /], ["s103", /^## §104\. /], ["s104", /^## §105\. /], ["s105", /^## §106\. /], ["s106", /^## §107\. /], ["s107", /^## §108\. /], ["s108", /^## §109\. /], ["s109", /^## §110\. /], ["s110", /^## §111\. /], ["s111", /^## §112\. /], ["s112", /^## §113\. /], ["s113", /^## §114\. /], ["s114", /^## §115\. /], ["s115", /^## §116\. /], ["s116", /^## §117\. /], ["s117", /^## §118\. /], ["s118", /^## §119\. /], ["s119", /^## §120\. /], ["s120", /^## §121\. /], ["s121", /^## §122\. /], ["s122", /^## Appendix A — /],
];

let text = fs.readFileSync(paperPath, "utf8").replace(/\r\n/g, "\n");
// Strip previous runs.
text = text.replace(/\n*<!-- engage:begin -->[\s\S]*?<!-- engage:end -->\n*/g, "\n\n");
text = text.replace(/\n*<!-- answer-key:begin -->[\s\S]*?<!-- answer-key:end -->\n*/g, "\n\n");
text = text.replace(/\n*<!-- references:begin -->[\s\S]*?<!-- references:end -->\n*/g, "\n\n");
text = text.replace(/\n*<!-- walkthrough:begin -->[\s\S]*?<!-- walkthrough:end -->\n*/g, "\n\n");
text = text.replace(/\n*<!-- exercises:begin -->[\s\S]*?<!-- exercises:end -->\n*/g, "\n\n");
let lines = text.split("\n");

const errors = [];
function insertionPoint(idx) {
  // Walk back over blank lines and one horizontal rule so the block sits before the separator.
  let i = idx;
  while (i > 0 && lines[i - 1].trim() === "") i--;
  if (i > 0 && lines[i - 1].trim() === "---") {
    i--;
    while (i > 0 && lines[i - 1].trim() === "") i--;
  }
  return i;
}
function insertAt(i, block) {
  lines.splice(i, 0, "", "<!-- engage:begin -->", ...block.split("\n"), "<!-- engage:end -->", "");
}

const strip = (s) => s.replace(/<[^>]+>/g, "").replace(/\s+/g, " ").trim();
const all = (re, s) => { const out = []; let m; const r = new RegExp(re.source, re.flags.includes("g") ? re.flags : re.flags + "g"); while ((m = r.exec(s))) out.push(m); return out; };
const esc = (s) => s; // content is already HTML-escaped by the format contract

// Pass 1: per-section Quick checks. They go first so that a checkpoint for the NEXT section, and a
// Part's end block, land after the last section's Quick check.
function headingLevel(l) { const m = l.match(/^(#{1,6}) /); return m ? m[1].length : 0; }
function sectionEnd(idx) {
  // The line index of the next heading at the same or a higher level, skipping fenced code.
  const lvl = headingLevel(lines[idx]);
  let fence = false;
  for (let i = idx + 1; i < lines.length; i++) {
    if (/^\s*(```|~~~)/.test(lines[i])) { fence = !fence; continue; }
    if (fence) continue;
    if (lines[i].startsWith("<!-- answer-key:begin")) return i;
    const h = headingLevel(lines[i]);
    if (h && h <= lvl) return i;
  }
  return lines.length;
}

// Corrections and references are data (corrections.json, references.json). Both are resolved here,
// against the stripped body, before anything is inserted: a claim is anchored by its exact heading
// and its exact quoted words, never by a line number, and the build refuses a claim it cannot find.
const norm = (s) => s.replace(/\s+/g, " ").trim();
const readJson = (name) => {
  const file = path.join(dir, name);
  return fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, "utf8")) : null;
};
function headingIndex(heading) {
  // Exact and unique, outside fenced code. A shell comment such as "# Boot ..." is not a heading.
  const hits = [];
  let fence = false;
  lines.forEach((l, i) => {
    if (/^\s*(```|~~~)/.test(l)) { fence = !fence; return; }
    if (!fence && l.trim() === heading) hits.push(i);
  });
  if (hits.length !== 1) { errors.push(`corrections: heading matched ${hits.length} times: ${heading}`); return -1; }
  return hits[0];
}
function sectionText(idx) { return norm(lines.slice(idx, sectionEnd(idx)).join("\n")); }
// Pandoc's gfm auto-identifier for a heading.
const slug = (h) => h.replace(/^#+\s*/, "").toLowerCase().replace(/[^\p{L}\p{N}\s_-]/gu, "").trim().replace(/\s+/g, "-");
const secLabel = (h) => (h.match(/§\d+(?:\.\d+)?/) || [h.replace(/^#+\s*/, "")])[0];

const corrections = readJson("corrections.json");
const banners = [];
if (corrections) {
  const located = corrections.corrections.map((c) => {
    const tgt = headingIndex(c.target);
    const body = tgt < 0 ? "" : sectionText(tgt);
    if (tgt >= 0 && !body.includes(`| ${c.id} |`)) errors.push(`corrections: ${c.id} has no row in ${c.target}`);
    const anchors = (c.anchors || []).map((a) => {
      const idx = headingIndex(a.heading);
      if (idx >= 0 && !sectionText(idx).includes(norm(a.quote))) errors.push(`corrections: ${c.id}: not in ${secLabel(a.heading)}: ${a.quote}`);
      // Quoting the claim in the addendum keeps the record readable once it is corrected.
      if (tgt >= 0 && !body.includes(norm(a.quote))) errors.push(`corrections: ${c.id}: row does not quote: ${a.quote}`);
      return idx;
    });
    return { ...c, anchors };
  });
  // A banner is a heading, or {heading, targets} for a further banner under a heading whose banner is
  // already published. Published banners are reader blocks and never change (verify_paper_integrity.js),
  // so a later addendum's corrections there get a banner of their own: the plain banner leaves out the
  // targets a {heading, targets} entry for the same heading claims.
  const claimed = new Map();
  for (const b of corrections.banners) if (typeof b === "object") {
    if (!claimed.has(b.heading)) claimed.set(b.heading, new Set());
    for (const t of b.targets) claimed.get(b.heading).add(t);
  }
  for (const entry of corrections.banners) {
    const further = typeof entry === "object";
    const heading = further ? entry.heading : entry;
    const idx = headingIndex(heading);
    if (idx < 0) continue;
    const end = sectionEnd(idx);
    const covers = (t) => (further ? entry.targets.includes(t) : !(claimed.get(heading) || new Set()).has(t));
    // A banner covers its whole section. Overlapping corrections merge into one line, grouped by target.
    const byTarget = new Map();
    for (const c of located) {
      if (!covers(c.target) || !c.anchors.some((i) => i >= idx && i < end)) continue;
      if (!byTarget.has(c.target)) byTarget.set(c.target, []);
      byTarget.get(c.target).push(c.id);
    }
    if (!byTarget.size) { errors.push(`corrections: banner covers no correction: ${heading}${further ? " (further)" : ""}`); continue; }
    const parts = [...byTarget].map(([t, ids]) => `<a href="#${slug(t)}">${secLabel(t)}</a> (${ids.join(", ")})`);
    // A heading with no § number (§3's "### Principle 1 — …") takes its slug, so the id has no spaces.
    const idOf = (h) => (/§\d/.test(secLabel(h)) ? secLabel(h).replace(/§/, "").replace(/\./g, "-") : slug(h));
    const id = `correction-${idOf(heading)}` + (further ? `-${idOf(entry.targets[0])}` : "");
    const where = parts.length > 1 ? `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}` : parts[0];
    banners.push({ heading, html: `<aside class="correction-note" id="${id}"><strong>Corrected.</strong> ${further ? "Further claims" : "Claims"} in this section are corrected in ${where}. The text below is preserved as first written.</aside>` });
  }
  for (const c of corrections.corrections) for (const a of c.alsoIn || []) {
    // Other documents carry some of the same claims. They are outside the frozen record, so one that
    // has since been fixed is news, not a build failure.
    const file = path.resolve(dir, "../../../..", a.file);
    if (!fs.existsSync(file) || !norm(fs.readFileSync(file, "utf8")).includes(norm(a.quote))) console.warn(`note: ${c.id}: no longer found in ${a.file}: ${a.quote}`);
  }
}

// Appendix H. Entries are ordered by author and unnumbered, so no citation is ever renumbered, and "Cited in" is derived.
const references = readJson("references.json");
let refsBlock = null;
if (references) {
  const sectionAt = (i) => { for (let j = i; j >= 0; j--) { const m = lines[j].match(/^#{2,3} (§\d+(?:\.\d+)?)/); if (m) return m[1]; if (/^#{1,3} /.test(lines[j]) && !/^#{1,3} §/.test(lines[j])) return null; } return null; };
  const citedIn = new Map();
  const note = (key, i) => { const s = sectionAt(i); if (!s) return; if (!citedIn.has(key)) citedIn.set(key, new Set()); citedIn.get(key).add(s); };
  const known = new Set(references.map((r) => r.key));
  if (known.size !== references.length) errors.push("references: duplicate key");
  const frozenIds = new Set();
  lines.forEach((l, i) => {
    for (const m of all(/\]\(#ref-([a-z0-9-]+)\)/g, l)) { if (!known.has(m[1])) errors.push(`references: no entry for #ref-${m[1]}`); else note(m[1], i); }
    for (const m of all(/arXiv:(\d{4}\.\d{4,5})/g, l)) { frozenIds.add(m[1]); const r = references.find((x) => x.arxiv === m[1]); if (r) note(r.key, i); }
  });
  for (const id of frozenIds) if (!references.some((r) => r.arxiv === id)) errors.push(`references: arXiv:${id} is cited but has no entry`);
  for (const r of references) {
    if (r.frozenCite) {
      const idx = lines.findIndex((l) => l.includes(r.frozenCite));
      if (idx < 0) errors.push(`references: ${r.key}: frozenCite not found: ${r.frozenCite}`); else note(r.key, idx);
    }
    if (!citedIn.has(r.key)) errors.push(`references: ${r.key} is never cited`);
  }
  const entry = (r) => {
    const loc = r.arxiv ? `[arXiv:${r.arxiv}](https://arxiv.org/abs/${r.arxiv})` : `[Link](${r.url})`;
    const seen = [...(citedIn.get(r.key) || [])].sort((a, b) => a.localeCompare(b, "en", { numeric: true })).join(", ");
    return `<a id="ref-${r.key}"></a>${r.authors} (${r.year}). *${r.title}*.${r.venue ? ` ${r.venue}.` : ""} ${loc}. Cited in ${seen}.`;
  };
  const body = [...references].sort((a, b) => a.authors.localeCompare(b.authors) || a.year - b.year || a.key.localeCompare(b.key)).map(entry);
  refsBlock = ["<!-- references:begin -->", "", "---", "", "## Appendix H — References", "",
    "Generated from `docs/architecture/paper_assets/engage/references.json`, with arXiv records taken from arXiv's own metadata on 2026-10-30 and 2026-10-31. A venue is named only where it was confirmed. Everything else is a preprint or an unreviewed web page, and §96 and §99.12 say which sources were read only in part.", "",
    body.join("\n\n"), "", "<!-- references:end -->"].join("\n");
}

// Pass 0: code walkthroughs ("How the code works"). One Markdown file per section in
// <engageDir>/../walkthroughs/, whose first line names the section it belongs to:
//   <!-- WALKTHROUGH in: ## §9. CLASSIFY & ROUTE — Risk and Urgency -->
// Each is placed at the end of its section's own text, so the Quick check spliced next lands after
// it. They are a living layer: regenerated from the code at each edition, never part of the frozen
// body (Appendix F, "Code walkthroughs").
const wtDir = path.join(dir, "..", "walkthroughs");
let walkthroughs = 0;
if (fs.existsSync(wtDir)) {
  for (const name of fs.readdirSync(wtDir).filter((f) => f.endsWith(".md")).sort()) {
    const src = fs.readFileSync(path.join(wtDir, name), "utf8").replace(/\r\n/g, "\n").trim();
    const m = src.match(/^<!-- WALKTHROUGH in: (.+?) -->\n/);
    if (!m) { errors.push(`walkthroughs/${name}: first line must name its section`); continue; }
    const idx = headingIndex(m[1].trim());
    if (idx < 0) continue;
    if (/<!-- (?:walkthrough|engage):(?:begin|end) -->/.test(src)) errors.push(`walkthroughs/${name}: contains a splice marker`);
    const at = insertionPoint(sectionEnd(idx));
    lines.splice(at, 0, "", "<!-- walkthrough:begin -->", "", src.slice(m[0].length).trim(), "", "<!-- walkthrough:end -->", "");
    walkthroughs++;
  }
}

const qcByUnit = {};
for (const [key] of UNITS) {
  const file = path.join(dir, key + "-cc.html");
  if (!fs.existsSync(file)) { if (process.env.REQUIRE_CC) errors.push(`missing ${key}-cc.html`); continue; }
  const src = fs.readFileSync(file, "utf8").replace(/\r\n/g, "\n");
  if (/\$/.test(src)) errors.push(`${key}-cc: contains a dollar sign`);
  qcByUnit[key] = [];
  for (const m of all(/<!-- QUICKCHECK after: (.+?) -->\n([\s\S]*?)\n<!-- END -->/g, src)) {
    const heading = m[1].trim();
    const idx = lines.findIndex((l) => l.trim() === heading);
    if (idx < 0) { errors.push(`${key}-cc: heading not found: ${heading}`); continue; }
    if (/\n\s*\n/.test(m[2])) errors.push(`${key}-cc: blank line inside block for ${heading}`);
    const qs = all(/<details class="qc"><summary>([\s\S]*?)<\/summary>([\s\S]*?)<\/details>/g, m[2])
      .map((q) => ({ q: q[1], a: q[2].trim() }));
    if (qs.length < 1 || qs.length > 3) errors.push(`${key}-cc: ${qs.length} questions for ${heading}`);
    const label = strip((m[2].match(/<p class="qc-label">([\s\S]*?)<\/p>/) || [])[1] || heading);
    insertAt(insertionPoint(sectionEnd(idx)), m[2]);
    qcByUnit[key].push({ label, qs });
  }
}

const keyUnits = [];
for (const [key, boundary] of UNITS) {
  const file = path.join(dir, key + ".html");
  if (!fs.existsSync(file)) { errors.push(`missing ${key}.html`); continue; }
  const src = fs.readFileSync(file, "utf8").replace(/\r\n/g, "\n");
  if (/\$/.test(src)) errors.push(`${key}: contains a dollar sign`);

  // Checkpoints
  const cps = all(/<!-- CHECKPOINT before: (.+?) -->\n([\s\S]*?)\n<!-- END -->/g, src);
  const cpKey = [];
  for (const m of cps) {
    const heading = m[1].trim();
    const idx = lines.findIndex((l) => l.trim() === heading);
    if (idx < 0) { errors.push(`${key}: checkpoint heading not found: ${heading}`); continue; }
    if (/\n\s*\n/.test(m[2])) errors.push(`${key}: blank line inside checkpoint`);
    insertAt(insertionPoint(idx), m[2]);
    const q = (m[2].match(/<p class="cp-q">([\s\S]*?)<\/p>/) || [])[1] || "";
    const a = (m[2].match(/<details class="cp-a">[\s\S]*?<\/summary>([\s\S]*?)<\/details>/) || [])[1] || "";
    cpKey.push({ q, a: a.trim() });
  }

  // End block
  const eb = src.match(/<!-- ENDBLOCK [^>]*-->\n([\s\S]*?)\n<!-- END -->/);
  if (!eb) { errors.push(`${key}: no ENDBLOCK`); continue; }
  let body = eb[1];
  // Advanced tier: spliced inside the unit's .engage container, after the standard problem set.
  let adv = null;
  const advFile = path.join(dir, key + "-adv.html");
  if (fs.existsSync(advFile)) {
    const advSrc = fs.readFileSync(advFile, "utf8").replace(/\r\n/g, "\n");
    if (/\$/.test(advSrc)) errors.push(`${key}-adv: contains a dollar sign`);
    const am = advSrc.match(/<!-- ADVBLOCK [^>]*-->\n([\s\S]*?)\n<!-- END -->/);
    if (!am) errors.push(`${key}-adv: no ADVBLOCK`);
    else {
      adv = am[1];
      if (/\n\s*\n/.test(adv)) errors.push(`${key}-adv: blank line inside block`);
      const bl = body.split("\n");
      const last = bl.length - 1 - [...bl].reverse().findIndex((l) => l.trim() === "</div>");
      bl.splice(last, 0, adv);
      body = bl.join("\n");
    }
  } else if (process.env.REQUIRE_ADV) errors.push(`missing ${key}-adv.html`);
  // Connections tier: after the advanced tier, still inside .engage. A unit may have none.
  let xb = null;
  const xFile = path.join(dir, key + "-x.html");
  if (fs.existsSync(xFile)) {
    const xSrc = fs.readFileSync(xFile, "utf8").replace(/\r\n/g, "\n");
    if (/\$/.test(xSrc)) errors.push(`${key}-x: contains a dollar sign`);
    const xm = xSrc.match(/<!-- XBLOCK [^>]*-->\n([\s\S]*?)\n?<!-- END -->/);
    if (!xm) errors.push(`${key}-x: no XBLOCK`);
    else if (!/<!-- NONE -->/.test(xm[1])) {
      xb = xm[1];
      if (/\n\s*\n/.test(xb)) errors.push(`${key}-x: blank line inside block`);
      const bl = body.split("\n");
      const last = bl.length - 1 - [...bl].reverse().findIndex((l) => l.trim() === "</div>");
      bl.splice(last, 0, xb);
      body = bl.join("\n");
    }
  } else if (process.env.REQUIRE_CC) errors.push(`missing ${key}-x.html`);
  const title = ((body.match(/^#### Check your understanding: (.+)$/m) || [])[1] || key).trim();
  const html = body.replace(/^#### .*\n\n?/, "");
  if (/\n\s*\n/.test(html)) errors.push(`${key}: blank line inside end block`);
  const bIdx = lines.findIndex((l) => boundary.test(l));
  if (bIdx < 0) { errors.push(`${key}: boundary not found`); continue; }
  insertAt(insertionPoint(bIdx), body);

  // Collect answer key material
  const cqs = all(/<details class="cq"><summary>([\s\S]*?)<\/summary>([\s\S]*?)<\/details>/g, html)
    .map((m) => ({ q: m[1], a: m[2].trim() }));
  const mcqs = all(/<div class="mcq" data-answer="(\d+)">([\s\S]*?)<details class="mcq-why">[\s\S]*?<\/summary>([\s\S]*?)<\/details>\s*<\/div>/g, html)
    .map((m) => {
      const opts = all(/<li>([\s\S]*?)<\/li>/g, m[2]).map((o) => o[1]);
      const n = parseInt(m[1], 10);
      const expl = m[3].trim();
      const letterInExpl = (strip(expl).match(/^([A-D])\./) || [])[1];
      const L = String.fromCharCode(64 + n);
      if (!(n >= 1 && n <= opts.length)) errors.push(`${key}: data-answer ${n} out of range`);
      if (letterInExpl && letterInExpl !== L) errors.push(`${key}: data-answer ${L} but explanation says ${letterInExpl}: ${strip(m[2]).slice(0, 60)}`);
      return { q: (m[2].match(/<p class="mcq-q">([\s\S]*?)<\/p>/) || [])[1] || "", expl, opts: opts.length };
    });
  const stdHtml = [adv, xb].reduce((h, b) => (b ? h.replace(b, "") : h), html);
  const xProbs = xb ? all(/<p class="problem-q">([\s\S]*?)<\/p>[\s\S]*?<details class="problem-sol">[\s\S]*?<\/summary>([\s\S]*?)<\/details>/g, xb)
    .map((m) => ({ q: m[1], a: m[2].trim() })) : [];
  if (xb && (xProbs.length < 1 || xProbs.length > 3)) errors.push(`${key}-x: ${xProbs.length} connection problems (want 0-3)`);
  const probs = all(/<p class="problem-q">([\s\S]*?)<\/p>[\s\S]*?<details class="problem-sol">[\s\S]*?<\/summary>([\s\S]*?)<\/details>/g, stdHtml)
    .map((m) => ({ q: m[1], a: m[2].trim() }));
  const advCqs = adv ? all(/<details class="cq-adv"><summary>([\s\S]*?)<\/summary>([\s\S]*?)<\/details>/g, adv)
    .map((m) => ({ q: m[1], a: m[2].trim() })) : [];
  const advProbs = adv ? all(/<p class="problem-q">([\s\S]*?)<\/p>[\s\S]*?<details class="problem-sol">[\s\S]*?<\/summary>([\s\S]*?)<\/details>/g, adv)
    .map((m) => ({ q: m[1], a: m[2].trim() })) : [];
  if (adv && (advCqs.length < 2 || advCqs.length > 3)) errors.push(`${key}-adv: ${advCqs.length} advanced questions (want 2-3)`);
  if (adv && (advProbs.length < 2 || advProbs.length > 3)) errors.push(`${key}-adv: ${advProbs.length} challenge problems (want 2-3)`);
  if (cqs.length !== 3) errors.push(`${key}: ${cqs.length} conceptual questions (want 3)`);
  if (mcqs.length !== 4) errors.push(`${key}: ${mcqs.length} quiz questions (want 4)`);
  if (probs.length !== 3) errors.push(`${key}: ${probs.length} problems (want 3)`);
  keyUnits.push({ key, title, cpKey, cqs, mcqs, probs, advCqs, advProbs, xProbs, qcs: qcByUnit[key] || [] });
}

// Exercises (coding and logic, Appendix F "Exercises"): a living layer like the walkthroughs. One file
// per Part, paper_assets/exercises/<key>/exercises.html, spliced after that Part's end block between
// <!-- exercises:begin/end -->. Coding exercises name their starter, test and solution files, which must
// exist; solutions are collected into Appendix I, so the PDF prints the exercises without them.
const exRoot = path.join(dir, "..", "exercises");
const exUnits = [];
if (fs.existsSync(exRoot)) {
  for (const [key, boundary] of UNITS) {
    const file = path.join(exRoot, key, "exercises.html");
    if (!fs.existsSync(file)) continue;
    const src = fs.readFileSync(file, "utf8").replace(/\r\n/g, "\n");
    const m = src.match(new RegExp(`<!-- EXERCISES ${key} -->\\n([\\s\\S]*?)\\n<!-- END -->`));
    if (!m) { errors.push(`exercises/${key}: no EXERCISES ${key} block`); continue; }
    const block = m[1];
    if (/\n\s*\n/.test(block)) errors.push(`exercises/${key}: blank line inside block`);
    if (/\$/.test(block)) errors.push(`exercises/${key}: contains a dollar sign`);
    if (/<!-- (?:exercises|engage|walkthrough):(?:begin|end) -->/.test(block)) errors.push(`exercises/${key}: contains a splice marker`);
    const items = all(/<div class="exercise" id="(ex-[\d-]+)"[^>]*>([\s\S]*?)\n<\/div><!-- \/exercise -->/g, block);
    if (!items.length) errors.push(`exercises/${key}: no exercises`);
    const sols = [];
    for (const it of items) {
      const body = it[2];
      for (const f of all(/data-file="([^"]+)"/g, body)) {
        if (!fs.existsSync(path.join(exRoot, key, f[1]))) errors.push(`exercises/${key}: ${it[1]} names a missing file ${f[1]}`);
      }
      const q = (body.match(/<p class="ex-title">([\s\S]*?)<\/p>/) || [])[1];
      const sol = (body.match(/<details class="ex-sol"><summary>[\s\S]*?<\/summary>([\s\S]*?)<\/details>/) || [])[1];
      if (!q) errors.push(`exercises/${key}: ${it[1]} has no ex-title`);
      if (!sol) errors.push(`exercises/${key}: ${it[1]} has no solution`);
      else sols.push({ q, a: sol.trim() });
    }
    const bIdx = lines.findIndex((l) => boundary.test(l));
    if (bIdx < 0) { errors.push(`exercises/${key}: boundary not found`); continue; }
    lines.splice(insertionPoint(bIdx), 0, "", "<!-- exercises:begin -->", ...block.split("\n"), "<!-- exercises:end -->", "");
    const title = strip((block.match(/<h4[^>]*>([\s\S]*?)<\/h4>/) || [])[1] || key);
    exUnits.push({ key, title, sols });
  }
}

// Appendix G — placed before the closing "Report prepared" block.
const ak = [];
ak.push("<!-- answer-key:begin -->");
ak.push("");
ak.push("---");
ak.push("");
ak.push("## Appendix G — Answer Key");
ak.push("");
ak.push("Model answers and worked solutions for every section quick check, *Pause and predict* checkpoint, conceptual question, quiz, problem set, advanced question, challenge problem and Connections problem in this paper. In the HTML edition each answer also sits, collapsed, beneath its question. In the PDF edition the questions are printed without answers, so this appendix is the only place they appear.");
ak.push("");
ak.push('<details class="answer-key" id="answer-key"><summary>Show the full answer key</summary>');
for (const u of keyUnits) {
  ak.push(`<div class="answer-key-unit" id="ak-${u.key}">`);
  ak.push(`<h4>${esc(u.title)}</h4>`);
  u.qcs.forEach((s) => s.qs.forEach((c) => { ak.push(`<p class="ak-q">${s.label}, ${c.q}</p>`); ak.push(c.a); }));
  u.cpKey.forEach((c, i) => { ak.push(`<p class="ak-q">Pause and predict ${i + 1}. ${c.q}</p>`); ak.push(c.a); });
  u.cqs.forEach((c) => { ak.push(`<p class="ak-q">Conceptual ${c.q}</p>`); ak.push(c.a); });
  u.mcqs.forEach((m) => { ak.push(`<p class="ak-q">Quiz ${m.q}</p>`); ak.push(m.expl); });
  u.probs.forEach((p) => { ak.push(`<p class="ak-q">${p.q}</p>`); ak.push(p.a); });
  u.advCqs.forEach((c) => { ak.push(`<p class="ak-q">Advanced ${c.q}</p>`); ak.push(c.a); });
  u.advProbs.forEach((p) => { ak.push(`<p class="ak-q">${p.q}</p>`); ak.push(p.a); });
  u.xProbs.forEach((p) => { ak.push(`<p class="ak-q">${p.q}</p>`); ak.push(p.a); });
  ak.push("</div>");
}
ak.push("</details>");
ak.push("<!-- answer-key:end -->");
const akText = ak.join("\n");
if (/<details class="answer-key"[\s\S]*\n\s*\n[\s\S]*<\/details>/.test(akText)) errors.push("blank line inside the answer key block");
let rIdx = lines.findIndex((l) => l.startsWith("**Report prepared 2026-04-16.**"));
if (rIdx < 0) errors.push("closing 'Report prepared' line not found");
else {
  const i = insertionPoint(rIdx);
  lines.splice(i, 0, "", ...akText.split("\n"), "");
  if (refsBlock) {
    const j = insertionPoint(lines.findIndex((l) => l.startsWith("**Report prepared 2026-04-16.**")));
    lines.splice(j, 0, "", ...refsBlock.split("\n"), "");
  }
  if (exUnits.length) {
    // Appendix I is part of the exercises layer: generated from the exercise sources, never frozen.
    const sol = ["<!-- exercises:begin -->", "", "---", "", "## Appendix I — Exercise Solutions", "",
      "Solutions to the coding and logic exercises at the end of each Part. Coding exercises are runnable: each has a starter file, a pytest file and a reference solution under `docs/architecture/paper_assets/exercises/`, and `python3 docs/architecture/paper_assets/exercises/grade.py` proves every reference solution passes its tests and every unmodified starter fails them. In the PDF edition the exercises are printed without solutions, so this appendix is the only place they appear.", "",
      '<details class="answer-key" id="exercise-solutions"><summary>Show all exercise solutions</summary>'];
    for (const u of exUnits) {
      sol.push(`<div class="exercise-solutions-unit" id="sol-${u.key}">`, `<h4>${u.title}</h4>`);
      for (const x of u.sols) { sol.push(`<p class="ak-q">${x.q}</p>`); sol.push(x.a); }
      sol.push("</div>");
    }
    sol.push("</details>", "", "<!-- exercises:end -->");
    const solText = sol.join("\n");
    if (/<details class="answer-key" id="exercise-solutions"[\s\S]*\n\s*\n[\s\S]*<\/details>/.test(solText)) errors.push("blank line inside the exercise solutions block");
    const k = insertionPoint(lines.findIndex((l) => l.startsWith("**Report prepared 2026-04-16.**")));
    lines.splice(k, 0, "", ...solText.split("\n"), "");
  }
}

// Banners go last, directly under their headings, so no earlier pass has to account for them.
for (const b of banners) {
  let i = lines.findIndex((l) => l.trim() === b.heading) + 1;
  // A further banner goes after the heading's earlier banners, so they keep their place.
  while (lines[i] === "" && lines[i + 1] === "<!-- engage:begin -->" && /^<aside class="correction-note"/.test(lines[i + 2] || "") && lines[i + 3] === "<!-- engage:end -->") i += 4;
  lines.splice(i, 0, "", "<!-- engage:begin -->", b.html, "<!-- engage:end -->", "");
}

let out = lines.join("\n").replace(/\n{3,}/g, "\n\n");
if (errors.length) {
  console.error("SPLICE ERRORS:\n  " + errors.join("\n  "));
  process.exit(1);
}
fs.writeFileSync(paperPath, out);
const counts = keyUnits.reduce((a, u) => {
  a.cp += u.cpKey.length; a.cq += u.cqs.length; a.mcq += u.mcqs.length; a.p += u.probs.length;
  a.acq += u.advCqs.length; a.ap += u.advProbs.length; a.xp += u.xProbs.length;
  a.qcb += u.qcs.length; a.qcq += u.qcs.reduce((n, s) => n + s.qs.length, 0); return a;
}, { cp: 0, cq: 0, mcq: 0, p: 0, acq: 0, ap: 0, xp: 0, qcb: 0, qcq: 0 });
console.log(`spliced ${keyUnits.length} units: ${counts.qcb} quick checks (${counts.qcq} questions), ${counts.cp} checkpoints, ${counts.cq} conceptual, ${counts.mcq} quiz, ${counts.p} problems, ${counts.acq} advanced conceptual, ${counts.ap} challenge problems, ${counts.xp} connections, ${banners.length} correction banners, ${references ? references.length : 0} references, ${walkthroughs} code walkthroughs, ${exUnits.reduce((n, u) => n + u.sols.length, 0)} exercises in ${exUnits.length} Parts`);
