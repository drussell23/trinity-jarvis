// Generates the §117 figures (fig236–fig239) as hand-built SVG.
// Usage: node n120_figures.js <figuresDir>
// Every label below is taken from trinity-exosuit at dd8353190d (cited in §117) or derived in §117's text.
"use strict";
const { C, text, box, line, label, pill, svg } = require("./figure_kit");

const merged = { fill: C.greenFill, stroke: C.green };
const design = { fill: C.greyFill, stroke: C.grey, dash: "3 3" };
const human = { fill: C.violetFill, stroke: C.violet };
function statusLegend(x, y) {
  return [
    pill(x, y, 190, 20, "merged (exosuit dd8353190d)", "live"),
    pill(x + 202, y, 110, 20, "design only", "info"),
  ].join("\n");
}

// The right-hand column of Fig 236: what works between runs, and the judge it may not edit.
function groundLab() {
  let b = "";
  const lab = [
    [130, ["O+V"], ["finds a failing run, proposes a fix", "outside protected_zones.yaml"]],
    [250, ["Reactor"], ["trains on recorded runs;", "must beat hand-tuned on held-out"]],
    [370, ["J-Prime"], ["local reasoning, offline", "on hold until the RTX 5090"]],
  ];
  lab.forEach(([y, t, s]) => { b += box(780, y, 300, 86, { ...design, title: t, sub: s, size: 14, subSize: 11, r: 8 }); });
  b += box(780, 490, 300, 86, { ...merged, title: ["Protected judge"], sub: ["limiter · envelope · spec", "parity · protocol (protected_zones.yaml)"], size: 14, subSize: 11, r: 8 });
  b += line([[930, 456], [930, 488]], { color: C.grey, noHead: true, dash: "3 3" });
  b += text(930, 600, "O+V may read the judge, never edit it", { size: 11, italic: true, fill: C.muted });
  return b;
}

// Horizontal grid lines and their labels for a chart whose y axis runs from y0 upwards.
function yGrid(values, x0, width, yOf, fmt) {
  return values.map((v) =>
    line([[x0, yOf(v)], [x0 + width, yOf(v)]], { color: "#e5e7eb", noHead: true, sw: 1 }) +
    label(x0 - 10, yOf(v), fmt(v), { anchor: "end" })).join("");
}

// ======================================================================
// Fig 236 — N-120: who decides what, and how fast
// ======================================================================
(function fig236() {
  const W = 1140, H = 700;
  let b = "";
  const col = (x, t) => text(x, 66, t, { size: 13, bold: true, fill: C.muted });
  b += col(250, "The loop (one tick every 10 ms)") + col(640, "Timescale") + col(930, "Ground lab (between runs)");
  const rows = [
    [96, human, ["The pilot or operator"], ["a spoken goal: \"hover at 10 metres\""], "seconds"],
    [176, design, ["JARVIS (brain)"], ["Claude / DoubleWord; reads goals back", "adapter not built (M2)"], "seconds"],
    [266, merged, ["Brain seam and intent gate"], ["server.py:183–186 · intents.py:21", "one brain · loopback · hover, waypoint, land, abort"], "per message"],
    [356, merged, ["Pilot"], ["sim3d/pilot.py: a goal becomes a thrust command"], "100 Hz"],
    [436, merged, ["C++ safety limiter"], ["safety_limiter.cpp:225", "brake_vertical → fit_envelope → limit_slew"], "100 Hz"],
    [526, merged, ["MuJoCo physics"], ["22 degrees of freedom, built from suit_spec.yaml"], "500 Hz"],
  ];
  rows.forEach(([y, st, t, s, ts]) => {
    b += box(70, y, 360, 66, { ...st, title: t, sub: s, size: 14, subSize: 11, r: 8 });
    b += text(640, y + 33, ts, { size: 13, bold: true, fill: C.blue });
  });
  for (let i = 0; i < rows.length - 1; i++) {
    const y0 = rows[i][0] + 66, y1 = rows[i + 1][0];
    b += line([[250, y0 + 2], [250, y1 - 2]], { color: C.grey });
  }
  b += line([[70, 559], [40, 559], [40, 389], [66, 389]], { color: C.blue, dash: "5 4" });
  b += label(30, 474, "state", { anchor: "end" });
  b += groundLab();
  b += text(W / 2, 640, "No language model sits inside the 10 ms loop. The pilot and the LLM reach the suit through the same seam.", { size: 12, fill: C.ink });
  b += statusLegend(370, 662);
  svg("fig236_n120_stack.svg", W, H, "Figure 236 — N-120: who decides what, and how fast", b);
})();

