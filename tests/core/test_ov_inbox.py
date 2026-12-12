"""O+V's inbox: a request is filed once, collected once, and its state is told truly.

The backlog (``.jarvis/backlog.json``) is where an operator's goal waits when
O+V cannot take it at once -- the Coding Council's front door files there when
``ov`` runs in another process, or not at all. Three things were wrong:
writers in different processes overwrote each other (no lock); nothing wrote
back that a goal had been taken, so every start of ``ov`` collected every
goal ever filed again; and the same request filed twice was two goals. And
the front door said "it will be picked up" without asking whether anything
was running to pick it up.
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, List

import pytest

import backend.core.coding_council as council
from backend.core.coding_council import config as council_config
from backend.core.ouroboros.governance import backlog_store as store
from backend.core.ouroboros.governance import chat_repl_backlog_executor as executor
from backend.core.ouroboros.governance import chat_response_style as receipts
from backend.core.ouroboros.governance.intake.sensors import backlog_sensor

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def inbox(monkeypatch, tmp_path):
    monkeypatch.setenv(council_config.ENABLED_ENV, "true")
    council_config.reset_config()
    monkeypatch.setattr(executor, "_OPERATOR_DISPATCH", None)
    monkeypatch.setenv("JARVIS_BACKLOG_AUTO_PROPOSED_ENABLED", "false")
    # The organism's attach socket, somewhere short (a socket path has a length limit).
    sock_dir = Path(tempfile.mkdtemp(prefix="ovx", dir="/tmp"))
    monkeypatch.setenv("JARVIS_ATTACH_IPC_SOCKET", str(sock_dir / "a.sock"))
    yield tmp_path
    council_config.reset_config()
    for p in sock_dir.iterdir():
        p.unlink()
    sock_dir.rmdir()


def _entries(root: Path) -> List[dict]:
    path = root / ".jarvis" / "backlog.json"
    return json.loads(path.read_text()) if path.exists() else []


# -- one rule for reading and changing it ------------------------------------------

def test_writers_in_different_processes_lose_nothing(tmp_path):
    path = tmp_path / ".jarvis" / "backlog.json"
    script = (f"import sys; sys.path.insert(0, {str(REPO)!r})\n"
              "from pathlib import Path\n"
              "from backend.core.ouroboros.governance import backlog_store as s\n"
              "who = sys.argv[1]\n"
              f"for i in range(40): assert s.append(Path({str(path)!r}), {{'task_id': f'{{who}}-{{i}}'}})\n")
    workers = [subprocess.Popen([sys.executable, "-c", script, w]) for w in ("a", "b", "c")]
    assert [w.wait(timeout=120) for w in workers] == [0, 0, 0]
    ids = [e["task_id"] for e in json.loads(path.read_text())]
    assert len(ids) == 120 and len(set(ids)) == 120


def test_a_backlog_that_is_not_a_list_is_kept_aside_and_filing_still_works(tmp_path):
    path = tmp_path / "backlog.json"
    for unreadable in ('{"not": "a list"}', "[broken"):
        path.write_text(unreadable)
        assert store.append(path, {"task_id": "x"}) is True
        assert json.loads(path.read_text()) == [{"task_id": "x"}]
    kept = sorted(p.read_text() for p in tmp_path.glob("backlog.json.unreadable-*"))
    assert kept == sorted(['{"not": "a list"}', "[broken"])             # nothing that was there is lost


def test_two_requests_are_one_goal_when_they_ask_the_same_thing():
    same = ["Add a weather command.", "add a  weather command", "ADD A WEATHER COMMAND!", " add a weather command "]
    assert len({store.normalized_goal(s) for s in same}) == 1
    assert store.normalized_goal("add a weather command") != store.normalized_goal("add a weather widget")
    assert store.normalized_goal("...") == ""


# -- filed once ----------------------------------------------------------------------

def test_the_same_turn_retried_gets_the_same_receipt_and_one_entry(inbox):
    first = council.request_evolution("add a weather command", origin="voice", request_id="r1", project_root=inbox)
    retried = council.request_evolution("add a weather command", origin="voice", request_id="r1", project_root=inbox)
    assert first.reference == retried.reference == "chat:r1" and retried.state == "filed"
    assert len(_entries(inbox)) == 1


def test_a_request_already_waiting_is_not_filed_again_and_says_so(inbox):
    first = council.request_evolution("Add a weather command.", origin="voice", request_id="r1", project_root=inbox)
    again = council.request_evolution("add a weather command", origin="voice", request_id="r2", project_root=inbox)
    assert first.state == "filed" and again.state == "deduplicated" and again.accepted
    assert len(_entries(inbox)) == 1                                     # one goal in the inbox
    fields = receipts._parse_dedup(again.reference)
    assert fields["f"] == "1" and float(fields["a"]) >= 0                # filed; how long ago
    assert "haven't added it again" in again.spoken()
    other = council.request_evolution("add a weather widget", origin="voice", request_id="r3", project_root=inbox)
    assert other.state == "filed" and len(_entries(inbox)) == 2


def test_once_it_has_been_taken_the_same_request_is_a_new_goal(inbox):
    council.request_evolution("add a weather command", origin="voice", request_id="r1", project_root=inbox)
    path = inbox / ".jarvis" / "backlog.json"
    assert store.mark_taken(path, "chat:r1", op_id="op-1", verdict="enqueued")
    taken, = _entries(inbox)
    assert taken["status"] == store.STATUS_TAKEN and taken["op_id"] == "op-1" and taken["taken_verdict"] == "enqueued"
    again = council.request_evolution("add a weather command", origin="voice", request_id="r2", project_root=inbox)
    assert again.state == "filed" and len(_entries(inbox)) == 2
    assert store.mark_taken(path, "chat:nobody", op_id="op-2", verdict="enqueued") is False


# -- collected once, across starts of the organism -------------------------------------

class _Intake:
    def __init__(self, verdict: str = "enqueued") -> None:
        self.verdict, self.envelopes = verdict, []

    async def ingest(self, envelope: Any) -> str:
        self.envelopes.append(envelope)
        return self.verdict


def _sensor(root: Path, intake: _Intake) -> backlog_sensor.BacklogSensor:
    return backlog_sensor.BacklogSensor(root / ".jarvis" / "backlog.json", root, intake,
                                        proposals_ledger_path=root / "no-proposals.jsonl")


def test_a_goal_taken_by_one_start_of_the_organism_is_not_offered_by_the_next(inbox):
    council.request_evolution("add a weather command", origin="voice", request_id="r1", project_root=inbox)
    first = _Intake()
    asyncio.run(_sensor(inbox, first)._scan_backlog_json())
    envelope, = first.envelopes
    entry, = _entries(inbox)
    assert entry["status"] == store.STATUS_TAKEN and entry["op_id"] == envelope.causal_id
    restarted = _Intake()                                                # a new process: nothing in memory
    asyncio.run(_sensor(inbox, restarted)._scan_backlog_json())
    assert restarted.envelopes == []


def test_a_goal_intake_refused_stays_pending_for_the_next_scan(inbox):
    council.request_evolution("add a weather command", origin="voice", request_id="r1", project_root=inbox)
    asyncio.run(_sensor(inbox, _Intake("backpressure"))._scan_backlog_json())
    assert _entries(inbox)[0]["status"] == store.STATUS_PENDING
    later = _Intake()
    asyncio.run(_sensor(inbox, later)._scan_backlog_json())
    assert len(later.envelopes) == 1 and _entries(inbox)[0]["status"] == store.STATUS_TAKEN


# -- the truth about who will collect it -------------------------------------------------

def _listening(path: str) -> socket.socket:
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    server.listen(4)
    return server


def test_filed_while_ov_is_not_running_it_says_it_waits_for_an_ov_run(inbox):
    receipt = asyncio.run(council.request_evolution_async("add a weather command", origin="voice",
                                                          project_root=inbox))
    assert receipt.state == "filed" and receipt.ov == "absent" and receipt.waits_for_ov
    said = receipt.spoken()
    assert "isn't running" in said and "run ov" in said and "nothing has been changed" in said
    assert "will collect" not in said and "handed that" not in said     # never "under way"


def test_filed_while_ov_runs_it_says_ov_will_collect_it(inbox):
    server = _listening(os.environ["JARVIS_ATTACH_IPC_SOCKET"])
    try:
        receipt = asyncio.run(council.request_evolution_async("add a weather command", origin="voice",
                                                              project_root=inbox))
        assert receipt.ov == "live" and not receipt.waits_for_ov and "will collect it" in receipt.spoken()
        twin = council.request_evolution("add a weather command", origin="voice", project_root=inbox)
        assert twin.state == "deduplicated" and twin.ov == "live" and "will collect it" in twin.spoken()
    finally:
        server.close()


def test_the_socket_of_an_ov_that_died_is_not_an_ov_running(inbox):
    server = _listening(os.environ["JARVIS_ATTACH_IPC_SOCKET"])
    server.close()                                                       # the inode stays; nobody listens
    receipt = council.request_evolution("add a weather command", origin="voice", project_root=inbox)
    assert receipt.ov == "stale" and receipt.waits_for_ov and "isn't running" in receipt.spoken()
    assert Path(os.environ["JARVIS_ATTACH_IPC_SOCKET"]).exists()        # the door never cleans ov's socket


def test_a_request_dispatched_in_this_process_asks_nothing_of_ov(inbox, monkeypatch):
    monkeypatch.setattr(executor, "_OPERATOR_DISPATCH", lambda message, turn: "op-0190-chat")
    asked: List[Any] = []

    async def never(*a, **k):
        asked.append(a)
        return "absent"
    monkeypatch.setattr(council, "ov_state", never)
    receipt = council.request_evolution("add a weather command", origin="voice", project_root=inbox)
    assert receipt.state == "dispatched" and receipt.ov == "" and asked == []
    assert "inbox" not in receipt.spoken()


def test_switched_off_nothing_is_probed_or_filed(inbox, monkeypatch):
    monkeypatch.setenv(council_config.ENABLED_ENV, "false")
    council_config.reset_config()
    asked: List[Any] = []

    async def never(*a, **k):
        asked.append(a)
        return "live"
    monkeypatch.setattr(council, "ov_state", never)
    receipt = asyncio.run(council.request_evolution_async("add a weather command", origin="voice",
                                                          project_root=inbox))
    assert receipt.state == council.DISABLED and asked == [] and _entries(inbox) == []
