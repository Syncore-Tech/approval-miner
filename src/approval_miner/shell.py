"""Split a shell command into simple commands, or refuse to.

This is deliberately not a shell parser. Anything it does not fully understand
(substitutions, heredocs, file redirects, loops, subshells) is reported as
opaque, and an opaque command is never used as evidence for a rule and is never
counted as covered by one.
"""

from __future__ import annotations

import posixpath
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
        part = _strip_wrappers(part)
        toks = tokens(part)
        # Checked after stripping, so that nothing can hide behind a wrapper.
        if not toks or toks[0] in _KEYWORDS or _ASSIGNMENT.match(toks[0]):
            return None
        out.append(part)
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


_REDIRECT = re.compile(r"(?:\d|&)?(?:<<<|<<-?|<>|>>|>\||[<>])&?[ \t]*[^\s;|&<>()]*")
# The usual way to pass a long message: "$(cat <<'EOF' ... EOF)". Its body is plain
# text. Other heredocs are left alone, since cutting too much would hide commands.
_MESSAGE = re.compile(r"""(?<=[ =]")\$\(cat <<'(\w+)'\n.*?^\1\n[ \t]*\)(?=")""", re.S | re.M)
# Commands whose arguments are files, so that ``cat $F`` could be any file.
_TAKES_FILES = frozenset(
    "cat head tail sort uniq grep rg wc diff cmp ls stat du file less more nl cut tee sed awk find".split()
)
_SEPARATORS = re.compile(r"&&|\|\||\|&|[;|&\n`(){}]")
_WRAPPERS = frozenset(
    """time timeout nice nohup stdbuf command builtin noglob nocorrect xargs env exec setsid flock ionice
    watch busybox toybox""".split()
)


def fragments(command: str) -> list[str]:
    """Every piece of ``command`` that could possibly run by itself.

    The opposite of ``split``: it never gives up, ignores quoting, and returns
    too much rather than too little. Used only to find out what a refusal covers.
    """
    text = _MESSAGE.sub("", command).replace("\\\n", " ")
    pieces = [text]
    for version in (text, _REDIRECT.sub(" ", text), text.replace("#", "\n")):
        pieces += _SEPARATORS.split(version)
    return [p for p in dict.fromkeys(x.strip().lstrip("$").strip() for x in pieces) if p]


def forms(simple: str) -> list[str]:
    """``simple`` with leading words dropped that a permission check may ignore."""
    out = []
    versions = [simple, _REDIRECT.sub(" ", simple), simple.split("#", 1)[0]]
    # The same words, written with other spacing or quoting.
    versions += [" ".join(v.split()) for v in versions] + [" ".join(tokens(v)) for v in versions]
    versions.append(" ".join(re.sub(r"[\"'\\]", "", simple).split()))
    for text in versions:
        text = text.strip()
        while text and text not in out:
            out.append(text)
            words = text.split()
            first = words[0]
            if first in _WRAPPERS:
                # Where a wrapper's own arguments end is unclear, so try every place.
                rest = words[1:]
                out += [" ".join(rest[i:]) for i in range(1, len(rest))]
            elif not (first in _KEYWORDS or _ASSIGNMENT.match(first)):
                break
            text = text[len(first) :].strip()
    return out


def paths(command: str, cwd: str) -> list[str]:
    """Every absolute path the words of ``command`` could stand for.

    A word with an expansion is cut there and ends in ``*``.
    """
    command = _MESSAGE.sub("", command)
    words = [w for w in re.split(r"[\s<>;|&()`\"'=,]+", command) if w] + _shell_words(command)
    bases = [cwd]
    for before, word in zip(words, words[1:], strict=False):
        if before in ("cd", "pushd", "-C"):
            bases += [posixpath.join(b, posixpath.expanduser(word)) for b in bases]
        if len(bases) > 16:
            break
    # A word that starts with an expansion says nothing about where it points. It
    # matters only where a file is expected.
    any_file = bool(re.search(r"[<>]\s*[\"']?[$*?`]", command)) or any(
        f.split()[0] in _TAKES_FILES and re.search(r"[$*?]", f) for f in fragments(command)
    )
    out = []
    for word in dict.fromkeys(words):
        word = posixpath.expanduser(word)
        literal = re.split(r"[*?\[{$]", word, maxsplit=1)[0]
        if not literal:
            if any_file and word:
                out.append("/*")  # could be anywhere
            continue
        for base in bases:
            full = normalize(posixpath.join(base, literal))
            if literal.endswith("/") and full != "/":
                full += "/"
            out.append(full if literal == word else full + "*")
    return list(dict.fromkeys(out))


def normalize(path: str) -> str:
    """Like ``normpath``, which would keep a double slash at the start."""
    return re.sub(r"^/+", "/", posixpath.normpath(path))


def _shell_words(command: str) -> list[str]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    words = []
    try:
        words.extend(lexer)
    except ValueError:
        pass  # an open quote; keep the words before it
    return words
