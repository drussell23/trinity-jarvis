# MAVLink SITL Bridge

Trinity plans missions for a simulated vehicle. It cannot fly one. This is the
first test of §95's claim that the safety spine carries over beyond code, in the
paper's "mobile robot or vehicle" column (§95.11), where the irreversible act
means verification has to come before the act.

**Scope: simulator only.** The bridge refuses any non-loopback endpoint, and no
flag changes that. Real aircraft would be a separate decision, needing autopilot
geofences and failsafes, a person with an RC transmitter, and legal review.

## Structure

```
 O+V tool loop
   │  mcp_mavsim_read_telemetry / mcp_mavsim_propose_mission
   │  (governance/mcp_tool_client.py: sterile env, sanitized results, taint, air gap)
   ▼
 planner_mcp.py          no socket, no MAVLink library, separate process
   │  files in the spool: reads telemetry.json, writes proposals/<id>.json
   ▼
 bridge.py               the only code holding a link, separate process
   │  MAVLink 2, signed, on loopback
   ▼
 PX4 SITL                in a container; the autopilot does all flight control
```

God's Eye View never touches this path. The `mavsim` server sets
`air_gap_from: [gods_eye_view]`, so an op that has read that data is refused here.

## Why this split

Python `asyncio` has no bound on worst-case timing, so it cannot run a control
loop (§95.12). Nothing here tries to: PX4 flies, and a stall in Trinity or the
bridge costs a late upload. Trinity works at the level of "here is a mission".

## What can leave

`bridge.send_guarded` is the single way out, with an allowlist of four messages:
`HEARTBEAT`, `MISSION_COUNT`, `MISSION_ITEM_INT` and `MISSION_ACK`. There is no
`COMMAND_LONG` or `COMMAND_INT`, which are how `ARM` and `TAKEOFF` are sent.
A mission item must be `MAV_CMD_NAV_WAYPOINT`, so a takeoff cannot ride inside
one. Arming, takeoff and starting a mission are the operator's, with their own
tools. A proposal's format has no command field.

`provision` sends `SETUP_SIGNING` directly, bypassing the allowlist, because
that is the one time it may be sent. It takes no input from the planner.

## What must be true to upload

All of these, checked again by the bridge at the moment of upload:

1. A person approved this exact content at a terminal. Editing it voids approval.
2. Telemetry is fresh. `stale` and `unknown` do not count as a known position.
3. The vehicle is known to be disarmed.
4. Every waypoint is finite, inside the operator's geofence and altitude band.

## Signing

The bridge always signs, and it drops unsigned traffic. PX4 enforces signing on
every link once it holds the key. By design, MAVLink authenticates and does not
encrypt, so telemetry can still be read by anything on the path. PX4 accepts
`HEARTBEAT`, `RADIO_STATUS`, `ADSB_VEHICLE` and `COLLISION` unsigned, so those
can still be spoofed. In particular, an unsigned `HEARTBEAT` could fake "disarmed"
to a reader that believed it, which is why the bridge drops unsigned frames.

## Run it

```bash
scripts/mavsim/sitl.sh up
scripts/mavsim/sitl.sh review
scripts/mavsim/sitl.sh approve <proposal-id>
scripts/mavsim/sitl.sh down
```

## Limits

- **Same user.** The spool is plain files under one uid, so another process
  running as you could write an approval. A real deployment needs the bridge and
  approvals under a different identity.
- **One simulator image**, a third-party PX4 v1.18 beta pinned by digest. ArduPilot
  has not been tried.
- **No flight tested.** A mission has been uploaded and read back from PX4. Nothing
  here has flown it, and the §95 question stays open until failure cases do:
  stale GPS, link loss, and a breached geofence.
- **Taint is in memory.** A restart forgets which ops read untrusted data.
