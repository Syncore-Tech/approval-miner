import json

import pytest
from helpers import approved, claude_rows, refused, write_jsonl

from approval_miner.cli import main

LONG_AGO = "2020-01-01T00:00:00+00:00"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    calls = approved("Bash", *["npm test a", "npm test b"] * 5) + [refused("Bash", "git push", "PR first")]
    write_jsonl(tmp_path / "claude/projects/p/s.jsonl", claude_rows(calls, repo))
    # A forked session repeats earlier lines; they must not count twice.
    write_jsonl(tmp_path / "claude/projects/p/fork.jsonl", claude_rows(calls, repo))
    return repo


def answer(monkeypatch, *replies):
    it = iter(replies)
    monkeypatch.setattr("builtins.input", lambda _="": next(it))


def policy():
    return json.loads(open("approval-policy.json").read())


def save(data):
    open("approval-policy.json", "w").write(json.dumps(data))


def settings():
    return json.loads(open(".claude/settings.local.json").read())


def test_whole_life_of_a_rule(repo, monkeypatch, capsys):
    assert main(["scan"]) == 0
    assert "11 tool calls" in capsys.readouterr().out
    assert main(["propose"]) == 0
    assert policy()["rules"][0]["evidence"]["approved"] == 10
    # Proposed is not accepted.
    assert main(["apply", "--write"]) == 0
    assert not (repo / ".claude").exists()

    answer(monkeypatch, "a")
    assert main(["review"]) == 0
    assert main(["replay", "--accepted"]) == 0
    assert "10 of 11" in capsys.readouterr().out

    (repo / ".claude").mkdir()
    mine = {"model": "x", "permissions": {"allow": ["Bash(make)"], "deny": ["Read(.env)"]}}
    (repo / ".claude/settings.local.json").write_text(json.dumps(mine))
    assert main(["apply"]) == 0  # dry run
    assert settings() == mine
    assert main(["apply", "--write"]) == 0
    assert settings()["permissions"]["allow"] == ["Bash(make)", "Bash(npm test *)"]
    assert main(["apply", "--write"]) == 0  # running twice changes nothing
    assert settings()["permissions"]["allow"] == ["Bash(make)", "Bash(npm test *)"]

    data = policy()
    data["rules"][0]["expires"] = LONG_AGO
    save(data)
    assert main(["propose"]) == 0  # asked again, still known to be ours
    assert policy()["rules"][0]["status"] == "proposed"
    assert main(["apply", "--write"]) == 0
    assert settings() == mine


def test_a_rule_the_user_already_had_is_never_removed(repo, monkeypatch):
    main(["propose"])
    answer(monkeypatch, "a")
    main(["review"])
    (repo / ".claude").mkdir()
    (repo / ".claude/settings.local.json").write_text('{"permissions": {"allow": ["Bash(npm test *)"]}}')
    main(["apply", "--write"])
    data = policy()
    data["rules"][0]["expires"] = LONG_AGO
    save(data)
    main(["apply", "--write"])
    assert settings()["permissions"]["allow"] == ["Bash(npm test *)"]


def test_verdicts_survive_a_new_proposal(repo, monkeypatch):
    main(["propose"])
    answer(monkeypatch, "r")
    main(["review"])
    main(["propose"])
    assert [r["status"] for r in policy()["rules"]] == ["rejected"]


def test_review_can_edit_and_checks_the_edit(repo, monkeypatch):
    main(["propose"])
    answer(monkeypatch, "e", "Bash(*)", "e", "Bash(npm test a)", "a")
    main(["review"])
    assert policy()["rules"][0]["rule"] == "Bash(npm test a)"


def test_backtest(repo, capsys):
    assert main(["backtest"]) == 0
    assert "Learned 1 rules from 8 older prompts" in capsys.readouterr().out


def test_codex_output_skips_exact_rules_and_foreign_files(repo, monkeypatch, capsys):
    main(["propose"])
    data = policy()
    data["rules"][0]["status"] = "accepted"
    data["rules"].append({**data["rules"][0], "rule": "Bash(python x.py)"})
    save(data)
    assert main(["apply", "--codex-rules", "x.rules", "--write"]) == 0
    text = (repo / "x.rules").read_text()
    assert 'prefix_rule(pattern=["npm", "test"], decision="allow")' in text and "python" not in text
    (repo / "x.rules").write_text("# mine")
    assert main(["apply", "--codex-rules", "x.rules", "--write"]) == 2


def test_broken_settings_are_left_alone(repo, monkeypatch):
    main(["propose"])
    (repo / ".claude").mkdir()
    (repo / ".claude/settings.local.json").write_text("{ // comment\n}")
    assert main(["apply", "--write"]) == 2
    assert (repo / ".claude/settings.local.json").read_text() == "{ // comment\n}"
