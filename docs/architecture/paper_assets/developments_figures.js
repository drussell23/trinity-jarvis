// Generates the §113 figures (fig200–fig201) as hand-built SVG. Figures 200–229 are reserved for §113.
// Usage: node developments_figures.js <figuresDir>
// Every label below is taken from the code at aeeea84852 or the reports §113 cites.
"use strict";
const { C, text, box, line, label, pill, svg } = require("./figure_kit");

// ======================================================================
// Fig 200 — Senses → O+V as merged, with the mode at observe
// ======================================================================
(function fig200() {
  const W = 1100, H = 640;
  let b = "";
  // kernel side
  b += box(30, 60, 330, 520, { fill: "#fafbfc", stroke: C.grey, dash: "6 4", r: 10, sw: 1.4 });
  b += text(50, 82, "JARVIS kernel (the runtime)", { size: 13, bold: true, anchor: "start", fill: C.grey });
  const senses = [
    ["Hearing", "hearing outcomes (D-4.5)"],
    ["Body", "turn_trace · stall_ledger"],
    ["Sight", "observation ledger"],
    ["Promise", "promise verdicts"],
    ["Hands", "hands_ledger"],
  ];
  senses.forEach(([t, s], i) => {
    b += box(55, 100 + i * 92, 280, 70, { fill: C.blueFill, stroke: C.blue, title: t, sub: s });
  });
  b += label(195, 565, "structure only: never the user's words, never pixels", { size: 11, italic: true });
  // file events
  b += box(400, 255, 170, 90, { fill: "#ffffff", stroke: C.blue, title: "File events", sub: ["ledger changed →", "settle 20 s; poll", "is the backstop"] });
  [135, 227, 319, 411, 503].forEach((y) => { b += line([[335, y], [400, 300]], { color: C.blue, sw: 1.2 }); });
  // O+V side
  b += box(610, 60, 460, 520, { fill: "#fafbfc", stroke: C.violet, dash: "6 4", r: 10, sw: 1.4 });
  b += text(630, 82, "O+V (its own process)", { size: 13, bold: true, anchor: "start", fill: C.violet });
  b += box(640, 100, 400, 80, { fill: C.violetFill, stroke: C.violet, title: "Sense engine", sub: ["clusters by structure; needs recurrence", "across separate sessions"] });
  b += line([[570, 300], [610, 300], [610, 140], [640, 140]], { color: C.blue });
  b += box(640, 210, 180, 70, { fill: C.greenFill, stroke: C.green, title: "mode: observe", sub: "brain_selection_policy.yaml:2368" });
  b += box(860, 210, 180, 70, { fill: "#ffffff", stroke: C.green, title: "/senses", sub: "findings shown" });
  b += line([[730, 180], [730, 210]], { color: C.green });
  b += line([[820, 245], [860, 245]], { color: C.green });
  // the unreached path
  const steps = [
    ["propose / act", "inbox, signed goal"],
    ["held landing", "kernel running: nothing moves"],
    ["apply at restart", "witness reverts if boot dies"],
    ["proof of effect", "Wald SPRT on the same sense"],
  ];
  steps.forEach(([t, s], i) => {
    b += box(640, 310 + i * 66, 400, 52, { fill: C.amberFill, stroke: C.amber, dash: "5 4", title: t, sub: s, size: 13, subSize: 11 });
    if (i) b += line([[840, 310 + i * 66 - 14], [840, 310 + i * 66]], { color: C.amber, dash: "4 3" });
  });
  b += line([[680, 280], [680, 310]], { color: C.amber, dash: "4 3" });
  b += label(840, 568, "merged; not reached while the mode is observe", { size: 11, fill: C.amber, italic: true });
  b += pill(30, 600, 170, 22, "path that runs today", "live");
  b += pill(215, 600, 260, 22, "merged, gated off by the mode", "off");
  svg("fig200_senses_to_ov.svg", W, H, "Senses → O+V, as merged at aeeea84852", b);
})();

// ======================================================================
// Fig 201 — Three tiers at aeeea84852
// ======================================================================
(function fig201() {
  const W = 1100, H = 700;
  let b = "";
  const cols = [
    ["On main", "merged at aeeea84852", C.green, C.greenFill, [
      "audio daemon · voiceprint · D-1..D-4.5",
      "vision client · Ghost display · cursor-free clicks",
      "Ferrari PR 1, PR2-1..5, 7, 8",
      "senses → O+V (mode: observe)",
      "held landings · proof of effect",
      "Items 1–5, 7",
      "paid seam · pools · PR 5",
      "spawn seam · posix_spawn",
      "memory recorder · K1 · GcGovernor",
      "function-length ratchet",
      "event spine (slice 1)",
    ]],
    ["Built, not merged", "staged in local worktrees", C.amber, C.amberFill, [
      "autonomy Stage 1 + follow-up",
      "cockpit view model (slice 2)",
      "op blocks and snake (slice 3)",
      "hint line and agent tree (slice 4)",
      "audio scope (PR W)",
      "governed web research (PR R)",
      "lanes, local health, Oracle,",
      "hygiene fixes",
    ]],
    ["Design only", "reports and operator decisions", C.violet, C.violetFill, [
      "allowance envelopes in Aegis",
      "trust ladder · TrustLedgerCore",
      "standing budget grant",
      "autonomy Stages 2–4",
      "Item 6: principal, SE key, plan gate",
      "Memory Sovereign governor and tiers",
      "cockpit slices 5–7",
      "Ferrari PR2-6 (parked)",
      "Linux/Windows recorders",
    ]],
  ];
  cols.forEach(([t, s, k, f, items], i) => {
    const x = 30 + i * 360;
    b += box(x, 60, 320, 610, { fill: f, stroke: k, r: 10 });
    b += text(x + 160, 86, t, { size: 16, bold: true, fill: k });
    b += text(x + 160, 106, s, { size: 11.5, fill: C.muted, italic: true });
    items.forEach((it, j) => { b += text(x + 18, 145 + j * 44, it, { size: 14, anchor: "start" }); });
  });
  b += line([[388, 365], [352, 365]], { color: C.grey, sw: 2.2 });
  b += line([[748, 365], [712, 365]], { color: C.grey, sw: 2.2 });
  b += label(550, 688, "An item moves left only by building, then review and merge.", { size: 11.5, italic: true });
  svg("fig201_three_tiers.svg", W, H, "Three tiers at aeeea84852: merged, built, designed", b);
})();
