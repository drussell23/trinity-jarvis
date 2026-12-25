"""Snapshot of N-120's proposed electrical design for the paper: run from trinity-exosuit main with its .venv."""
import json, subprocess, sys
from backend import skeleton
from backend.suit_spec import load_suit_spec
from backend.safety.envelope import load_envelope
from backend.electrical.spec import load_electrical
from backend.electrical import analysis as a
from backend.electrical.layout import wiring_layout

s, env = load_suit_spec(), load_envelope()
e = load_electrical(s)
assert a.problems(e, s, env) == []
commit = subprocess.check_output(["git", "rev-parse", "--short=7", "HEAD"], text=True).strip()
J = skeleton.joints(s)
segs = [{"name": g.name, "head": list(J[g.head]), "tail": list(J[g.tail]), "r": g.capsule_radius_m or 0.04} for g in skeleton.segments(s)]
lay = wiring_layout(e, s)
cab = {c["name"]: c for c in e["cables"]}
cables = [{"name": c["name"], "class": c["class"], "points": [list(p) for _, p in c["points"]],
           "awg": cab[c["name"]].get("awg"), "length_m": round(a.cable_length_m(e, s, cab[c["name"]]), 4)} for c in lay["cables"]]
b = a.budget(e)
def r(x, n=4): return round(x, n)
out = {
  "_source": f"trinity-exosuit main {commit}: backend/electrical (analysis.py, layout.py) over config/suit_electrical.yaml; exported by the command in Appendix F",
  "commit": commit,
  "rules": e["rules"],
  "packs": {p: {k: r(v) for k, v in a.pack_figures(e, p).items()} for p in ("main_pack", "backup_pack")},
  "budget": {k: {"nominal_w": r(v["nominal_w"], 2), "peak_w": r(v["peak_w"], 2)} for k, v in b.items()},
  "circuits": [{k: (r(v) if isinstance(v, float) else v) for k, v in c.items()} for c in a.power_circuits(e, s)],
  "buses": [{"name": x["name"], "members": x["members"], "bps": x.get("data_bps"), "max_m": x.get("max_length_m"),
             "length_m": r(a.bus_lengths(e, s)[x["name"]], 3)} for x in e["buses"]],
  "estop": {**{k: r(v) for k, v in a.estop_loop(e, s).items()}, "members": e["estop"]["members"], "awg": e["estop"]["awg"],
            "coil_a": e["estop"].get("coil_current_a")},
  "reserve": {k: r(v) for k, v in a.reserve(e, env).items()},
  "holdup": {k: r(v) for k, v in a.holdup(e).items()},
  "mass_kg": {k: r(v, 3) for k, v in a.mass_kg(e, s).items()},
  "brain_reaches_thrust": a.brain_reaches_thrust(e),
  "envelope": {"min_battery_soc": env["min_battery_soc"]},
  "part_clearance_min_m": r(min(a.clearances(e, s).values())), "route_clearance_min_m": r(min(a.route_clearance_m(e, s).values())),
  "segments": segs, "parts": [{**p, "at": list(p["at"]), "size_m": list(p["size_m"])} for p in lay["parts"]], "cables": cables,
}
json.dump(out, sys.stdout, indent=1, default=float)
