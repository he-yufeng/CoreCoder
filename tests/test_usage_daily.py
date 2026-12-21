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


def _save_with_usage(root, session_id, saved_at, usage, models, text):
    session.save_session(
        [{"role": "user", "content": text}],
        next(iter(models)),
        session_id,
        usage=session.SessionUsage(usage[0], usage[1], models),
    )
    path = root / f"{session_id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["saved_at"] = saved_at
    path.write_text(json.dumps(data), encoding="utf-8")


def test_usage_report_daily_groups_dates_models_and_cost(isolated_sessions, monkeypatch, capsys):
    _save_with_usage(
        isolated_sessions, "new-a", "2026-02-15 09:00:00", (1000, 500),
        {"gpt-4o-mini": (1000, 500)}, "private alpha",
    )
    _save_with_usage(
        isolated_sessions, "new-b", "2026-02-15 18:00:00", (200, 100),
        {"gpt-4.1-mini": (200, 100)}, "private beta",
    )
    _save_with_usage(
        isolated_sessions, "old", "2026-02-01 12:00:00", (40, 20),
        {"gpt-4o-mini": (40, 20)}, "private old",
    )
    _save_with_usage(
        isolated_sessions, "unknown", "?", (8, 4),
        {"unpriced": (8, 4)}, "private unknown",
    )
    session.save_session([], "fixture-model", "no-usage")
    before = {path.name: path.read_bytes() for path in isolated_sessions.iterdir()}

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--daily", "--json"])
    cli.main()

    output = capsys.readouterr()
    assert output.err == ""
    payload = json.loads(output.out)
    assert payload["totals"]["total_tokens"] == 1872
    assert payload["days"] == [
        {
            "date": "2026-02-15",
            "sessions": 2,
            "prompt_tokens": 1200,
            "completion_tokens": 600,
            "total_tokens": 1800,
            "estimated_cost_usd": pytest.approx(0.00069),
            "models": {
                "gpt-4.1-mini": {"prompt_tokens": 200, "completion_tokens": 100},
                "gpt-4o-mini": {"prompt_tokens": 1000, "completion_tokens": 500},
            },
        },
        {
            "date": "2026-02-01",
            "sessions": 1,
            "prompt_tokens": 40,
            "completion_tokens": 20,
            "total_tokens": 60,
            "estimated_cost_usd": pytest.approx(0.000018),
            "models": {
                "gpt-4o-mini": {"prompt_tokens": 40, "completion_tokens": 20},
            },
        },
    ]
    assert "private" not in output.out
    assert {path.name: path.read_bytes() for path in isolated_sessions.iterdir()} == before

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--daily"])
    cli.main()
    text = capsys.readouterr().out
    assert "Daily usage (unknown saved dates omitted):" in text
    assert "2026-02-15: 2 sessions, 1200 prompt + 600 completion = 1800 total, ~$0.0007" in text
    assert "2026-02-01: 1 session, 40 prompt + 20 completion = 60 total, ~$0.0000" in text
    assert "private" not in text

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--json"])
    cli.main()
    assert "days" not in json.loads(capsys.readouterr().out)


def test_usage_report_daily_respects_date_window_and_unpriced_models(isolated_sessions, monkeypatch, capsys):
    _save_with_usage(
        isolated_sessions, "inside", "2026-02-10 12:00:00", (10, 5),
        {"unpriced": (10, 5)}, "inside",
    )
    _save_with_usage(
        isolated_sessions, "outside", "2026-03-01 00:00:00", (100, 50),
        {"gpt-4o-mini": (100, 50)}, "outside",
    )
    monkeypatch.setattr(sys, "argv", [
        "corecoder", "--usage-report", "--daily", "--since", "2026-02-01",
        "--until", "2026-02-28", "--json",
    ])

    cli.main()

    payload = json.loads(capsys.readouterr().out)
    assert [row["date"] for row in payload["days"]] == ["2026-02-10"]
    assert payload["days"][0]["estimated_cost_usd"] is None
    assert payload["days"][0]["total_tokens"] == 15


def test_daily_requires_usage_report_and_empty_report_has_no_days(isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--daily"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert "--daily requires --usage-report" in capsys.readouterr().err

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--daily", "--json"])
    cli.main()
    payload = json.loads(capsys.readouterr().out)
    assert payload["days"] == []
    assert payload["totals"]["sessions"] == 0