// ======================================================================
// Fig 237 — the metric passed, the look did not
// ======================================================================
(function fig237() {
  const W = 960, H = 520;
  let b = "";
  const x0 = 120, y0 = 420, hgt = 300, lo = 0.75, hi = 1.0;
  const yOf = (v) => y0 - ((v - lo) / (hi - lo)) * hgt;
  b += yGrid([0.75, 0.8, 0.85, 0.9, 0.95, 1.0], x0, 760, yOf, (v) => v.toFixed(2));
  b += label(46, 270, "IoU", { bold: true });
  const views = ["front", "back", "side"];
  const sets = [
    ["Block 4C helmet", [0.910, 0.913, 0.798], C.blueFill, C.blue],
    ["Block 4D traced helmet (rejected)", [0.952, 0.954, 0.924], C.redFill, C.red],
    ["4C restored, 4D collar kept", [0.909, 0.912, 0.791], C.greenFill, C.green],
  ];
  views.forEach((v, i) => {
    const gx = x0 + 40 + i * 250;
    sets.forEach(([_, vals, f, s], k) => {
      const x = gx + k * 58, y = yOf(vals[i]);
      b += box(x, y, 48, y0 - y, { fill: f, stroke: s, r: 2, sw: 1.3 });
      b += text(x + 24, y - 11, vals[i].toFixed(3), { size: 11, fill: s, bold: true });
    });
    b += text(gx + 82, y0 + 22, v, { size: 13, bold: true });
  });
  sets.forEach(([name, _, f, s], k) => {
    const lx = 150 + k * 260;
    b += box(lx, 62, 22, 16, { fill: f, stroke: s, r: 2, sw: 1.2 });
    b += text(lx + 30, 70, name, { size: 11.5, anchor: "start" });
  });
  b += text(W / 2, 470, "4D scored higher in every view and was merged (da91a81). The operator rejected it on sight (2026-12-22).", { size: 12 });
  b += text(W / 2, 492, "Helmet-region IoU. Sources: docs/trinity-exosuit-images/{15_block4c, 16_block4d_helmet at da91a81, 17_helmet_restored_4c}/scores.json; §117.9", { size: 10.5, italic: true, fill: C.muted });
  svg("fig237_metric_vs_review.svg", W, H, "Figure 237 — The metric passed and the look did not", b);
})();

// ======================================================================
// Fig 238 — why every pilot must be an intent source
// ======================================================================
(function fig238() {
  const W = 1040, H = 470;
  let b = "";
  const x0 = 110, y0 = 380, w = 820, h = 290, tmax = 400, amax = 70;
  const X = (t) => x0 + (t / tmax) * w, Y = (a) => y0 - (a / amax) * h;
  b += yGrid([0, 10, 20, 30, 40, 50, 60, 70], x0, w, Y, String);
  [0, 50, 100, 150, 200, 250, 300, 350, 400].forEach((t) => { b += label(X(t), y0 + 18, String(t)); });
  b += label(x0 + w / 2, y0 + 40, "time after a disturbance starts (ms)", { bold: true });
  b += label(52, 235, "rotation (°)", { bold: true });
  const deg = (t) => (3 * t / 1000) * 180 / Math.PI;
  b += line([[X(0), Y(0)], [X(400), Y(deg(400))]], { color: C.amber, noHead: true, sw: 2.6 });
  b += line([[X(0), Y(34.4)], [X(400), Y(34.4)]], { color: C.grey, noHead: true, dash: "4 4" });
  b += label(X(330), Y(34.4) - 12, "tilt limit 34.4°");
  b += line([[X(10), Y(0)], [X(10), Y(70)]], { color: C.green, noHead: true, sw: 2 });
  b += text(X(10) + 8, Y(62), ["limiter tick: 10 ms", "1.7° turned"], { size: 11.5, anchor: "start", fill: C.green, bold: true });
  b += line([[X(250), Y(0)], [X(250), Y(70)]], { color: C.violet, noHead: true, sw: 2, dash: "6 4" });
  b += text(X(250) + 8, Y(10), ["a person reacts: ~250 ms (assumed)", "43° turned"], { size: 11.5, anchor: "start", fill: C.violet, bold: true });
  b += text(X(60), Y(52), "tumbling at the envelope's 3 rad/s", { size: 11.5, anchor: "start", fill: C.amber });
  b += text(W / 2, 450, "Derived from config/safety_envelope.yaml (max_angular_rate_rad_s 3.0, max_tilt_rad 0.6); §117.6", { size: 10.5, italic: true, fill: C.muted });
  svg("fig238_who_can_fly.svg", W, H, "Figure 238 — Why every pilot must be an intent source", b);
})();

