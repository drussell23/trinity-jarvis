// Generates the §95 figures (fig13–fig20) as hand-built SVG.
// Usage: node universal_figures.js <figuresDir>
// Every label below is taken from the code paths cited in §95; nothing is traced from another document.
"use strict";
const fs = require("fs");
const path = require("path");
const { C, FONT, esc, outDir, text, box, line, label, pill, svg, legend } = require("./figure_kit");

// ======================================================================
// Fig 13 — the universal loop
// ======================================================================
(function fig13() {
  const W = 1100, H = 720;
  const stages = [
    ["SENSE", "intake sensors,", "dedup + storm shed", "unified_intake_router"],
    ["KNOW", "TRUE / FALSE / UNKNOWN,", "environment integrity", "world_state · environment_integrity"],
    ["PROPOSE", "the model generates", "a candidate (probabilistic)", "candidate_generator"],
    ["DECIDE", "risk tier + floors,", "strictest wins", "risk_engine · risk_tier_floor"],
    ["ACT", "one owner, fenced,", "contained, reserved", "lock_manager · op_lease · process_session"],
    ["CONFIRM", "evidence of effect,", "not an acknowledgement", "test_reality · plan_falsification"],
    ["RECORD", "hash-chained,", "replayable", "provenance_ledger · determinism/"],
    ["LEARN", "tighten-only;", "verify or roll back", "adaptation/ · training_handoff"],
  ];
  const bw = 222, bh = 96, gx = 40, x0 = 70, yTop = 170, yBot = 400;
  let b = "";
  // human authority band
  b += box(70, 62, 960, 62, { fill: C.violetFill, stroke: C.violet, title: "HUMAN AUTHORITY (the zero-order doll)", titleFill: C.violet,
    sub: "signs the roadmap · approves Orange-tier acts · preempts any op (BaseException) · alone can publish (zero-push air-gap)" });
  const pos = [];
  for (let i = 0; i < 8; i++) {
    const row = i < 4 ? 0 : 1;
    const col = row === 0 ? i : 7 - i;
    const x = x0 + col * (bw + gx), y = row === 0 ? yTop : yBot;
    pos.push([x, y]);
    const det = stages[i][0] === "PROPOSE";
    b += box(x, y, bw, bh, {
      fill: det ? C.amberFill : C.blueFill, stroke: det ? C.amber : C.blue,
      title: stages[i][0], sub: [stages[i][1], stages[i][2]],
    });
    b += label(x + bw / 2, y + bh + 14, stages[i][3], { size: 10, italic: true });
  }
  // arrows top row left->right
  for (let i = 0; i < 3; i++) b += line([[pos[i][0] + bw, yTop + bh / 2], [pos[i + 1][0], yTop + bh / 2]]);
  // down from DECIDE(3) to ACT(4)
  b += line([[pos[3][0] + bw / 2, yTop + bh + 24], [pos[4][0] + bw / 2, yBot]]);
  // bottom row right->left
  for (let i = 4; i < 7; i++) b += line([[pos[i][0], yBot + bh / 2], [pos[i + 1][0] + bw, yBot + bh / 2]]);
  // LEARN back up to SENSE (left side loop)
  b += line([[pos[7][0] - 0, yBot + bh / 2], [40, yBot + bh / 2], [40, yTop + bh / 2], [pos[0][0], yTop + bh / 2]], { dash: "6 4" });
  b += label(46, (yTop + yBot + bh) / 2, "next cycle", { anchor: "start", size: 10.5 });
  // authority down arrows
  b += line([[pos[3][0] + bw / 2, 124], [pos[3][0] + bw / 2, yTop]], { color: C.violet });
  b += label(pos[3][0] + bw / 2 + 8, 146, "approve / refuse", { anchor: "start", fill: C.violet });
  // the boundary
  b += `<line x1="${pos[1][0] + bw + gx / 2}" y1="${yTop - 18}" x2="${pos[1][0] + bw + gx / 2}" y2="${yTop + bh + 8}" stroke="${C.red}" stroke-width="1.4" stroke-dasharray="5 4"/>`;
  b += `<line x1="${pos[2][0] + bw + gx / 2}" y1="${yTop - 18}" x2="${pos[2][0] + bw + gx / 2}" y2="${yTop + bh + 8}" stroke="${C.red}" stroke-width="1.4" stroke-dasharray="5 4"/>`;
  b += label(pos[2][0] + bw / 2, yTop - 10, "the only probabilistic stage", { fill: C.amber, bold: true });
  // recovery band
  b += box(70, 560, 960, 70, { fill: C.greyFill, stroke: C.grey, title: "RECOVERY — outside the loop it guards",
    sub: ["per-target exponential cooldown · circuit breaker · loop deadman · external process watchdog (separate process)",
      "panic arbiter · emergency alert levels · the watchdog reads only the clock, never the op-ledger"] });
  b += line([[550, 560], [550, 528]], { color: C.grey, dash: "4 3" });
  b += label(560, 544, "may halt any stage", { anchor: "start" });
  b += text(W / 2, 668, "Everything except PROPOSE is deterministic code. The model's output is a proposal; authority stays with code and the human.", { size: 12, fill: C.muted, italic: true });
  svg("fig13_universal_loop.svg", W, H, "Figure 13 — The universal loop: one spine, any actuator", b);
})();

