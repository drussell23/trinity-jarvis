"""backend.core.model_profile -- what each model's API accepts, and every request made to fit it.

The contract, model by model, against the shipped policy: a request written
for one model is never refused by the model that finally answers it. The
facts are the Messages API's (which thinking modes, whether sampling
parameters and a forced tool are taken); these tests pin that the shipped
profiles state them and that normalizing applies exactly them.
"""
from __future__ import annotations

import copy
from typing import Any, Dict

import pytest

from backend.core import model_profile as mp
from backend.core import policy_file

OPUS, FABLE, SONNET, HAIKU, OLD = ("claude-opus-5-5", "claude-fable-5-2", "claude-sonnet-5-5", "claude-haiku-5-5",
                                   "claude-sonnet-4-6")


@pytest.fixture(autouse=True)
def _fresh():
    mp.reset_for_tests()
    yield
    mp.reset_for_tests()


def req(model: str, *, effort: str = "", **fields: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"model": model, "max_tokens": 64, "messages": [{"role": "user", "content": "hi"}], **fields}
    if effort:
        out["extra_body"] = {"output_config": {"effort": effort}}
    return out


def fit(model: str, **fields: Any) -> Dict[str, Any]:
    return mp.normalized(req(model, **fields))[0]


# -- the shipped profiles ---------------------------------------------------------------------------------

def test_every_model_the_policy_sends_a_job_to_has_a_profile_that_holds():
    jobs = policy_file.section("claude_lane")["jobs"]
    roles = policy_file.section("assistant_models").get("jobs") or {}
    named = {str(j["model"]) for j in jobs.values() if isinstance(j, dict) and j.get("model")}
    named |= {str(v) for j in roles.values() if isinstance(j, dict) and j.get("provider") == "claude"
              for k, v in j.items() if k in ("model", "conserve")}
    assert named and all(mp.profile(m) is not None for m in named), sorted(m for m in named if mp.profile(m) is None)
    for model in (OPUS, FABLE, SONNET, HAIKU, OLD):
        assert mp.profile(model).model == model


def test_no_job_states_a_models_capability_any_more():
    jobs = policy_file.section("claude_lane")["jobs"]
    assert not [name for name, job in jobs.items() if isinstance(job, dict) and "sampling" in job]


# -- thinking: the contract table ---------------------------------------------------------------------------

@pytest.mark.parametrize("model, asked, effort, sent", [
    # always thinks: off and budgets become adaptive, at any effort
    (OPUS, {"type": "disabled"}, "low", {"type": "adaptive"}),
    (OPUS, {"type": "enabled", "budget_tokens": 8000}, "high", {"type": "adaptive"}),
    (OPUS, {"type": "between_tools"}, "", {"type": "adaptive"}),
    (FABLE, {"type": "disabled"}, "", {"type": "adaptive"}),
    (OPUS, {"type": "adaptive", "display": "summarized"}, "", {"type": "adaptive", "display": "summarized"}),
    (OPUS, {"type": "enabled", "budget_tokens": 4000, "display": "summarized"}, "",
     {"type": "adaptive", "display": "summarized"}),
    # its own "off" is between_tools, alone, and only at high or below
    (SONNET, {"type": "disabled"}, "low", {"type": "between_tools"}),
    (SONNET, {"type": "disabled"}, "", {"type": "between_tools"}),              # its default effort is high
    (SONNET, {"type": "disabled"}, "xhigh", {"type": "adaptive"}),
    (SONNET, {"type": "between_tools", "display": "summarized"}, "medium", {"type": "between_tools"}),
    (SONNET, {"type": "between_tools"}, "max", {"type": "adaptive"}),
    (SONNET, {"type": "enabled", "budget_tokens": 2000}, "", {"type": "adaptive"}),
    # off is "disabled", at high or below
    (HAIKU, {"type": "disabled"}, "low", {"type": "disabled"}),
    (HAIKU, {"type": "disabled"}, "", {"type": "disabled"}),                    # its default effort is medium
    (HAIKU, {"type": "disabled"}, "high", {"type": "disabled"}),
    (HAIKU, {"type": "disabled"}, "xhigh", {"type": "adaptive"}),
    (HAIKU, {"type": "between_tools"}, "low", {"type": "disabled"}),
    (HAIKU, {"type": "enabled", "budget_tokens": 2000}, "", {"type": "adaptive"}),
    # the older model still takes a budget, and off at any effort
    (OLD, {"type": "enabled", "budget_tokens": 2000}, "", {"type": "enabled", "budget_tokens": 2000}),
    (OLD, {"type": "disabled"}, "max", {"type": "disabled"}),
    (OLD, {"type": "adaptive"}, "", {"type": "adaptive"}),
])
def test_thinking_is_sent_as_the_final_model_accepts_it(model, asked, effort, sent):
    assert fit(model, thinking=asked, effort=effort)["thinking"] == sent


