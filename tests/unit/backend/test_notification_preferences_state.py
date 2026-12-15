"""NotificationHub keeps users' notification preferences in its own organ
state, beside its templates (2026-11-15): it kept them in the learning
database's ``user_preferences`` table, retired when that file became the
voiceprint only."""
from __future__ import annotations

import asyncio
import json

import pytest


@pytest.fixture
def hub_cls(tmp_path, monkeypatch):
    import unified_supervisor as us
    monkeypatch.setattr(us, "_ORGAN_STORAGE_ROOT", tmp_path / "organs")
    return us.NotificationHub, tmp_path / "organs" / "notifications" / "preferences.json"


def test_preferences_are_kept_and_a_new_hub_loads_them(hub_cls):
    Hub, path = hub_cls

    async def scenario():
        hub = Hub()
        await hub.set_user_preferences("operator", quiet_hours=(22, 7), opt_outs=["marketing"],
                                       channel_preferences={"voice": False})
        await hub.set_user_preferences("guest", frequency_limit={"email": 3})
        again = Hub()
        await again._load_persisted_preferences()
        return again._preferences
    loaded = asyncio.run(scenario())
    assert loaded["operator"].quiet_hours == (22, 7) and loaded["operator"].opt_outs == ["marketing"]
    assert loaded["operator"].channel_preferences == {"voice": False}
    assert loaded["guest"].frequency_limit == {"email": 3}               # every user kept, not the last
    envelope = json.loads(path.read_text())
    assert set(envelope["data"]) == {"operator", "guest"} and "_schema_version" in envelope


def test_no_file_or_a_damaged_one_starts_without_preferences(hub_cls):
    Hub, path = hub_cls

    async def load():
        hub = Hub()
        await hub._load_persisted_preferences()
        return hub._preferences, hub._preferences_loaded
    assert asyncio.run(load()) == ({}, True)
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    assert asyncio.run(load()) == ({}, True)
    path.write_text(json.dumps({"data": {"operator": "not a mapping", "": {}}}))
    assert asyncio.run(load()) == ({}, True)


def test_the_hub_never_reaches_the_learning_database():
    import inspect
    import unified_supervisor as us
    src = inspect.getsource(us.NotificationHub)
    assert "learning_database" not in src and "learn_preference" not in src and "get_preferences(" not in src