// ======================================================================
// Fig 14 — the catalogue, by family and status
// ======================================================================
(function fig14() {
  const fam = [
    ["KNOWING", [["Environment integrity gate", "live"], ["Capability liveness", "live"], ["Capability assurance", "live"], ["Reachability ledger", "live"], ["Memory / commit admission", "live"], ["Operator presence", "live"], ["Memory admission manifest", "live"], ["Tri-state world state", "live"]]],
    ["DECIDING", [["Risk tiers (five)", "live"], ["Risk-tier floors", "live"], ["Iron Gate checks", "live"], ["Cockpit permission ask", "live"], ["Standing approvals", "live"], ["Shadow-review enforce", "live"], ["Semantic Guardian", "live"], ["Session budget authority", "live"], ["Operator commit authority", "off"], ["ApprovalStore", "dead"], ["Z3 / SMT prover", "dead"], ["Governance manifest cap", "off"], ["Mutation gate", "off"]]],
    ["ACTING", [["Zero-push air-gap", "live"], ["Pre-push secret gate", "live"], ["Egress redactor", "live"], ["PID-namespace isolation", "live"], ["Test-run cgroup cap", "live"], ["Container sandbox", "off"], ["Fencing tokens", "live"], ["Atomic dispatch claim", "live"], ["Op lease", "live"], ["Generation fence", "live"], ["Break-glass tokens", "live"], ["Intake dedup + shed", "live"], ["Durable writes", "live"], ["Reserve-commit ledger", "off"], ["Runtime sandbox", "off"]]],
    ["CONFIRMING", [["Test Reality Gate", "live"], ["Plan falsification", "live"], ["Tail-loss guard", "live"], ["Payload integrity scan", "live"], ["Undefined-name ratchet", "live"], ["Adapter verify-or-rollback", "live"], ["Held-out gain gate", "dead"]]],
    ["RECORDING", [["Provenance ledger", "live"], ["Determinism + replay", "live"], ["HMAC session seals", "live"], ["Intake DLQ", "live"], ["Landing labels chain", "live"]]],
    ["RECOVERING", [["Exponential cooldown", "live"], ["Provider cooldown", "live"], ["Circuit breaker", "live"], ["Loop deadman", "live"], ["External watchdog", "live"], ["Panic arbiter", "live"], ["Human preemption", "live"], ["Emergency alert levels", "live"], ["Degradation ladder", "dead"]]],
    ["LEARNING", [["Tighten-only adaptation", "live"], ["Shadow before enforce", "live"], ["Training lease", "live"], ["Adapter registry", "live"], ["Contract filter", "live"], ["Deadline guard", "live"]]],
  ];
  const W = 1180, colW = 160, gap = 6, x0 = 22, top = 92, rowH = 26;
  const maxRows = Math.max(...fam.map((f) => f[1].length));
  const H = top + 40 + maxRows * (rowH + 4) + 90;
  let b = legend(W / 2 - 220, 52);
  fam.forEach(([name, items], i) => {
    const x = x0 + i * (colW + gap);
    b += box(x, top, colW, 32, { fill: C.blue, stroke: C.blue, title: name, titleFill: "#ffffff", size: 13 });
    items.forEach(([n, k], j) => {
      const y = top + 40 + j * (rowH + 4);
      const fill = { live: C.greenFill, off: C.amberFill, dead: C.redFill }[k], st = { live: C.green, off: C.amber, dead: C.red }[k];
      b += box(x, y, colW, rowH, { fill, stroke: st, r: 5, sw: 1.1 });
      b += text(x + colW / 2, y + rowH / 2, n, { size: 10.6, fill: C.ink });
    });
  });
  const counts = fam.flatMap((f) => f[1]).reduce((a, [, k]) => ((a[k] = (a[k] || 0) + 1), a), {});
  const total = fam.reduce((a, f) => a + f[1].length, 0);
  b += text(W / 2, H - 46, `${total} mechanisms across three repositories: ${counts.live} live, ${counts.off} built but default-off, ${counts.dead} dead or unreachable (status as of 2026-10-28, §95.3).`, { size: 12.5, fill: C.ink });
  b += text(W / 2, H - 24, "Status is read from each module's own enable function and its production call sites, not from documentation.", { size: 11.5, fill: C.muted, italic: true });
  svg("fig14_mechanism_catalogue.svg", W, H, "Figure 14 — The safety spine: mechanisms by family and by what is actually live", b);
  fs.writeFileSync(path.join(outDir, ".fig14_counts.json"), JSON.stringify({ total, ...counts }));
})();