// ======================================================================
// Fig 239 — O+V's ground lab: a score it cannot reach
// ======================================================================
(function fig239() {
  const W = 1140, H = 560;
  let b = "";
  const steps = [
    [60, 120, design, ["1. A failing run"], ["replayed from config hashes and seed (D1)"]],
    [330, 120, design, ["2. O+V proposes a fix"], ["code outside protected paths only"]],
    [600, 120, design, ["3. Held-out scenarios"], ["hidden from O+V's workspace (D4)"]],
    [870, 120, merged, ["4. The judge scores"], ["limiter · envelope · parity", "unchanged, protected"]],
    [870, 330, human, ["5. The operator decides"], ["before and after, reproducible"]],
    [60, 330, design, ["Protected-path refusal (D2)"], ["O+V's tools refuse writes to", "protected_zones.yaml paths"]],
  ];
  steps.forEach(([x, y, st, t, s]) => { b += box(x, y, 220, 96, { ...st, title: t, sub: s, size: 13.5, subSize: 11, r: 8 }); });
  b += line([[280, 168], [326, 168]], { color: C.blue });
  b += line([[550, 168], [596, 168]], { color: C.blue });
  b += line([[820, 168], [866, 168]], { color: C.blue });
  b += line([[980, 216], [980, 326]], { color: C.blue });
  b += line([[870, 400], [440, 400], [440, 220]], { color: C.grey, dash: "5 4" });
  b += label(655, 388, "rejected: back to step 2");
  b += line([[280, 360], [480, 360], [480, 290], [840, 290], [840, 200], [868, 200]], { color: C.red, dash: "4 3" });
  b += label(660, 278, "keeps O+V's writes away from the judge", { fill: C.red });
  b += text(W / 2, 470, "The opposite of reward-writing loops such as Eureka, where the model writes the reward it is scored by.", { size: 12 });
  b += text(W / 2, 492, "Here the player never touches the judge (PRD principle 3). Sources: config/protected_zones.yaml; §117.10", { size: 10.5, italic: true, fill: C.muted });
  b += statusLegend(370, 520);
  svg("fig239_ground_lab.svg", W, H, "Figure 239 — O+V's ground lab: a score it cannot reach", b);
})();

// ======================================================================
// Figures 240–246: the limiter's mathematics. Constants are the envelope's and the spec's at
// trinity-exosuit dd8353190d; every formula is the one in native/src/safety_limiter.cpp.
// ======================================================================
const K = {
  m: 100, g: 9.80665, Tmax: 2000, slew: 4000, f: 0.8, tilt: 0.6, dt: 0.01, vTd: 0.5, vDesc: 10,
  boot: { max: 750, tau: 0.05 }, palm: { max: 350, tau: 0.04 },
};
K.W = K.m * K.g;
K.bFloor = K.f * (K.Tmax / K.m - K.g);

// Distance to slow from v to touchdown speed: one tick held, thrust slewed up to m(g + b), then braking.
function stopDistance(v) {
  const h = 1e-4, target = K.m * (K.g + K.bFloor);
  let T = K.W - K.slew * K.dt, x = 0, t = 0;
  while (v > K.vTd) {
    if (t >= K.dt) T = Math.min(target, T + K.slew * h);
    const a = K.g - T / K.m;
    x += v * h + 0.5 * a * h * h; v += a * h; t += h;
  }
  return x;
}

const poly = (pts, color, o = {}) => line(pts, { color, noHead: true, sw: o.sw || 2.4, dash: o.dash });
const raw = (s) => s;

