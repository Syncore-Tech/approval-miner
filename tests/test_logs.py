import json

import pytest
from helpers import PROJECT, approved, claude_rows, refused, write_jsonl

from approval_miner import claude_log, codex_log


def test_claude_decisions(tmp_path):
    calls = [*approved("Bash", "npm test"), refused("Bash", "git push", "use a PR")]
    rows = list(claude_rows(calls))
    write_jsonl(tmp_path / "p/s.jsonl", rows)
    with (tmp_path / "p/s.jsonl").open("a") as f:
        f.write('{"type": "user", "mess')  # still being written
    got = list(claude_log.read(tmp_path))
    assert [(c.decision, c.reason) for c in got] == [("approved", ""), ("refused", "use a PR")]


def test_claude_without_recorded_decision_never_claims_approval(tmp_path):
    rows = list(claude_rows([*approved("Bash", "npm test"), refused("Bash", "git push")]))
    for r in rows:
        r.pop("permissionDecision", None)
    write_jsonl(tmp_path / "s.jsonl", rows)
    assert [c.decision for c in claude_log.read(tmp_path)] == ["unknown", "refused"]


def test_claude_automatic_decisions_are_not_human(tmp_path):
    rows = list(claude_rows(approved("Bash", "npm test")))
    rows[1]["permissionDecision"] = {"decision": "accept", "source": "config", "reasonType": "classifier"}
    write_jsonl(tmp_path / "s.jsonl", rows)
    assert [c.decision for c in claude_log.read(tmp_path)] == ["auto"]


ASK = {"cmd": "npm run a", "sandbox_permissions": "require_escalated", "justification": "ok?"}
RAN = "Chunk ID: fb0563\nWall time: 0.0000 seconds\nProcess exited with code 254\nOutput:\nnpm error"
ABORTED = "Wall time: 4.9 seconds\naborted by user"
FORBIDDEN = (
    "exec_command failed: CreateProcess { message: \"Rejected(\\\"`/bin/bash -lc 'npm run a'` rejected: "
    'policy forbids commands starting with `npm run`\\")" }'
)


@pytest.mark.parametrize(
    "reviewer, args, status, output, want",
    [
        # Row shapes captured from Codex 0.180.0.
        ("user", ASK, "failed", RAN, "approved"),
        ("user", ASK, "declined", ABORTED, "refused"),
        ("user", ASK, None, FORBIDDEN, "auto"),
        ("user", ASK, None, ABORTED, "unknown"),  # approved, then interrupted
        # Sessions without item_completed events.
        ("user", ASK, None, RAN, "approved"),
        ("user", ASK, None, "exec command rejected by user", "refused"),
        ("user", ASK, None, "something else", "unknown"),
        ("auto_review", ASK, "completed", RAN, "auto"),
        ("user", {"cmd": "npm run a"}, "completed", RAN, "unknown"),
    ],
)
def test_codex(tmp_path, reviewer, args, status, output, want):
    turn = {"cwd": PROJECT, "approval_policy": "on-request", "approvals_reviewer": reviewer}
    use = {"type": "function_call", "name": "exec_command", "call_id": "x", "arguments": json.dumps(args)}
    done = {"type": "item_completed", "item": {"type": "CommandExecution", "id": "x", "status": status}}
    rows = [("turn_context", turn), ("response_item", use)]
    rows += [("event_msg", done)] if status else []
    rows += [("response_item", {"type": "function_call_output", "call_id": "x", "output": output})]
    write_jsonl(
        tmp_path / "rollout-1.jsonl",
        [{"timestamp": "2026-12-01T00:00:00Z", "type": k, "payload": v} for k, v in rows],
    )
    (got,) = codex_log.read(tmp_path)
    assert (got.decision, got.inferred, got.cwd) == (want, want == "approved", PROJECT)