// ======================================================================
// Fig 15 — the three-valued world
// ======================================================================
(function fig15() {
  const W = 1100, H = 660;
  let b = "";
  // left: how a reading becomes UNKNOWN
  b += text(260, 70, "How a reading is produced — WorldState.read()", { size: 14, bold: true });
  const causes = [
    ["no probe registered", "UNKNOWN"], ["probe raised an exception", "UNKNOWN"], ["probe exceeded 2.0 s timeout", "UNKNOWN"],
    ["probe returned None / non-bool", "UNKNOWN"], ["probe returned True", "TRUE"], ["probe returned False", "FALSE"],
  ];
  causes.forEach(([c, v], i) => {
    const y = 100 + i * 44;
    b += box(40, y, 260, 34, { fill: C.greyFill, stroke: C.grey, r: 5, sw: 1.1 });
    b += text(170, y + 17, c, { size: 12 });
    const kind = v === "UNKNOWN" ? [C.amberFill, C.amber] : v === "TRUE" ? [C.greenFill, C.green] : [C.redFill, C.red];
    b += line([[300, y + 17], [372, y + 17]], { color: C.grey });
    b += box(374, y + 2, 110, 30, { fill: kind[0], stroke: kind[1], r: 15, sw: 1.3, title: v, titleFill: kind[1], size: 12.5 });
  });
  b += box(40, 372, 444, 64, { fill: C.blueFill, stroke: C.blue, title: "Cache (TTL 2.0 s, clamped 0–30 s)",
    sub: ["a cached UNKNOWN is never served:", "the next read probes the world again"] });
  // right: truth table
  const tx = 560;
  b += text(tx + 240, 70, "What each question answers", { size: 14, bold: true });
  const hdr = ["reading", "satisfies(p)", "refutes(p)", "unmet()"];
  const rows = [["TRUE", "yes", "no", "—"], ["FALSE", "no", "yes", "listed"], ["UNKNOWN", "no", "no", "listed"]];
  const cw = 120, rh = 40;
  hdr.forEach((h, i) => { b += box(tx + i * cw, 92, cw, rh, { fill: C.blue, stroke: C.blue, r: 0, title: h, titleFill: "#fff", size: 12.5 }); });
  rows.forEach((r, j) => r.forEach((v, i) => {
    const hl = j === 2 && (i === 1 || i === 2);
    b += box(tx + i * cw, 92 + (j + 1) * rh, cw, rh, { fill: hl ? C.amberFill : "#fff", stroke: C.rule, r: 0, sw: 1, title: v, size: 12.5, titleFill: i === 0 ? C.ink : C.ink });
  }));
  b += label(tx + 240, 270, "UNKNOWN neither satisfies nor refutes — the asymmetry is chosen per call site", { size: 11.5, italic: true });
  // call sites
  b += box(tx, 300, 230, 136, { fill: C.amberFill, stroke: C.amber, title: ["Precondition gates", "use refutes()"],
    sub: ["voice_command_router._clear_the_way", "capability_router._channel_unreachable", "capability_router._immediate_authority", "→ UNKNOWN proceeds (liveness)"], subSize: 10.5 });
  b += box(tx + 250, 300, 230, 136, { fill: C.greenFill, stroke: C.green, title: ["Post-remedy check", "uses satisfies(fresh)"],
    sub: ["voice_command_router after a remedy:", "the precondition must now be", "KNOWN TRUE, re-probed, no cache", "→ UNKNOWN fails (safety)"], subSize: 10.5 });
  // bottom lesson
  b += box(40, 470, 1020, 120, { fill: "#fff", stroke: C.rule, title: "The universal rule this implies (§95.4)",
    sub: ["Every check must declare which error it can afford. A safety check asks satisfies(): only KNOWN TRUE passes, so UNKNOWN blocks.",
      "A liveness check asks refutes(): only KNOWN FALSE blocks, so UNKNOWN proceeds. Trinity uses both, and the slogan",
      "\"unknown never passes a check\" is true of the first kind only. A physical system must make this choice explicitly for every gate."], subSize: 12 });
  b += text(W / 2, 626, "Source: backend/system_control/world_state.py — Truth (L74), read (L238), satisfies (L320), refutes (L330), unmet (L335).", { size: 11, fill: C.muted, italic: true });
  svg("fig15_three_valued_world.svg", W, H, "Figure 15 — Knowing: the three-valued world state", b);
})();