// Axes, grid and tick labels for a plot whose data maps through X and Y.
function plotFrame(f) {
  let b = "";
  f.yt.forEach((v) => { b += line([[f.x0, f.Y(v)], [f.x0 + f.w, f.Y(v)]], { color: "#e5e7eb", noHead: true, sw: 1 }) + label(f.x0 - 10, f.Y(v), f.yf(v), { anchor: "end" }); });
  f.xt.forEach((v) => { b += label(f.X(v), f.y0 + 18, f.xf(v)); });
  b += line([[f.x0, f.y0], [f.x0 + f.w, f.y0]], { color: C.grey, noHead: true, sw: 1.2 });
  b += line([[f.x0, f.y0], [f.x0, f.y0 - f.h]], { color: C.grey, noHead: true, sw: 1.2 });
  b += label(f.x0 + f.w / 2, f.y0 + 42, f.xl, { bold: true });
  b += text(f.x0 - 76, f.y0 - f.h / 2, f.yl, { size: 11, bold: true, fill: C.muted });
  return b;
}

// ---------- Fig 240: one limiter tick ----------
(function fig240() {
  const W = 1140, H = 900;
  let b = "";
  const steps = [
    ["1  advance_clock", "dt = min(t_now − t_last, 250 ms); a clock that stands still or runs back gives dt = 0"],
    ["2  screen", "e-stop · invalid telemetry · non-finite command → STOPPED;  battery < 15 % · temperature > 85 °C → FAILSAFE_LATCHED"],
    ["3  accept", "latched → command rejected;  sequence ≤ last sequence → rejected as stale"],
    ["4  target", "brain silent > 250 ms or attitude out → FAILSAFE:  T = m [ g + k (v* − v) ],  v* = 2 m/s down, k = 1.5 /s"],
    ["5  horizon", "braking margin to the boundary the suit moves toward (reported, not enforced)"],
    ["6  brake_vertical", "T_up clamped to [ T_floor , max(T_ceil , T_floor) ]: the floor wins a conflict"],
    ["7  fit_envelope", "0 ≤ T_up ≤ 2000 N;   |T_side| ≤ min( T_up · tan 0.6 ,  √(2000² − T_up²) )"],
    ["8  limit_slew", "|T − T_prev| ≤ 4000 N/s × dt = 40 N per 10 ms tick"],
    ["9  finish", "verdict: PASSED · LIMITED · REJECTED · FAILSAFE · STOPPED, with every limit that acted"],
  ];
  steps.forEach(([t, s], i) => {
    const y = 64 + i * 88, st = i === 5 || i === 6 || i === 7 ? merged : { fill: "#ffffff", stroke: C.blue };
    b += box(60, y, 1020, 64, { ...st, r: 8 });
    b += text(80, y + 20, t, { size: 14, bold: true, anchor: "start", mono: true });
    b += text(80, y + 44, s, { size: 12, anchor: "start", fill: C.ink });
    if (i < steps.length - 1) b += line([[570, y + 66], [570, y + 86]], { color: C.grey });
  });
  b += text(W / 2, 870, "Green: the three steps that shape thrust, in the order of safety_limiter.cpp:225. Source: SafetyLimiter::evaluate, safety_limiter.cpp:211–227", { size: 10.5, italic: true, fill: C.muted });
  svg("fig240_limiter_tick.svg", W, H, "Figure 240 — One limiter tick, step by step", b);
})();

// ---------- Fig 241: the limiter's modes ----------
(function fig241() {
  const W = 1140, H = 640;
  let b = "";
  const S = {
    nom: [70, 250, merged, "NOMINAL", "flies the brain's thrust,", "shaped by steps 6–8"],
    fs: [640, 90, { fill: C.amberFill, stroke: C.amber }, "FAILSAFE", "T = m[g + k(v* − v)]", "descends at 2 m/s"],
    lat: [640, 290, { fill: C.amberFill, stroke: C.amber }, "FAILSAFE_LATCHED", "same thrust;", "brain's commands rejected"],
    stop: [640, 470, { fill: C.redFill, stroke: C.red }, "STOPPED", "motors off: T = 0", "no slew, no barrier"],
  };
  Object.values(S).forEach(([x, y, st, t, s1, s2]) => { b += box(x, y, 300, 90, { ...st, title: [t], sub: [s1, s2], size: 15, subSize: 11.5, r: 10 }); });
  b += line([[370, 262], [636, 122]], { color: C.amber }) + label(400, 150, "brain silent > 250 ms, or attitude out", { anchor: "start" });
  b += line([[640, 160], [374, 290]], { color: C.green }) + label(520, 258, "condition clears", { fill: C.green });
  b += line([[370, 305], [636, 335]], { color: C.amber }) + label(470, 348, "battery < 15 % · temp > 85 °C", { anchor: "start" });
  b += line([[790, 180], [790, 286]], { color: C.amber }) + label(800, 233, "battery · temp", { anchor: "start" });
  b += line([[300, 340], [636, 505]], { color: C.red }) + text(70, 420, ["e-stop · invalid telemetry ·", "non-finite command", "(from any mode)"], { size: 11, anchor: "start", fill: C.red });
  b += line([[940, 515], [1060, 515], [1060, 60], [220, 60], [220, 246]], { color: C.green, dash: "5 4" });
  b += line([[940, 335], [1060, 335]], { color: C.green, dash: "5 4", noHead: true });
  b += label(640, 76, "reset_estop: telemetry valid, battery and temperature nominal, no e-stop pending; follows the brain only after it speaks", { fill: C.green });
  b += text(W / 2, 610, "Source: safety_limiter.cpp:246–310 (screen, latch_stop, latch_failsafe, accept, target) and :507–517 (reset_estop)", { size: 10.5, italic: true, fill: C.muted });
  svg("fig241_limiter_modes.svg", W, H, "Figure 241 — The limiter's four modes", b);
})();

