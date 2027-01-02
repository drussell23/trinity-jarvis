"""A lease is sized to the call it is for (2026-12-31).

Every Claude call asked Aegis for a lease with a fixed guess of $0.05, so the
most any answer could cost was $0.075. An operation whose prompt alone cost
$0.088 had its answer cut after eight tokens, three times in a row, and every
cut answer was paid for. The lease is now exchanged, once the ledger holds the
built call, for one of its real price; and a cut answer says that it was cut.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from backend.core.ouroboros.aegis import client as aegis_client
from backend.core.ouroboros.aegis import daemon, forwarding
from backend.core.ouroboros.aegis.budget_state_machine import BudgetCaps, ImmutableBudgetStateMachine
from backend.core.ouroboros.aegis.daemon import build_app
from backend.core.ouroboros.aegis.upstream_registry import WireFamily
from aiohttp.test_utils import TestClient, TestServer

PSK = "psk-for-tests"


@pytest.fixture
async def aegis(tmp_path):
    """A running daemon: $1.50 an hour, $0.40 for a BACKGROUND route, a 1.5 margin on a guess."""
    budget = ImmutableBudgetStateMachine(
        caps=BudgetCaps(session_cap_usd=5.0, hourly_burn_cap_usd=1.5, route_caps_usd={"BACKGROUND": 0.4},
                        overrun_multiplier=1.5), wal_path=tmp_path / "wal.jsonl")
    served = TestClient(TestServer(build_app(budget=budget, bootstrap_psk=PSK, lease_ttl_s=300, session_ttl_s=300)))
    await served.start_server()
    said = await (await served.post("/session/establish", headers={"Authorization": f"Bearer {PSK}"})).json()
    session = {"Authorization": f"Bearer {said['session_token']}"}

    async def ask(path, body, headers=session):
        answer = await served.post(path, headers=headers, json=body)
        return answer.status, await answer.json()

    yield SimpleNamespace(ask=ask, budget=budget, session=session, served=served)
    await served.close()


async def guessed(aegis, route="standard"):
    _, body = await aegis.ask("/lease/acquire", {"op_id": "op-1", "route": route, "estimated_cost_usd": 0.05})
    return body["lease_token"]


def sized(token, price=0.318, most=0.9):
    return {"lease_token": token, "estimated_cost_usd": price, "max_cost_usd": most}


def open_reserves(aegis):
    return dict(aegis.budget._open_reserves)


# ================================================================== the exchange
async def test_a_resized_lease_lets_the_answer_cost_what_its_call_can_cost(aegis):
    status, body = await aegis.ask("/lease/resize", sized(await guessed(aegis)))
    assert status == 200 and body["ok"] is True
    assert body["lease"]["max_usd"] == pytest.approx(0.9) and body["lease"]["est_usd"] == pytest.approx(0.318)
    assert (body["lease"]["op_id"], body["lease"]["route"]) == ("op-1", "standard")


async def test_the_price_is_reserved_as_it_is_and_the_guess_given_back(aegis):
    _, body = await aegis.ask("/lease/resize", sized(await guessed(aegis)))
    assert list(open_reserves(aegis).items()) == [(body["lease"]["nonce"], pytest.approx(0.318))]
    assert body["verdict"]["remaining_hourly_usd"] == pytest.approx(1.5 - 0.318)


async def test_a_guess_still_has_its_margin(aegis):
    await guessed(aegis)
    assert list(open_reserves(aegis).values()) == [pytest.approx(0.075)]


async def test_the_most_is_held_to_what_the_caps_have_left(aegis):
    _, body = await aegis.ask("/lease/resize", sized(await guessed(aegis), price=0.3, most=9.0))
    assert body["lease"]["max_usd"] == pytest.approx(1.5)
    _, body = await aegis.ask("/lease/resize", sized(await guessed(aegis, "BACKGROUND"), price=0.3, most=9.0))
    assert body["lease"]["max_usd"] == pytest.approx(0.4)


async def test_the_most_is_held_to_what_the_session_has_left(aegis):
    aegis.budget._session_debit_usd = 4.5                                       # earlier today: no longer in the hour
    _, body = await aegis.ask("/lease/resize", sized(await guessed(aegis), price=0.3, most=9.0))
    assert body["lease"]["max_usd"] == pytest.approx(0.5)


async def test_a_call_its_caps_cannot_pay_is_refused_and_leaves_nothing_reserved(aegis):
    status, body = await aegis.ask("/lease/resize", sized(await guessed(aegis), price=1.6, most=2.0))
    assert status == 200 and body["ok"] is False and "hourly" in body["verdict"]["detail"]
    assert open_reserves(aegis) == {}


async def test_the_old_lease_is_used_up_and_the_new_one_is_good(aegis):
    old = await guessed(aegis)
    _, body = await aegis.ask("/lease/resize", sized(old))
    assert (await aegis.ask("/lease/resize", sized(old)))[0] == 403
    _, redeemed = await aegis.ask("/lease/redeem", {"lease_token": body["lease_token"], "actual_cost_usd": 0.1})
    assert redeemed["ok"] is True


async def test_a_new_lease_has_its_own_full_lifetime(aegis, monkeypatch):
    old = await guessed(aegis)
    start = daemon.time.time()
    monkeypatch.setattr(daemon, "time", SimpleNamespace(time=lambda: start + 100))
    _, body = await aegis.ask("/lease/resize", sized(old))
    assert body["lease"]["iat"] == pytest.approx(start + 100, abs=1) and body["lease"]["exp"] == pytest.approx(start + 400, abs=1)


async def test_without_a_session_nothing_is_exchanged(aegis):
    token = await guessed(aegis)
    assert await aegis.ask("/lease/resize", sized(token), {}) == (401, {"ok": False, "error": "missing_bearer"})
    status, body = await aegis.ask("/lease/resize", sized(token), {"Authorization": "Bearer not-one"})
    assert status == 403 and body["error"].startswith("session_token_")
    assert (await aegis.ask("/lease/resize", sized(token)))[0] == 200          # it was not used up


@pytest.mark.parametrize("wrong", [{"lease_token": None}, {"estimated_cost_usd": None}, {"max_cost_usd": "much"},
                                   {"estimated_cost_usd": -0.1}, {"estimated_cost_usd": 1.0, "max_cost_usd": 0.5},
                                   {"max_cost_usd": float("inf")}, {"estimated_cost_usd": float("nan")}])
async def test_a_body_that_names_no_price_is_refused_and_the_lease_kept(aegis, wrong):
    token = await guessed(aegis)
    body = {k: v for k, v in {**sized(token), **wrong}.items() if v is not None}
    status, said = await aegis.ask("/lease/resize", body)
    assert status == 400 and said["ok"] is False and said["error"].startswith("invalid_body")
    assert (await aegis.ask("/lease/resize", sized(token)))[0] == 200


async def test_a_free_call_is_sized_at_nothing(aegis):
    _, body = await aegis.ask("/lease/resize", sized(await guessed(aegis), price=0.0, most=0.0))
    assert body["ok"] is True and body["lease"]["max_usd"] == 0.0


# ================================================================== the client
@pytest.fixture
def client_of(aegis):
    made = aegis_client.AegisClient.__new__(aegis_client.AegisClient)
    made._aegis_url = ""

    async def token():
        return aegis.session["Authorization"].split()[1]

    async def http():
        return aegis.served
    made._ensure_session_token, made._ensure_http = token, http
    return made


async def test_the_client_exchanges_a_lease(aegis, client_of):
    old = await client_of.acquire_lease(op_id="op-1", route="standard", estimated_cost_usd=0.05)
    new = await client_of.resize_lease(old, estimated_cost_usd=0.2, max_cost_usd=0.6)
    assert new != old and list(open_reserves(aegis).values()) == [pytest.approx(0.2)]
    lease = daemon.validate_lease_token(aegis.served.app[daemon._K_HMAC_KEY], new, now_s=daemon.time.time(),
                                        nonce_ledger=aegis.served.app[daemon._K_NONCE_LEDGER]).payload
    assert (lease["est_usd"], lease["max_usd"]) == (pytest.approx(0.2), pytest.approx(0.6))


async def test_the_client_raises_what_the_daemon_refused(aegis, client_of):
    old = await client_of.acquire_lease(op_id="op-1", route="standard", estimated_cost_usd=0.05)
    with pytest.raises(aegis_client.AegisClientError, match="hourly burn cap exceeded"):
        await client_of.resize_lease(old, estimated_cost_usd=1.6, max_cost_usd=2.0)
    with pytest.raises(aegis_client.AegisClientError, match="/lease/resize returned 403"):
        await client_of.resize_lease(old, estimated_cost_usd=0.1, max_cost_usd=0.2)


# ================================================================== a cut answer says so
class _Out:
    def __init__(self, gone=False):
        self.written, self.gone = b"", gone

    async def write(self, data):
        if self.gone:
            raise ConnectionResetError
        self.written += data


LEASE = SimpleNamespace(max_cost_usd=0.075, nonce="n1")


async def cut(family=WireFamily.ANTHROPIC, *, finished=False, gone=False):
    out = _Out(gone)
    usage = forwarding.UsageAccumulator(input_tokens=44188, output_tokens=8, finished=finished)
    await forwarding._tell_of_cut(out, family, usage, 0.088376, LEASE)
    return out.written.decode()


async def test_a_cut_answer_ends_in_the_providers_own_error_event():
    head, data = (await cut()).strip().split("\n")
    assert head == "event: error"
    error = json.loads(data[len("data: "):])
    assert error["type"] == "error" and error["error"]["type"] == forwarding.COST_CUT
    assert "$0.075000" in error["error"]["message"] and "$0.088376" in error["error"]["message"]


async def test_a_whole_answer_or_another_wire_gets_no_error():
    assert await cut(finished=True) == "" and await cut(WireFamily.OPENAI_COMPAT) == ""


async def test_a_caller_that_has_gone_is_no_error():
    assert await cut(gone=True) == ""


def test_an_answer_is_finished_when_the_provider_says_why_it_stopped():
    usage = forwarding.UsageAccumulator()
    forwarding._update_usage_anthropic(usage, {"type": "message_delta", "delta": {"stop_reason": None}, "usage": {}})
    assert usage.finished is False
    forwarding._update_usage_anthropic(usage, {"type": "message_delta", "delta": {"stop_reason": "end_turn"}})
    assert usage.finished is True
    forwarding._update_usage_anthropic(usage, {"type": "message_delta", "usage": {"output_tokens": 3}})
    assert usage.finished is True and usage.output_tokens == 3
