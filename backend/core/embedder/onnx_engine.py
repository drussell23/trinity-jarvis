"""The model itself: ONNX Runtime and its tokenizer, both read from one folder.

Imported by the embedder's own process and by nothing else: the point of that
process is that nobody else holds a model.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Sequence

import numpy as np
import onnxruntime
from tokenizers import Tokenizer

from backend.core.embedder.lanes import Interrupted
from backend.core.embedder.space import SpaceUnavailable, VectorSpace

WEIGHTS, TOKENIZER = "model_optimized.onnx", "tokenizer.json"


@dataclass(frozen=True)
class Tokens:
    ids: Sequence[int]
    type_ids: Sequence[int]

    @property
    def tokens(self) -> int:
        return len(self.ids)


class RunStopper:
    """Ends one run, whether or not it has begun."""

    def __init__(self) -> None:
        self.options = onnxruntime.RunOptions()

    def ask(self) -> None:
        self.options.terminate = True


class OnnxEngine:
    def __init__(self, folder: Path, how: Dict[str, Any]) -> None:
        files = [Path(folder) / WEIGHTS, Path(folder) / TOKENIZER]
        self.space = VectorSpace.from_files(files, **how)
        self._tokenizer = Tokenizer.from_file(str(files[1]))
        self._tokenizer.enable_truncation(self.space.max_tokens)
        self._tokenizer.no_padding()
        self._session = onnxruntime.InferenceSession(str(files[0]), providers=["CPUExecutionProvider"])
        self._inputs = {i.name for i in self._session.get_inputs()}
        width = self._session.get_outputs()[0].shape[-1]
        if width != self.space.dim:
            raise SpaceUnavailable(f"{WEIGHTS} makes vectors of {width}, not {self.space.dim}")

    def encode(self, text: str) -> Tokens:
        # Half of a surrogate pair is legal in a str and not in a text: it becomes U+FFFD.
        whole = text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
        found = self._tokenizer.encode(whole)
        return Tokens(found.ids, found.type_ids)

    def stopper(self) -> RunStopper:
        return RunStopper()

    def run(self, batch: Sequence[Tokens], stop: RunStopper) -> List[np.ndarray]:
        feed = self._feed(batch)
        try:
            hidden = self._session.run(None, feed, stop.options)[0]
        except Exception as exc:
            if stop.options.terminate:
                raise Interrupted() from exc
            raise
        return list(self._pooled(hidden, feed["attention_mask"]))

    def _feed(self, batch: Sequence[Tokens]) -> Dict[str, np.ndarray]:
        shape = (len(batch), max(t.tokens for t in batch))
        feed = {n: np.zeros(shape, np.int64) for n in ("input_ids", "attention_mask", "token_type_ids")}
        for row, t in enumerate(batch):
            feed["input_ids"][row, :t.tokens] = t.ids
            feed["attention_mask"][row, :t.tokens] = 1
            feed["token_type_ids"][row, :t.tokens] = t.type_ids
        return {n: v for n, v in feed.items() if n in self._inputs or n == "attention_mask"}

    def _pooled(self, hidden: np.ndarray, mask: np.ndarray) -> np.ndarray:
        if self.space.pooling == "cls":
            rows = hidden[:, 0]
        else:
            weight = mask[..., None].astype(hidden.dtype)
            rows = (hidden * weight).sum(1) / weight.sum(1)
        if self.space.normalized:
            rows = rows / np.maximum(np.linalg.norm(rows, axis=1, keepdims=True), 1e-12)
        return rows.astype(np.float32)