// ---------- Fig 242: the thrust cone ----------
(function fig242() {
  const W = 880, H = 640, ox = 140, oy = 560, s = 0.22;
  const P = (side, up) => [ox + side * s, oy - up * s];
  let b = "";
  const ti = K.Tmax * Math.sin(K.tilt), tu = K.Tmax * Math.cos(K.tilt);
  const arc = []; for (let a = 0; a <= K.tilt + 1e-9; a += K.tilt / 30) arc.push(P(K.Tmax * Math.sin(a), K.Tmax * Math.cos(a)));
  b += raw(`<path d="M${ox},${oy} L${P(ti, tu).join(",")} ${arc.reverse().map((p) => "L" + p.join(",")).join(" ")} Z" fill="${C.greenFill}" stroke="none"/>`);
  b += poly([P(0, 0), P(ti, tu)], C.green) + poly(arc, C.green);
  const full = []; for (let a = 0; a <= Math.PI / 2; a += 0.05) full.push(P(K.Tmax * Math.sin(a), K.Tmax * Math.cos(a)));
  b += poly(full, C.grey, { dash: "4 4", sw: 1.2 });
  b += line([P(0, 0), P(0, 2200)], { color: C.ink, sw: 1.2 }) + line([P(0, 0), P(2150, 0)], { color: C.ink, sw: 1.2 });
  b += label(P(0, 2200)[0] + 10, P(0, 2200)[1] + 6, "T_up (N)", { anchor: "start", bold: true }) + label(P(2150, 0)[0], oy + 20, "|T_side| (N)", { bold: true });
  const side = K.W * Math.tan(K.tilt);
  b += poly([P(0, K.W), P(side, K.W)], C.blue, { sw: 2 }) + label(P(side, K.W)[0] + 8, P(side, K.W)[1], `at hover (980.7 N up): |T_side| ≤ ${side.toFixed(1)} N → ${(side / K.m).toFixed(2)} m/s² sideways`, { anchor: "start", fill: C.blue });
  b += label(P(ti, tu)[0] + 10, P(ti, tu)[1] - 4, `tilt limit: |T_side| = T_up · tan 0.6  (meets |T| = 2000 N at T_up = ${tu.toFixed(0)} N)`, { anchor: "start", fill: C.green });
  b += label(P(0, K.Tmax)[0] + 12, P(0, K.Tmax)[1] - 12, "|T| ≤ 2000 N", { anchor: "start", fill: C.green });
  b += text(W / 2, 610, "Admissible thrust (green). fit_envelope keeps the vertical part and shrinks the side part to fit. Source: safety_limiter.cpp:456–475", { size: 10.5, italic: true, fill: C.muted });
  svg("fig242_thrust_cone.svg", W, H, "Figure 242 — The thrust the limiter allows", b);
})();

