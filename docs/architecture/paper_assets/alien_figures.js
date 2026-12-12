// Generates the §115 figures (fig230–fig235) as hand-built SVG.
// Usage: node alien_figures.js <figuresDir>
// Every label below is taken from the code paths cited in §115, checked at aeeea84852.
"use strict";
const { C, text, box, line, label, pill, svg } = require("./figure_kit");

const STATUS = {
  code: [C.greenFill, C.green], process: [C.amberFill, C.amber], wish: [C.redFill, C.red],
};
// Box styles for the three labels used throughout §115.
const merged = { fill: C.greenFill, stroke: C.green };
const built = { fill: C.amberFill, stroke: C.amber, dash: "6 4" };
const design = { fill: C.greyFill, stroke: C.grey, dash: "3 3" };
function statusLegend(x, y) {
  return [
    pill(x, y, 150, 20, "merged (aeeea84852)", "live"),
    pill(x + 162, y, 150, 20, "built, not merged", "off"),
    pill(x + 324, y, 110, 20, "design only", "info"),
  ].join("\n");
}

// ======================================================================
// Fig 230 — from the operator's words to checks
// ======================================================================
(function fig230() {
  const W = 1100, H = 640;
  let b = "";
  const cols = [
    [40, "The operator's words"], [330, "Criterion"], [640, "What enforces it"], [930, "Status"],
  ];
  cols.forEach(([x, t]) => { b += text(x, 70, t, { size: 13, bold: true, anchor: "start", fill: C.muted }); });
  const rows = [
    ["\"Absolutely no hardcoded values\"", "Q1 one policy file", "policy_file + per-reader checks", "code, partly", "wish"],
    ["\"each function can't be no more than 30\"", "Q2 30-line ratchet", "function_length + git hooks", "code, local", "code"],
    ["\"bulletproof system\"", "Q3 every mutant killed", "~/.jarvis/tools/hand_mut.py", "process", "process"],
    ["\"Root-Cause Only\"", "Q4 same-order comparison", "~/.jarvis/tools/cmp_run.sh", "process", "process"],
    ["\"Zero ... shortcut solutions\"", "Q5 commit grant", "commit_authority_cli (hook)", "code, local", "code"],
    ["\"Uncompromising Resilience\"", "Q6 the gates", "Iron Gate · risk tiers · Sentinel", "code", "code"],
    ["\"smooth as fast on my macOS 16gb\"", "Q7 16 GB budget", "memory authority (Sovereign: design)", "partly", "wish"],
    ["\"ALIEN TECHNOLOGY LEVEL\"", "Q8 native hot paths", "audiod · capture .mm · dsp crate", "partly", "process"],
    ["(operator, 2026-12-04)", "Q9 three OSes", "one darwin-only seam", "aspiration", "wish"],
  ];
  rows.forEach(([w, c, m, s, k], i) => {
    const y = 90 + i * 56;
    const [f, st] = STATUS[k];
    b += box(30, y, 270, 44, { fill: C.violetFill, stroke: C.violet, r: 6, sw: 1.2 });
    b += text(165, y + 22, w, { size: 11.5, italic: true, fill: C.violet });
    b += line([[300, y + 22], [325, y + 22]], { color: C.grey });
    b += box(325, y, 280, 44, { fill: "#ffffff", stroke: C.blue, r: 6, sw: 1.2 });
    b += text(465, y + 22, c, { size: 12.5, bold: true });
    b += line([[605, y + 22], [630, y + 22]], { color: C.grey });
    b += box(630, y, 280, 44, { fill: "#ffffff", stroke: C.rule, r: 6, sw: 1.2 });
    b += text(770, y + 22, m, { size: 11.5, mono: true, fill: C.ink });
    b += box(925, y + 8, 150, 28, { fill: f, stroke: st, r: 14, sw: 1.3 });
    b += text(1000, y + 22, s, { size: 11.5, bold: true, fill: st });
  });
  b += pill(300, 600, 150, 20, "enforced by code", "live");
  b += pill(462, 600, 170, 20, "enforced by process", "off");
  b += pill(644, 600, 150, 20, "aspiration", "dead");
  b += text(W / 2, 630, "None of the nine runs in CI. Sources: §115.3, Table 115-1", { size: 10.5, fill: C.muted, italic: true });
  svg("fig230_criteria_ladder.svg", W, H, "Figure 230 — From the operator's words to checks", b);
})();