def test_a_request_that_names_no_thinking_gets_none():
    assert "thinking" not in fit(OPUS) and "thinking" not in fit(HAIKU, effort="max")


def test_an_effort_that_is_not_on_the_ladder_does_not_show_off_to_be_allowed():
    assert fit(HAIKU, thinking={"type": "disabled"}, effort="extreme")["thinking"] == {"type": "adaptive"}


def test_the_effort_is_read_from_the_body_or_beside_it_else_the_models_default():
    found = mp.profile(SONNET)
    assert mp.effort_of(req(SONNET, effort="low"), found) == "low"
    assert mp.effort_of({**req(SONNET), "output_config": {"effort": "max"}}, found) == "max"
    assert mp.effort_of(req(SONNET), found) == "high" and mp.effort_of({"extra_body": "junk"}, found) == "high"
    assert fit(SONNET, thinking={"type": "disabled"}, output_config={"effort": "max"})["thinking"] == {"type": "adaptive"}


# -- sampling and a forced tool -------------------------------------------------------------------------------

@pytest.mark.parametrize("model, kept", [(OPUS, False), (FABLE, False), (SONNET, False), (HAIKU, False), (OLD, True)])
def test_sampling_parameters_are_dropped_only_for_a_model_that_takes_none(model, kept):
    sent = fit(model, temperature=0.2, top_p=0.9, top_k=40)
    assert all((knob in sent) is kept for knob in ("temperature", "top_p", "top_k"))


@pytest.mark.parametrize("model, forced_ok", [(OPUS, False), (FABLE, False), (SONNET, False), (HAIKU, True), (OLD, True)])
def test_a_forced_tool_becomes_auto_only_where_it_is_refused(model, forced_ok):
    forced = {"type": "tool", "name": "emit", "disable_parallel_tool_use": True}
    sent = fit(model, tool_choice=forced)["tool_choice"]
    assert sent == (forced if forced_ok else {"type": "auto", "disable_parallel_tool_use": True})
    any_tool = fit(model, tool_choice={"type": "any"})["tool_choice"]
    assert any_tool == ({"type": "any"} if forced_ok else {"type": "auto"})
    for free in ({"type": "auto"}, {"type": "none"}):
        assert fit(model, tool_choice=dict(free))["tool_choice"] == free


# -- what it never does ------------------------------------------------------------------------------------------

def test_the_request_it_was_given_is_never_changed_and_nothing_else_of_it_is():
    asked = req(OPUS, effort="low", thinking={"type": "disabled"}, temperature=0.0,
                tool_choice={"type": "tool", "name": "emit"}, system="s", tools=[{"name": "emit"}])
    before = copy.deepcopy(asked)
    sent, changes = mp.normalized(asked, job="ouroboros:plan")
    assert asked == before
    assert {k: sent[k] for k in ("model", "max_tokens", "messages", "system", "tools", "extra_body")} == {
        k: before[k] for k in ("model", "max_tokens", "messages", "system", "tools", "extra_body")}
    assert len(changes) == 3 and "always thinks" in changes[0] and "temperature dropped" in changes[1]
    assert "tool_choice tool 'emit' -> auto" in changes[2]


def test_a_request_that_already_fits_is_sent_as_asked_with_nothing_said(caplog):
    asked = req(OPUS, effort="high", thinking={"type": "adaptive"}, tool_choice={"type": "auto"})
    with caplog.at_level("INFO", logger=mp.logger.name):
        sent, changes = mp.normalized(asked)
    assert sent == asked and changes == [] and caplog.text == ""


def test_a_model_without_a_profile_is_sent_as_asked_and_said_once(caplog):
    asked = req("qwen3-coder-ov:30b", thinking={"type": "disabled"}, temperature=0.2, tool_choice={"type": "any"})
    with caplog.at_level("INFO", logger=mp.logger.name):
        first = mp.normalized(asked)
        second = mp.normalized(asked)
    assert first == (asked, []) == second
    assert caplog.text.count("no profile for model 'qwen3-coder-ov:30b'") == 1
    assert mp.normalized({"messages": []}) == ({"messages": []}, [])           # no model at all


