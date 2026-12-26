import json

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


def _codex(reviewer, args, output):
    t = "2026-12-01T00:00:00Z"
    return [
        {"timestamp": t, "type": "session_meta", "payload": {"id": "c1", "cwd": PROJECT}},
        {
            "timestamp": t,
            "type": "turn_context",
            "payload": {"cwd": PROJECT, "approval_policy": "on-request", "approvals_reviewer": reviewer},
        },
        {
            "timestamp": t,
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "exec_command",
                "call_id": "x",
                "arguments": json.dumps(args),
            },
        },
        {
            "timestamp": t,
            "type": "response_item",
            "payload": {"type": "function_call_output", "call_id": "x", "output": output},
        },
    ]


def test_codex(tmp_path):
    escalated = {"cmd": "npm ci", "sandbox_permissions": "require_escalated"}
    for reviewer, args, output, want in [
        ("user", escalated, "done", "approved"),
        ("user", escalated, "exec command rejected by user", "refused"),
        ("auto_review", escalated, "done", "auto"),
        ("user", {"cmd": "npm ci"}, "done", "unknown"),
    ]:
        write_jsonl(tmp_path / "rollout-1.jsonl", _codex(reviewer, args, output))
        (got,) = codex_log.read(tmp_path)
        assert (got.decision, got.inferred, got.cwd) == (want, want == "approved", PROJECT)
