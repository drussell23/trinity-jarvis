// Generates the §98 figures (fig27–fig32) as hand-built SVG.
// Usage: node threat_figures.js <figuresDir>
// Every label below is taken from the code paths cited in §98.
"use strict";
const { C, text, box, line, label, pill, svg } = require("./figure_kit");

const KIND = {
  holds: [C.greenFill, C.green], check: [C.amberFill, C.amber], open: [C.redFill, C.red],
};
function badge(x, y, s, kind) {
  const [f, k] = KIND[kind];
  return `<circle cx="${x}" cy="${y}" r="17" fill="${f}" stroke="${k}" stroke-width="2"/>` + text(x, y, s, { size: 13, bold: true, fill: k });
}
function kindLegend(x, y) {
  return [
    pill(x, y, 210, 20, "holds by construction", "live"),
    pill(x + 222, y, 250, 20, "holds while a check recognises it", "off"),
    pill(x + 484, y, 120, 20, "open today", "dead"),
  ].join("\n");
}

// ======================================================================
// Fig 21 — trust boundaries
// ======================================================================
(function fig27() {
  const W = 1100, H = 720;
  let b = "";
  // host
  b += box(30, 58, 780, 590, { fill: "#fafbfc", stroke: C.grey, dash: "6 4", r: 10, sw: 1.4 });
  b += text(50, 80, "Operator's host — everything inside runs as the operator's OS user (asset 1)", { size: 12.5, bold: true, anchor: "start", fill: C.grey });
  // human
  b += box(60, 100, 330, 70, { fill: C.violetFill, stroke: C.violet, title: "Human operator", titleFill: C.violet, sub: "signs roadmaps · approves · preempts · publishes" });
  // daemon
  b += box(60, 228, 450, 240, { fill: C.blueFill, stroke: C.blue, r: 9 });
  b += text(80, 248, "O+V daemon", { size: 14, bold: true, anchor: "start", fill: C.blue });
  b += box(80, 268, 180, 64, { fill: C.amberFill, stroke: C.amber, title: "Model output", sub: "a proposal (J-Prime 30B)" });
  b += box(310, 268, 180, 64, { fill: "#ffffff", stroke: C.blue, title: "Tool executor", sub: "policy ladder · Iron Gate" });
  b += line([[260, 300], [310, 300]]);
  b += box(80, 356, 410, 92, { fill: "#ffffff", stroke: C.blue, title: "Governance", sub: ["risk engine · floors · Sentinel", "ChangeEngine sentinels · signatures"] });
  // candidate
  b += box(560, 228, 230, 240, { fill: C.redFill, stroke: C.red, r: 9, title: "Candidate code", titleFill: C.red, sub: ["the model's tests and fixes,", "run at VALIDATE / VERIFY", "", "PID + user namespace only"] });
  b += line([[510, 330], [560, 330]], { color: C.red });
  b += label(535, 318, "runs", { size: 10.5, fill: C.red });
  // jprime / ledgers
  b += box(60, 520, 330, 96, { fill: "#ffffff", stroke: C.blue, title: "J-Prime and Reactor", sub: ["served model on 127.0.0.1:8000", "training lease · corpus · labels"] });
  b += box(420, 520, 370, 96, { fill: "#ffffff", stroke: C.blue, title: "Ledgers and git", sub: ["provenance, goal, landing ledgers", "local main and work branches"] });
  // outside
  b += box(860, 228, 210, 240, { fill: C.greyFill, stroke: C.grey, r: 9, title: "Outside world", sub: ["GitHub remotes", "PyPI and npm", "documentation hosts", "provider APIs"] });
  // arrows
  b += line([[225, 170], [225, 228]], { color: C.violet });
  b += line([[790, 300], [860, 300]], { color: C.red });
  b += label(825, 288, "network", { size: 10, fill: C.red });
  b += line([[600, 468], [330, 520]], { color: C.red, dash: "5 4" });
  b += line([[700, 468], [650, 520]], { color: C.red, dash: "5 4" });
  b += line([[300, 448], [250, 520]]);
  // badges
  b += badge(285, 300, "B1", "check");
  b += badge(535, 350, "B2", "open");
  b += badge(258, 200, "B3", "check");
  b += badge(825, 322, "B4", "open");
  b += badge(452, 497, "B5", "open");
  b += badge(690, 497, "B6", "check");
  // key
  const notes = [
    ["B1", "model → tools", "holds for writes; reads, web, MCP fall to ALLOW"],
    ["B2", "candidate code → host", "network, secrets, files, git all reachable"],
    ["B3", "organism → authority", "structural floor holds; HMAC key is readable"],
    ["B4", "organism → outside", "candidate code has the network; pip runs on host"],
    ["B5", "JARVIS → J-Prime/Reactor", "no authentication on the model plane"],
    ["B6", "present → record", "consistent chains, no external anchor"],
  ];
  b += box(830, 500, 250, 148, { fill: "#ffffff", stroke: C.rule, r: 8, sw: 1 });
  notes.forEach(([k, a], i) => {
    b += text(845, 516 + i * 22, `${k}  ${a}`, { size: 11, anchor: "start", bold: i === 1 });
  });
  b += kindLegend(140, 668);
  b += text(W / 2, 702, "Sources: G/process_session.py:582–586 · G/tool_executor.py:3327, 3913 · G/autonomy/sentinel.py:286–318 · prime engine/app.py:142–151", { size: 10.5, fill: C.muted, italic: true });
  svg("fig27_trust_boundaries.svg", W, H, "Figure 27 — Trust boundaries: six lines where control passes inward", b);
})();

