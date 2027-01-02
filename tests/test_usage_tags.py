import json
import sys

import pytest

from corecoder import cli, session


@pytest.fixture
def isolated_sessions(monkeypatch, tmp_path):
    root = tmp_path / "sessions"
    monkeypatch.setattr(session, "SESSIONS_DIR", root)

    def unexpected_init(*args, **kwargs):
        pytest.fail("offline usage commands must not boot a run")

    monkeypatch.setattr(cli.Config, "from_env", unexpected_init)
    for name in ("LLM", "LiteLLM", "load_mcp_tools", "load_hooks"):
        monkeypatch.setattr(cli, name, unexpected_init)
    return root


def _save_with_usage(root, session_id, usage, models, text, tags=()):
    session.save_session(
        [{"role": "user", "content": text}],
        next(iter(models)),
        session_id,
        usage=session.SessionUsage(usage[0], usage[1], models),
    )
    if tags:
        session.set_session_tags(session_id, tags)


def test_usage_report_by_tag_groups_untagged_and_multi_tag_sessions(
    isolated_sessions, monkeypatch, capsys
):
    _save_with_usage(
        isolated_sessions, "s1", (1000, 500),
        {"gpt-4o-mini": (1000, 500)}, "secret one", tags=("work", "research"),
    )
    _save_with_usage(
        isolated_sessions, "s2", (200, 100),
        {"gpt-4o-mini": (200, 100)}, "secret two", tags=("work",),
    )
    _save_with_usage(
        isolated_sessions, "s3", (300, 100),
        {"deepseek-chat": (300, 100)}, "secret three",
    )
    session.save_session([{"role": "user", "content": "no usage"}], "m", "s4")
    before = {path.name: path.read_bytes() for path in isolated_sessions.iterdir()}

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--by-tag", "--json"])
    cli.main()

    output = capsys.readouterr()
    assert output.err == ""
    payload = json.loads(output.out)
    assert payload["totals"]["total_tokens"] == 2200
    assert payload["sessions_without_usage"] == 1
    assert payload["tags"] == [
        {
            "tag": "work",
            "sessions": 2,
            "prompt_tokens": 1200,
            "completion_tokens": 600,
            "total_tokens": 1800,
            "estimated_cost_usd": pytest.approx(0.00054),
            "models": {"gpt-4o-mini": {"prompt_tokens": 1200, "completion_tokens": 600}},
        },
        {
            "tag": "research",
            "sessions": 1,
            "prompt_tokens": 1000,
            "completion_tokens": 500,
            "total_tokens": 1500,
            "estimated_cost_usd": pytest.approx(0.00045),
            "models": {"gpt-4o-mini": {"prompt_tokens": 1000, "completion_tokens": 500}},
        },
        {
            "tag": None,
            "sessions": 1,
            "prompt_tokens": 300,
            "completion_tokens": 100,
            "total_tokens": 400,
            "estimated_cost_usd": pytest.approx(0.000191),
            "models": {"deepseek-chat": {"prompt_tokens": 300, "completion_tokens": 100}},
        },
    ]
    assert sum(row["total_tokens"] for row in payload["tags"]) == 3700
    assert "secret" not in output.out
    assert {path.name: path.read_bytes() for path in isolated_sessions.iterdir()} == before

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--by-tag"])
    cli.main()
    text = capsys.readouterr().out
    assert "Tag usage (untagged sessions last; a session with multiple tags counts once per tag):" in text
    assert "  work: 2 sessions, 1200 prompt + 600 completion = 1800 total, ~$" in text
    assert "  research: 1 session, 1000 prompt + 500 completion = 1500 total, ~$" in text
    assert "  (untagged): 1 session, 300 prompt + 100 completion = 400 total, ~$" in text
    assert "secret" not in text


def test_usage_report_by_tag_json_only_with_flag(isolated_sessions, monkeypatch, capsys):
    _save_with_usage(
        isolated_sessions, "s1", (100, 50),
        {"gpt-4o-mini": (100, 50)}, "hello", tags=("work",),
    )

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--json"])
    cli.main()
    payload = json.loads(capsys.readouterr().out)
    assert "tags" not in payload


def test_usage_report_tag_filter_is_case_insensitive_and_combines_with_by_tag(
    isolated_sessions, monkeypatch, capsys
):
    _save_with_usage(
        isolated_sessions, "s1", (1000, 500),
        {"gpt-4o-mini": (1000, 500)}, "one", tags=("Work",),
    )
    _save_with_usage(
        isolated_sessions, "s2", (200, 100),
        {"gpt-4o-mini": (200, 100)}, "two", tags=("Later",),
    )

    monkeypatch.setattr(
        sys, "argv", ["corecoder", "--usage-report", "--tag", "WORK", "--by-tag", "--json"]
    )
    cli.main()
    payload = json.loads(capsys.readouterr().out)
    assert [row["id"] for row in payload["sessions"]] == ["s1"]
    assert payload["totals"]["total_tokens"] == 1500
    assert [row["tag"] for row in payload["tags"]] == ["Work"]
    assert payload["tags"][0]["total_tokens"] == 1500

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--tag", "missing", "--json"])
    cli.main()
    empty = json.loads(capsys.readouterr().out)
    assert empty["sessions"] == []
    assert empty["totals"]["sessions"] == 0

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--tag", "missing"])
    cli.main()
    assert "No saved sessions have recorded usage." in capsys.readouterr().out


def test_usage_by_tag_empty(isolated_sessions):
    assert session.usage_by_tag([]) == []


@pytest.mark.parametrize(
    "args, message",
    [
        (["--by-tag"], "--by-tag requires --usage-report"),
        (
            ["--tag", "work"],
            (
                "--tag requires --list-sessions, --prune-sessions, --usage-report, "
                "--export-all-sessions or --backup-sessions"
            ),
        ),
        (["--usage-report", "--tag", "bad, tag"], "--tag must be a printable tag"),
    ],
)
def test_tag_usage_options_reject_invalid_combinations(
    isolated_sessions, monkeypatch, capsys, args, message
):
    monkeypatch.setattr(sys, "argv", ["corecoder", *args])
    with pytest.raises(SystemExit) as excinfo:
        cli.main()
    assert excinfo.value.code == 2
    assert message in capsys.readouterr().err