// ======================================================================
// Fig 16 — reserve, commit, fence
// ======================================================================
(function fig16() {
  const W = 1100, H = 700;
  let b = "";
  // state machine
  const S = (x, y, t, k, sub) => box(x, y, 170, 62, { fill: k[0], stroke: k[1], title: t, titleFill: k[1], sub, subSize: 10.5 });
  b += box(40, 90, 150, 50, { fill: C.greyFill, stroke: C.grey, title: "is_duplicate?", sub: "COMMITTED with same key", subSize: 10 });
  b += S(250, 84, "RESERVED", [C.blueFill, C.blue], "uuid4 commit_id, lease");
  b += S(560, 84, "COMMITTED", [C.greenFill, C.green], "terminal");
  b += S(560, 184, "ABORTED", [C.redFill, C.red], "terminal");
  b += S(560, 284, "EXPIRED", [C.amberFill, C.amber], "terminal");
  b += line([[190, 115], [250, 115]]); b += label(220, 103, "no");
  b += line([[115, 140], [115, 196]], { color: C.red }); b += label(122, 168, "yes", { anchor: "start", fill: C.red });
  b += box(40, 198, 150, 40, { fill: C.redFill, stroke: C.red, title: "skip", titleFill: C.red, sub: "already done", subSize: 10, size: 12 });
  b += line([[420, 108], [560, 108]], { color: C.green }); b += label(490, 96, "commit()", { fill: C.green });
  b += line([[420, 124], [470, 124], [470, 215], [560, 215]], { color: C.red }); b += label(478, 170, "abort(reason)", { anchor: "start", fill: C.red });
  b += line([[400, 146], [400, 315], [560, 315]], { color: C.amber }); b += label(408, 260, "expire_stale(): lease past", { anchor: "start", fill: C.amber });
  b += box(760, 84, 300, 262, { fill: "#fff", stroke: C.rule, title: "Pre-execution invariants", sub: [
    "check_pre_exec_invariants(), in order:", "", "1. the fencing token still matches", "2. monotonic now < expires_at", "3. no COMMITTED row has this idempotency key", "",
    "commit / abort run", "UPDATE … WHERE state = 'reserved'", "rowcount 0 → ValueError:", "every non-RESERVED state is terminal"], subSize: 11.5 });
  // side effect timeline
  b += text(W / 2, 390, "One action, end to end (email triage runner, the ledger's only caller)", { size: 14, bold: true });
  const steps = ["is_duplicate", "reserve", "pre-exec check", "side effect", "commit"];
  steps.forEach((s, i) => {
    const x = 70 + i * 200;
    const k = s === "side effect" ? [C.violetFill, C.violet] : [C.blueFill, C.blue];
    b += box(x, 412, 160, 46, { fill: k[0], stroke: k[1], title: s, titleFill: k[1], size: 13 });
    if (i) b += line([[x - 40, 435], [x, 435]]);
  });
  // crash window
  b += `<rect x="${70 + 3 * 200 + 80}" y="470" width="${200}" height="26" fill="${C.redFill}" stroke="${C.red}" stroke-dasharray="4 3" rx="4"/>`;
  b += text(70 + 3 * 200 + 180, 483, "crash window", { size: 11.5, fill: C.red, bold: true });
  b += box(70, 512, 960, 112, { fill: C.redFill, stroke: C.red, title: "What the ledger does not yet guarantee (§95.5)", titleFill: C.red, sub: [
    "A crash after the side effect and before commit leaves RESERVED → EXPIRED; is_duplicate looks only at COMMITTED, so the act can run again (at-least-once).",
    "expires_at_monotonic is persisted, but time.monotonic() restarts on reboot, so expiry of pre-reboot rows is unreliable.",
    "No UNIQUE constraint on idempotency_key: the guarantee lives in code, not in the schema. The only caller (email triage) is default-off."], subSize: 11.5 });
  b += text(W / 2, 660, "Source: backend/core/contracts/action_commit_ledger.py; backend/autonomy/email_triage/runner.py L730–805; governance/lock_manager.py (fencing).", { size: 11, fill: C.muted, italic: true });
  svg("fig16_reserve_commit_fence.svg", W, H, "Figure 16 — Acting once: reserve, commit, fence", b);
})();

