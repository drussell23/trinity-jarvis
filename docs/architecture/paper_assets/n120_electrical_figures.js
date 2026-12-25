// Generates the §121 figures (fig247–fig252) as hand-built SVG.
// Usage: node n120_electrical_figures.js <figuresDir>
// Every plotted value is read from n120_electrical_snapshot.json, which n120_electrical_export.py writes from
// trinity-exosuit's backend/electrical at the commit it names (Appendix F gives the command). Nothing is typed in.
"use strict";
const fs = require("fs");
const path = require("path");
const { C, text, box, line, label, pill, svg } = require("./figure_kit");

const S = JSON.parse(fs.readFileSync(path.join(__dirname, "n120_electrical_snapshot.json"), "utf8"));
const at = `trinity-exosuit ${S.commit}`;
const CABLE = { power: C.amber, data: C.blue, estop: C.red, holdup: C.violet };
const KIND = {
  pack: [C.amberFill, C.amber], power: [C.amberFill, C.amber], safety: [C.greenFill, C.green],
  compute: [C.blueFill, C.blue], sensor: [C.greyFill, C.grey], radio: [C.violetFill, C.violet],
  estop: [C.redFill, C.red], node: ["#fde9d9", "#c2410c"],
};
const fmt = (v, d = 1) => Number(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
const part = (n) => S.parts.find((p) => p.name === n);
const circuit = (n) => S.circuits.find((c) => c.cable === n);
const bus = (n) => S.buses.find((b) => b.name === n);
const kindBox = (x, y, w, h, kind, title, sub, o = {}) =>
  box(x, y, w, h, { fill: KIND[kind][0], stroke: KIND[kind][1], title, sub, size: o.size || 13, subSize: o.subSize || 10.5, r: 7 });
const foot = (W, y, s) => text(W / 2, y, s, { size: 10.5, italic: true, fill: C.muted });
const proposed = (x, y) => pill(x, y, 270, 20, `PROPOSED · computed at ${at}`, "info");

function wireKey(x, y) {
  return Object.entries(CABLE).map(([k, c], i) =>
    line([[x + i * 150, y], [x + i * 150 + 34, y]], { color: c, noHead: true, sw: 3 }) +
    label(x + i * 150 + 42, y, k === "holdup" ? "backup (hold-up)" : k, { anchor: "start", fill: c, bold: true })).join("");
}

// ======================================================================
// Fig 247 — the three layers and the one path from goal to thrust
// ======================================================================
function fig247Boxes() {
  const m = S.packs.main_pack, b = S.packs.backup_pack;
  return [
    kindBox(40, 90, 210, 64, "pack", ["Main pack 6S2P"], [`${fmt(m.nominal_v)} V · ${fmt(m.energy_wh)} Wh · ${fmt(m.max_current_a, 0)} A`]),
    kindBox(40, 420, 210, 64, "pack", ["Backup pack 2S1P"], [`${fmt(b.nominal_v)} V · ${fmt(b.energy_wh)} Wh`]),
    kindBox(330, 90, 210, 64, "power", ["PDU"], ["contactor · fuses · r12, r5"]),
    kindBox(330, 420, 210, 64, "safety", ["Safety rail 5 V"], ["ideal-diode OR: main or backup"]),
    kindBox(330, 250, 210, 64, "compute", ["Brain"], ["flight computer · Trinity on board"]),
    kindBox(620, 250, 210, 64, "safety", ["Limiter"], ["safety computer · IMU A and B (SPI)"]),
    kindBox(910, 160, 210, 64, "node", ["Boot nodes ×2"], ["pump · valve · igniter · servos"]),
    kindBox(910, 340, 210, 64, "node", ["Palm nodes ×2"], ["pump · valve · igniter · servos"]),
    kindBox(620, 520, 210, 56, "estop", ["E-stop loop"], ["chest · left wrist · right wrist"]),
    kindBox(910, 520, 210, 56, "estop", ["Fuel-valve relay"], ["held only while the loop is closed"]),
  ].join("\n");
}
function fig247Wires() {
  const P = CABLE.power, D = CABLE.data, E = CABLE.estop, H = CABLE.holdup;
  return [
    line([[250, 122], [328, 122]], { color: P, sw: 3 }), line([[250, 466], [328, 466]], { color: H, sw: 2.5 }),
    line([[410, 154], [410, 248]], { color: P }), line([[510, 154], [510, 200], [725, 200], [725, 248]], { color: P }),
    line([[540, 122], [1150, 122], [1150, 372], [1122, 372]], { color: P }), line([[1015, 122], [1015, 158]], { color: P }),
    line([[330, 140], [312, 140], [312, 436], [328, 436]], { color: P, dash: "5 4" }), line([[540, 452], [700, 452], [700, 316]], { color: H, sw: 2.5 }),
    line([[540, 282], [618, 282]], { color: D, both: true, sw: 2.4 }), line([[830, 270], [908, 200]], { color: D, both: true, sw: 2.4 }),
    line([[830, 296], [908, 366]], { color: D, both: true, sw: 2.4 }), line([[830, 548], [908, 548]], { color: E, sw: 2.4 }),
    line([[365, 154], [365, 190], [290, 190], [290, 600], [725, 600], [725, 578]], { color: E, noHead: true, sw: 2 }), line([[1015, 518], [1015, 406]], { color: E, sw: 2, dash: "5 4" }),
  ].join("\n");
}
(function fig247() {
  const W = 1180, H = 690;
  let b = fig247Boxes() + fig247Wires();
  b += label(579, 268, "can_brain", { fill: C.blue, bold: true }) + label(842, 214, "can_legs", { fill: C.blue, bold: true, anchor: "end" });
  b += label(842, 356, "can_arms", { fill: C.blue, bold: true, anchor: "end" }) + label(545, 612, "r12 feeds the loop", { anchor: "start" }) + label(318, 380, "r5", { anchor: "start", fill: C.amber });
  b += label(1022, 466, "valves open only while held", { anchor: "start", fill: C.red });
  b += text(725, 368, ["no bus joins the brain", "to a thruster node"], { size: 12, bold: true, fill: C.green });
  b += wireKey(120, 646) + proposed(860, 636);
  b += foot(W, 674, "Thrust is commanded only by the limiter; the brain's one bus ends there. Pressing any e-stop, or a broken loop wire, drops the valve relay.");
  svg("fig247_n120_electrical_architecture.svg", W, H, "Figure 247 — N-120's electrical system: power, data and the e-stop", b);
})();

// ======================================================================
// Fig 248 — where every part sits, and how the harness runs on the body
// ======================================================================
const SCALE = 300, GROUND = 650;
function viewOf(name, cx) {
  const back = name === "back";
  return { cx, X: (p) => cx + (back ? -p[0] : p[2]) * SCALE, Y: (p) => GROUND - p[1] * SCALE, w: (s) => (back ? s[0] : s[2]) * SCALE };
}
function body(v) {
  return S.segments.map((g) => {
    const d = `M${v.X(g.head).toFixed(1)},${v.Y(g.head).toFixed(1)} L${v.X(g.tail).toFixed(1)},${v.Y(g.tail).toFixed(1)}`;
    return `<path d="${d}" stroke="#d7dbe2" stroke-opacity="0.85" stroke-width="${(2 * g.r * SCALE).toFixed(1)}" stroke-linecap="round" fill="none"/>`;
  }).join("\n");
}
function harness(v) {
  const runs = S.cables.map((c) => line(c.points.map((p) => [Number(v.X(p).toFixed(1)), Number(v.Y(p).toFixed(1))]), { color: CABLE[c.class], noHead: true, sw: 2.2 }));
  const boxes = S.parts.map((p) => {
    const w = v.w(p.size_m), h = p.size_m[1] * SCALE, k = KIND[p.kind];
    return `<rect x="${(v.X(p.at) - w / 2).toFixed(1)}" y="${(v.Y(p.at) - h / 2).toFixed(1)}" width="${w.toFixed(1)}" height="${h.toFixed(1)}" fill="${k[0]}" stroke="${k[1]}" stroke-width="1.4"/>`;
  });
  return runs.join("\n") + "\n" + boxes.join("\n");
}
function callouts(v, xText) {
  const named = S.parts.filter((p) => !p.name.endsWith("_r")).sort((a, b) => b.at[1] - a.at[1]);
  let y = v.Y(named[0].at) - 26, out = "";
  named.forEach((p) => {
    y = Math.max(y + 24, v.Y(p.at));
    out += line([[v.X(p.at), v.Y(p.at)], [xText + 6, y]], { color: C.grey, noHead: true, sw: 0.8 });
    out += label(xText, y, p.name, { anchor: "end", fill: KIND[p.kind][1], bold: true });
  });
  return out;
}
(function fig248() {
  const W = 1180, H = 760, back = viewOf("back", 470), side = viewOf("side", 930);
  let b = body(back) + harness(back) + callouts(back, 200) + body(side) + harness(side);
  b += text(470, 80, "Back view: the suit's left on the left", { size: 13, bold: true, fill: C.muted });
  b += text(930, 80, "Side view: front to the right", { size: 13, bold: true, fill: C.muted });
  b += wireKey(220, 690) + proposed(860, 680);
  const arm = S.cables.find((c) => c.name === "arm_l"), leg = S.cables.find((c) => c.name === "leg_l");
  b += foot(W, 724, `Rest pose. Cables run through shell clips and through the joints, 9 cm (legs) and 6.5 cm (arms) off the axis, with service loops: arm ${fmt(arm.length_m, 2)} m, leg ${fmt(leg.length_m, 2)} m.`);
  b += foot(W, 744, `Every part stands ≥ ${fmt(S.part_clearance_min_m * 1000, 1)} mm off its body capsule and every run ≥ ${fmt(S.route_clearance_min_m * 1000, 1)} mm outside one; the checks refuse less (${S.rules.min_clearance_m * 1000} mm, −${S.rules.route_tolerance_m * 1000} mm).`);
  svg("fig248_n120_electrical_layout.svg", W, H, "Figure 248 — Where N-120's electrical parts go, and how the harness runs", b);
})();

// ======================================================================
// Fig 249 — one-line power diagram
// ======================================================================
const BRANCHES = ["arm_l", "arm_r", "leg_l", "leg_r", "brain_feed", "radio_link", "limiter_bus", "imu_a_link", "imu_b_link"];
function branchRow(c, y) {
  const amps = c.peak_a < 1 ? fmt(c.peak_a, 2) : fmt(c.peak_a, 1);
  const tight = c.drop_fraction > 0.02 || c.fuse_a >= c.ampacity_a;
  return line([[470, y], [480, y]], { color: CABLE.power, noHead: true, sw: 3 }) +
    `<rect x="480" y="${y - 8}" width="30" height="16" rx="8" fill="#fff" stroke="${C.amber}" stroke-width="1.6"/>` +
    label(495, y, `${fmt(c.fuse_a, c.fuse_a % 1 ? 1 : 0)} A`, { size: 9.5, bold: true, fill: C.amber }) +
    line([[510, y], [860, y]], { color: CABLE.power, sw: 2 }) +
    label(520, y - 11, `${c.awg.replace("_", " ").toUpperCase()} · ${fmt(c.length_m, 2)} m · ${amps} A peak · ${fmt(c.drop_fraction * 100, 2)} % drop · ampacity ${fmt(c.ampacity_a, 1)} A`, { anchor: "start", size: 10, fill: tight ? C.red : C.muted, bold: tight }) +
    kindBox(862, y - 17, 190, 34, part(c.feeds).kind, [c.feeds], null, { size: 12 });
}
(function fig249() {
  const W = 1180, H = 640, feed = circuit("pack_feed"), hold = circuit("backup_feed"), m = S.packs.main_pack;
  let b = kindBox(40, 250, 190, 70, "pack", ["Main pack"], [`${fmt(m.nominal_v)} V nominal, ${fmt(m.min_v)} V empty`, `${fmt(m.energy_wh)} Wh · ${fmt(m.max_current_a, 0)} A`]);
  b += line([[230, 285], [300, 285]], { color: CABLE.power, sw: 4 });
  b += label(265, 232, ["2 pairs of", feed.awg.replace("_", " ").toUpperCase()], { size: 10 }) + label(265, 308, `${fmt(feed.peak_a, 1)} A peak`, { size: 10, bold: true });
  b += kindBox(300, 235, 150, 100, "power", ["PDU"], ["contactor", `${fmt(feed.fuse_a, 0)} A main fuse`, `ampacity ${fmt(feed.ampacity_a, 0)} A`]);
  b += line([[450, 285], [470, 285]], { color: CABLE.power, noHead: true, sw: 4 });
  b += line([[470, 90], [470, 90 + 56 * (BRANCHES.length - 1)]], { color: CABLE.power, noHead: true, sw: 4 });
  BRANCHES.forEach((n, i) => { b += branchRow(circuit(n), 90 + 56 * i); });
  b += kindBox(40, 470, 190, 60, "pack", ["Backup pack"], [`${fmt(S.packs.backup_pack.nominal_v)} V · ${fmt(S.packs.backup_pack.energy_wh)} Wh`]);
  b += line([[230, 500], [300, 500]], { color: CABLE.holdup, sw: 2.5 }) + label(265, 482, `${fmt(hold.fuse_a, 0)} A`, { size: 10 });
  b += kindBox(300, 466, 150, 68, "safety", ["Safety rail"], ["ideal-diode OR", "limiter and IMUs"]);
  b += label(40, 572, `Red: within 1 % of the 3 % drop limit, or a fuse equal to its wire's ampacity. Rule: fuse ≥ ${S.rules.fuse_over_peak} × peak and ≤ ampacity; drop ≤ ${S.rules.max_voltage_drop_fraction * 100} % at ${fmt(m.min_v)} V.`, { anchor: "start", size: 10.5 });
  b += proposed(860, 586);
  b += foot(W, 620, "Peak currents assume every load at its peak at once and the pack at its lowest voltage; the drop is out and back over the cable's routed length, service loops included.");
  svg("fig249_n120_one_line_power.svg", W, H, "Figure 249 — N-120's one-line power diagram", b);
})();

// ======================================================================
// Fig 250 — data buses and the e-stop loop
// ======================================================================
const NODE_AT = {
  radio: [90, 110], brain: [90, 230], bms: [90, 350], limiter: [440, 230], imu_a: [300, 100], imu_b: [560, 100],
  node_boot_l: [790, 130], node_boot_r: [1010, 130], node_palm_l: [790, 330], node_palm_r: [1010, 330],
};
function busLinks() {
  let b = "";
  const named = new Set();
  S.buses.forEach((bs) => bs.members.slice(1).forEach((m, i) => {
    const a = NODE_AT[bs.members[i]], z = NODE_AT[m];
    b += line([[a[0] + 70, a[1] + 20], [z[0] + 70, z[1] + 20]], { color: C.blue, noHead: true, sw: 2.4 });
    if (named.has(bs.name)) return;
    named.add(bs.name);
    const spi = bs.name.startsWith("spi"), mx = spi ? z[0] + 70 : (a[0] + z[0]) / 2 + 70, my = spi ? z[1] - 14 : (a[1] + z[1]) / 2 + 8;
    b += label(mx, my, `${bs.name} · ${fmt(bs.bps / 1e6, 0)} Mbit/s · ${fmt(bs.length_m, 2)} m (max ${fmt(bs.max_m, 1)})`, { size: 9.5, bold: true, fill: C.blue });
  }));
  return b;
}
function estopRow(y) {
  const e = S.estop, xs = e.members.map((_, i) => 60 + i * 220);
  let b = "";
  e.members.forEach((n, i) => { b += kindBox(xs[i], y, 170, 40, part(n).kind, [n], null, { size: 12 }); });
  xs.forEach((x, i) => { b += line([[x + 170, y + 20], [i + 1 < xs.length ? xs[i + 1] : 940, y + 20]], { color: C.red, sw: 2.2 }); });
  b += kindBox(940, y - 6, 190, 52, "estop", ["Valve relay coil"], [`${fmt(e.coil_a, 2)} A · sees ${fmt(e.coil_v, 2)} V of ${fmt(e.rail_v, 0)}`]);
  b += line([[1035, y + 46], [1035, y + 76], [145, y + 76], [145, y + 40]], { color: C.red, sw: 2 });
  b += label(590, y + 90, `normally closed series loop · ${fmt(e.length_m, 2)} m of ${e.awg.replace("_", " ").toUpperCase()} · relay holds at ≥ ${S.rules.coil_pickup_fraction * 100} % of the rail · no computer in the loop; the limiter only senses it`, { size: 10.5 });
  return b;
}
(function fig250() {
  const W = 1180, H = 700;
  let b = busLinks();
  Object.entries(NODE_AT).forEach(([n, [x, y]]) => { b += kindBox(x, y, 140, 40, part(n).kind, [n], null, { size: 12 }); });
  b += box(740, 410, 400, 50, { fill: C.greenFill, stroke: C.green, title: ["Removing the limiter leaves the brain able to reach:"], sub: [`${["brain", "radio", "bms"].join(", ")}; thruster nodes reached: ${S.brain_reaches_thrust.length ? S.brain_reaches_thrust.join(", ") : "none"}`], size: 12, subSize: 11 });
  b += text(590, 492, "The e-stop", { size: 14, bold: true, fill: C.red });
  b += estopRow(520) + proposed(860, 640);
  b += foot(W, 680, "Bus lengths are the wired chain through each bus's members, routed over the cables that carry it (Dijkstra). A CAN chain has 120 Ω at both ends.");
  svg("fig250_n120_data_and_estop.svg", W, H, "Figure 250 — N-120's data buses and e-stop loop", b);
})();

// ======================================================================
// Fig 251 — the power budget
// ======================================================================
(function fig251() {
  const W = 1180, H = 600, rows = Object.entries(S.budget).filter(([k, v]) => k !== "total" && v.peak_w > 0);
  const x0 = 220, wMax = 820, max = Math.max(...rows.map(([, v]) => v.peak_w)), X = (w) => (w / max) * wMax;
  let b = "";
  rows.forEach(([k, v], i) => {
    const y = 70 + i * 40;
    b += label(x0 - 10, y + 12, k, { anchor: "end", fill: KIND[part(k).kind][1], bold: true });
    b += box(x0, y, X(v.peak_w), 24, { fill: C.amberFill, stroke: C.amber, r: 2, sw: 1 }) + box(x0, y + 6, X(v.nominal_w), 12, { fill: C.amber, stroke: C.amber, r: 1, sw: 1 });
    b += label(x0 + X(v.peak_w) + 8, y + 12, `${fmt(v.nominal_w, 1)} / ${fmt(v.peak_w, 1)} W`, { anchor: "start", size: 10.5 });
  });
  const t = S.budget.total, yT = 70 + rows.length * 40 + 20;
  b += text(x0, yT, `Total drawn from the pack: ${fmt(t.nominal_w, 1)} W nominal, ${fmt(t.peak_w, 1)} W peak (converter losses included).`, { size: 13, bold: true, anchor: "start" });
  b += box(x0, yT + 22, 28, 12, { fill: C.amber, stroke: C.amber, r: 1 }) + label(x0 + 36, yT + 28, "nominal", { anchor: "start" });
  b += box(x0 + 120, yT + 20, 28, 16, { fill: C.amberFill, stroke: C.amber, r: 2 }) + label(x0 + 156, yT + 28, "peak (every load at its peak at once)", { anchor: "start" });
  b += proposed(860, yT + 18) + foot(W, H - 18, "Each load is divided by its rail's converter efficiency (r12 0.92, r5 and safety 0.88, node 0.92); pumps run from the pack bus directly.");
  svg("fig251_n120_power_budget.svg", W, H, "Figure 251 — N-120's power budget, part by part", b);
})();

// ======================================================================
// Fig 252 — margins: drop, fuse and energy
// ======================================================================
function dropPanel(x0, y0) {
  const rows = ["arm_l", "leg_l", "brain_feed", "pack_feed"].map(circuit), W = 420, limit = S.rules.max_voltage_drop_fraction;
  let b = text(x0 + W / 2, y0 - 30, "Voltage drop at peak, against the 3 % limit", { size: 13, bold: true });
  rows.forEach((c, i) => {
    const y = y0 + i * 44, w = (c.drop_fraction / limit) * W;
    b += label(x0 - 8, y + 10, c.cable, { anchor: "end", bold: true }) + box(x0, y, w, 20, { fill: C.amberFill, stroke: C.amber, r: 2, sw: 1 });
    b += label(Math.max(x0 + w, x0 + W) + 8, y + 10, `${fmt(c.drop_fraction * 100, 2)} %`, { anchor: "start", size: 10.5 });
  });
  b += line([[x0 + W, y0 - 10], [x0 + W, y0 + 170]], { color: C.red, noHead: true, dash: "5 4" }) + label(x0 + W, y0 + 184, "3 %", { fill: C.red, bold: true });
  return b;
}
function energyPanel(x0, y0) {
  const r = S.reserve, peakNeed = (S.budget.total.peak_w * r.descent_s / 3600) * S.rules.reserve_margin, max = 70, W = 420, X = (wh) => (wh / max) * W;
  const rows = [["reserve held (15 %)", r.have_wh, C.green], ["descent need, nominal", r.need_wh, C.amber], ["descent need, all at peak", peakNeed, C.red],
    ["backup pack", S.holdup.have_wh, C.violet], ["hold-up need, 300 s", S.holdup.need_wh, C.violet]];
  let b = text(x0 + W / 2, y0 - 30, `Energy for the ${fmt(r.descent_s, 0)} s failsafe descent (× ${S.rules.reserve_margin})`, { size: 13, bold: true });
  rows.forEach(([name, wh, col], i) => {
    const y = y0 + i * 40;
    b += label(x0 - 8, y + 10, name, { anchor: "end", bold: true }) + box(x0, y, Math.max(2, X(wh)), 20, { fill: col, stroke: col, r: 2, sw: 1 });
    b += label(x0 + Math.max(2, X(wh)) + 6, y + 10, `${fmt(wh, 2)} Wh`, { anchor: "start", size: 10.5 });
  });
  return b;
}
(function fig252() {
  const W = 1180, H = 470, peakNeed = (S.budget.total.peak_w * S.reserve.descent_s / 3600) * S.rules.reserve_margin;
  let b = dropPanel(150, 110) + energyPanel(720, 110);
  b += label(930, 330, `At the all-at-once peak the floor would have to be ${fmt((peakNeed / S.packs.main_pack.energy_wh) * 100, 1)} %, not 15 %.`, { fill: C.red, bold: true });
  b += proposed(860, 380) + foot(W, 440, "The check passes on the nominal draw, as reserve() computes it. Which draw a real descent needs is an assumption until measured (§121.7).");
  svg("fig252_n120_electrical_margins.svg", W, H, "Figure 252 — How much margin each check leaves", b);
})();
