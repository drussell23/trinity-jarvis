# [Ouroboros] Modified by Ouroboros (op=op-01a16c41-) at 2026-10-24 04:55 UTC
# Reason: `backend/core/resilience/crdt.py` has no corresponding test module. CREATE `tests/test_crdt.py` containing focused tests

"""
CRDT Module Tests
=================

Tests for the Conflict-Free Replicated Data Types implementation.
"""

import asyncio
import json
import time
from unittest.mock import patch, MagicMock
from backend.core.resilience.crdt import (
    GCounter,
    PNCounter,
    LWWRegister,
    ORSet,
    LWWMap,
)


class TestGCounter:
    def test_increment(self):
        counter = GCounter(repo_id="test")
        result = counter.increment(5)
        assert result.value() == 5
        assert "test" in result.counts
        assert result.counts["test"] == 5

    def test_increment_negative_raises(self):
        counter = GCounter(repo_id="test")
        try:
            counter.increment(-1)
            assert False, "Should have raised ValueError"
        except ValueError:
            pass

    def test_merge(self):
        counter1 = GCounter(repo_id="test")
        counter2 = GCounter(repo_id="test")
        
        counter1 = counter1.increment(3)
        counter2 = counter2.increment(5)
        
        merged = counter1.merge(counter2)
        assert merged.value() == 5
        
    def test_merge_multiple_repos(self):
        counter1 = GCounter(repo_id="repo1")
        counter2 = GCounter(repo_id="repo2")
        
        counter1 = counter1.increment(3)
        counter2 = counter2.increment(5)
        
        merged = counter1.merge(counter2)
        assert merged.value() == 8

    def test_to_dict_from_dict(self):
        counter = GCounter(repo_id="test")
        counter = counter.increment(5)
        
        data = counter.to_dict()
        restored = GCounter.from_dict(data)
        
        assert restored.value() == 5
        assert restored.repo_id == "test"


class TestPNCounter:
    def test_increment(self):
        counter = PNCounter(repo_id="test")
        result = counter.increment(3)
        assert result.value() == 3

    def test_decrement(self):
        counter = PNCounter(repo_id="test")
        counter = counter.increment(5)
        result = counter.decrement(2)
        assert result.value() == 3


    def test_to_dict_from_dict(self):
        counter = PNCounter(repo_id="test")
        counter = counter.increment(5).decrement(2)
        
        data = counter.to_dict()
        restored = PNCounter.from_dict(data)
        
        assert restored.value() == 3
        assert restored.repo_id == "test"


class TestLWWRegister:
    def test_set_value(self):
        register = LWWRegister(repo_id="test")
        result = register.set("value1")
        assert result.value() == "value1"
        assert result.timestamp > 0

    def test_merge_later_timestamp(self):
        register1 = LWWRegister(repo_id="test")
        register2 = LWWRegister(repo_id="test")
        
        # Set values with different timestamps
        time.sleep(0.01)  # Ensure timestamp difference
        register1 = register1.set("value1")
        time.sleep(0.01)
        register2 = register2.set("value2")
        
        merged = register1.merge(register2)
        assert merged.value() == "value2"


    def test_merge_same_timestamp(self):
        register1 = LWWRegister(repo_id="repo1")
        register2 = LWWRegister(repo_id="repo2")
        
        # Same timestamp, different repo IDs - tie-break by repo ID
        time.sleep(0.01)
        register1 = register1.set("value1")
        time.sleep(0.01)
        register2 = register2.set("value2")
        
        merged = register1.merge(register2)
        assert merged.value() == "value2"

    def test_to_dict_from_dict(self):
        register = LWWRegister(repo_id="test")
        register = register.set("test_value")
        
        data = register.to_dict()
        restored = LWWRegister.from_dict(data)
        
        assert restored.value() == "test_value"
        assert restored.timestamp == data["timestamp"]
        assert restored.repo_id == "test"


class TestORSet:
    def test_add(self):
        s = ORSet(repo_id="test")
        result = s.add("element1")
        assert "element1" in result.elements
        assert len(result.elements["element1"]) == 1

    def test_remove_nonexistent(self):
        s = ORSet(repo_id="test")
        result = s.remove("nonexistent")
        assert result.contains("nonexistent") is False

    def test_add_then_remove(self):
        s = ORSet(repo_id="test")
        s = s.add("element1")
        s = s.remove("element1")
        assert s.contains("element1") is False

    def test_add_remove_and_readd(self):
        s = ORSet(repo_id="test")
        s = s.add("element1")
        s = s.remove("element1")
        s = s.add("element1")
        assert s.contains("element1") is True

    def test_merge_with_element(self):
        s1 = ORSet(repo_id="test1")
        s2 = ORSet(repo_id="test2")
        
        s1 = s1.add("element1")
        s2 = s2.add("element2")
        
        merged = s1.merge(s2)
        assert merged.contains("element1") is True
        assert merged.contains("element2") is True
        

    def test_to_dict_from_dict(self):
        s = ORSet(repo_id="test")
        s = s.add("element1")
        s = s.remove("element1")
        
        data = s.to_dict()
        restored = ORSet.from_dict(data)
        
        assert restored.contains("element1") is False
        assert restored.repo_id == "test"


class TestLWWMap:
    def test_set_value(self):
        m = LWWMap(repo_id="test")
        result = m.set("key1", "value1")
        assert result.get("key1") == "value1"

    def test_delete_key(self):
        m = LWWMap(repo_id="test")
        m = m.set("key1", "value1")
        m = m.delete("key1")
        
        assert m.get("key1") is None

    def test_merge_maps(self):
        m1 = LWWMap(repo_id="test")
        m2 = LWWMap(repo_id="test")
        
        m1 = m1.set("key1", "value1")
        m2 = m2.set("key2", "value2")
        
        merged = m1.merge(m2)
        assert merged.get("key1") == "value1"
        assert merged.get("key2") == "value2"

    def test_merge_maps_with_timestamp_conflict(self):
        # Set values with different timestamps for same key
        m1 = LWWMap(repo_id="test")
        m2 = LWWMap(repo_id="test")
        
        m1 = m1.set("key1", "value1")
        time.sleep(0.01)  # Ensure timestamp difference
        m2 = m2.set("key1", "value2")
        
        merged = m1.merge(m2)
        assert merged.get("key1") == "value2"

    def test_to_dict_from_dict(self):
        m = LWWMap(repo_id="test")
        m = m.set("key1", "value1")
        
        data = m.to_dict()
        restored = LWWMap.from_dict(data)
        
        assert restored.get("key1") == "value1"
        assert restored.repo_id == "test"

    def test_value_excludes_none(self):
        m = LWWMap(repo_id="test")
        m = m.set("key1", "value1")
        m = m.delete("key1")
        
        result_dict = m.value()
        assert "key1" not in result_dict


class TestImportSmoke:
    def test_module_import(self):
        # This tests that all the imports work without errors
        from backend.core.resilience.crdt import (
            CRDT,
            GCounter,
            PNCounter,
            LWWRegister,
            ORSet,
            LWWMap,
            CRDTStateManager,
            get_crdt_state_manager,
            shutdown_crdt_state_manager,
        )
        
        assert CRDT is not None
        assert GCounter is not None
        assert PNCounter is not None
        assert LWWRegister is not None
        assert ORSet is not None
        assert LWWMap is not None
        assert CRDTStateManager is not None
        assert get_crdt_state_manager is not None
        assert shutdown_crdt_state_manager is not None