// ======================================================================
// Fig 17 — strictest wins, with two exceptions
// ======================================================================
(function fig17() {
  const W = 1100, H = 640;
  let b = "";
  const y = 120;
  b += box(30, y, 170, 80, { title: "CLASSIFY", sub: ["RiskEngine.classify", "→ raw tier"] });
  b += box(250, y - 20, 220, 120, { fill: C.amberFill, stroke: C.amber, title: "Relaxers (can LOWER)", titleFill: C.amber,
    sub: ["trust_calibration.maybe_relax_tier", "default OFF (needs two flags)", "", "REVIEW clean-approve down-level", "default ON; never over a hard gate"], subSize: 10.5 });
  b += box(520, y - 40, 240, 160, { fill: C.greenFill, stroke: C.green, title: "Floors (can only RAISE)", titleFill: C.green,
    sub: ["JARVIS_MIN_RISK_TIER + session floor", "paranoia mode · quiet hours", "vision · confidence · boundary", "convergence · rehearsal · recursion", "cross-repo · trust narrowing", "→ max(candidates)"], subSize: 10.5 });
  b += box(810, y - 20, 150, 120, { fill: C.greenFill, stroke: C.green, title: "Ceiling", titleFill: C.green, sub: ["JARVIS_RISK_CEILING", "raises only"], subSize: 10.5 });
  b += box(990, y + 10, 90, 60, { title: "GATE", sub: "final tier" });
  b += line([[200, y + 40], [250, y + 40]]); b += line([[470, y + 40], [520, y + 40]]); b += line([[760, y + 40], [810, y + 40]]); b += line([[960, y + 40], [990, y + 40]]);
  // tier ladder
  b += text(W / 2, 300, "The ladder the floors compose over (risk_tier_floor._ORDER)", { size: 14, bold: true });
  const tiers = [["safe_auto", 0, C.green], ["notify_apply", 1, "#7a8f1e"], ["approval_required", 2, C.amber], ["critical_elevation", 3, "#c2410c"], ["blocked", 4, C.red]];
  tiers.forEach(([t, n, c], i) => {
    const x = 90 + i * 186;
    b += box(x, 324, 166, 50, { fill: "#fff", stroke: c, sw: 2, title: t, titleFill: c, sub: `order ${n}`, size: 13 });
    if (i) b += line([[x - 20, 349], [x, 349]], { color: C.grey });
  });
  b += label(W / 2, 392, "critical_elevation maps to APPROVAL_REQUIRED at the RiskTier boundary; RiskTier itself has five members incl. ORDER_2_GOVERNANCE", { size: 11 });
  // the rule + the two exceptions
  b += box(40, 420, 500, 160, { fill: C.greenFill, stroke: C.green, title: "The rule", titleFill: C.green, sub: [
    "apply_floor_to_name returns the tier unchanged when",
    "order[floor] ≤ order[tier]; otherwise it raises it.",
    "An exception inside the composer falls back to the env floor",
    "(fail-closed); a misconfiguration (a vision floor set weaker",
    "than allowed) raises RiskFloorConfigError instead."], subSize: 11.5 });
  b += box(560, 420, 500, 160, { fill: C.amberFill, stroke: C.amber, title: "Two honest exceptions", titleFill: C.amber, sub: [
    "1. Relaxers run before the floors, so a tier CLASSIFY set can end",
    "lower than it began; floors re-clamp only to what a floor demands.",
    "2. The main GATE call passes no signal_source or target_files,",
    "so the vision, boundary, rehearsal and recursion floors cannot",
    "fire on that path. Strictest-wins holds among the floors evaluated."], subSize: 11.5 });
  b += text(W / 2, 612, "Source: governance/risk_tier_floor.py — recommended_floor (L607), apply_floor_to_name (L705); phase_runners/gate_runner.py L186, L767–790.", { size: 11, fill: C.muted, italic: true });
  svg("fig18_strictest_wins.svg", W, H, "Figure 18 — Deciding: strictest wins, with two exceptions", b);
})();

