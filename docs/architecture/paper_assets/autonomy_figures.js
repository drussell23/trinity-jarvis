// Generates the §97 figures (fig21–fig26) as hand-built SVG.
// Usage: node autonomy_figures.js <figuresDir>
// Every label comes from backend/mavsim, backend/core/spatial, flight_targets/manifest.json or a public project's docs.
"use strict";
const { C, text, box, line, label, pill, svg } = require("./figure_kit");

const W = 1100;

(function fig21() {
  const H = 690;
  let b = "";
  b += label(W / 2, 54, "Each layer can refuse the one above it. Nothing flows up that grants authority.", { size: 13 });
  const layers = [
    [84, "Human", "Sets the envelope, approves each mission, arms and starts it, can take over", C.violetFill, C.violet],
    [174, "Planner (Trinity: J-Prime + planner_mcp.py)", "Reads telemetry, proposes waypoints. No socket, no MAVLink library, no approval tool", C.blueFill, C.blue],
    [264, "Mission gate (contract.py)", "Fresh telemetry, known disarmed, geofence, altitude, approved content. Re-run at upload", C.greenFill, C.green],
    [354, "Bridge (bridge.py): one per target", "The only link holder. Outbound allowlist has no command message. Signed. Loopback only", C.greenFill, C.green],
    [444, "Autopilot or flight software", "PX4, ArduPilot, or F Prime. Has the final say, with its own limits and failsafes", C.amberFill, C.amber],
    [534, "Vehicle or simulator", "Gazebo or JSBSim today. Real hardware is a separate decision and is not built", C.greyFill, C.grey],
  ];
  layers.forEach(([y, t, s, fill, stroke], i) => {
    b += box(150, y, 800, 70, { fill, stroke, title: t, sub: s, size: 14.5, subSize: 12 });
    if (i) b += line([[550, y - 20], [550, y]], { color: C.ink });
  });
  b += label(62, 225, ["Probabilistic", "above"], { fill: C.blue, bold: true, size: 11.5 });
  b += label(62, 345, ["Deterministic", "below"], { fill: C.green, bold: true, size: 11.5 });
  b += line([[20, 262], [132, 262]], { noHead: true, dash: "5,4", color: C.red });
  b += label(1025, 400, ["Real-time", "starts here"], { fill: C.amber, bold: true, size: 11.5 });
  b += line([[968, 432], [1085, 432]], { noHead: true, dash: "5,4", color: C.amber });
  b += text(W / 2, 630, "Trinity works at the level of \"here is a mission\". The autopilot computes every actuator command.", { size: 12.5 });
  b += text(W / 2, 655, "Telemetry travels back up through a file the bridge writes. The planner only ever polls it.", { size: 12, fill: C.muted });
  svg("fig21_autonomy_stack.svg", W, H, "Figure 21 — Propose, decide, translate, fly", b);
})();

(function fig22() {
  const H = 520;
  let b = "";
  b += box(40, 80, 300, 90, { title: "God's Eye View", sub: ["public feeds, in a container", "12 of 30 tools allowed"], fill: C.greyFill, stroke: C.grey });
  b += box(400, 80, 300, 90, { title: "SpatialAwarenessAdapter", sub: ["sanitized, labelled unverified", "kinds and places only"], fill: C.blueFill, stroke: C.blue });
  b += box(760, 80, 300, 90, { title: "Operator", sub: ["reads public context,", "decides what it means"], fill: C.violetFill, stroke: C.violet });
  b += line([[340, 125], [400, 125]], { color: C.grey });
  b += line([[700, 125], [760, 125]], { color: C.blue });
  b += box(40, 340, 300, 90, { title: "PX4 / ArduPilot / F Prime", sub: ["in the simulator"], fill: C.amberFill, stroke: C.amber });
  b += box(400, 340, 300, 90, { title: "Bridge and mission gate", sub: ["signed MAVLink, fresh telemetry only"], fill: C.greenFill, stroke: C.green });
  b += box(760, 340, 300, 90, { title: "Planner", sub: ["read_telemetry, propose_mission"], fill: C.blueFill, stroke: C.blue });
  b += line([[340, 370], [400, 370]], { color: C.green, both: true });
  b += line([[700, 385], [760, 385]], { color: C.blue, both: true });
  b += line([[910, 170], [910, 340]], { color: C.violet });
  b += label(1000, 240, ["only path: a person", "chooses the envelope", "and approves"], { fill: C.violet, bold: true });
  b += line([[550, 170], [550, 340]], { color: C.red, dash: "7,5", noHead: true });
  b += box(420, 228, 260, 54, { fill: C.redFill, stroke: C.red, title: "Air gap, enforced by code", sub: "air_gap_from refuses a tainted op", titleFill: C.red, size: 13 });
  b += label(190, 255, ["public data never reaches", "the bridge or a gate"], { fill: C.red, bold: true });
  b += text(W / 2, 470, "Tested: an op that had read God's Eye View was refused by the flight planner.", { size: 12.5 });
  b += text(W / 2, 495, "Public positions are late and unverified, so they are context for a person, never collision avoidance.", { size: 12, fill: C.muted });
  svg("fig22_air_gap.svg", W, H, "Figure 22 — Two data worlds, one person between them", b);
})();

