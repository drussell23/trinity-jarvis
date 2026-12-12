"""Simulated flight: Trinity plans, a separate bridge holds the link.

See docs/architecture/MAVLINK_SITL_BRIDGE.md. ``contract`` and ``planner_mcp``
are what Trinity reaches, and they import no socket or MAVLink library (a test
enforces this). ``bridge`` runs as its own process and is the only code that
can talk to a vehicle. Simulator only: it refuses a non-loopback endpoint.
"""