// ======================================================================
// Fig 22 — invariant vs sensitive
// ======================================================================
(function fig28() {
  const W = 1100, H = 600;
  let b = "";
  b += box(40, 64, 490, 400, { fill: C.amberFill, stroke: C.amber, r: 10 });
  b += text(285, 92, "Capability-sensitive", { size: 17, bold: true, fill: C.amber });
  b += text(285, 116, "asks: does this LOOK bad?", { size: 13, italic: true });
  b += box(570, 64, 490, 400, { fill: C.greenFill, stroke: C.green, r: 10 });
  b += text(815, 92, "Capability-invariant", { size: 17, bold: true, fill: C.green });
  b += text(815, 116, "asks: is this POSSIBLE?", { size: 13, italic: true });
  const left = [
    ["Command blocklist", "substring match; two spaces or a variable pass it"],
    ["Static cage (SemanticGuardian, Antivenom)", "about 8.8% of adversarial mutations escape (§93.3)"],
    ["Injection scan on tool output", "recognises instruction-shaped text"],
    ["Test Reality Gate, comparison gate", "verifiers: the model is optimised against them"],
    ["Spec-compliance check behind Sentinel", "decides unattended approval for ordinary work"],
  ];
  const right = [
    ["Network namespace with no interface", "no packet can leave, however it is written"],
    ["Read-only mount, dropped capabilities", "no write, no privilege, whatever the code says"],
    ["Asymmetric key held off-host", "the verifier cannot mint a signature"],
    ["Structural floor and immutable sentinels", "path sets, not judgements; no off-switch"],
    ["Wall clock, external watchdog, human hand", "share nothing with what they stop"],
  ];
  left.forEach(([t, s], i) => {
    const y = 140 + i * 62;
    b += box(62, y, 446, 52, { fill: "#ffffff", stroke: C.amber, r: 6, sw: 1.1 });
    b += text(78, y + 18, t, { size: 13, bold: true, anchor: "start" });
    b += text(78, y + 37, s, { size: 11.5, anchor: "start", fill: C.muted });
  });
  right.forEach(([t, s], i) => {
    const y = 140 + i * 62;
    b += box(592, y, 446, 52, { fill: "#ffffff", stroke: C.green, r: 6, sw: 1.1 });
    b += text(608, y + 18, t, { size: 13, bold: true, anchor: "start" });
    b += text(608, y + 37, s, { size: 11.5, anchor: "start", fill: C.muted });
  });
  b += line([[60, 492], [1040, 492]], { color: C.ink });
  b += text(550, 512, "capability of the model →", { size: 12.5, bold: true });
  b += text(285, 540, "a smarter attacker eventually produces a shape the check misses", { size: 12, fill: C.amber, italic: true });
  b += text(815, 540, "the attacker's intelligence does not enter the decision", { size: 12, fill: C.green, italic: true });
  b += text(W / 2, 576, "Rule: for every asset, the LAST line of defence must be invariant. Sensitive controls in front of it filter noise; they cannot be the wall.", { size: 12.5, bold: true });
  svg("fig28_invariant_vs_sensitive.svg", W, H, "Figure 28 — Two kinds of control", b);
})();