// ---------- Fig 243: braking height against descent speed ----------
(function fig243() {
  const W = 1040, H = 560;
  const f = { x0: 120, y0: 460, w: 820, h: 380, X: (v) => 120 + (v / 20) * 820, Y: (x) => 460 - (x / 32) * 380,
    xt: [0, 2, 4, 6, 8, 10, 12, 14, 16, 18, 20], yt: [0, 4, 8, 12, 16, 20, 24, 28, 32], xf: String, yf: String,
    xl: "descent speed v (m/s)", yl: ["height", "needed (m)"] };
  let b = plotFrame(f);
  const vs = []; for (let v = 0.5; v <= 20.001; v += 0.25) vs.push(v);
  b += poly(vs.map((v) => [f.X(v), f.Y((v * v - K.vTd ** 2) / (2 * K.bFloor))]), C.blue);
  b += poly(vs.map((v) => [f.X(v), f.Y(stopDistance(v))]), C.red);
  b += poly([[f.X(10), f.Y(0)], [f.X(10), f.Y(32)]], C.grey, { dash: "4 4", sw: 1.2 });
  b += label(f.X(10) + 6, f.Y(30), "envelope: max descent 10 m/s", { anchor: "start" });
  const i10 = (100 - 0.25) / (2 * K.bFloor), l10 = stopDistance(10);
  b += label(f.X(10) + 8, f.Y(i10) + 12, `${i10.toFixed(2)} m`, { anchor: "start", fill: C.blue, bold: true });
  b += label(f.X(10) - 8, f.Y(l10) - 12, `${l10.toFixed(2)} m`, { anchor: "end", fill: C.red, bold: true });
  b += text(170, 110, `ideal: h = (v² − 0.5²) / 2b,  b = 0.8 (T_max/m − g) = ${K.bFloor.toFixed(2)} m/s²`, { size: 12, anchor: "start", fill: C.blue });
  b += text(170, 132, "with one tick held and thrust slewed up at 4,000 N/s (simplified reach())", { size: 12, anchor: "start", fill: C.red });
  b += text(W / 2, 530, "Computed from the envelope by paper_assets/n120_figures.js; reach() in safety_limiter.cpp:106–139 also sheds back to hover", { size: 10.5, italic: true, fill: C.muted });
  svg("fig243_braking_height.svg", W, H, "Figure 243 — How high the suit must start braking", b);
})();

// ---------- Fig 244: hover forces ----------
(function fig244() {
  const W = 1000, H = 720, cx = 500;
  let b = "";
  const body = { fill: C.greyFill, stroke: C.grey, r: 10, sw: 1.4 };
  b += box(cx - 28, 80, 56, 60, body) + box(cx - 70, 145, 140, 190, body);
  b += box(cx - 250, 165, 180, 34, body) + box(cx + 70, 165, 180, 34, body);
  b += box(cx - 62, 340, 50, 200, body) + box(cx + 12, 340, 50, 200, body);
  b += box(cx - 72, 540, 70, 26, { ...body, fill: C.blueFill }) + box(cx + 2, 540, 70, 26, { ...body, fill: C.blueFill });
  b += box(cx - 270, 199, 44, 16, { ...body, fill: C.blueFill }) + box(cx + 226, 199, 44, 16, { ...body, fill: C.blueFill });
  const up = (x, tip, n, lab) => line([[x, tip + n * 0.28], [x, tip + 4]], { color: C.blue, sw: 3 }) + label(x, tip + n * 0.28 + 16, lab, { fill: C.blue, bold: true });
  b += up(cx - 248, 216, 156.0, "palm 156.0 N") + up(cx + 248, 216, 156.0, "palm 156.0 N");
  b += up(cx - 50, 568, 334.3, "boot 334.3 N") + up(cx + 50, 568, 334.3, "boot 334.3 N");
  b += line([[cx + 120, 230], [cx + 120, 230 + 980.7 * 0.14]], { color: C.red, sw: 3 }) + label(cx + 130, 300, "weight 980.7 N", { anchor: "start", fill: C.red, bold: true });
  b += text(150, 470, ["each thruster at 44.6 % of its maximum:", "980.7 / 2,200 = 0.446", "2 × 334.3 + 2 × 156.0 = 980.7 N"], { size: 12.5, anchor: "start" });
  b += text(W / 2, 700, "Schematic, not to scale; thruster exits drawn below the boots and palms. Source: config/suit_spec.yaml:8, :61–67", { size: 10.5, italic: true, fill: C.muted });
  svg("fig244_hover_forces.svg", W, H, "Figure 244 — Hover: four thrusters against the weight", b);
})();