// ======================================================================
// Fig 231 — five senses, one engine
// ======================================================================
(function fig231() {
  const W = 1100, H = 660;
  let b = "";
  b += box(30, 55, 470, 520, { fill: "#fafbfc", stroke: C.grey, dash: "6 4", r: 10, sw: 1.3 });
  b += text(50, 76, "JARVIS kernel and daemons (the runtime)", { size: 12.5, bold: true, anchor: "start", fill: C.grey });
  b += box(580, 55, 490, 520, { fill: "#fafbfc", stroke: C.blue, dash: "6 4", r: 10, sw: 1.3 });
  b += text(600, 76, "O+V (a sibling process)", { size: 12.5, bold: true, anchor: "start", fill: C.blue });
  const senses = [
    ["Hearing", "hearing_outcomes", "asr_evidence/outcomes.json", "off", "proposes"],
    ["Sight", "observation_service", "vision/observations.json", "on", "findings"],
    ["Hands", "app_hands · loop_step", "hands/causal_ledger.json", "on", "proposes"],
    ["Body", "turn_trace · stalls", "turn-traces.jsonl, loop_stalls", "on", "proposes"],
    ["Promise", "promise_audit", "promise-audit.jsonl", "on", "findings"],
  ];
  senses.forEach(([n, w, f, en, pr], i) => {
    const y = 95 + i * 92;
    b += box(50, y, 170, 70, { ...merged, title: n, sub: w, mono: true });
    b += box(260, y + 8, 220, 54, { fill: "#ffffff", stroke: C.rule, title: "ledger", size: 11.5, sub: f, mono: true, subSize: 10 });
    b += line([[220, y + 35], [260, y + 35]], { color: C.green });
    b += line([[480, y + 35], [600, y + 35]], { color: C.blue, dash: "5 4" });
    b += label(540, y + 24, "read only", { size: 10 });
    const tag = en === "off" ? "enabled: false" : pr === "findings" ? "findings only" : "may propose";
    b += pill(605, y + 24, 120, 22, tag, en === "off" ? "dead" : pr === "findings" ? "info" : "live");
  });
  b += box(760, 110, 290, 380, { fill: C.blueFill, stroke: C.blue, r: 9 });
  b += text(905, 132, "SenseSensor (one engine)", { size: 13.5, bold: true, fill: C.blue });
  const steps = [
    "wake on file change (file_watch)",
    "wait settle_s = 20 s of quiet",
    "read off the loop (to_thread)",
    "cluster by structure",
    "gate: min_sessions, min_recurrence",
    "senses.mode = observe → report",
    "propose → route_proposal (off)",
    "proof of effect after each pass",
  ];
  steps.forEach((s, i) => {
    b += box(775, 150 + i * 41, 260, 32, { fill: "#ffffff", stroke: C.blue, r: 6, sw: 1.1 });
    b += text(905, 166 + i * 41, s, { size: 11.2 });
  });
  b += line([[725, 300], [760, 300]], { color: C.blue });
  b += box(760, 505, 290, 52, { fill: C.redFill, stroke: C.red, title: "intake refuses sight, promise", sub: "not in _VALID_SOURCES", subSize: 10.5 });
  b += statusLegend(330, 595);
  b += text(W / 2, 640, "Sources: P:2367–2385 · S/sense_sensor.py:1–49, 300–345 · G/sense_registry.py:76–155 · G/intake/intent_envelope.py:74–88", { size: 10.5, fill: C.muted, italic: true });
  svg("fig231_senses_engine.svg", W, H, "Figure 231 — Five senses, one engine, one direction", b);
})();