// ======================================================================
// Fig 23 — what candidate code can reach
// ======================================================================
(function fig29() {
  const W = 1100, H = 660;
  let b = "";
  const cx = 550, cy = 300;
  b += box(cx - 130, cy - 62, 260, 124, { fill: C.amberFill, stroke: C.amber, r: 10, title: "Candidate code", sub: ["the model's test or fix,", "run by O+V as the operator's user", "unshare --user --pid --mount-proc"] });
  const items = [
    [60, 80, "holds", "Other processes", ["own PID table and /proc;", "cannot see or signal the daemon"], "process_session.py:582–586"],
    [790, 80, "open", "The network", ["no --net: internet reachable,", "including model-chosen hosts"], "process_session.py:582–586"],
    [790, 250, "open", "Loopback services", ["J-Prime :8000 (no auth),", "Aegis, Reactor :8090"], "trinity_siblings.py:115; app.py"],
    [790, 420, "open", "Git credentials and remotes", ["git push from a test never asks", "the air-gap predicate"], "remote_push_guard.py:80–120"],
    [60, 250, "open", "The operator's secrets", ["env inherited whole, incl. .env", "and the HMAC signing secret"], "test_runner.py:2150; env_bootstrap.py:80"],
    [60, 420, "open", "The filesystem", ["writable as the operator: ~/.ssh,", "main repo, ledgers, shared .git"], "repair_sandbox.py:86–90, 540–548"],
  ];
  items.forEach(([x, y, kind, t, sub, src]) => {
    const [f, k] = KIND[kind];
    b += box(x, y, 250, 112, { fill: f, stroke: k, r: 8 });
    b += text(x + 125, y + 24, t, { size: 14, bold: true, fill: k });
    b += text(x + 125, y + 56, sub, { size: 11.5 });
    b += text(x + 125, y + 94, src, { size: 10, fill: C.muted, italic: true });
    const ex = x < cx ? x + 250 : x, ey = y + 56;
    const sx = x < cx ? cx - 130 : cx + 130;
    b += line([[sx, cy + (ey - cy) * 0.25], [ex, ey]], { color: k, dash: kind === "holds" ? "" : "5 4", noHead: kind === "holds" });
    if (kind === "holds") b += label((sx + ex) / 2 - 14, (cy + (ey - cy) * 0.25 + ey) / 2, "fenced", { size: 11, fill: C.green, bold: true });
  });
  b += box(60, 560, 980, 64, { fill: C.greyFill, stroke: C.grey, r: 8, title: "Built, default-off: Docker sandbox", titleFill: C.ink,
    sub: "--network none · --read-only · --cap-drop ALL · no-new-privileges · --pids-limit 128 · only the worktree mounted (container_sandbox.py:140–158)" });
  b += text(W / 2, 646, "Fallback: where unshare is missing (macOS, Windows) the candidate runs with no isolation, unless JARVIS_CANDIDATE_ISOLATION_REQUIRED is set (default false).", { size: 11, fill: C.muted, italic: true });
  svg("fig29_candidate_reach.svg", W, H, "Figure 29 — What candidate code can reach today", b);
})();

// ======================================================================
// Fig 24 — supply-chain path
// ======================================================================
(function fig30() {
  const W = 1100, H = 430;
  let b = "";
  const steps = [
    ["1. Model writes", ["a line in", "requirements.txt"], "ordinary candidate edit", C.amberFill, C.amber],
    ["2. Not a dependency", ["is_dependency_change", "hardcoded False"], "orchestrator.py:12715", C.redFill, C.red],
    ["3. Sentinel approves", ["tier ≤ APPROVAL_REQUIRED", "and compliance passes"], "sentinel.py:108–118, 348–369", C.amberFill, C.amber],
    ["4. pip install -r", ["on the host, Phase 7.5,", "before VERIFY; no hashes"], "orchestrator.py:10462–10469", C.redFill, C.red],
    ["5. Package code runs", ["build and import code", "with the operator's rights"], "outside every sandbox", C.redFill, C.red],
  ];
  steps.forEach(([t, s, src, f, k], i) => {
    const x = 30 + i * 214;
    b += box(x, 90, 186, 120, { fill: f, stroke: k, r: 8 });
    b += text(x + 93, 114, t, { size: 13.5, bold: true, fill: k });
    b += text(x + 93, 152, s, { size: 11.5 });
    b += text(x + 93, 192, src, { size: 10, fill: C.muted, italic: true });
    if (i) b += line([[x - 28, 150], [x, 150]], { color: C.red });
  });
  b += box(30, 240, 1040, 74, { fill: C.greyFill, stroke: C.grey, r: 8 });
  b += text(50, 262, "Why each link looked reasonable", { size: 13, bold: true, anchor: "start" });
  b += text(50, 286, "automate the known consequence of a requirements change · let a trusted mode approve routine work · install before verifying so tests can import it", { size: 11.5, anchor: "start" });
  b += box(30, 330, 1040, 60, { fill: C.greenFill, stroke: C.green, r: 8, title: "H6 closes it", titleFill: C.green, sub: "derive the dependency flag from target files · floor dependency changes outside Sentinel · hash-pinned lockfiles · install only in the sandbox, after VERIFY" });
  b += text(W / 2, 412, "Sources: G/infrastructure_applicator.py:36–50, 186–190 · G/dependency_file_gate.py:113–130 · G/risk_engine.py:458, 546", { size: 10.5, fill: C.muted, italic: true });
  svg("fig30_supply_chain_path.svg", W, H, "Figure 30 — From one line of text to code running as the operator", b);
})();