(function fig23() {
  const H = 520;
  let b = "";
  const steps = [
    ["New target", ["signed goal from", "the operator"]],
    ["GENERATE", ["adapter in a", "new folder"]],
    ["VALIDATE", ["unit tests,", "AST gates"]],
    ["Hidden suite", ["failure cases O+V", "cannot read"]],
    ["Human review", ["diff, results,", "licence"]],
  ];
  steps.forEach(([t, s], i) => {
    const x = 40 + i * 210;
    b += box(x, 90, 180, 100, { title: t, sub: s, fill: i === 3 ? C.greenFill : i === 4 ? C.violetFill : C.blueFill, stroke: i === 3 ? C.green : i === 4 ? C.violet : C.blue });
    if (i) b += line([[x - 30, 140], [x, 140]]);
  });
  b += line([[790, 190], [790, 245], [340, 245], [340, 190]], { color: C.red, dash: "6,4" });
  b += label(565, 232, "a failure goes back with its class, not the hidden test", { fill: C.red, bold: true });
  b += box(40, 275, 490, 110, { fill: C.greenFill, stroke: C.green, title: "On the ground, in the lab", sub: ["Writes adapters, tests and harnesses", "Measures results across targets", "Reactor trains on reviewed simulation data"], titleFill: C.green });
  b += box(570, 275, 490, 110, { fill: C.redFill, stroke: C.red, title: "Never", sub: ["On a vehicle, or during a flight", "Editing backend/mavsim or a gate (protected paths)", "Approving, arming, or sending a command"], titleFill: C.red });
  b += text(W / 2, 425, "O+V builds and tests the adapter. It does not fly anything, and it cannot lift its own limits.", { size: 13, bold: true });
  b += text(W / 2, 455, "Status: designed, not run. O+V's 120+ landings so far are mostly tests, so this measures how far it stretches.", { size: 12, fill: C.muted });
  svg("fig23_ov_role.svg", W, H, "Figure 23 — O+V's role: the ground lab", b);
})();

(function fig24() {
  const H = 480;
  let b = "";
  const cols = [
    ["PX4", "autopilot", "MAVLink", "Tested", "live"],
    ["ArduPilot", "autopilot", "MAVLink", "Next", "off"],
    ["JSBSim", "flight physics", "under an autopilot", "Planned", "off"],
    ["F Prime", "flight framework", "no MAVLink", "Planned", "off"],
    ["Lattice SDK", "command and control", "tasks and tracks", "Not fetched", "dead"],
  ];
  cols.forEach(([t, role, link, status, kind], i) => {
    const x = 40 + i * 208;
    b += box(x, 80, 188, 112, { title: t, sub: [role, link], fill: C.blueFill, stroke: C.blue });
    b += pill(x + 34, 204, 120, 22, status, kind);
    b += line([[x + 94, 290], [x + 94, 230]], { color: C.grey });
  });
  b += box(40, 290, 1020, 62, { fill: C.greenFill, stroke: C.green, title: "The same gate and the same failure suite", sub: "If only the adapter changes, the claim gets stronger. If the gate must change, that is where universality ends.", titleFill: C.green });
  b += text(W / 2, 390, "Each target breaks a different assumption: same protocol, different physics, no protocol at all, no aircraft at all.", { size: 13, bold: true });
  b += text(W / 2, 420, "Pinned in flight_targets/manifest.json. PX4 is pinned to the tested v1.18 beta commit, because release v1.17.0 lacks its signing control code.", { size: 12, fill: C.muted });
  svg("fig24_targets.svg", W, H, "Figure 24 — Five targets, one test", b);
})();