// ======================================================================
// Fig 18 — brakes, latches and watchdogs
// ======================================================================
(function fig18() {
  const W = 1100, H = 700;
  let b = "";
  // degradation ladder (dead)
  b += text(280, 66, "Degradation ladder — governance/degradation.py", { size: 14, bold: true });
  const modes = [["FULL_AUTONOMY", 0], ["REDUCED_AUTONOMY", 1], ["READ_ONLY_PLANNING", 2], ["EMERGENCY_STOP", 3]];
  modes.forEach(([m, n], i) => {
    const y = 90 + i * 70;
    const k = n === 3 ? [C.redFill, C.red] : n === 2 ? [C.amberFill, C.amber] : [C.blueFill, C.blue];
    b += box(80, y, 240, 50, { fill: k[0], stroke: k[1], title: m, titleFill: k[1], sub: `mode ${n}`, size: 13 });
  });
  b += box(350, 90, 190, 120, { fill: "#fff", stroke: C.rule, title: "Triggers", sub: ["≥3 rollbacks in 3600 s → STOP", "pressure EMERGENCY → STOP", "pressure CRITICAL → READ_ONLY", "ELEVATED or GCP down → REDUCED"], subSize: 10.3 });
  b += line([[320, 325], [360, 325], [360, 375], [200, 375], [200, 350]], { color: C.red });
  b += label(368, 350, "sticky: evaluate() returns None", { anchor: "start", fill: C.red });
  b += text(80, 400, ["only exit: explicit_reset() → FULL_AUTONOMY", "(not enforced as human-only; held in memory, so a restart clears it)"], { size: 10.5, fill: C.red, anchor: "start" });
  b += box(350, 222, 190, 76, { fill: C.redFill, stroke: C.red, title: "Status: not driven", titleFill: C.red, sub: ["nothing calls evaluate()", "or record_rollback()", "→ mode stays FULL_AUTONOMY"], subSize: 10.5 });
  // live mechanisms
  b += text(820, 66, "What does stop the loop today", { size: 14, bold: true });
  const live = [
    ["Emergency alert levels", "five levels, GREEN to HOUSE_PARTY; blocks at ORANGE+ until confirm_resume()"],
    ["Per-target cooldown", "a failing target's cooldown doubles each failure — the runaway brake"],
    ["Circuit breaker", "scoped trips plus a global trip; stop repeating what keeps failing"],
    ["Loop deadman", "a stalled event loop is a failure: stacks + tombstone, suspend-skew aware"],
    ["External watchdog", "a separate process kills the organism on a stale heartbeat"],
    ["Human preemption", "OperationPreemptedError is a BaseException: except Exception cannot swallow it"],
  ];
  live.forEach(([t, s], i) => {
    const y = 88 + i * 62;
    b += box(590, y, 470, 52, { fill: C.greenFill, stroke: C.green, r: 6, sw: 1.2 });
    b += text(605, y + 16, t, { size: 12.5, bold: true, anchor: "start", fill: C.green });
    b += text(605, y + 36, s, { size: 10.6, anchor: "start", fill: C.ink });
  });
  // isolation invariant
  b += box(40, 470, 1020, 150, { fill: C.violetFill, stroke: C.violet, title: "The Watchdog Isolation Invariant (harness.py)", titleFill: C.violet, sub: [
    "The wall-clock cap and its hard-kill thread read only time.monotonic() / time.time() — never the op-ledger, a phase, or any liveness signal of the system they guard.",
    "An \"extend while VERIFY is running\" waiver was rejected: a wedged VERIFY would keep the waiver true forever and the watchdog would deadlock with the system.",
    "A watchdog that shares a resource — signal path, logging lock, or state-ledger — with what it guards is not a watchdog.",
    "This is the most portable rule in the system: it holds for a robot's e-stop exactly as for a soak runner."], subSize: 11.5 });
  b += text(W / 2, 656, "Sources: governance/degradation.py; emergency_protocols.py; autonomy/sentinel_cooldown.py; circuit_breaker.py; loop_deadman.py; external_watchdog.py; preemption.py.", { size: 11, fill: C.muted, italic: true });
  svg("fig19_brakes_and_watchdogs.svg", W, H, "Figure 19 — Stopping: brakes, latches and watchdogs", b);
})();

