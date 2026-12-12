"""Stand-ins the ASR-bias tests share: a small dictionary, and the policy's asr_bias section with overrides."""
from __future__ import annotations

import copy
from typing import Any, Dict

import pytest

from backend.core import policy_file

#: "note" and "finder" have nine words one letter away; "slack" one; "pal" is short.
LEXICON = frozenset("""note node nose vote mote rote dote tote cote lote
finder binder kinder finer funder fonder minder winder hinder tinder
slack black mail male pal preview safari home the cat sat""".split())


@pytest.fixture
def bias_policy(monkeypatch):
    """The shipped ``asr_bias`` section, as a dict a test may change."""
    real = policy_file.section
    section: Dict[str, Any] = copy.deepcopy(dict(real("asr_bias")))
    monkeypatch.setattr(policy_file, "section", lambda name: section if name == "asr_bias" else real(name))
    return section


@pytest.fixture
def lexicon(monkeypatch):
    from backend.voice import asr_bias_tiers as tiers
    monkeypatch.setattr(tiers, "lexicon", lambda: LEXICON)
    return LEXICON


@pytest.fixture
def ledgers(tmp_path, monkeypatch):
    """The calibration and drift ledgers, in a folder of the test's own."""
    from backend.voice import asr_bias_calibration as cal
    monkeypatch.setattr(cal, "ledger_path", lambda: tmp_path / cal.LEDGER)
    monkeypatch.setattr(cal, "drift_path", lambda: tmp_path / cal.DRIFT_LEDGER)
    monkeypatch.setattr(cal, "model_id", lambda: "model-1")
    cal.reset_noted()
    yield tmp_path
    cal.reset_noted()
