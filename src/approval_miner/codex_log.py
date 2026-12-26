"""Read Codex rollouts (~/.codex/sessions/**/rollout-*.jsonl).

Codex records that a command was declined, but not that one was approved. An
approval is inferred only when a command asked to leave the sandbox, the turn's
reviewer was the user, and the log shows that the command really ran. Anything
less is reported as unknown. A command already allowed by one of your Codex
rules looks the same as an approved one, so these calls are marked ``inferred``.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterator
from pathlib import Path

from .model import APPROVED, AUTO, REFUSED, UNKNOWN, Call, parse_time

_SHELL_TOOLS = ("exec_command", "shell_command", "shell")
_RAN = re.compile(r"(?:exited with code|exit code:?|exit_code\W+)\s*-?\d", re.I)


def read(root: Path) -> Iterator[Call]:
    files = [root] if root.is_file() else sorted(root.rglob("rollout-*.jsonl"))
    for path in files:
        yield from _read_file(path)


def _read_file(path: Path) -> Iterator[Call]:
    session, turn = path.stem, {}
    cwd = ""
    uses: dict[str, tuple[dict, dict, str]] = {}
    results: list[tuple] = []
    status: dict[str, str] = {}  # may come before or after the output
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            payload = row.get("payload") if isinstance(row, dict) else None
            if not isinstance(payload, dict):
                continue
            kind = row.get("type")
            if kind == "session_meta":
                session = str(payload.get("id") or session)
                cwd = str(payload.get("cwd") or cwd)
            elif kind == "turn_context":
                turn = payload
                cwd = str(payload.get("cwd") or cwd)
            elif kind == "event_msg":
                item = payload.get("item")
                if payload.get("type") == "item_completed" and isinstance(item, dict):
                    if item.get("type") == "CommandExecution":
                        status[str(item.get("id"))] = str(item.get("status"))
            elif kind != "response_item":
                continue
            elif payload.get("type") == "function_call" and payload.get("name") in _SHELL_TOOLS:
                try:
                    args = json.loads(payload.get("arguments") or "{}")
                except ValueError:
                    continue
                if isinstance(args, dict) and _command(args):
                    uses[str(payload.get("call_id"))] = (args, turn, str(args.get("workdir") or cwd))
            elif payload.get("type") == "function_call_output":
                call_id = str(payload.get("call_id"))
                time = parse_time(row.get("timestamp"))
                if call_id not in uses or time is None:
                    continue
                results.append((call_id, time, *uses.pop(call_id), _text(payload.get("output"))))
    for call_id, time, args, ctx, where, output in results:
        decision = _decide(args, ctx, output, status.get(call_id, ""))
        yield Call(
            id=call_id,
            agent="codex",
            session=session,
            time=time,
            cwd=where,
            tool="Bash",
            input={"command": _command(args)},
            decision=decision,
            inferred=decision == APPROVED,
        )


def _decide(args: dict, turn: dict, output: str, status: str) -> str:
    head = output[:400]
    if "policy forbids" in head or "rejected by user approval settings" in head:
        return AUTO
    if turn.get("approval_policy") == "never" or turn.get("approvals_reviewer") not in (None, "user"):
        return AUTO
    if status == "declined" or head.startswith("exec command rejected by user"):
        return REFUSED
    escalated = args.get("sandbox_permissions") == "require_escalated" or args.get(
        "with_escalated_permissions"
    )
    ran = status in ("completed", "failed") or (not status and bool(_RAN.search(head)))
    if escalated and ran and "aborted by user" not in head:
        return APPROVED
    return UNKNOWN


def _text(output: object) -> str:
    if isinstance(output, dict):
        output = output.get("content", output)
    return output if isinstance(output, str) else json.dumps(output)


def _command(args: dict) -> str:
    cmd = args.get("cmd") or args.get("command")
    if isinstance(cmd, list):
        cmd = [str(c) for c in cmd]
        if len(cmd) == 3 and cmd[0].rsplit("/", 1)[-1] in ("bash", "sh", "zsh") and cmd[1] in ("-c", "-lc"):
            return cmd[2]
        return shlex.join(cmd)
    return cmd if isinstance(cmd, str) else ""