// ======================================================================
// Fig 19 — the learning loop as a sequence
// ======================================================================
(function fig19() {
  const W = 1100, H = 900;
  const lanes = [["JARVIS / O+V", 160, C.blue, C.blueFill], ["J-Prime (serving)", 550, C.violet, C.violetFill], ["Reactor (training)", 920, C.amber, C.amberFill]];
  let b = "";
  lanes.forEach(([n, x, c, f]) => {
    b += box(x - 110, 56, 220, 40, { fill: f, stroke: c, title: n, titleFill: c });
    b += `<line x1="${x}" y1="96" x2="${x}" y2="${H - 70}" stroke="${c}" stroke-width="1.2" stroke-dasharray="4 4"/>`;
  });
  const J = 160, P = 550, R = 920;
  const steps = [
    [J, J, "0–1  per-candidate rows; git-proven landed / surviving labels (hash-chained)"],
    [J, J, "2  LABELING: enough training yield? else REFUSED below_training_batch"],
    [J, R, "3  PREFLIGHT (output-schema contracts + O+V diff applier passed by env)"],
    [R, J, "   exit 2 = REFUSED (corpus, hardware, window, time budget)"],
    [J, P, "4  read the HF base from the served adapter header (/api/show)"],
    [J, P, "5  BASELINE: greedy smoke of the incumbent inside an evaluation scope"],
    [J, P, "6  LEASING: /v1/lease/acquire — drain, unload, nvidia-smi proves VRAM free"],
    [P, J, "   128-bit token; SERVING → DRAINING → RELEASED; requests now get 503"],
    [J, R, "7  TRAINING: GRPO with --time-budget-s; lease renewed every TTL/3"],
    [R, R, "   deadline guard: stop at a step boundary, still save the adapter"],
    [R, J, "8  adapter_model.safetensors (none → FAILED)"],
    [J, R, "9  CONVERTING: PEFT → GGUF"],
    [J, P, "10 PUBLISHING: sha256 + GGUF header checks; origin version kept"],
    [J, P, "11 RESTORING: /v1/lease/release; reload picks up the new adapter"],
    [J, P, "12 VERIFYING: same tasks, greedy; pass if accepted ≥ max(1, baseline − tol)"],
    [J, P, "13 on loss: /reject — weights deleted, previous version restored"],
    [J, J, "14 re-smoke the restored model: ROLLED_BACK only if back ≥ baseline"],
  ];
  steps.forEach(([a, z, s], i) => {
    const y = 128 + i * 42;
    const col = a === P ? C.violet : a === R ? C.amber : C.blue;
    if (a === z) {
      const dir = a === R ? -1 : 1;
      b += line([[a, y], [a + 40 * dir, y], [a + 40 * dir, y + 16], [a + 4 * dir, y + 16]], { color: col });
      b += text(a + 50 * dir, y + 4, s.trim(), { size: 11.2, anchor: dir > 0 ? "start" : "end" });
    } else {
      b += line([[a, y + 10], [z, y + 10]], { color: col, dash: a === J ? null : "5 3" });
      const mid = (a + z) / 2;
      b += `<rect x="${Math.min(a, z) + 8}" y="${y - 10}" width="${Math.abs(z - a) - 16}" height="16" fill="#fff" opacity="0.85"/>`;
      b += text(mid, y - 2, s, { size: 11.2 });
    }
  });
  b += box(40, H - 64, 1020, 52, { fill: C.greyFill, stroke: C.grey, title: "Fail-safe exits", size: 12, sub: [
    "If the cycle is cancelled, the lease is released; if JARVIS dies, J-Prime's expiry watch restores serving only when VRAM is actually free. \"Rollback on loss\" means losing step 12, not a training-loss signal."], subSize: 11.2 });
  svg("fig20_learning_loop.svg", W, H, "Figure 20 — Learning without loosening: one exclusive GPU cycle", b);
})();