def test_each_change_is_said_once_per_model_with_the_job_that_asked(caplog):
    with caplog.at_level("INFO", logger=mp.logger.name):
        for _ in range(3):
            mp.normalized(req(OPUS, temperature=0.1), job="ouroboros:generate")
    said = [r.getMessage() for r in caplog.records]
    assert said == ["[ModelProfile] claude-opus-5-5 (ouroboros:generate): temperature dropped "
                    "(this model takes no sampling parameters)"]


# -- a profile that does not hold ----------------------------------------------------------------------------------

@pytest.mark.parametrize("broken, why", [
    ({"thinking": [], "sampling": True, "forced_tool_choice": True}, "thinking names no mode"),
    ({"thinking": ["adaptive"], "thinking_off": "disabled", "sampling": True, "forced_tool_choice": True},
     "is not one of its thinking modes"),
    ({"thinking": ["adaptive"], "default_effort": "extreme", "sampling": True, "forced_tool_choice": True},
     "is not an effort"),
    ({"thinking": ["adaptive"], "thinking_off_max_effort": "loud", "sampling": True, "forced_tool_choice": True},
     "is not an effort"),
    ({"thinking": ["adaptive"], "sampling": "no", "forced_tool_choice": True}, "sampling is true or false"),
    ({"thinking": ["adaptive"], "sampling": True}, "forced_tool_choice is true or false"),
    ({"sampling": True, "forced_tool_choice": True}, "KeyError"),
])
def test_a_profile_that_does_not_hold_changes_nothing_and_says_why(monkeypatch, caplog, broken, why):
    monkeypatch.setattr(policy_file, "section", lambda name: {"m": broken} if name == "model_profiles" else {})
    asked = req("m", temperature=0.5, thinking={"type": "disabled"})
    with caplog.at_level("WARNING", logger=mp.logger.name):
        assert mp.profile("m") is None and mp.normalized(asked) == (asked, [])
    assert "does not hold" in caplog.text and (why in caplog.text or why == "KeyError")


def test_an_unreadable_policy_changes_nothing_and_never_raises(monkeypatch, caplog):
    def unreadable(name):
        raise OSError("policy unreadable")
    monkeypatch.setattr(policy_file, "section", unreadable)
    asked = req(OPUS, temperature=0.5)
    with caplog.at_level("WARNING", logger=mp.logger.name):
        assert mp.normalized(asked) == (asked, []) and mp.normalized(asked) == (asked, [])
    assert caplog.text.count("model_profiles could not be read (OSError)") == 1


def test_a_model_that_cannot_think_off_without_a_ceiling_and_one_with_no_adaptive_mode(monkeypatch):
    profiles = {"budget-only": {"thinking": ["enabled", "disabled"], "thinking_off": "disabled", "sampling": True,
                                "forced_tool_choice": True},
                "budget-always": {"thinking": ["enabled"], "sampling": True, "forced_tool_choice": True}}
    monkeypatch.setattr(policy_file, "section", lambda name: profiles if name == "model_profiles" else {})
    assert fit("budget-only", thinking={"type": "adaptive"})["thinking"] == {"type": "enabled"}
    assert fit("budget-only", thinking={"type": "disabled"}, effort="max")["thinking"] == {"type": "disabled"}
    assert fit("budget-always", thinking={"type": "disabled"})["thinking"] == {"type": "enabled"}
    assert mp.profile("") is None


# -- at the two places a Claude request is assembled ---------------------------------------------------------------

def test_the_assistants_request_is_sent_as_its_model_accepts(monkeypatch):
    """The live defect: the voice job asks ``thinking: disabled``; its heavier
    fallback model cannot turn thinking off that way."""
    from backend.core import claude_lane_transport as clt
    body = {"model": SONNET, "messages": [{"role": "user", "content": "hi"}]}
    assert clt.how_asked("voice_fast:turn")["thinking"] == "disabled"
    assert clt.request_from(body, "voice_fast:turn")["thinking"] == {"type": "between_tools"}
    assert clt.request_from({**body, "model": HAIKU}, "voice_fast:turn")["thinking"] == {"type": "disabled"}
    assert clt.request_from({**body, "model": OPUS}, "voice_fast:turn")["thinking"] == {"type": "adaptive"}


