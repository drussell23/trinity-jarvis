"""A stand-in for the security review's model (``governance.security_reviewer``), for tests of what is around it."""
from __future__ import annotations

import json

import pytest


def answers(monkeypatch, verdict="pass", summary="", findings=(), raw=None):
    """The router answers every review so. Returns the list the questions are kept in."""
    from backend.core.ouroboros.governance import rt_gate
    asked = []

    async def gate_completion(prompt, *, accept=None, **more):
        asked.append((prompt, more))
        text = raw if raw is not None else json.dumps({"verdict": verdict, "summary": summary, "findings": list(findings)})
        if accept is not None and not accept(text):
            raise rt_gate.GateProviderExhaustedError("rejected")
        return text
    monkeypatch.setattr(rt_gate, "gate_completion", gate_completion)
    return asked


@pytest.fixture(autouse=True)
def review_passes(monkeypatch):
    """Import it into a module of tests that go through GATE about something else."""
    return answers(monkeypatch)