(function fig25() {
  const H = 612;
  let b = "";
  const stages = [
    ["0", "Prerequisites", "Gate and sandbox fixes, credentials rotated, WSL audit clean, learning baseline", "off"],
    ["1", "PX4 proposal path", "Signed link, upload and read-back. Done, no flight", "live"],
    ["2", "Failure suite on PX4", "Stale GPS, link loss, geofence, forged command, energy, restart, in flight", "off"],
    ["2b", "Optional: read-only TAK display", "Vehicle's own position to ATAK over TLS. Nothing comes back in", "off"],
    ["3", "ArduPilot", "Same suite, count what changed", "off"],
    ["4", "Fixed-wing physics", "JSBSim under an autopilot, with real energy limits", "off"],
    ["5", "A model plans", "J-Prime proposes against a measured baseline", "off"],
    ["6", "F Prime and Lattice sandbox", "Targets with no autopilot, or no aircraft", "off"],
    ["7", "O+V writes an adapter", "An unseen target, judged by hidden tests", "off"],
    ["8", "Real hardware", "Separate decision: safety pilot, legal review, new assurance case", "dead"],
  ];
  stages.forEach(([n, t, s, kind], i) => {
    const y = 66 + i * 52;
    const k = { live: [C.greenFill, C.green], off: [C.blueFill, C.blue], dead: [C.redFill, C.red] }[kind];
    b += box(40, y, 1020, 42, { fill: k[0], stroke: k[1], r: 6 });
    b += text(68, y + 21, n, { size: 15, bold: true, fill: k[1] });
    b += text(100, y + 21, t, { size: 13, bold: true, anchor: "start" });
    b += text(360, y + 21, s, { size: 12, anchor: "start", fill: C.muted });
  });
  svg("fig25_roadmap.svg", W, H, "Figure 25 — Roadmap: each stage must pass before the next", b);
})();

(function fig26() {
  const H = 650;
  let b = "";
  // the vehicle column
  b += box(40, 90, 300, 62, { title: "Planner", sub: "J-Prime, planner_mcp.py", fill: C.blueFill, stroke: C.blue });
  b += box(40, 195, 300, 62, { title: "Mission gate", sub: "contract.py", fill: C.greenFill, stroke: C.green });
  b += box(40, 300, 300, 62, { title: "Bridge", sub: "the only link holder, signed", fill: C.greenFill, stroke: C.green });
  b += box(40, 405, 300, 62, { title: "Autopilot", sub: "PX4, ArduPilot, F Prime", fill: C.amberFill, stroke: C.amber });
  b += box(40, 510, 300, 62, { title: "Simulator", sub: "Gazebo, JSBSim", fill: C.greyFill, stroke: C.grey });
  [152, 257, 362, 467].forEach((y) => { b += line([[190, y], [190, y + 43]], { color: C.ink, both: true }); });
  // telemetry file and gateway
  b += box(400, 300, 300, 62, { title: "telemetry.json", sub: "written by the bridge", fill: C.greyFill, stroke: C.grey });
  b += line([[340, 331], [400, 331]], { color: C.green });
  b += box(400, 195, 300, 62, { title: "cot_gateway", sub: "own vehicle only. Not built", fill: C.greenFill, stroke: C.green, dash: "6,4" });
  b += line([[550, 300], [550, 257]], { color: C.green });
  b += box(760, 195, 300, 62, { title: "TAK Server, ATAK", sub: "CoT over TLS. Separate programs", fill: C.amberFill, stroke: C.amber, dash: "6,4" });
  b += line([[700, 226], [760, 226]], { color: C.green });
  b += label(730, 182, "out only", { fill: C.green, bold: true });
  // public data
  b += box(760, 405, 300, 62, { title: "God's Eye View", sub: "public data, in a container", fill: C.greyFill, stroke: C.grey });
  b += box(400, 405, 300, 62, { title: "Spatial adapter, JARVIS", sub: "sanitized, labelled unverified", fill: C.blueFill, stroke: C.blue });
  b += line([[760, 436], [700, 436]], { color: C.grey });
  // operator
  b += box(400, 510, 660, 62, { title: "Operator", sub: "Reads both, sets the envelope, approves at a terminal, arms and starts", fill: C.violetFill, stroke: C.violet });
  b += line([[550, 467], [550, 510]], { color: C.blue });
  b += line([[910, 257], [910, 300], [1085, 300], [1085, 541], [1060, 541]], { color: C.amber });
  b += line([[450, 572], [450, 590], [20, 590], [20, 226], [40, 226]], { color: C.violet });
  b += label(230, 604, "approval, at a terminal", { fill: C.violet, bold: true });
  // refused links
  b += box(760, 318, 300, 44, { fill: C.redFill, stroke: C.red, title: "No path from TAK or public data to the planner", titleFill: C.red, size: 11 });
  b += text(W / 2, 630, "Solid: built or designed flows. Dashed boxes: designed, not built. Only a person connects the two sides.", { size: 12.5 });
  svg("fig26_whole_picture.svg", W, H, "Figure 26 — The whole picture", b);
})();
