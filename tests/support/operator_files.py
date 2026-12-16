"""Pictures a test attaches stand for the operator's own files (``image_egress``).

A test writes its attachments under pytest's temp folder, which
``image_egress`` refuses as one of JARVIS's own folders: an operator's file
is never approved from there. A test of attachment handling that is not a
test of that rule names its temp folder as the operator's with this fixture
(``pytestmark = pytest.mark.usefixtures("operator_files_in_tmp")`` and an
import of it). The rule itself is tested in ``tests/core/test_image_egress.py``.
"""
from __future__ import annotations

import pytest


@pytest.fixture
def operator_files_in_tmp(monkeypatch, tmp_path):
    """Files under *tmp_path* are the operator's; every other folder is judged as shipped."""
    from backend.core import image_egress

    real = image_egress._own_file
    inside = tmp_path.resolve()

    def own_file(path, own_roots):
        resolved = image_egress.Path(image_egress.os.path.realpath(image_egress.os.fspath(path)))
        return False if resolved == inside or inside in resolved.parents else real(path, own_roots)
    monkeypatch.setattr(image_egress, "_own_file", own_file)
    image_egress.reset_for_tests()
    yield
    image_egress.reset_for_tests()
