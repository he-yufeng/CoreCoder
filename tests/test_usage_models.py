import json
import sys

import pytest

from corecoder import cli, session


@pytest.fixture
def isolated_sessions(monkeypatch, tmp_path):
    root = tmp_path / "sessions"
    monkeypatch.setattr(session, "SESSIONS_DIR", root)

    def unexpected_init(*args, **kwargs):
        pytest.fail("offline session commands must not boot a run")

    monkeypatch.setattr(cli.Config, "from_env", unexpected_init)
    for name in ("LLM", "LiteLLM", "load_mcp_tools", "load_hooks"):
        monkeypatch.setattr(cli, name, unexpected_init)
    return root


def _save_with_usage(root, session_id, usage, models, text):
    session.save_session(
        [{"role": "user", "content": text}],
        next(iter(models)),
        session_id,
        usage=session.SessionUsage(usage[0], usage[1], models),
    )


def test_usage_report_by_model_groups_models_and_sorts_by_tokens(
    isolated_sessions, monkeypatch, capsys
):
    _save_with_usage(
        isolated_sessions, "s1", (1000, 500),
        {"gpt-4o-mini": (1000, 500), "deepseek-chat": (300, 100)}, "secret one",
    )
    _save_with_usage(
        isolated_sessions, "s2", (200, 100),
        {"gpt-4o-mini": (200, 100)}, "secret two",
    )
    before = {path.name: path.read_bytes() for path in isolated_sessions.iterdir()}

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--by-model", "--json"])
    cli.main()

    output = capsys.readouterr()
    assert output.err == ""
    payload = json.loads(output.out)
    assert payload["totals"]["total_tokens"] == 2200
    assert payload["models"] == [
        {
            "model": "gpt-4o-mini",
            "sessions": 2,
            "prompt_tokens": 1200,
            "completion_tokens": 600,
            "total_tokens": 1800,
            "estimated_cost_usd": pytest.approx(0.00054),
        },
        {
            "model": "deepseek-chat",
            "sessions": 1,
            "prompt_tokens": 300,
            "completion_tokens": 100,
            "total_tokens": 400,
            "estimated_cost_usd": pytest.approx(0.000191),
        },
    ]
    assert "secret" not in output.out
    assert {path.name: path.read_bytes() for path in isolated_sessions.iterdir()} == before

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--by-model"])
    cli.main()
    text = capsys.readouterr().out
    assert "Model usage:" in text
    assert "  gpt-4o-mini: 2 sessions, 1200 prompt + 600 completion = 1800 total, ~$0.0005" in text
    assert "  deepseek-chat: 1 session, 300 prompt + 100 completion = 400 total, ~$0.0002" in text
    assert "secret" not in text


def test_usage_report_by_model_json_only_with_flag(isolated_sessions, monkeypatch, capsys):
    _save_with_usage(
        isolated_sessions, "s1", (100, 50),
        {"gpt-4o-mini": (100, 50)}, "hello",
    )

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--json"])
    cli.main()
    payload = json.loads(capsys.readouterr().out)
    assert "models" not in payload
    assert payload["totals"]["models"] == {
        "gpt-4o-mini": {"prompt_tokens": 100, "completion_tokens": 50},
    }


def test_usage_report_by_model_unknown_price(isolated_sessions, monkeypatch, capsys):
    _save_with_usage(
        isolated_sessions, "inside", (10, 5),
        {"mystery-model": (10, 5)}, "inside",
    )

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--by-model", "--json"])
    cli.main()
    rows = json.loads(capsys.readouterr().out)["models"]
    assert rows == [{
        "model": "mystery-model", "sessions": 1, "prompt_tokens": 10,
        "completion_tokens": 5, "total_tokens": 15, "estimated_cost_usd": None,
    }]

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--by-model"])
    cli.main()
    text = capsys.readouterr().out
    assert "mystery-model: 1 session, 10 prompt + 5 completion = 15 total, cost unavailable" in text


def test_by_model_requires_usage_report(isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--by-model"])
    with pytest.raises(SystemExit) as excinfo:
        cli.main()
    assert excinfo.value.code == 2
    assert "--by-model requires --usage-report" in capsys.readouterr().err


def test_usage_by_model_empty(isolated_sessions):
    assert session.usage_by_model([]) == []