def test_the_engines_request_fits_the_model_an_operator_pinned(monkeypatch):
    """The other live defect: a pin replaces the model and the tier's settings
    are not applied, so the caller's temperature and thinking budget reached
    a model that takes neither."""
    from backend.core.ouroboros.governance import metered_claude as mc
    monkeypatch.setattr(mc, "operator_pin", lambda: OPUS)
    with mc.purpose("generate"):
        sent = mc.as_tiered(req(HAIKU, temperature=0.2, thinking={"type": "enabled", "budget_tokens": 4000},
                                tool_choice={"type": "any"}))
    assert sent["model"] == OPUS and "temperature" not in sent
    assert sent["thinking"] == {"type": "adaptive"} and sent["tool_choice"] == {"type": "auto"}


def test_a_tier_that_moves_to_another_model_is_fitted_to_that_one(monkeypatch):
    from backend.core.ouroboros.governance import metered_claude as mc
    monkeypatch.setattr(mc, "operator_pin", lambda: "")
    with mc.purpose("plan"):
        sent = mc.as_tiered(req(mc.default_model(), temperature=0.7, tool_choice={"type": "tool", "name": "plan"}))
    assert sent["model"] == OPUS and "temperature" not in sent and sent["tool_choice"] == {"type": "auto"}
    assert sent["thinking"] == {"type": "adaptive"}


# -- each change is said in words (what mutation testing showed was unpinned) ---------------------------------

@pytest.mark.parametrize("model, fields, effort, said", [
    (SONNET, {"thinking": {"type": "disabled"}}, "low",
     ["thinking disabled -> between_tools (this model's way to not think)"]),
    (SONNET, {"thinking": {"type": "between_tools", "display": "summarized"}}, "low",
     ["thinking between_tools: its other fields dropped (off takes none)"]),
    (SONNET, {"thinking": {"type": "between_tools"}}, "low", []),
    (SONNET, {"thinking": {"type": "disabled"}}, "max",
     ["thinking disabled -> adaptive (it cannot be off at effort max)"]),
    (OPUS, {"thinking": {"type": "disabled"}}, "", ["thinking disabled -> adaptive (this model always thinks)"]),
    (OPUS, {"thinking": {"type": "enabled", "budget_tokens": 9}}, "",
     ["thinking enabled -> adaptive (its budget is not taken)"]),
    (OPUS, {"thinking": {"type": "interleaved"}}, "", ["thinking interleaved -> adaptive"]),
    (OPUS, {"thinking": {}}, "", ["thinking unnamed -> adaptive"]),
    (OPUS, {"tool_choice": {"type": "any"}}, "",
     ["tool_choice any -> auto (this model does not take a forced tool: the prompt must ask for it)"]),
    (OPUS, {"tool_choice": {"type": "tool"}}, "",
     ["tool_choice tool -> auto (this model does not take a forced tool: the prompt must ask for it)"]),
    (OPUS, {"top_p": 0.9, "top_k": 5}, "", ["top_p, top_k dropped (this model takes no sampling parameters)"]),
])
def test_what_was_changed_is_said_exactly(model, fields, effort, said):
    assert mp.normalized(req(model, effort=effort, **fields))[1] == said


def test_off_is_allowed_at_any_effort_where_the_model_names_no_ceiling():
    free = mp.Profile(model="m", thinking=("enabled", "disabled"), thinking_off="disabled")
    assert mp._off_allowed(free, "max") is True and mp._off_allowed(free, "") is True
    assert (free.sampling, free.forced_tool_choice, free.default_effort) == (True, True, "")
    never = mp.Profile(model="m", thinking=("adaptive",))
    assert mp._off_allowed(never, "low") is False


def test_a_change_is_said_again_after_a_reset_and_a_policy_problem_is_a_warning(caplog, monkeypatch):
    with caplog.at_level("INFO", logger=mp.logger.name):
        mp.normalized(req(OPUS, temperature=0.1))
        mp.reset_for_tests()
        mp.normalized(req(OPUS, temperature=0.1))
    assert len([r for r in caplog.records if "temperature dropped" in r.getMessage()]) == 2
    assert all(r.levelname == "INFO" for r in caplog.records)
    caplog.clear()
    monkeypatch.setattr(policy_file, "section", lambda name: {"m": {"thinking": []}})
    with caplog.at_level("INFO", logger=mp.logger.name):
        mp.profile("m")
    assert [r.levelname for r in caplog.records] == ["WARNING"]