// ---------- Fig 245: slew and lag ----------
(function fig245() {
  const W = 1040, H = 540;
  const f = { x0: 120, y0: 440, w: 820, h: 340, X: (t) => 120 + (t / 0.5) * 820, Y: (n) => 440 - (n / 1100) * 340,
    xt: [0, 0.1, 0.2, 0.3, 0.4, 0.5], yt: [0, 200, 400, 600, 800, 1000], xf: (v) => v.toFixed(1), yf: String,
    xl: "time after the command (s)", yl: ["total", "thrust (N)"] };
  let b = plotFrame(f);
  const stair = [], lag = []; let out = 0, act = 0;
  for (let i = 0; i <= 50; i++) {
    stair.push([f.X(i * K.dt), f.Y(out)]); out = Math.min(K.W, out + K.slew * K.dt); stair.push([f.X(i * K.dt), f.Y(out)]);
    for (let j = 0; i < 50 && j < 100; j++) { act += (out - act) * (1e-4 / K.boot.tau); lag.push([f.X(i * K.dt + j * 1e-4), f.Y(act)]); }
  }
  b += poly([[f.X(0), f.Y(K.W)], [f.X(0.5), f.Y(K.W)]], C.grey, { dash: "4 4", sw: 1.2 }) + label(f.X(0.5) - 4, f.Y(K.W) - 12, "hover 980.7 N", { anchor: "end" });
  b += poly(stair, C.green, { sw: 2 }) + poly(lag, C.amber, { sw: 2.4 });
  b += text(560, 300, ["limiter output: +40 N per tick, hover after 0.245 s", "thrust felt: lag τ = 0.05 s (boot), 18 % of the gap per tick"], { size: 12, anchor: "start" });
  b += box(540, 282, 12, 4, { fill: C.green, stroke: C.green, r: 0 }) + box(540, 297, 12, 4, { fill: C.amber, stroke: C.amber, r: 0 });
  b += text(W / 2, 512, "From zero to hover. Slew 4,000 N/s (safety_envelope.yaml); time constants suit_spec.yaml:64, :67", { size: 10.5, italic: true, fill: C.muted });
  svg("fig245_slew_and_lag.svg", W, H, "Figure 245 — What the limiter sends and what the thrusters give", b);
})();

// ---------- Fig 246: the rule of three ----------
(function fig246() {
  const W = 1040, H = 540, L = Math.log10;
  const f = { x0: 120, y0: 440, w: 820, h: 340, X: (n) => 120 + ((L(n) - 1) / 5) * 820, Y: (p) => 440 - ((L(p) + 6) / 6) * 340,
    xt: [10, 100, 1e3, 1e4, 1e5, 1e6], yt: [1e-6, 1e-5, 1e-4, 1e-3, 1e-2, 1e-1, 1], xf: (v) => v.toLocaleString("en-US"), yf: (v) => "10" + String(Math.round(L(v))).replace("-", "⁻").replace(/\d/g, (d) => "⁰¹²³⁴⁵⁶⁷⁸⁹"[d]),
    xl: "failure-free independent trials n (log scale)", yl: ["95 % upper", "bound on p"] };
  let b = plotFrame(f);
  const pts = []; for (let e = 1; e <= 6.001; e += 0.05) { const n = 10 ** e; pts.push([f.X(n), f.Y(1 - 0.05 ** (1 / n))]); }
  b += poly(pts, C.blue);
  [[648, "648 grid landings: 0.46 % if they were random"], [2994, "2,994 random: below 1 in 1,000"], [299572, "299,572 random: below 1 in 100,000"]].forEach(([n, t], i) => {
    const p = 1 - 0.05 ** (1 / n), end = i === 2;
    b += raw(`<circle cx="${f.X(n)}" cy="${f.Y(p)}" r="5" fill="${i ? C.green : C.red}"/>`) + label(f.X(n) + (end ? -10 : 10), f.Y(p) + (end ? 22 : -14), t, { anchor: end ? "end" : "start", fill: i ? C.green : C.red, bold: true });
  });
  b += text(600, 110, "p_max = 1 − 0.05^(1/n) ≈ 3 / n", { size: 13, anchor: "start", fill: C.blue, bold: true });
  b += text(W / 2, 512, "Hanley and Lippman-Hand (1983). The bound needs independent random trials; the 648 landings are a grid (§117.11)", { size: 10.5, italic: true, fill: C.muted });
  svg("fig246_rule_of_three.svg", W, H, "Figure 246 — How many clean runs a failure-rate bound needs", b);
})();
