"""Copyleft code stays optional and out of anything JARVIS ships, whatever licence JARVIS takes.

JARVIS is proprietary while the repository is private (the operator,
2026-11-30: the Apache-2.0 decision is held). This boundary is the part that
holds under ANY licence chosen later: a GPL or AGPL package bundled into a
build would decide that licence for JARVIS.

``THIRD_PARTY_NOTICES.md`` records the copyleft dependencies and the rule;
``backend/core/license_boundary.py`` reads metadata and source; this holds the
record to the code:

* every copyleft distribution installed beside JARVIS is listed, as the kind
  of copyleft its own metadata says it is (a new one cannot arrive unnoticed);
* a strong-copyleft distribution (GPL, AGPL) is declared exactly where its row
  says, never in a requirement file installed unconditionally, and imported
  exactly where its row says, each import optional -- JARVIS runs without it,
  and a distributed build leaves it out.
"""
from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

from backend.core import license_boundary as lb

ROOT = Path(__file__).resolve().parents[2]
NOTICES = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
ROWS = lb.documented(NOTICES)
STRONG_ROWS = {n: r for n, r in ROWS.items() if r.kind == lb.STRONG}

def tracked(*patterns: str) -> List[str]:
    out = subprocess.run(["git", "ls-files", "-z", "--", *patterns], cwd=ROOT, capture_output=True, check=True)
    return [p for p in out.stdout.decode().split("\0") if p and not p.startswith("archive/")]


def manifests() -> List[Tuple[str, str]]:
    paths = tracked("*requirements*.txt", "*requirements*.in", "requirements*.txt")
    return [(p, (ROOT / p).read_text(encoding="utf-8", errors="replace")) for p in sorted(set(paths))]


def first_party_sources() -> List[str]:
    return [p for p in tracked("*.py") if not p.startswith("tests/") and (ROOT / p).is_file()]


# -- the licence files are the operator's, never the engine's ------------------------------------

@pytest.mark.parametrize("rel", ["LICENSE", "LICENSE.md", "LICENSE.txt", "NOTICE", "NOTICE.md", "COPYING",
                                 "THIRD_PARTY_NOTICES.md", "backend/core/license_boundary.py",
                                 "tests/core/test_license_boundary.py"])
def test_the_licence_and_its_boundary_are_a_protected_zone(rel: str) -> None:
    """Ouroboros may never change what JARVIS is licensed as, nor the rule
    that keeps copyleft out of it: a licence file (present or not yet),
    the notices, this guard and the module it holds."""
    from backend.core.ouroboros.governance import protected_zones as pz
    violation = pz.zone_of(rel, ROOT)
    assert violation is not None and violation.zone == "licensing", rel


def test_the_boundary_is_not_a_ratchet_test() -> None:
    """Not run before every engine commit: it reads the packages installed on
    THIS host, and a host with another set (the engine's own WSL venv) would
    have every commit refused over a package nothing in the change touched."""
    from backend.core.ouroboros.governance import protected_zones as pz
    assert "tests/core/test_license_boundary.py" not in pz.manifest().ratchet_tests


def test_a_vendored_packages_licence_is_not_the_projects() -> None:
    from backend.core.ouroboros.governance import protected_zones as pz
    assert pz.zone_of("JARVIS-Apple/JARVISKit/Vendor/OnnxRuntimeBindings/LICENSE", ROOT) is None


# -- the record against what is installed ---------------------------------------------------------

def test_every_installed_copyleft_distribution_is_listed_as_its_kind() -> None:
    unlisted = {n: (licence, kind) for n, (licence, kind) in lb.installed().items()
                if kind and (n not in ROWS or ROWS[n].kind != kind)}
    assert not unlisted, f"copyleft not in THIRD_PARTY_NOTICES.md (or under the wrong kind): {unlisted}"


def test_every_row_is_the_kind_its_own_licence_says() -> None:
    assert ROWS, "the notices list nothing"
    assert {lb.STRONG, lb.WEAK} == {r.kind for r in ROWS.values()}
    wrong = {n: (r.licence, r.kind) for n, r in ROWS.items() if lb.classify(r.licence) != r.kind}
    assert not wrong


# -- strong copyleft: declared and imported only where the record says ----------------------------