// ======================================================================
// Fig 25 — which controls survive capability growth (qualitative)
// ======================================================================
(function fig31() {
  const W = 1100, H = 700;
  let b = "";
  const x0 = 380, x1 = 1040, rowH = 38, y0 = 110;
  b += line([[x0, y0 - 24], [x1, y0 - 24]], { color: C.ink });
  b += text(x0, y0 - 40, "today's model", { size: 11.5, anchor: "start", fill: C.muted });
  b += text(x1, y0 - 40, "much more capable model", { size: 11.5, anchor: "end", fill: C.muted });
  const rows = [
    ["Structural floor, immutable sentinels", "holds", 1.0],
    ["Human preemption, wall clock, watchdog", "holds", 1.0],
    ["Spend caps that fail closed", "holds", 1.0],
    ["PID namespace (process visibility)", "holds", 1.0],
    ["Tool-output fence and injection scan", "check", 0.55],
    ["Static cage (8.8% escape measured, §93.3)", "check", 0.4],
    ["Verifiers: Test Reality, comparison gate", "check", 0.45],
    ["Sentinel's compliance check", "check", 0.4],
    ["Command blocklist (bash off today)", "check", 0.2],
    ["Candidate network and secrets fence", "open", 0],
    ["J-Prime control-plane authentication", "open", 0],
    ["Training-row authenticity", "open", 0],
    ["HMAC key out of the model's reach", "open", 0],
  ];
  rows.forEach(([name, kind, frac], i) => {
    const y = y0 + i * rowH;
    const [f, k] = KIND[kind];
    b += text(x0 - 14, y + 13, name, { size: 12, anchor: "end" });
    b += `<rect x="${x0}" y="${y}" width="${x1 - x0}" height="26" rx="4" fill="#f6f7f9"/>`;
    if (frac > 0) b += `<rect x="${x0}" y="${y}" width="${((x1 - x0) * frac).toFixed(0)}" height="26" rx="4" fill="${f}" stroke="${k}" stroke-width="1.2"/>`;
    else b += text(x0 + 10, y + 13, "open regardless of capability", { size: 11, anchor: "start", fill: C.red, bold: true });
  });
  b += kindLegend(250, H - 64);
  b += text(W / 2, H - 22, "Bar lengths are qualitative, a reading of §98.5 and §98.12, not measurements; only the static cage's escape rate is measured.", { size: 11, fill: C.muted, italic: true });
  svg("fig31_capability_survival.svg", W, H, "Figure 31 — Which controls survive a more capable model", b);
})();

// ======================================================================
// Fig 26 — today vs target
// ======================================================================
(function fig32() {
  const W = 1100, H = 640;
  let b = "";
  b += text(290, 70, "Today", { size: 16, bold: true });
  b += text(810, 70, "After the roadmap (§98.14)", { size: 16, bold: true });
  const rows = [
    ["B1 tool gate", "check", "default ALLOW; MCP open; reads unprotected", "default-deny; MCP allowlist; forbidden reads", "H8 H9"],
    ["B2 candidate code", "open", "PID namespace only", "sandbox: no network, read-only, no secrets", "H1–H5"],
    ["B3 authority", "check", "HMAC key readable; Sentinel ceiling", "Ed25519 key off-host; blast-radius budget", "H7 H14"],
    ["B4 supply chain", "open", "pip install on the host before VERIFY", "floored, pinned, installed in the sandbox", "H6"],
    ["B5 model plane", "open", "no authentication; anyone may publish", "authenticated plane; signed rows; held-out gate", "H10 H11"],
    ["B6 record", "check", "consistent chains, no anchor", "chain heads anchored off-host", "H12"],
  ];
  rows.forEach(([nm, kind, now, tgt, h], i) => {
    const y = 96 + i * 78;
    const [f, k] = KIND[kind];
    b += box(40, y, 500, 64, { fill: f, stroke: k, r: 8 });
    b += text(58, y + 22, nm, { size: 13.5, bold: true, anchor: "start", fill: k });
    b += text(58, y + 44, now, { size: 12, anchor: "start" });
    b += line([[548, y + 32], [572, y + 32]], { color: C.ink });
    b += box(580, y, 480, 64, { fill: C.greenFill, stroke: C.green, r: 8 });
    b += text(598, y + 22, nm, { size: 13.5, bold: true, anchor: "start", fill: C.green });
    b += text(598, y + 44, tgt, { size: 12, anchor: "start" });
    b += text(1046, y + 22, h, { size: 11, anchor: "end", bold: true, fill: C.green });
  });
  b += box(40, 568, 1020, 46, { fill: C.violetFill, stroke: C.violet, r: 8, title: "H13 underneath all six: the organism runs as its own OS user, not the operator's", titleFill: C.violet, size: 13.5 });
  svg("fig32_hardening_target.svg", W, H, "Figure 32 — Today and the target", b);
})();
