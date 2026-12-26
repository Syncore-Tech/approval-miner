import json

import pytest
from helpers import approved, call, claude_rows, refused, write_jsonl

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
    save({**data, "project": "/other"})  # another project must not replace these rules
    assert main(["apply", "--codex-rules", "x.rules", "--write"]) == 2
    (repo / "x.rules").write_text("# mine")
    assert main(["apply", "--codex-rules", "x.rules", "--write"]) == 2


def test_broken_settings_are_left_alone(repo, monkeypatch):
    main(["propose"])
    (repo / ".claude").mkdir()
    (repo / ".claude/settings.local.json").write_text("{ // comment\n}")
    assert main(["apply", "--write"]) == 2
    assert (repo / ".claude/settings.local.json").read_text() == "{ // comment\n}"


def test_rules_expire_after_the_policy_is_gone_or_the_project_moved(repo, monkeypatch):
    for change in ("deleted", "moved"):
        main(["propose"])
        answer(monkeypatch, "a")
        main(["review"])
        main(["apply", "--write"])
        assert settings()["permissions"]["allow"] == ["Bash(npm test *)"]
        data = policy()
        if change == "moved":
            ledger = repo / ".claude/settings.local.approval-miner.json"
            ledger.write_text(
                json.dumps({"rules": [{**json.loads(ledger.read_text())["rules"][0], "expires": LONG_AGO}]})
            )
            data["project"] = "/new/place"
        save({**data, "rules": []})
        main(["apply", "--write"])
        assert settings()["permissions"]["allow"] == []
        (repo / "approval-policy.json").unlink()


def test_a_later_refusal_suspends_an_accepted_rule(repo, tmp_path, monkeypatch, capsys):
    main(["propose"])
    answer(monkeypatch, "a")
    main(["review"])
    main(["apply", "--write"])
    main(["propose"])
    assert policy()["rules"][0]["status"] == "accepted"  # older refusals do not undo a verdict
    later = call("Bash", "npm test x | sort", "refused", days_ago=-1)
    write_jsonl(tmp_path / "claude/projects/p/later.jsonl", claude_rows([later], repo))
    capsys.readouterr()
    main(["propose"])
    assert "no longer accepted: Bash(npm test *)" in capsys.readouterr().out
    main(["apply", "--write"])
    assert "Bash(npm test *)" not in settings()["permissions"]["allow"]


@pytest.mark.parametrize(
    "text", ['{"permissions": null}', '{"permissions": []}', '{"permissions": {"allow": "abc"}}', "[]"]
)
def test_settings_of_the_wrong_shape_are_refused(repo, text):
    main(["propose"])
    (repo / ".claude").mkdir()
    (repo / ".claude/settings.local.json").write_text(text)
    assert main(["apply", "--write"]) == 2
    assert (repo / ".claude/settings.local.json").read_text() == text


@pytest.mark.parametrize("extra", [[], ["--all-projects"]])
def test_a_withdrawn_rule_goes_even_if_the_project_name_changed(repo, tmp_path, monkeypatch, extra):
    main(["propose"])
    answer(monkeypatch, "a")
    main(["review"])
    main(["apply", "--write"])
    ledger = repo / ".claude/settings.local.approval-miner.json"
    if not extra:
        ledger.write_text(ledger.read_text().replace(str(repo), "/old/name"))
    later = call("Bash", "npm test x", "refused", days_ago=-1)
    write_jsonl(tmp_path / "claude/projects/p/later.jsonl", claude_rows([later], repo))
    main(["propose", *extra])
    main(["propose", *extra])  # a second look must not forget the withdrawal
    main(["apply", "--write"])
    assert "Bash(npm test *)" not in settings()["permissions"]["allow"]


@pytest.mark.parametrize("text", ["[]", '{"rules": null}', '{"rules": [{"rule": "x"}]}'])
def test_a_damaged_ledger_is_reported(repo, text):
    main(["propose"])
    (repo / ".claude").mkdir()
    (repo / ".claude/settings.local.approval-miner.json").write_text(text)
    assert main(["apply", "--write"]) == 2
