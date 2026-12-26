"""Split a shell command into simple commands, or refuse to.

This is deliberately not a shell parser. Anything it does not fully understand
(substitutions, heredocs, file redirects, loops, subshells) is reported as
opaque, and an opaque command is never used as evidence for a rule and is never
counted as covered by one.
"""

from __future__ import annotations

import re
import shlex

_HARMLESS_REDIRECT = re.compile(r"(?:\d?>&\d|(?:\d|&)?>>?[ \t]*/dev/null)(?=[\s;|&]|$)")
_KEYWORDS = frozenset(
    "for while until if then else elif fi do done case esac select function { } ! [[ (( coproc".split()
)
_ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*\+?=")
_DURATION = re.compile(r"^\d+(\.\d+)?[smhd]?$")


def split(command: str) -> list[str] | None:
    """Return the simple commands in ``command``, or None if it is opaque."""
    text = command.replace("\\\n", " ").strip()
    parts: list[str] = []
    buf: list[str] = []
    quote = ""
    i = 0
    while i < len(text):
        c = text[i]
        if quote == "'":
            buf.append(c)
            if c == "'":
                quote = ""
            i += 1
            continue
        if c == "\\":
            buf.append(text[i : i + 2])
            i += 2
            continue
        if c == "`" or (c == "$" and text[i + 1 : i + 2] in ("(", "'")):
            return None
        if quote == '"':
            buf.append(c)
            if c == '"':
                quote = ""
            i += 1
            continue
        if c in "'\"":
            quote = c
            buf.append(c)
            i += 1
            continue
        at_word_start = not buf or buf[-1][-1].isspace()
        if at_word_start:
            m = _HARMLESS_REDIRECT.match(text, i)
            if m:
                i = m.end()
                continue
            if c == "#":
                return None
        if c in "<>()":
            return None
        if c in ";|&\n":
            parts.append("".join(buf))
            buf = []
            two = text[i : i + 2]
            i += 2 if two in ("&&", "||", "|&") else 1
            continue
        buf.append(c)
        i += 1
    if quote:
        return None
    parts.append("".join(buf))

    out = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        toks = tokens(part)
        if not toks or toks[0] in _KEYWORDS or _ASSIGNMENT.match(toks[0]):
            return None
        out.append(_strip_wrappers(part))
    return out or None


def tokens(simple: str) -> list[str]:
    try:
        return shlex.split(simple)
    except ValueError:
        return []


def _strip_wrappers(part: str) -> str:
    """Drop ``time``, ``nohup`` and plain ``timeout N``, as Claude Code does."""
    while True:
        words = part.split(None, 2)
        if len(words) > 1 and words[0] in ("time", "nohup") and not words[1].startswith("-"):
            part = part.split(None, 1)[1]
        elif len(words) > 2 and words[0] == "timeout" and _DURATION.match(words[1]):
            part = words[2]
        else:
            return part
