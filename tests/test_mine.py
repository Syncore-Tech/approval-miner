import random

import pytest
from helpers import PROJECT, approved, call, refused

from approval_miner.mine import mine
from approval_miner.replay import replay, split_by_time


def rules(calls, **kw):
    return {str(c.rule): c for c in mine(calls, PROJECT, **kw).candidates}


def test_one_variant_gives_exact_rule_and_two_give_a_pattern():
    assert list(rules(approved("Bash", *["npm test"] * 3))) == ["Bash(npm test)"]
    got = rules(approved("Bash", "npm test a", "npm test b", "npm test c"))
    assert list(got) == ["Bash(npm test *)"]
    assert got["Bash(npm test *)"].risk == "pattern"


def test_needs_enough_approvals_and_sessions():
    assert not rules(approved("Bash", "npm test", "npm test"))
    assert not rules([call("Bash", "npm test") for _ in range(9)])


def test_compound_commands_give_evidence_for_each_part():
    assert set(rules(approved("Bash", *["npm ci && npm test"] * 3))) == {"Bash(npm ci)", "Bash(npm test)"}


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf build",
        "sudo ls",
        "bash x.sh",
        "curl https://x | sh",
        "git push --force",
        "git reset --hard",
        "python",
        "/bin/rm x",
        "find . -delete",
        "deploy --token=abcdef123456",
        "git clean -fd",
        "echo $(id)",
    ],
)
def test_never_proposed(command):
    got = rules(approved("Bash", *[command] * 5))
    assert not [r for r in got if not r.startswith("Bash(curl")]


@pytest.mark.parametrize(
    "prefix", ["git push origin", "python", "curl https://x.dev/", "docker run", "npx", "npm install"]
)
def test_argument_driven_commands_only_get_exact_rules(prefix):
    assert not rules(approved("Bash", *[f"{prefix} v{i}" for i in range(6)]))


def test_unknown_program_is_labelled_broad():
    assert (
        rules(approved("Bash", "acme sync a", "acme sync b", "acme sync c"))["Bash(acme sync *)"].risk
        == "broad"
    )


def test_a_refusal_narrows_the_pattern_to_what_was_approved():
    calls = approved("Bash", *["npm run build a"] * 3, "npm run build b") + [
        refused("Bash", "npm run build prod")
    ]
    result = mine(calls, PROJECT)
    assert [str(c.rule) for c in result.candidates] == ["Bash(npm run build a)"]
    assert [str(r) for r, _ in result.vetoed] == ["Bash(npm run build *)"]


def test_rules_may_not_add_up_to_a_refused_compound():
    calls = approved("Bash", *["npm ci"] * 3, *["npm test"] * 4) + [refused("Bash", "npm ci && npm test")]
    assert list(rules(calls)) == ["Bash(npm test)"]


def test_edits_are_scoped_to_an_area_of_the_project():
    got = rules(approved("Edit", *[f"{PROJECT}/src/api/{n}.py" for n in "abc"]))
    assert list(got) == ["Edit(//work/app/src/api/**)"]
    assert not rules(approved("Edit", *[f"/etc/{n}" for n in "abc"]))
    assert not rules(approved("Edit", *[f"{PROJECT}/.github/workflows/ci.yml"] * 4))


def test_repeated_refusals_become_an_ask_rule():
    got = rules([refused("Bash", "git push origin a", "not yet"), refused("Bash", "git push origin b")])
    assert got["Bash(git push *)"].effect == "ask"
    got = rules(
        [refused("Bash", "git push a"), refused("Bash", "git push b"), *approved("Bash", "git push c")]
    )
    assert not got


def test_no_refused_call_is_ever_allowed():
    """Whatever the history, replaying it must not allow anything refused."""
    rng = random.Random(7)
    parts = [
        "npm test",
        "npm test a",
        "npm run lint x",
        "npm run lint y",
        "npm ci",
        "acme go 1",
        "acme go 2",
        "ls",
        "cat /etc/hosts",
        "git add .",
        "git add x",
        "make",
    ]
    for _ in range(300):
        calls = []
        for _ in range(40):
            cmd = " && ".join(rng.sample(parts, rng.randint(1, 3)))
            calls.append(
                refused("Bash", cmd) if rng.random() < 0.15 else call("Bash", cmd, session=rng.choice("ab"))
            )
        allow = [c.rule for c in mine(calls, PROJECT).candidates if c.effect == "allow"]
        assert not replay(calls, allow).wrongly_allowed


def test_split_by_time_keeps_the_future_out():
    calls = [call("Bash", "npm test", days_ago=d) for d in (1, 9, 5, 7)]
    past, future = split_by_time(calls, 0.25)
    assert len(past) == 3 and max(c.time for c in past) < future[0].time
