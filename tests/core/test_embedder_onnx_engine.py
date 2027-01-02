"""The engine against a tiny real ONNX model: a table of vectors, one row per word."""
from __future__ import annotations

import numpy as np
import pytest

onnx = pytest.importorskip("onnx")
pytest.importorskip("onnxruntime")
tokenizers = pytest.importorskip("tokenizers")

from onnx import TensorProto, helper, numpy_helper  # noqa: E402

from backend.core.embedder import onnx_engine as oe  # noqa: E402
from backend.core.embedder.lanes import Interrupted  # noqa: E402
from backend.core.embedder.space import SpaceUnavailable  # noqa: E402

WORDS = {"[CLS]": 0, "[UNK]": 1, "red": 2, "blue": 3, "\ufffd": 4}
TABLE = np.array([[3, 4, 0], [0, 1, 0], [0, 0, 2], [6, 0, 8], [1, 1, 1]], np.float32)
HOW = dict(model_id="tiny", dim=3, normalized=True, max_tokens=4, pooling="cls")


def _write_model(path, rows):
    """hidden = table[input_ids]; padding is given a loud value, so a mask that is ignored shows."""
    nodes = [helper.make_node("Gather", ["table", "input_ids"], ["found"]),
             helper.make_node("Cast", ["attention_mask"], ["seen"], to=TensorProto.FLOAT),
             helper.make_node("Unsqueeze", ["seen", "last"], ["mask"]),
             helper.make_node("Sub", ["one", "mask"], ["pad"]),
             helper.make_node("Mul", ["pad", "loud"], ["noise"]),
             helper.make_node("Add", ["found", "noise"], ["hidden"])]
    fixed = [numpy_helper.from_array(rows, "table"), numpy_helper.from_array(np.array([2]), "last"),
             numpy_helper.from_array(np.array(1, np.float32), "one"),
             numpy_helper.from_array(np.array(1000, np.float32), "loud")]
    ins = [helper.make_tensor_value_info(n, TensorProto.INT64, ["b", "n"]) for n in ("input_ids", "attention_mask")]
    out = helper.make_tensor_value_info("hidden", TensorProto.FLOAT, ["b", "n", rows.shape[1]])
    graph = helper.make_graph(nodes, "tiny", ins, [out], fixed)
    onnx.save(helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)], ir_version=8), str(path))


@pytest.fixture
def folder(tmp_path):
    words = tokenizers.Tokenizer(tokenizers.models.WordLevel(WORDS, unk_token="[UNK]"))
    words.pre_tokenizer = tokenizers.pre_tokenizers.WhitespaceSplit()
    words.post_processor = tokenizers.processors.TemplateProcessing(single="[CLS] $A", special_tokens=[("[CLS]", 0)])
    words.enable_padding(length=9)  # as a downloaded tokenizer may be: the engine pads for itself
    words.save(str(tmp_path / oe.weights.TOKENIZER))
    _write_model(tmp_path / oe.weights.WEIGHTS, TABLE)
    return tmp_path


def _run(engine, *texts):
    return engine.run([engine.encode(t) for t in texts], engine.stopper())


def test_the_first_row_is_taken_and_brought_to_length_one(folder):
    [found] = _run(oe.OnnxEngine(folder, HOW), "red")
    assert found.dtype == np.float32 and np.allclose(found, [0.6, 0.8, 0])


def test_without_normalizing_the_numbers_are_the_models(folder):
    [found] = _run(oe.OnnxEngine(folder, {**HOW, "normalized": False}), "red")
    assert np.allclose(found, [3, 4, 0])


def test_the_mean_leaves_padding_out(folder):
    engine = oe.OnnxEngine(folder, {**HOW, "pooling": "mean", "normalized": False})
    short, long = _run(engine, "red", "red blue")
    assert np.allclose(short, TABLE[[0, 2]].mean(0)) and np.allclose(long, TABLE[[0, 2, 3]].mean(0))


def test_a_text_gets_the_same_vector_alone_and_in_a_batch(folder):
    engine = oe.OnnxEngine(folder, {**HOW, "pooling": "mean"})
    texts = ["red", "blue red blue", ""]
    assert np.allclose(np.array(_run(engine, *texts)), np.array([_run(engine, t)[0] for t in texts]))


def test_a_long_text_is_cut_and_a_short_one_is_not_padded(folder):
    engine = oe.OnnxEngine(folder, HOW)
    assert engine.encode("red " * 50).tokens == HOW["max_tokens"] and engine.encode("red").tokens == 2


def test_a_broken_character_is_read_as_the_replacement(folder):
    engine = oe.OnnxEngine(folder, HOW)
    assert list(engine.encode("red \ud800").ids) == [0, 2, WORDS["\ufffd"]]


def test_a_whole_emoji_is_left_as_it_is(folder):
    assert list(oe.OnnxEngine(folder, HOW).encode("\U0001f642").ids) == [0, WORDS["[UNK]"]]


def test_a_run_asked_to_end_is_interrupted_and_the_next_one_works(folder):
    engine = oe.OnnxEngine(folder, HOW)
    stop = engine.stopper()
    stop.ask()
    with pytest.raises(Interrupted):
        engine.run([engine.encode("red")], stop)
    assert len(_run(engine, "red")) == 1


def test_the_models_own_failure_is_not_an_interruption(folder):
    engine = oe.OnnxEngine(folder, HOW)
    with pytest.raises(Exception) as said:
        engine.run([oe.Tokens([99], [0])], engine.stopper())
    assert not isinstance(said.value, Interrupted)


def test_a_model_of_another_width_is_refused(folder):
    with pytest.raises(SpaceUnavailable, match="3, not 4"):
        oe.OnnxEngine(folder, {**HOW, "dim": 4})


def test_the_space_is_named_by_both_files(folder):
    before = oe.OnnxEngine(folder, HOW).space.weights_digest
    _write_model(folder / oe.weights.WEIGHTS, TABLE * 2)
    assert oe.OnnxEngine(folder, HOW).space.weights_digest != before


def test_a_batch_is_as_wide_as_its_longest_text_and_no_wider(folder):
    engine = oe.OnnxEngine(folder, HOW)
    feed = engine._feed([engine.encode("red"), engine.encode("red blue")])
    assert {a.shape for a in feed.values()} == {(2, 3)}
