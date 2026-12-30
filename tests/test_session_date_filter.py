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


def _save(session_id, saved_at, *, user="work", cwd=None):
    session.save_session(
        [{"role": "user", "content": user}], "fixture-model", session_id, cwd=cwd,
    )
    path = session.SESSIONS_DIR / f"{session_id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["saved_at"] = saved_at
    path.write_text(json.dumps(data), encoding="utf-8")


def _dated_fixture(isolated_sessions):
    _save("alpha", "2026-01-31 23:00:00", user="old work")
    _save("beta", "2026-02-01 00:00:00", user="release checks")
    _save("gamma", "2026-02-28 23:59:59", user="release checks")
    _save("delta", "2026-03-01 00:00:00", user="new work")
    _save("unknown", "?", user="unknown date")


def test_list_sessions_filters_inclusive_saved_date_window(
    isolated_sessions, monkeypatch, capsys
):
    _dated_fixture(isolated_sessions)
    before = {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")}

    monkeypatch.setattr(sys, "argv", [
        "corecoder", "--list-sessions", "--since", "2026-02-01",
        "--until", "2026-02-28", "--json",
    ])
    cli.main()

    output = capsys.readouterr()
    assert output.err == ""
    rows = json.loads(output.out)
    assert [row["id"] for row in rows] == ["gamma", "beta"]
    assert set(rows[0]) == {"id", "model", "saved_at", "preview"}

    monkeypatch.setattr(sys, "argv", [
        "corecoder", "--list-sessions", "--since", "2026-02-28",
    ])
    cli.main()
    text = capsys.readouterr().out
    assert "gamma" in text and "delta" in text
    assert "beta" not in text and "alpha" not in text and "unknown" not in text

    monkeypatch.setattr(sys, "argv", [
        "corecoder", "--list-sessions", "--until", "2026-02-01",
    ])
    cli.main()
    text = capsys.readouterr().out
    assert "alpha" in text and "beta" in text
    assert "gamma" not in text and "delta" not in text and "unknown" not in text
    assert {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")} == before


def test_list_sessions_date_window_combines_with_query_tag_and_limit(
    isolated_sessions, monkeypatch, capsys
):
    _dated_fixture(isolated_sessions)
    session.add_session_tag("beta", "work")
    session.add_session_tag("gamma", "work")

    monkeypatch.setattr(sys, "argv", [
        "corecoder", "--list-sessions", "release", "--search-content", "--tag", "WORK",
        "--since", "2026-02-01", "--until", "2026-02-28", "--json",
    ])
    cli.main()
    assert [row["id"] for row in json.loads(capsys.readouterr().out)] == ["gamma", "beta"]

    monkeypatch.setattr(sys, "argv", [
        "corecoder", "--list-sessions", "--since", "2026-04-01", "--json",
    ])
    cli.main()
    assert json.loads(capsys.readouterr().out) == []

    monkeypatch.setattr(sys, "argv", [
        "corecoder", "--list-sessions", "--since", "2026-04-01",
    ])
    cli.main()
    assert "No saved sessions match." in capsys.readouterr().out


@pytest.mark.parametrize("argv", [
    ["corecoder", "--since", "2026-01-01"],
    ["corecoder", "--until", "2026-01-31"],
])
def test_date_window_requires_usage_report_or_list_sessions(
    isolated_sessions, monkeypatch, capsys, argv
):
    _save("one", "2026-01-15 10:00:00")
    before = (isolated_sessions / "one.json").read_bytes()
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as error:
        cli.main()
    result = capsys.readouterr()
    assert error.value.code == 2
    assert result.out == ""
    assert "--usage-report" in result.err and "--list-sessions" in result.err
    assert "--prune-sessions" in result.err and "--backup-sessions" in result.err
    assert (isolated_sessions / "one.json").read_bytes() == before


@pytest.mark.parametrize("argv", [
    ["corecoder", "--list-sessions", "--since", "2026-2-1"],
    ["corecoder", "--list-sessions", "--until", "2026-02-30"],
    ["corecoder", "--list-sessions", "--since", "2026-03-01", "--until", "2026-02-01"],
])
def test_list_sessions_rejects_invalid_date_window(
    isolated_sessions, monkeypatch, capsys, argv
):
    _dated_fixture(isolated_sessions)
    before = {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")}
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as error:
        cli.main()
    result = capsys.readouterr()
    assert error.value.code == 2
    assert result.out == ""
    assert "must" in result.err
    assert "since" in result.err or "until" in result.err
    assert {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")} == before


def test_list_sessions_api_validates_window_directly(isolated_sessions):
    _dated_fixture(isolated_sessions)
    with pytest.raises(ValueError, match="since must be YYYY-MM-DD"):
        session.list_sessions(since="2026-2-1")
    with pytest.raises(ValueError, match="since must not be after until"):
        session.list_sessions(since="2026-03-01", until="2026-02-01")
    assert [row["id"] for row in session.list_sessions(since="2026-02-01", until="2026-02-01")] == ["beta"]
