"""
shell_structure - a shell command as structure: what runs, joined how, and writing where.

A command JARVIS runs is never pasted into a shell as text. The text is
parsed into its structure -- simple commands (argument vectors), the
operators joining them, and the redirections each one makes -- and the
string a shell is finally given is RENDERED from that structure: every word
quoted (``shlex.quote``), every operator one of a closed set. Whatever the
text contained, the shell sees exactly the structure that was analysed:
a quote, a ``$(...)`` or a ``;`` inside a word stays inside that word.

(2026-11-11: the one existing Terminal helper interpolated the command into
an AppleScript string unescaped -- ``do script "{command}"`` -- so a quote in
the command ended the script's string.)

Why a lexer of its own rather than ``shlex.shlex(punctuation_chars=True)``:
that splitter forgets adjacency, so ``echo 2 > f`` (prints "2" into f) and
``echo 2> f`` (sends stderr to f) come out as the same tokens; and it forgets
quoting, so a quoted ``'*'`` and a wildcard ``*`` look alike. Both decide
what a command does. For a command with no operators, the words this lexer
produces are exactly ``shlex.split``'s (the reference; tested).

What is supported, and what is refused (with the reason, never guessed at):

* simple commands joined by ``|``, ``&&``, ``||`` and ``;``;
* redirections ``<``, ``>``, ``>>``, ``>|``, ``&>``, ``&>>``, with a file
  descriptor prefix (``2>``, ``2>>``) and duplication (``2>&1``, ``>&2``);
* environment assignments before a command (``LANG=C ls``) stay
  assignments;
* ``~`` at the start of an unquoted word is the home directory, and an
  unquoted wildcard (``*``, ``?``, ``[...]``) is expanded against the files
  that exist (relative to the working directory the caller gives); a pattern
  that matches nothing stays as written;
* refused: an unquoted ``$`` or backquote (variables and command
  substitution -- what they produce cannot be analysed before it runs),
  ``&`` (a background job outlives its bound), here-documents ``<<``,
  subshells and groups ``( ) { }``, and any other operator.

Python 3.9+, stdlib only. Parsing NEVER raises anything but
:class:`ShellStructureError`.
"""
from __future__ import annotations

import glob
import os
import shlex
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

#: Operators that join simple commands.
JOINERS = ("|", "||", "&&", ";")
#: Redirection operators, after an optional file-descriptor number.
REDIRECTS = ("<", ">", ">>", ">|", "&>", "&>>", ">&", "<&")
#: Redirections that WRITE their target (it is created or changed).
WRITES = (">", ">>", ">|", "&>", "&>>")
#: Of those, the ones that replace the target's contents.
TRUNCATES = (">", ">|", "&>")
#: Characters that begin an operator outside quotes.
_OPERATOR_CHARS = "|&;<>(){}"
_GLOB_CHARS = "*?["
#: Targets a write to which changes no file.
NULL_DEVICES = ("/dev/null", "/dev/stdout", "/dev/stderr")


