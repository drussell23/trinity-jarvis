"""A vector space is named by the files that make its vectors, not by a label."""
from __future__ import annotations

import dataclasses
import os

import pytest

from backend.core.embedder import space as sp


@pytest.fixture
def model(tmp_path):
    (tmp_path / "model.onnx").write_bytes(b"weights" * 1000)
    (tmp_path / "tokenizer.json").write_bytes(b'{"vocab": 1}')
    return tmp_path


def _files(folder):
    return [folder / "model.onnx", folder / "tokenizer.json"]


def _space(folder, **changed):
    fields = dict(model_id="m", dim=384, normalized=True, max_tokens=512, pooling="cls")
    return sp.VectorSpace.from_files(_files(folder), **{**fields, **changed})


def test_the_same_files_elsewhere_are_the_same_space(model, tmp_path_factory):
    other = tmp_path_factory.mktemp("copy")
    for f in _files(model):
        (other / f.name).write_bytes(f.read_bytes())
    assert _space(model) == _space(other)


@pytest.mark.parametrize("name", ["model.onnx", "tokenizer.json"])
def test_one_changed_byte_in_either_file_is_another_space(model, name):
    before = _space(model)
    raw = bytearray((model / name).read_bytes())
    raw[-1] ^= 1
    (model / name).write_bytes(bytes(raw))
    assert _space(model).weights_digest != before.weights_digest


def test_bytes_moved_from_one_file_to_the_next_do_not_look_the_same(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"12"), b.write_bytes(b"3")
    first = sp.weights_digest([a, b])
    a.write_bytes(b"1"), b.write_bytes(b"23")
    assert sp.weights_digest([a, b]) != first


@pytest.mark.parametrize("changed", [
    {"model_id": "n"}, {"dim": 385}, {"normalized": False}, {"max_tokens": 256}, {"pooling": "mean"}])
def test_every_field_is_part_of_the_digest(model, changed):
    assert _space(model, **changed).digest != _space(model).digest


def test_the_weights_are_part_of_the_digest(model):
    space = _space(model)
    assert dataclasses.replace(space, weights_digest="0" * 64).digest != space.digest


def test_a_missing_or_empty_file_is_no_space(model):
    (model / "tokenizer.json").write_bytes(b"")
    with pytest.raises(sp.SpaceUnavailable, match="tokenizer.json"):
        _space(model)
    os.unlink(model / "tokenizer.json")
    with pytest.raises(sp.SpaceUnavailable, match="tokenizer.json"):
        _space(model)


def test_no_files_is_no_space():
    with pytest.raises(sp.SpaceUnavailable):
        sp.weights_digest([])


def test_a_mismatch_is_an_error_that_names_both(model):
    ours, theirs = _space(model), _space(model, pooling="mean")
    ours.require(_space(model))
    with pytest.raises(sp.SpaceMismatch) as said:
        ours.require(theirs)
    assert ours.digest[:12] in str(said.value) and theirs.digest[:12] in str(said.value)


def test_a_key_holds_the_space_and_never_the_text(model):
    ours, theirs = _space(model), _space(model, pooling="mean")
    assert ours.key("hello") == ours.key("hello")
    assert len({ours.key("hello"), ours.key("hello "), theirs.key("hello")}) == 3
    assert isinstance(ours.key("hello"), bytes) and len(ours.key("hello")) == 32


def test_a_text_with_a_broken_character_still_has_its_own_key(model):
    space = _space(model)
    assert space.key("a\ud800") != space.key("a\ud801")
