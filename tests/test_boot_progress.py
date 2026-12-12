# [Ouroboros] Modified by Ouroboros (op=op-01a16a12-) at 2026-10-23 18:46 UTC
# Reason: `backend/core/ouroboros/cli/boot_progress.py` has no corresponding test module. CREATE `tests/test_boot_progress.py` con

from __future__ import annotations
import json
import os
import time
from dataclasses import replace
import pytest
from backend.core.ouroboros.cli.boot_progress import (
    BootStage,
    Progress,
    boot_progress_enabled,
    history_path,
    max_samples,
    overrun_tolerance,
    overrun_grace_s,
    progress_ceiling,
    min_boot_s,
    observed_boot_durations,
    record_boot_duration,
    expected_boot_s,
    _finite_seconds,
    log_size,
    read_log_tail,
    make_progress,
)

class TestBootProgress:

    def test_finite_seconds_handles_nan(self):
        assert _finite_seconds(float('nan')) == 0.0

    def test_finite_seconds_handles_inf(self):
        assert _finite_seconds(float('inf')) == 0.0

    def test_finite_seconds_handles_negative(self):
        assert _finite_seconds(-1.0) == 0.0

    def test_finite_seconds_handles_valid_input(self):
        assert _finite_seconds(42.5) == 42.5

    def test_finite_seconds_handles_invalid_input(self):
        assert _finite_seconds('invalid') == 0.0

    def test_boot_progress_enabled_default_true(self):
        assert boot_progress_enabled() is True

    def test_boot_progress_enabled_env_false(self, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_BOOT_PROGRESS_ENABLED', 'false')
        assert boot_progress_enabled() is False

    def test_boot_progress_enabled_env_true(self, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_BOOT_PROGRESS_ENABLED', 'true')
        assert boot_progress_enabled() is True

    def test_history_path_default(self):
        assert history_path() == '.jarvis/boot_durations.json'

    def test_history_path_env_set(self, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_BOOT_HISTORY_PATH', '/custom/path')
        assert history_path() == '/custom/path'

    def test_max_samples_default(self):
        assert max_samples() == 40

    def test_max_samples_env_set(self, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_BOOT_HISTORY_MAX', '100')
        assert max_samples() == 100

    def test_max_samples_env_invalid(self, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_BOOT_HISTORY_MAX', 'invalid')
        assert max_samples() == 40

    def test_overrun_tolerance_default(self):
        assert overrun_tolerance() == 0.25

    def test_overrun_tolerance_env_set(self, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_BOOT_OVERRUN_TOLERANCE', '0.5')
        assert overrun_tolerance() == 0.5

    def test_overrun_tolerance_env_invalid(self, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_BOOT_OVERRUN_TOLERANCE', 'invalid')
        assert overrun_tolerance() == 0.25

    def test_overrun_grace_s_default(self):
        assert overrun_grace_s() == 3.0

    def test_overrun_grace_s_env_set(self, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_BOOT_OVERRUN_GRACE_S', '5.0')
        assert overrun_grace_s() == 5.0

    def test_overrun_grace_s_env_invalid(self, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_BOOT_OVERRUN_GRACE_S', 'invalid')
        assert overrun_grace_s() == 3.0

    def test_progress_ceiling_default(self):
        assert progress_ceiling() == 0.97

    def test_progress_ceiling_env_set_high(self, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_BOOT_PROGRESS_CEILING', '0.99')
        assert progress_ceiling() == 0.99

    def test_progress_ceiling_env_set_low(self, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_BOOT_PROGRESS_CEILING', '0.4')
        assert progress_ceiling() == 0.5

    def test_progress_ceiling_env_invalid(self, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_BOOT_PROGRESS_CEILING', 'invalid')
        assert progress_ceiling() == 0.97

    def test_min_boot_s_default(self):
        assert min_boot_s() == 2.0

    def test_min_boot_s_env_set(self, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_MIN_BOOT_S', '3.0')
        assert min_boot_s() == 3.0

    def test_min_boot_s_env_invalid(self, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_MIN_BOOT_S', 'invalid')
        assert min_boot_s() == 2.0

    def test_observed_boot_durations_nonexistent_file(self):
        result = observed_boot_durations('/non/existent/file.json')
        assert result == []

    def test_observed_boot_durations_empty_file(self, tmp_path):
        file_path = tmp_path / 'empty.json'
        file_path.write_text(json.dumps({}))
        result = observed_boot_durations(str(file_path))
        assert result == []

    def test_observed_boot_durations_with_data(self, tmp_path):
        file_path = tmp_path / 'data.json'
        file_path.write_text(json.dumps({'durations': [10.0, 20.0, 30.0]}))
        result = observed_boot_durations(str(file_path))
        assert result == [10.0, 20.0, 30.0]

    def test_observed_boot_durations_filters_below_floor(self, tmp_path):
        file_path = tmp_path / 'data.json'
        file_path.write_text(json.dumps({'durations': [0.5, 10.0, 30.0]}))
        result = observed_boot_durations(str(file_path))
        assert result == [10.0, 30.0]

    def test_record_boot_duration_below_floor(self, tmp_path, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_BOOT_HISTORY_PATH', str(tmp_path / 'history.json'))
        record_boot_duration(1.0)  # Below floor of 2.0
        result = observed_boot_durations()
        assert result == []

    def test_record_boot_duration_above_floor(self, tmp_path, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_BOOT_HISTORY_PATH', str(tmp_path / 'history.json'))
        record_boot_duration(10.0)
        result = observed_boot_durations()
        assert result == [10.0]

    def test_expected_boot_s_no_history(self):
        assert expected_boot_s() is None

    def test_expected_boot_s_insufficient_history(self, tmp_path, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_BOOT_HISTORY_PATH', str(tmp_path / 'history.json'))
        record_boot_duration(10.0)
        result = expected_boot_s()
        assert result is None

    def test_expected_boot_s_with_history(self, tmp_path, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_BOOT_HISTORY_PATH', str(tmp_path / 'history.json'))
        record_boot_duration(10.0)
        record_boot_duration(20.0)
        record_boot_duration(30.0)
        result = expected_boot_s()
        assert result == 20.0

    def test_make_progress(self):
        progress = make_progress('/tmp/log.txt')
        assert isinstance(progress, Progress)
        assert progress.log_path == '/tmp/log.txt'

    def test_log_size_nonexistent_file(self):
        assert log_size('/non/existent/file.log') == 0

    def test_log_size_existing_file(self, tmp_path):
        file_path = tmp_path / 'test.log'
        file_path.write_text('test content')
        assert log_size(str(file_path)) == 12

    def test_read_log_tail_nonexistent_file(self):
        assert read_log_tail('/non/existent/file.log') == ''

    def test_read_log_tail_empty_file(self, tmp_path):
        file_path = tmp_path / 'test.log'
        file_path.touch()
        assert read_log_tail(str(file_path)) == ''

    def test_read_log_tail_with_content(self, tmp_path):
        file_path = tmp_path / 'test.log'
        file_path.write_text('test content')
        assert read_log_tail(str(file_path), since=0) == 'test content'

    def test_read_log_tail_since_offset(self, tmp_path):
        file_path = tmp_path / 'test.log'
        file_path.write_text('test content')
        assert read_log_tail(str(file_path), since=5) == 'content'

    def test_progress_observe_log_no_match(self):
        progress = Progress()
        progress.observe_log('no match here', now=time.time())
        assert progress._reached == 0

    def test_progress_observe_log_with_match(self):
        progress = Progress()
        progress.observe_log('[AegisPreflight]', now=10.0)
        assert progress._reached == 1
        assert progress._last_stage_at == 10.0

    def test_progress_overrun_s_no_history(self):
        progress = Progress()
        result = progress.overrun_s(20.0)
        assert result is None






    def test_progress_fraction_no_evidence_no_estimate(self):
        progress = Progress()
        result = progress.fraction(10.0)
        assert result is None

    def test_progress_fraction_with_evidence(self, tmp_path, monkeypatch):
        monkeypatch.setenv('JARVIS_OV_BOOT_HISTORY_PATH', str(tmp_path / 'history.json'))
        record_boot_duration(10.0)
        progress = Progress(expected_s=15.0)
        progress.observe_log('[AegisPreflight]', now=10.0)
        result = progress.fraction(10.0)
        assert result is not None