// ======================================================================
// Fig 232 — the slow loop, closed through the senses
// ======================================================================
(function fig232() {
  const W = 1100, H = 665;
  let b = "";
  const nodes = [
    [40, 90, "Sense ledger", "a runtime writes", merged],
    [230, 90, "Recurrence gate", "min_sessions · min_recurrence", merged],
    [420, 90, "senses.mode", "ships observe", merged],
    [610, 90, "Protected zones", "guards are not a target", merged],
    [800, 90, "Intake source?", "hearing · body · hands", merged],
    [800, 240, "pending_ack", "a person acknowledges", merged],
    [610, 240, "Pipeline", "classify · generate · validate", merged],
    [420, 240, "Iron Gate · tiers", "Sentinel ceiling in act", merged],
    [230, 240, "Approve in line", "cockpit Slices 2–4", built],
    [40, 240, "Approve by voice", "needs Item 6 token", design],
    [230, 400, "Held landing", "while a kernel runs", merged],
    [420, 400, "Restart applies", "boot watch rolls back", merged],
    [610, 400, "Quarantine", "re-apply loop closed", design],
    [800, 400, "Proof of effect", "same sense, SPRT", merged],
    [800, 530, "Trust ledger", "observe → propose → act", design],
  ];
  nodes.forEach(([x, y, t, s, st]) => { b += box(x, y, 170, 70, { ...st, title: t, sub: s, size: 13, subSize: 10.5 }); });
  const arrows = [
    [[210, 125], [230, 125]], [[400, 125], [420, 125]], [[590, 125], [610, 125]], [[780, 125], [800, 125]],
    [[885, 160], [885, 240]], [[800, 275], [780, 275]], [[610, 275], [590, 275]], [[420, 275], [400, 275]],
    [[315, 310], [315, 400]], [[400, 435], [420, 435]], [[590, 435], [610, 435]], [[780, 435], [800, 435]],
    [[885, 470], [885, 530]],
  ];
  arrows.forEach((a) => { b += line(a); });
  b += line([[230, 275], [210, 275]], { color: C.grey, dash: "4 3" });
  b += line([[970, 435], [1040, 435], [1040, 60], [125, 60], [125, 90]], { color: C.green, dash: "6 4" });
  b += label(580, 50, "the same sense judges the landing: the loop closes", { size: 11, fill: C.green, bold: true });
  b += box(40, 530, 340, 60, { fill: "#ffffff", stroke: C.rule, r: 8, sw: 1 });
  b += text(210, 548, "With every default: mode observe, hearing off.", { size: 11.5 });
  b += text(210, 570, "Nothing from the senses gets past the third box.", { size: 11.5, bold: true });
  b += statusLegend(330, 608);
  b += text(W / 2, 645, "Sources: S/sense_sensor.py:300–345 · G/intake/unified_intake_router.py:1793–1797 · G/landing_apply.py:1–24 · P:1480–1497 · north-star design §3", { size: 10.5, fill: C.muted, italic: true });
  svg("fig232_slow_loop.svg", W, H, "Figure 232 — The slow loop, closed through the senses", b);
})();