// ======================================================================
// Fig 20 — writing so it survives
// ======================================================================
(function fig20() {
  const W = 1100, H = 470;
  let b = "";
  const steps = [
    ["mkstemp", "temp file in the", "destination directory"],
    ["write + flush", "", ""],
    ["fsync(temp)", "F_FULLFSYNC on Darwin,", "os.fsync elsewhere"],
    ["os.replace", "atomic rename; Windows", "retries sharing violations"],
    ["fsync(dir)", "makes the rename", "itself durable"],
  ];
  steps.forEach(([t, a, c], i) => {
    const x = 40 + i * 210;
    b += box(x, 80, 180, 92, { title: t, sub: [a, c].filter(Boolean) });
    if (i) b += line([[x - 30, 126], [x, 126]]);
  });
  const crash = [
    ["crash before replace", "old file intact; temp unlinked on any BaseException"],
    ["crash after replace, before dir fsync", "rename may be lost on power failure — hence step 5"],
    ["sync impossible", "raises (fail closed); never reports a write it did not make"],
  ];
  crash.forEach(([t, s], i) => {
    const y = 200 + i * 52;
    b += box(40, y, 1020, 42, { fill: i === 2 ? C.greenFill : C.amberFill, stroke: i === 2 ? C.green : C.amber, r: 6, sw: 1.1 });
    b += text(60, y + 21, t, { size: 12.5, bold: true, anchor: "start" });
    b += text(400, y + 21, s, { size: 12, anchor: "start" });
  });
  b += box(40, 368, 1020, 54, { fill: C.redFill, stroke: C.red, title: "Gaps", titleFill: C.red, sub: "about 20 governance modules still define their own _atomic_write (several skip the directory fsync); fsync_dir is a no-op on Windows" , subSize: 11.5 });
  b += text(W / 2, 448, "Source: backend/core/ouroboros/governance/durable_io.py — atomic_replace (L201), atomic_write_text (L283), is_space_exhaustion (L337).", { size: 11, fill: C.muted, italic: true });
  svg("fig17_durable_writes.svg", W, H, "Figure 17 — Writing so it survives a power cut", b);
})();
