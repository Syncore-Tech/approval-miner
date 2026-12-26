import itertools
import json
from datetime import UTC, datetime, timedelta

from approval_miner.model import APPROVED, REFUSED, Call

_ids = itertools.count()
NOW = datetime.now(UTC)
PROJECT = "/work/app"


def call(tool, value, decision=APPROVED, session="s1", days_ago=5, reason=""):
    key = {"Bash": "command", "WebFetch": "url"}.get(tool, "file_path")
    n = next(_ids)
    return Call(
        f"t{n}",
        "claude",
        session,
        NOW - timedelta(days=days_ago) + timedelta(seconds=n),
        PROJECT,
        tool,
        {key: value},
        decision,
        reason,
    )


def approved(tool, *values):
    """Each value approved once, spread over two sessions."""
    return [call(tool, v, session=f"s{i % 2}") for i, v in enumerate(values)]


def refused(tool, value, reason=""):
    return call(tool, value, REFUSED, reason=reason)


def claude_rows(calls, cwd=PROJECT):
    """The transcript lines Claude Code 2.1.358 writes for these calls."""
    for c in calls:
        base = {"sessionId": c.session, "cwd": str(cwd), "timestamp": c.time.isoformat()}
        yield {
            **base,
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": c.id, "name": c.tool, "input": c.input}],
            },
        }
        row = {**base, "type": "user"}
        if c.decision == APPROVED:
            row["permissionDecision"] = {
                "decision": "accept",
                "source": "user_temporary",
                "grantScope": "once",
            }
            text = "ok"
        else:
            row["permissionDecision"] = {"decision": "reject", "source": "user_reject"}
            text = (
                "The user doesn't want to proceed with this tool use. The tool use was rejected (eg. if it "
                "was a file edit, the new_string was NOT written to the file). "
            )
            text += f"To tell you how to proceed, the user said:\n{c.reason}" if c.reason else "STOP"
        row["message"] = {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": c.id, "content": text}],
        }
        yield row


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