// ======================================================================
// Fig 233 — one interaction, two loops (timeline)
// ======================================================================
(function fig233() {
  const W = 1200, H = 700;
  let b = "";
  const lanes = [
    ["User", 80], ["audiod (Swift)", 150], ["Kernel: mind, sight, hands", 220], ["Ledgers (files)", 330],
    ["O+V (sibling process)", 440], ["Landing", 540],
  ];
  lanes.forEach(([n, y]) => {
    b += line([[200, y], [1170, y]], { color: C.rule, noHead: true, sw: 1 });
    b += text(190, y, n, { size: 12, bold: true, anchor: "end", fill: C.muted });
  });
  b += line([[200, 275], [1170, 275]], { color: C.ink, noHead: true, sw: 1, dash: "8 5" });
  b += text(1170, 287, "fast loop above · slow loop below", { size: 10.5, anchor: "end", italic: true, fill: C.muted });
  const ev = [
    [262, 80, "F1 speaks", merged], [300, 150, "F1 VAD · STT 160 ms", merged], [395, 150, "F3 turn end 200–2000 ms", merged],
    [490, 150, "F4 speaker ≤5.0 s", merged], [585, 220, "F5 first chunk (learned)", merged], [680, 220, "F6 sight look", merged],
    [775, 220, "F7 hands, cursor-free", merged], [870, 150, "F9 speaks", merged], [965, 220, "F10 promise audit", merged],
    [1060, 220, "F11 cockpit turn", design],
  ];
  ev.forEach(([x, y, t, st]) => { b += box(x - 45, y - 18, 92, 36, { ...st, r: 6, sw: 1.2 }) + text(x, y, t.split(" ").length > 3 ? [t.split(" ").slice(0, 2).join(" "), t.split(" ").slice(2).join(" ")] : t, { size: 9.6 }); });
  // live-session file
  b += box(250, 312, 160, 36, { ...merged, r: 6 });
  b += text(330, 330, ["live_session.json", "hearing · speaking"], { size: 9.8, mono: true });
  b += line([[275, 98], [300, 312]], { color: C.green });
  b += line([[330, 348], [330, 422]], { color: C.green });
  b += box(260, 422, 150, 36, { fill: C.redFill, stroke: C.red, r: 6 });
  b += text(335, 440, ["stop paid call,", "yield; hold new work"], { size: 9.6, fill: C.red });
  // ledgers
  b += box(700, 312, 330, 36, { ...merged, r: 6 });
  b += text(865, 330, "observations · causal_ledger · turn-traces · promise-audit", { size: 9.6, mono: true });
  [[680, 238], [775, 238], [965, 238]].forEach(([x, y]) => { b += line([[x, y], [x + 30 > 1030 ? 1000 : x + 30, 312]], { color: C.green }); });
  // O+V lane
  const ov = [
    [480, 440, "resume after 120 s quiet", merged], [640, 440, "sense wakes: settle 20 s", merged],
    [800, 440, "cluster · gate · observe", merged], [960, 440, "propose: merged, off", { ...merged, dash: "6 4" }], [1110, 440, "trust · tiers", design],
  ];
  ov.forEach(([x, y, t, st]) => { b += box(x - 70, y - 18, 140, 36, { ...st, r: 6, sw: 1.2 }) + text(x, y, t, { size: 9.8 }); });
  b += line([[865, 348], [690, 422]], { color: C.blue, dash: "5 4" });
  b += line([[410, 440], [410, 440]], { noHead: true });
  b += box(520, 522, 330, 36, { ...merged, r: 6 });
  b += text(685, 540, "held while the kernel runs · said after 90 s quiet · applied at restart", { size: 9.6 });
  b += line([[960, 458], [850, 530]], { color: C.grey, dash: "4 3" });
  b += text(690, 610, "No step of either loop waits on the other. Bounds are configured values (Table 115-4), not measurements.", { size: 11.5, italic: true });
  b += statusLegend(480, 635);
  b += text(W / 2, 680, "Sources: ADC:359–382 · voice_gate.py:279–282 · voice_brain_lane.py:281–284 · live_session.py:1–40 · live_preemption.py:1–28 · P:1476–1589", { size: 10.5, fill: C.muted, italic: true });
  svg("fig233_realtime_timeline.svg", W, H, "Figure 233 — One interaction, two loops", b);
})();

// ======================================================================
// Fig 234 — memory between the loops, today and designed
// ======================================================================
(function fig234() {
  const W = 1100, H = 640;
  let b = "";
  b += box(30, 55, 500, 520, { fill: "#fafbfc", stroke: C.green, r: 10, sw: 1.3 });
  b += text(280, 78, "Today (merged)", { size: 14, bold: true, fill: C.green });
  const today = [
    ["Admission", "O+V starts on a 1500 MB grant (memory_budget_broker)"],
    ["Yield", "stopped at CRITICAL, back below CONSTRAINED; cool-down 300→3600 s"],
    ["Burst gate", "heavy phases: 600 MB burst, ≤2 ops × 400 MB; user's turn pauses the clock"],
    ["Fan-out", "MemoryPressureGate 8 / 3 / 1 at warn / high / critical (env defaults)"],
    ["Sentinel", "no new dispatch at high or critical"],
    ["Boot loads", "a module loads only if its learned cost fits, margin 25 %"],
    ["Recorder", "sovereign_observer samples every JARVIS process"],
  ];
  today.forEach(([t, s], i) => { b += box(50, 95 + i * 66, 460, 56, { ...merged, title: t, sub: s, size: 12.5, subSize: 10.3 }); });
  b += box(570, 55, 500, 520, { fill: "#fafbfc", stroke: C.grey, r: 10, sw: 1.3, dash: "3 3" });
  b += text(820, 78, "Memory Sovereign (design only)", { size: 14, bold: true, fill: C.grey });
  b += box(590, 95, 460, 64, { ...design, title: "Swift governor, one verdict", sub: ["kernel pressure signal · footprint per process", "acts before swap fills · works while Python is frozen"], size: 12.5, subSize: 10.3 });
  const tiers = [
    ["Tier 0 never shed", "audiod · voice models · the turn · ov control · Aegis", C.greenFill, C.green],
    ["Tier 1 shed first", "caches · idle vision streams · back-scans", C.blueFill, C.blue],
    ["Tier 2 pause", "O+V heavy phases · sense proposals", C.amberFill, C.amber],
    ["Tier 3 standby", "O+V itself, 0 MB, wakes on a finding or a goal", C.redFill, C.red],
  ];
  tiers.forEach(([t, s, f, k], i) => { b += box(590, 180 + i * 78, 460, 64, { fill: f, stroke: k, dash: "3 3", title: t, sub: s, size: 12.5, subSize: 10.5 }); });
  b += line([[820, 159], [820, 180]], { color: C.grey });
  b += text(820, 515, "Footprint budget that fails a change: not built", { size: 11.5, bold: true, fill: C.red });
  b += text(820, 540, "measured_mb, swift_native: \"not built yet\"", { size: 10.5, mono: true, fill: C.muted });
  b += text(W / 2, 600, "Measured 2026-12-06 (third capture): JARVIS 8.40 GB at peak, O+V engine 3.18 GB, 97 % of readings under pressure.", { size: 11.5, italic: true });
  b += text(W / 2, 626, "Sources: ov_sibling.py:1–40 · P:2613–2680, 2828–2887 · G/memory_pressure_gate.py:119–144 · sovereign_observer/launch.py:91–92 · memory-sovereign design", { size: 10.5, fill: C.muted, italic: true });
  svg("fig234_memory_arbitration.svg", W, H, "Figure 234 — Memory between the two loops", b);
})();