class ShellStructureError(ValueError):
    """The command cannot be run as analysed structure; ``reason`` says why
    in words a user can act on."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Redirect:
    """One redirection: ``fd`` (None: the operator's default), ``op``, and
    its ``target`` -- a path, or for ``>&``/``<&`` a descriptor number."""

    op: str
    target: str
    fd: Optional[int] = None

    @property
    def writes(self) -> bool:
        return self.op in WRITES and self.target not in NULL_DEVICES

    @property
    def truncates(self) -> bool:
        return self.writes and self.op in TRUNCATES

    def render(self) -> str:
        prefix = "" if self.fd is None else str(self.fd)
        if self.op in (">&", "<&"):
            return f"{prefix}{self.op}{self.target}"
        return f"{prefix}{self.op} {shlex.quote(self.target)}"


@dataclass(frozen=True)
class SimpleCommand:
    """One program and its arguments, with its redirections."""

    argv: Tuple[str, ...]
    redirects: Tuple[Redirect, ...] = ()
    #: ``NAME=value`` assignments that precede the program.
    env: Tuple[Tuple[str, str], ...] = ()

    @property
    def program(self) -> str:
        return self.argv[0] if self.argv else ""

    def render(self, *, redirects: bool = True) -> str:
        words = [f"{name}={shlex.quote(value)}" for name, value in self.env]
        words.extend(shlex.quote(w) for w in self.argv)
        if redirects:
            words.extend(r.render() for r in self.redirects)
        return " ".join(words)


@dataclass(frozen=True)
class ShellPlan:
    """A command as structure: ``commands[i]`` is joined to ``commands[i+1]``
    by ``joiners[i]``."""

    commands: Tuple[SimpleCommand, ...]
    joiners: Tuple[str, ...] = ()

    def render(self) -> str:
        """The command a shell is given: every word quoted, every operator
        one of :data:`JOINERS` / :data:`REDIRECTS`."""
        parts: List[str] = []
        for index, command in enumerate(self.commands):
            parts.append(command.render())
            if index < len(self.joiners):
                parts.append(self.joiners[index])
        return " ".join(parts)

    @property
    def writes(self) -> Tuple[Redirect, ...]:
        """Every redirection that writes a file."""
        return tuple(r for c in self.commands for r in c.redirects if r.writes)

    @property
    def is_simple(self) -> bool:
        """One command, no redirection: the text is the structure."""
        return len(self.commands) == 1 and not self.commands[0].redirects


# -- the lexer ---------------------------------------------------------------------------

@dataclass
class _Word:
    text: str = ""
    #: Each character's quoting (True: it came from inside quotes or after a
    #: backslash) -- what decides whether ~ and wildcards are expanded.
    quoted: List[bool] = field(default_factory=list)
    #: The word touched the operator that follows it (``2>``: a descriptor).
    glued_to_next: bool = False

    def add(self, ch: str, quoted: bool) -> None:
        self.text += ch
        self.quoted.append(quoted)

    def assignment(self) -> Optional[Tuple[str, str]]:
        """``(name, value)`` when this is ``NAME=value`` with an unquoted name."""
        eq = self.text.find("=")
        name = self.text[:eq]
        if eq <= 0 or any(self.quoted[:eq + 1]) or not (name[0].isalpha() or name[0] == "_"):
            return None
        if not all(c.isalnum() or c == "_" for c in name):
            return None
        return name, self.text[eq + 1:]


_Token = Tuple[str, object]          # ("word", _Word) | ("op", str)


def _lex(command: str) -> List[_Token]:
    tokens: List[_Token] = []
    word: Optional[_Word] = None
    i, n = 0, len(command)

    def end_word(glued: bool = False) -> None:
        nonlocal word
        if word is not None:
            word.glued_to_next = glued
            tokens.append(("word", word))
            word = None

    while i < n:
        ch = command[i]
        if ch in " \t\n":
            end_word()
            i += 1
            continue
        if ch == "\\":
            if i + 1 >= n:
                raise ShellStructureError("the command ends with a lone backslash")
            word = word or _Word()
            if command[i + 1] != "\n":                      # backslash-newline continues the line
                word.add(command[i + 1], True)
            i += 2
            continue
        if ch == "'":
            close = command.find("'", i + 1)
            if close < 0:
                raise ShellStructureError("a single quote is not closed")
            word = word or _Word()
            for c in command[i + 1:close]:
                word.add(c, True)
            i = close + 1
            continue
        if ch == '"':
            word = word or _Word()
            i += 1
            while True:
                if i >= n:
                    raise ShellStructureError("a double quote is not closed")
                c = command[i]
                if c == '"':
                    i += 1
                    break
                if c == "\\" and i + 1 < n and command[i + 1] in '"\\$`\n':
                    if command[i + 1] != "\n":
                        word.add(command[i + 1], True)
                    i += 2
                    continue
                if c in "$`":
                    raise ShellStructureError(
                        "it uses a variable or command substitution ($ or a backquote), whose result "
                        "cannot be checked before it runs; write the value out instead")
                word.add(c, True)
                i += 1
            continue
        if ch in "$`":
            raise ShellStructureError(
                "it uses a variable or command substitution ($ or a backquote), whose result cannot "
                "be checked before it runs; write the value out instead")
        if ch == "#" and word is None:
            break                                                # a comment: the rest is not run
        if ch in _OPERATOR_CHARS:
            end_word(glued=True)
            j = i
            while j < n and command[j] in _OPERATOR_CHARS and (j - i) < 3:
                j += 1
            # longest known operator at i
            for length in range(j - i, 0, -1):
                op = command[i:i + length]
                if op in JOINERS or op in REDIRECTS or op in ("&", "<<", "<<<", "(", ")", "{", "}", ";;"):
                    break
            else:
                op = command[i]
            tokens.append(("op", op))
            i += len(op)
            continue
        word = word or _Word()
        word.add(ch, False)
        i += 1
    end_word()
    return tokens


def _refuse_op(op: str) -> ShellStructureError:
    reasons = {
        "&": "it runs something in the background, which would outlive the time limit",
        "<<": "it uses a here-document, which is not supported here",
        "<<<": "it uses a here-string, which is not supported here",
        "(": "it uses a subshell or group, which is not supported here",
        ")": "it uses a subshell or group, which is not supported here",
        "{": "it uses a group, which is not supported here",
        "}": "it uses a group, which is not supported here",
    }
    return ShellStructureError(reasons.get(op, f"it uses the operator {op!r}, which is not supported here"))


def _expand(word: _Word, cwd: str, *, expand: bool = True) -> List[str]:
    """The words *word* stands for: ~ and wildcards expanded where unquoted
    (*expand* False: as written -- for analysis, which must not depend on
    which files exist)."""
    text = word.text
    if not expand:
        return [text]
    if text.startswith("~") and not word.quoted[0]:
        slash = text.find("/")
        head = text if slash < 0 else text[:slash]
        if all(not q for q in word.quoted[:len(head)]):
            expanded = os.path.expanduser(head)
            if expanded != head:
                text = expanded + ("" if slash < 0 else text[slash:])
                word = _Word(text, [False] * len(text))
    if not any(c in _GLOB_CHARS and not q for c, q in zip(word.text, word.quoted)):
        return [text]
    pattern = "".join(glob.escape(c) if q else c for c, q in zip(word.text, word.quoted))
    base = pattern if os.path.isabs(pattern) else os.path.join(cwd, pattern)
    matches = sorted(glob.glob(base))
    if not matches:
        return [text]                                           # matches nothing: as written
    if os.path.isabs(pattern):
        return matches
    return [os.path.relpath(m, cwd) for m in matches]


def parse(command: str, *, cwd: Optional[str] = None, expand: bool = True) -> ShellPlan:
    """*command* as a :class:`ShellPlan`; :class:`ShellStructureError` when
    it cannot be run as analysed structure. *cwd* is where wildcards are
    matched (the working directory the command will run in); *expand* False
    leaves ~ and wildcards as written."""
    if not isinstance(command, str) or not command.strip():
        raise ShellStructureError("there is no command")
    where = cwd or os.getcwd()
    tokens = _lex(command)
    commands: List[SimpleCommand] = []
    joiners: List[str] = []
    argv: List[str] = []
    env: List[Tuple[str, str]] = []
    redirects: List[Redirect] = []
    index = 0

    def close_command(joiner: Optional[str]) -> None:
        nonlocal argv, redirects, env
        if not argv:
            if joiner is None and not commands:
                raise ShellStructureError("there is no command")
            named = joiner or (joiners[-1] if joiners else "a redirection")
            raise ShellStructureError(f"an operator ({named}) has no command on one side")
        commands.append(SimpleCommand(tuple(argv), tuple(redirects), tuple(env)))
        argv, redirects, env = [], [], []
        if joiner is not None:
            joiners.append(joiner)

    while index < len(tokens):
        kind, value = tokens[index]
        if kind == "word":
            word = value
            assert isinstance(word, _Word)
            nxt = tokens[index + 1] if index + 1 < len(tokens) else None
            if (word.glued_to_next and nxt is not None and nxt[0] == "op" and nxt[1] in REDIRECTS
                    and word.text.isdigit() and not any(word.quoted)):
                fd = int(word.text)                              # "2>": a descriptor, not an argument
                index += 1
                op = str(nxt[1])
            else:
                assigned = word.assignment() if not argv else None
                if assigned is not None:
                    env.append(assigned)
                else:
                    argv.extend(_expand(word, where, expand=expand))
                index += 1
                continue
        else:
            op, fd = str(value), None
        if op in JOINERS:
            close_command(op)
            index += 1
            continue
        if op not in REDIRECTS:
            raise _refuse_op(op)
        index += 1
        if index >= len(tokens) or tokens[index][0] != "word":
            raise ShellStructureError(f"the redirection {op!r} has no target")
        target_word = tokens[index][1]
        assert isinstance(target_word, _Word)
        index += 1
        if op in (">&", "<&"):
            if not target_word.text.isdigit():
                if op == ">&":                                   # csh-style ">& file" = &>
                    op = "&>"
                else:
                    raise ShellStructureError(f"the redirection {op!r} needs a descriptor number")
            if op in (">&", "<&"):
                redirects.append(Redirect(op, target_word.text, fd))
                continue
        targets = _expand(target_word, where, expand=expand)
        if len(targets) != 1:
            raise ShellStructureError(f"the redirection {op!r} names {len(targets)} files; it takes one")
        redirects.append(Redirect(op, targets[0], fd))
    if argv or redirects or not commands:
        close_command(None)
    elif joiners and joiners[-1] != ";":
        raise ShellStructureError(f"it ends with the operator {joiners[-1]!r}")
    elif joiners:
        joiners.pop()                                            # a trailing ";" ends the last command
    return ShellPlan(tuple(commands), tuple(joiners))


def words(command: str) -> Sequence[str]:
    """The words of an operator-free command, as this lexer reads them
    (``shlex.split`` is the reference for these)."""
    return [str(v.text) for k, v in _lex(command) if k == "word"]  # type: ignore[union-attr]


__all__ = ["JOINERS", "NULL_DEVICES", "REDIRECTS", "Redirect", "ShellPlan", "ShellStructureError",
           "SimpleCommand", "TRUNCATES", "WRITES", "parse", "words"]