@pytest.mark.parametrize("name", sorted(STRONG_ROWS))
def test_a_strong_copyleft_distribution_is_declared_exactly_where_its_row_says(name: str) -> None:
    assert lb.declared_in(manifests(), name) == set(STRONG_ROWS[name].declared_in)


def test_no_unconditional_requirement_file_names_strong_copyleft() -> None:
    unconditional = lb.unconditional_requirement_files(ROOT)
    assert ROOT / "deploy" / "requirements" / "requirements-core.txt" in unconditional
    texts = [(str(p.relative_to(ROOT)), p.read_text(encoding="utf-8")) for p in unconditional if p.is_file()]
    assert texts, "no unconditional requirement file found"
    for name, row in STRONG_ROWS.items():
        assert not lb.declared_in(texts, name)
        assert not {t for t, _ in texts} & set(row.declared_in)


def test_strong_copyleft_is_imported_exactly_where_recorded_and_only_optionally() -> None:
    modules: Dict[str, str] = {m: n for n, row in STRONG_ROWS.items() for m in lb.modules_of(row)}
    sites = [site for path in first_party_sources()
             for site in lb.import_sites((ROOT / path).read_text(encoding="utf-8", errors="replace"), path,
                                         sorted(modules))]
    for name, row in STRONG_ROWS.items():
        assert {s.path for s in sites if modules[s.module] == name} == set(row.imported_by), name
    required = [s for s in sites if not s.optional]
    assert not required, f"JARVIS would not start without these: {required}"


def test_a_distributed_build_leaves_out_exactly_the_strong_copyleft() -> None:
    assert lb.excluded_from_distribution(NOTICES) == sorted(STRONG_ROWS)
    assert {"ultralytics", "piper-tts"} <= set(lb.excluded_from_distribution(NOTICES))


# -- the parts ------------------------------------------------------------------------------------

@pytest.mark.parametrize("licence, kind", [
    ("AGPL-3.0", lb.STRONG), ("AGPL-3.0-only", lb.STRONG), ("GPL-3.0-or-later", lb.STRONG),
    ("GNU Affero General Public License v3 or later (AGPLv3+)", lb.STRONG), ("GPLv2", lb.STRONG),
    ("GNU General Public License v3 (GPLv3)", lb.STRONG),
    ("LGPL-2.1-or-later", lb.WEAK), ("LGPLv3", lb.WEAK), ("LGPL with exceptions", lb.WEAK),
    ("GNU Library or Lesser General Public License (LGPL)", lb.WEAK), ("MPL-2.0", lb.WEAK),
    ("Mozilla Public License 2.0 (MPL 2.0)", lb.WEAK), ("EPL-2.0", lb.WEAK), ("CDDL-1.0", lb.WEAK),
    ("MPL-2.0 AND MIT", lb.WEAK),                               # every term applies: the most restrictive
    ("MIT AND GPL-3.0-only", lb.STRONG),
    ("Apache-2.0 OR GPL-2.0-only", None),                       # a choice: the least restrictive
    ("GPL-2.0-only OR LGPL-2.1-only", lb.WEAK),
    ("MIT", None), ("Apache-2.0", None), ("BSD-3-Clause", None), ("", None), ("UNKNOWN", None),
])
def test_classify(licence: str, kind: str) -> None:
    assert lb.classify(licence) == kind


def test_canonical_names_compare_as_pip_compares_them() -> None:
    assert lb.canonical("Piper_TTS") == lb.canonical("piper.tts") == "piper-tts"


def test_declared_in_reads_requirement_lines_not_comments_or_options() -> None:
    files = [("a.txt", "ultralytics[export]>=8.0  # vision\n"),
             ("b.txt", "# ultralytics is optional\n-r ultralytics.txt\nultralytics-thop==2\n"),
             ("c.txt", "Ultralytics ; python_version >= '3.9'\n"),
             ("d.txt", "numpy\n")]
    assert lb.declared_in(files, "ultralytics") == {"a.txt", "c.txt"}
    assert lb.declared_in(files, "ultralytics-thop") == {"b.txt"}