// ======================================================================
// Fig 235 — two interruptions
// ======================================================================
(function fig235() {
  const W = 1100, H = 560;
  let b = "";
  b += text(40, 70, "A. The user talks over JARVIS (barge-in)", { size: 13.5, bold: true, anchor: "start", fill: C.blue });
  const a = [
    ["JARVIS speaking", "voice_activity: speaking"],
    ["Sound on the mic", "≥120 ms, or ≥600 ms while speaking"],
    ["Speaker check", "is it the user? cap 2000 ms"],
    ["Stop speech", "15 ms fade; cool-down 500 ms"],
  ];
  a.forEach(([t, s], i) => {
    b += box(40 + i * 265, 90, 225, 70, { ...merged, title: t, sub: s, size: 13, subSize: 10.5 });
    if (i) b += line([[40 + i * 265 - 40, 125], [40 + i * 265, 125]]);
  });
  b += text(40, 215, "B. The user starts talking while O+V generates", { size: 13.5, bold: true, anchor: "start", fill: C.blue });
  const c = [
    ["Voice leaves idle", "kernel writes live_session.json"],
    ["O+V follows the file", "repeats the state locally"],
    ["Pool preempts", "paid call stops, settled at use"],
    ["Operation yields", "resumable; no half-done write"],
  ];
  c.forEach(([t, s], i) => {
    b += box(40 + i * 265, 235, 225, 70, { ...merged, title: t, sub: s, size: 13, subSize: 10.5 });
    if (i) b += line([[40 + i * 265 - 40, 270], [40 + i * 265, 270]]);
  });
  b += line([[930, 305], [930, 345], [700, 345]], {});
  b += box(440, 330, 260, 64, { ...merged, title: "Resume from last durable phase", sub: "after 120 s of quiet", size: 12.5, subSize: 10.5 });
  b += line([[440, 362], [330, 362]], { color: C.amber });
  b += box(70, 330, 260, 64, { fill: C.amberFill, stroke: C.amber, title: "After 3 preemptions", sub: "the operation is allowed to finish", size: 12.5, subSize: 10.5 });
  b += box(70, 420, 630, 56, { ...design, title: "Owner's own goal: immune to preemption at the scheduler root", sub: "north-star §3.4; one owner express slot is in policy, immunity on every path not checked", size: 12, subSize: 10.3 });
  b += statusLegend(330, 492);
  b += text(W / 2, 535, "Sources: ADC:345–349, 404–410 · barge_in_controller.py:38, 45–47 · live_session.py:1–40 · live_preemption.py:1–28 · P:1578–1589, 2919–2925", { size: 10.5, fill: C.muted, italic: true });
  svg("fig235_interrupt.svg", W, H, "Figure 235 — Two interruptions", b);
})();
