"""Read Claude Code transcripts (~/.claude/projects/**/*.jsonl).

Recent versions store who decided each call next to its result, for example
``"permissionDecision": {"decision": "accept", "source": "user_temporary"}``.
Where that is missing, a refusal can still be told from its text, but an
approval cannot, so such calls are reported as unknown rather than guessed.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

from .model import ALWAYS, APPROVED, AUTO, REFUSED, UNKNOWN, Call, parse_time

_SOURCES = {"user_temporary": APPROVED, "user_permanent": ALWAYS, "user_reject": REFUSED}
_REFUSAL = "The user doesn't want to proceed with this tool use."
_STOPPED = "this call was stopped while running"
_SAID = "the user said:"


def read(root: Path) -> Iterator[Call]:
    files = [root] if root.is_file() else sorted(root.rglob("*.jsonl"))
    for path in files:
        yield from _read_file(path)


def _read_file(path: Path) -> Iterator[Call]:
    uses: dict[str, dict] = {}
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                row = json.loads(line)
            except ValueError:
                continue  # a partly written last line
            if not isinstance(row, dict) or row.get("type") not in ("assistant", "user"):
                continue
            message = row.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use" and isinstance(block.get("input"), dict):
                    uses[block.get("id", "")] = block
                elif block.get("type") == "tool_result":
                    use = uses.pop(block.get("tool_use_id", ""), None)
                    time = parse_time(row.get("timestamp"))
                    if use is None or time is None:
                        continue
                    decision, reason = _decide(row, block)
                    yield Call(
                        id=use["id"],
                        agent="claude",
                        session=str(row.get("sessionId") or path.stem),
                        time=time,
                        cwd=str(row.get("cwd") or ""),
                        tool=str(use.get("name")),
                        input=use["input"],
                        decision=decision,
                        reason=reason,
                    )


def _decide(row: dict, block: dict) -> tuple[str, str]:
    text = _text(block.get("content"))
    reason = ""
    if text.startswith(_REFUSAL) and _SAID in text:
        reason = text.split(_SAID, 1)[1].strip()
    recorded = row.get("permissionDecision")
    if isinstance(recorded, dict):
        return _SOURCES.get(recorded.get("source"), AUTO), reason
    if text.startswith(_REFUSAL) and _STOPPED not in text:
        return REFUSED, reason
    return UNKNOWN, ""


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
    return ""