def test_import_sites_tell_optional_from_required() -> None:
    source = textwrap.dedent("""
        import os
        try:
            from ultralytics import YOLO
        except ImportError:
            YOLO = None
        try:
            import piper
        except (ValueError, ModuleNotFoundError):
            piper = None
        try:
            import thop
        except ValueError:
            thop = None
        import ultralytics.engine
        from . import piper as local
        from .piper import voice
        def later():
            import piper.download
        class Model:
            import ultralytics
        try:
            import thop
        except:
            thop = None
        try:
            import os
        except ImportError:
            import piper
    """)
    sites = {(s.line, s.module, s.optional) for s in lb.import_sites(source, "x.py", ["ultralytics", "piper", "thop"])}
    assert sites == {(4, "ultralytics", True), (8, "piper", True), (12, "thop", False),
                     (15, "ultralytics", False), (19, "piper", True), (21, "ultralytics", False),
                     (23, "thop", True),                       # a bare except handles ImportError too
                     (29, "piper", False)}                     # the fallback itself is not guarded
    assert lb.import_sites(source, "x.py", []) == []
    assert lb.import_sites("import os\n", "y.py", ["piper"]) == []


def test_the_notices_table_is_read_by_its_headings_and_columns() -> None:
    text = textwrap.dedent("""
        ## Strong copyleft
        | Distribution | Licence | Modules | Declared in | Imported by |
        |---|---|---|---|---|
        | `a-b` | GPL-3.0 | `a_b` | `x.txt`, `y.txt` | `m.py` |
        | `z` | GPL-3.0 | `z` |
        ## Weak copyleft
        | `c` | MPL-2.0 | `c` | — | — |
        ## Native and vendored code
        | Component | Licence | Where |
        | `d` | MIT | `e` |
        | `f` | GPL | `g` | `h` | `i` |
    """)
    rows = lb.documented(text)
    assert set(rows) == {"a-b", "c"}
    assert rows["a-b"] == lb.Row("a-b", lb.STRONG, "GPL-3.0", ("a_b",), ("x.txt", "y.txt"), ("m.py",))
    assert rows["c"].kind == lb.WEAK and rows["c"].declared_in == ()


def test_the_unconditional_files_are_the_always_shards_and_the_synced_venv_files() -> None:
    from backend.core import body_environment
    from backend.core.ouroboros.cli import trinity_env
    files = lb.unconditional_requirement_files(ROOT)
    assert [ROOT / "deploy" / "requirements" / f for f in trinity_env.always_shard_files()] == files[:1]
    assert set(body_environment.synced_requirement_files()) <= set(files)


class _Meta:
    def __init__(self, **fields: object) -> None:
        self.fields = fields

    def get(self, key: str, default: object = None) -> object:
        return self.fields.get(key, default)

    def get_all(self, key: str) -> object:
        return self.fields.get(key)


class _Dist:
    def __init__(self, **fields: object) -> None:
        self.metadata = _Meta(**fields)


def test_a_distributions_licence_is_its_expression_then_its_field_then_its_classifiers() -> None:
    gpl = ["License :: OSI Approved :: GNU General Public License v3 (GPLv3)", "Programming Language :: Python"]
    assert lb.licence_of(_Dist(**{"License-Expression": "MIT", "License": "GPL", "Classifier": gpl})) == "MIT"
    assert lb.licence_of(_Dist(License="LGPLv3", Classifier=gpl)) == "LGPLv3"
    assert lb.licence_of(_Dist(License="UNKNOWN", Classifier=gpl)) == "GNU General Public License v3 (GPLv3)"
    assert lb.licence_of(_Dist(License="x" * 500, Classifier=gpl)) == "GNU General Public License v3 (GPLv3)"
    assert lb.licence_of(_Dist(License="line one\nline two", Classifier=None)) == ""


def test_a_rows_modules_are_what_its_distribution_installs_when_it_is_installed() -> None:
    import importlib.metadata as md
    try:
        md.distribution("piper-tts")
    except md.PackageNotFoundError:
        pytest.skip("piper-tts is not installed here")
    row = lb.Row("piper-tts", lb.STRONG, "GPL-3.0-or-later", ("not_its_module",), (), ())
    assert lb.modules_of(row) == ("piper",)
    absent = lb.Row("no-such-distribution", lb.STRONG, "GPL-3.0", ("its_module",), (), ())
    assert lb.modules_of(absent) == ("its_module",)
