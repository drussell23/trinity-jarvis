"""
speech_segments - JARVIS speaks a reply while it is still being written.

A reply was spoken only once it was whole: the model wrote all of it, then
all of it was rendered to audio, then it played -- about six seconds of
silence after "do I have any meetings tomorrow?" (2026-10-14: 1.0 s to
write, 2.1 s to render, 1.1 s of that fixed per render). Spoken a sentence
at a time, the first sentence plays while the second is written and
rendered.

* ``SentenceSplitter`` turns a stream of model tokens into sentences (it
  came from the audio pipeline, ``backend/audio/conversation_pipeline``,
  which re-exports it); ``sentences`` splits finished text by the same rule.
* ``voice_while_writing`` consumes a token stream: when the command's voice
  is a client (backend.core.command_identity), each finished sentence is
  said as soon as it is written, and the text voiced is recorded on the
  command, so its end does not say the reply again. The host's own speakers
  take the reply whole, as before -- their announcement queue has several
  workers and would not keep a reply's sentences in order.

  When the user talks over the reply (``backend.core.command_cancel``), the
  wait for the model's next words is cut off where it is, the model's stream
  is CLOSED -- its HTTP connection released, not left to the garbage
  collector -- no further sentence is said, and
  :class:`~backend.core.command_cancel.CommandInterrupted` is raised; what
  was said before is already recorded as voiced.

* A reply ends on a complete thought. A model stopped by its token cap (or
  its time budget, ``deadline``) leaves the sentence it was writing
  unfinished -- "And you can also" -- and the end of the stream used to say it
  anyway, and record it as said. The stream's last piece now says why it
  ended (:class:`Ended`, from the model's finish reason); after a cut the
  unfinished sentence is neither said nor kept, and the reply closes on the
  last complete one. A reply cut before any sentence was complete raises
  :class:`UnfinishedReply`: the caller's own fallback answers instead of
  silence.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import inspect
import time
from typing import Any, AsyncIterator, Awaitable, Callable, List, Optional, Tuple, Union

logger = logging.getLogger(__name__)

# A sentence ends at ., ! or ? followed by whitespace.
_SENTENCE_END = re.compile(r'(?<=[.!?])\s+')
# A piece closes a sentence when it ends at ., ! or ? -- past any closing
# quotes or brackets ('He said "yes."').
_CLOSES = re.compile(r'[.!?]["\'”’)\]]*\s*$')


def closes(text: str) -> bool:
    """Whether *text* ends a sentence."""
    return bool(_CLOSES.search(text or ""))


#: Finish reasons that mean the model ended its answer itself (OpenAI-style
#: chat completions and llama.cpp; Anthropic's stop_reason). Every other
#: reported reason -- "length", "max_tokens", "content_filter", "pause_turn",
#: "refusal", our own DEADLINE -- is a cut. These are the providers' protocol
#: words, not tunables.
_FINISHED = frozenset({"stop", "end_turn", "stop_sequence", "tool_calls", "tool_use", "function_call", "eos"})

#: The reason a reply ended when its time budget ran out (``voice_while_writing``).
DEADLINE = "deadline"


class Ended(str):
    """A model stream's last piece: text-free, it says why the stream ended
    (*reason*, the provider's finish reason; "" when it reported none). A
    consumer that only joins text is unaffected by it."""

    reason: str

    def __new__(cls, reason: Optional[str] = "") -> "Ended":
        piece = super().__new__(cls, "")
        piece.reason = str(reason or "").strip().lower()
        return piece

    @property
    def cut(self) -> bool:
        """Whether the model was stopped before it ended its answer. A stream
        that reported no reason is not known to be cut, and is taken as it
        was written."""
        return cut_short(self.reason)


def cut_short(reason: Optional[str]) -> bool:
    """Whether finish *reason* means the answer was stopped before its end."""
    reason = str(reason or "").strip().lower()
    return bool(reason) and reason not in _FINISHED


class UnfinishedReply(Exception):
    """The reply was cut (*reason*) before any sentence of it was complete:
    there is nothing whole to say. *withheld*: what had been written."""

    def __init__(self, reason: str, withheld: str) -> None:
        super().__init__(f"cut ({reason}) before a sentence was complete: {withheld[:80]!r}")
        self.reason = reason
        self.withheld = withheld


class _Break(str):
    """A piece of a stream that says: what came before it is a whole thing
    to say -- whatever its punctuation. A writer that knows a line is done
    (the fast brain's "say" argument, once its closing quote arrives) need
    not wait for the stream to end for it to be heard. It is text-free."""


#: The one end-of-sentence mark (see :class:`_Break`).
BREAK = _Break("")


def _min_sentence_chars() -> int:
    """Shortest piece said on its own ("8 a.m." must not be one); a typo is the default."""
    try:
        return max(1, int(os.getenv("JARVIS_SPEECH_MIN_SENTENCE_CHARS", "") or 10))
    except ValueError:
        return 10


class SentenceSplitter:
    """
    Accumulates LLM tokens until a sentence boundary, then yields complete
    sentences for TTS. This lets the user hear the first word at ~300-500ms
    instead of waiting for the full LLM response.
    """

    def __init__(self, min_sentence_len: int = 0):
        self._min_len = min_sentence_len or _min_sentence_chars()
        #: How the last stream split ended (its :class:`Ended`; None: it did not say).
        self.ended: Optional[Ended] = None
        #: The unfinished sentence a cut stream ended on, not yielded ("" if none).
        self.withheld = ""
        #: Sentences yielded by the last split.
        self.yielded = 0

    async def split(
        self, token_stream: AsyncIterator[str]
    ) -> AsyncIterator[str]:
        """
        Consume an async stream of tokens and yield complete sentences.
        Handles cases where sentence-ending punctuation arrives without
        trailing whitespace (common with token-by-token LLM streaming).
        A stream that ends cut (its :class:`Ended`) does not have its last,
        unfinished sentence yielded: it is kept on ``withheld``.
        """
        self.ended, self.withheld, self.yielded = None, "", 0
        async for sentence in self._split(token_stream):
            self.yielded += 1
            yield sentence

    async def _split(self, token_stream: AsyncIterator[str]) -> AsyncIterator[str]:
        buffer = ""

        async for token in token_stream:
            if isinstance(token, Ended):
                self.ended = token
                continue
            if token is BREAK:
                if buffer.strip():
                    yield buffer.strip()
                buffer = ""
                continue
            buffer += token

            # Check for sentence boundaries
            while True:
                match = _SENTENCE_END.search(buffer)
                if match and match.start() >= self._min_len:
                    sentence = buffer[:match.end()].strip()
                    buffer = buffer[match.end():]
                    if sentence:
                        yield sentence
                else:
                    # Check for punctuation at end of buffer followed by
                    # trailing whitespace (the regex doesn't match because
                    # there's no subsequent text yet).
                    stripped = buffer.rstrip()
                    if (
                        len(stripped) >= self._min_len
                        and stripped
                        and stripped[-1] in '.!?'
                        and len(buffer) != len(stripped)
                    ):
                        buffer = ""
                        yield stripped
                    break

        # Flush remaining buffer -- up to its last complete sentence when the
        # stream was cut while the model was still writing one.
        buffer = buffer.strip()
        if buffer:
            if self.ended is not None and self.ended.cut:
                buffer, self.withheld = _unfinished(buffer)
            if buffer:
                yield buffer


def _unfinished(text: str) -> Tuple[str, str]:
    """*text* split at its last sentence end: what is complete, and the
    sentence still being written after it ("" when *text* ends one)."""
    text = (text or "").strip()
    if closes(text):
        return text, ""
    last = None
    for last in _SENTENCE_END.finditer(text):
        pass
    if last is None:
        return "", text
    return text[:last.start()].strip(), text[last.end():].strip()


def closed(text: str, ended: Optional[Ended]) -> Tuple[str, str]:
    """*text* as it may be said, and what is withheld: the whole of it, or --
    when the stream that wrote it was cut (*ended*) -- up to its last complete
    sentence."""
    if ended is None or not ended.cut:
        return text, ""
    return _unfinished(text)


def sentences(text: str, min_sentence_len: int = 0) -> List[str]:
    """*text* as the sentences SentenceSplitter would yield, in order."""
    limit = min_sentence_len or _min_sentence_chars()
    out: List[str] = []
    rest = (text or "").strip()
    while rest:
        cut = next((m for m in _SENTENCE_END.finditer(rest) if m.start() >= limit), None)
        if cut is None:
            out.append(rest)
            break
        out.append(rest[:cut.start()].strip())
        rest = rest[cut.end():].strip()
    return [s for s in out if s]


#: What a sentence becomes before it is said: the text to say, or None (not said).
Revise = Callable[[str], Union[Optional[str], Awaitable[Optional[str]]]]


async def _revised(revise: Optional[Revise], sentence: str) -> Optional[str]:
    if revise is None:
        return sentence
    out: Any = revise(sentence)
    if inspect.isawaitable(out):
        out = await out
    return out


async def _within(next_piece: Awaitable[Any], deadline: Optional[float]) -> Any:
    """*next_piece*, awaited until *deadline* (``time.monotonic()``; None:
    no limit). Past it: ``asyncio.TimeoutError``, the wait cancelled."""
    if deadline is None:
        return await next_piece
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        close = getattr(next_piece, "close", None)
        if close is not None:
            close()                                    # never awaited: not left to warn
        raise asyncio.TimeoutError
    return await asyncio.wait_for(next_piece, remaining)


def _close_on(ended: Optional[Ended], withheld: str, complete: bool, source: str) -> None:
    """Report a reply that closed short of what was written, and refuse one
    that has nothing complete to say (:class:`UnfinishedReply`)."""
    if ended is None or not ended.cut:
        return
    if withheld:
        logger.info("[Speech] the reply was cut (%s) mid-sentence; it closes on its last complete "
                    "sentence, %r left unsaid (%s)", ended.reason, withheld[:60], source)
        from backend.core import turn_trace
        turn_trace.reply_closed(reason=ended.reason, unsaid=withheld, source=source)
    if not complete and (withheld or ended.reason == DEADLINE):
        raise UnfinishedReply(ended.reason, withheld)


async def voice_while_writing(chunks: AsyncIterator[str], *, source: str,
                              revise: Optional[Revise] = None,
                              deadline: Optional[float] = None) -> str:
    """What of *chunks* is said; on the way, each finished sentence is said to
    the command's client voice and recorded as voiced. Without a client voice
    the text is only collected (the end of the command says it).
    *revise*: what each sentence becomes before it is said -- its text, or
    None to leave it unsaid and out of the text returned
    (``conversation_grounding``: the user's own words handed back as an answer).

    The reply closes on a complete thought: when the stream ends cut (its
    :class:`Ended`) -- or *deadline* (``time.monotonic()``) passes, which
    closes the stream and is a cut too -- the sentence the model was still
    writing is neither said nor returned. Cut before any sentence was
    complete (or past *deadline* before anything was written):
    :class:`UnfinishedReply`.

    Stopped with the command (``command_cancel``): the stream is closed and
    CommandInterrupted raised. The stream is always closed before this returns.
    """
    from backend.core.command_cancel import current_cancel, race_iter
    from backend.core.command_identity import command_voice, note_voiced

    written: List[str] = []
    token = current_cancel()
    stream = chunks.__aiter__()
    end: List[Ended] = []

    async def tee() -> AsyncIterator[str]:
        # The wait for the model's next words is the part a stop cuts off:
        # raced, it is cancelled inside the provider's read -- and the part a
        # deadline cuts off, the same way.
        pieces = race_iter(stream)
        try:
            while True:
                try:
                    chunk = await _within(pieces.__anext__(), deadline)
                except StopAsyncIteration:
                    return
                except asyncio.TimeoutError:
                    end[:] = [Ended(DEADLINE)]
                    yield end[0]
                    return
                if isinstance(chunk, Ended):
                    end[:] = [chunk]
                    yield chunk
                elif chunk is BREAK:
                    yield chunk
                elif chunk:
                    written.append(chunk)
                    yield chunk
        finally:
            aclose_pieces = getattr(pieces, "aclose", None)
            if aclose_pieces is not None:
                await aclose_pieces()

    sentences_out = None
    try:
        if command_voice.get() is None:
            async for _ in tee():
                pass
            said, withheld = closed("".join(written), end[0] if end else None)
            _close_on(end[0] if end else None, withheld, bool(said.strip()), source)
            if revise is None:
                return said
            kept_quiet = [await _revised(revise, s) for s in sentences(said)]
            return " ".join(s for s in kept_quiet if s)

        from backend.core.supervisor.unified_voice_orchestrator import safe_say, spoken_form

        splitter = SentenceSplitter()
        sentences_out = splitter.split(tee())
        kept: List[str] = []
        async for sentence in sentences_out:
            if token is not None:
                token.checkpoint()
            revised = await _revised(revise, sentence)
            if not revised:
                continue
            sentence = revised
            kept.append(sentence)
            # An answer the user asked for is never a repeat to suppress.
            if await safe_say(spoken_form(sentence), source=source, skip_dedup=True):
                note_voiced(sentence)
            else:
                logger.info("[Speech] a written sentence was not voiced (%s): %s", source, sentence[:60])
        _close_on(splitter.ended, splitter.withheld, splitter.yielded > 0, source)
        if revise is not None:
            return " ".join(kept)
        return closed("".join(written), splitter.ended)[0]
    finally:
        # Deterministically, outermost first: an abandoned async generator is
        # only closed when the garbage collector gets to it, and until then
        # the model's stream holds its connection open.
        if sentences_out is not None:
            await sentences_out.aclose()
        aclose = getattr(stream, "aclose", None)
        if aclose is not None:
            await aclose()


__all__ = ["BREAK", "DEADLINE", "Ended", "SentenceSplitter", "UnfinishedReply", "closed", "closes",
           "cut_short", "sentences", "voice_while_writing"]
