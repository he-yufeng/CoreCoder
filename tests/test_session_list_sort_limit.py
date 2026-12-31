import json
import sys

import pytest

from corecoder import cli, session


@pytest.fixture
def isolated_sessions(monkeypatch, tmp_path):
    root = tmp_path / "sessions"
    root.mkdir()
    monkeypatch.setattr(session, "SESSIONS_DIR", root)

    def unexpected_init(*args, **kwargs):
        pytest.fail("offline session listing must not boot a run")

    monkeypatch.setattr(cli.Config, "from_env", unexpected_init)
    for name in ("LLM", "LiteLLM", "load_mcp_tools", "load_hooks"):
        monkeypatch.setattr(cli, name, unexpected_init)
    return root


def _write(root, session_id, saved_at, *, pinned=False, preview="work"):
    data = {
        "id": session_id,
        "model": "fixture-model",
        "saved_at": saved_at,
        "messages": [{"role": "user", "content": f"{preview} {session_id}"}],
    }
    if pinned:
        data["pinned_at"] = "2026-01-01T00:00:00Z"
    (root / f"{session_id}.json").write_text(json.dumps(data), encoding="utf-8")


def _fixture(root):
    _write(root, "pinned-old", "2025-12-31 23:00:00", pinned=True)
    _write(root, "zzz-oldest", "2026-01-01 08:00:00")
    _write(root, "mmm-middle", "2026-02-01 08:00:00")
    _write(root, "aaa-newest", "2026-03-01 08:00:00")
    _write(root, "pinned-new", "2026-02-15 12:00:00", pinned=True)
    _write(root, "unknown-date", "?")


def _invoke(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["corecoder", *args])
    cli.main()


def _json_rows(monkeypatch, capsys, *args):
    _invoke(monkeypatch, "--list-sessions", *args, "--json")
    output = capsys.readouterr()
    assert output.err == ""
    return json.loads(output.out)


def test_sort_by_saved_time_keeps_pinned_first_and_default_unchanged(isolated_sessions, monkeypatch, capsys):
    _fixture(isolated_sessions)
    before = {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")}

    default_ids = [row["id"] for row in _json_rows(monkeypatch, capsys)]
    assert default_ids == [
        "pinned-old", "pinned-new", "zzz-oldest", "unknown-date", "mmm-middle", "aaa-newest",
    ]
    assert [row["id"] for row in _json_rows(monkeypatch, capsys, "--sort", "id")] == default_ids
    assert [row["id"] for row in _json_rows(monkeypatch, capsys, "--sort", "saved")] == [
        "pinned-new", "pinned-old", "aaa-newest", "mmm-middle", "zzz-oldest", "unknown-date",
    ]
    assert [row["id"] for row in _json_rows(monkeypatch, capsys, "--sort", "oldest")] == [
        "pinned-old", "pinned-new", "zzz-oldest", "mmm-middle", "aaa-newest", "unknown-date",
    ]

    rows = _json_rows(monkeypatch, capsys, "--sort", "saved")
    assert all(set(row) == {"id", "model", "saved_at", "preview"} for row in rows)
    assert {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")} == before


def test_sort_by_saved_time_text_view_follows_the_same_order(isolated_sessions, monkeypatch, capsys):
    _fixture(isolated_sessions)
    _invoke(monkeypatch, "--list-sessions", "--sort", "saved")
    output = capsys.readouterr()
    assert output.err == ""
    lines = [line for line in output.out.splitlines() if "fixture-model" in line]
    assert [line.split()[0] for line in lines] == [
        "pinned-new", "pinned-old", "aaa-newest", "mmm-middle", "zzz-oldest", "unknown-date",
    ]


def test_time_sort_ties_and_unknown_dates_are_deterministic(isolated_sessions):
    _write(isolated_sessions, "a-tie", "2026-01-01 00:00:00")
    _write(isolated_sessions, "b-tie", "2026-01-01 00:00:00")
    _write(isolated_sessions, "u-a", "?")
    _write(isolated_sessions, "u-b", "?")
    _write(isolated_sessions, "bad-date", "not-a-date")

    assert [row["id"] for row in session.list_sessions(sort="saved")] == [
        "b-tie", "a-tie", "u-b", "u-a", "bad-date",
    ]
    assert [row["id"] for row in session.list_sessions(sort="oldest")] == [
        "a-tie", "b-tie", "bad-date", "u-a", "u-b",
    ]


def test_limit_caps_after_filters_and_zero_lists_every_match(isolated_sessions, monkeypatch, capsys):
    for index in range(25):
        session_id = f"s{index:02d}"
        _write(isolated_sessions, session_id, f"2026-01-{index + 1:02d} 08:00:00")
    for session_id in ("s01", "s03", "s10"):
        session.add_session_tag(session_id, "batch")

    assert [row["id"] for row in _json_rows(monkeypatch, capsys)] == [f"s{i:02d}" for i in range(24, 4, -1)]
    assert [row["id"] for row in _json_rows(monkeypatch, capsys, "--limit", "5")] == ["s24", "s23", "s22", "s21", "s20"]
    assert [row["id"] for row in _json_rows(monkeypatch, capsys, "--limit", "0")] == [f"s{i:02d}" for i in range(24, -1, -1)]
    assert [row["id"] for row in _json_rows(monkeypatch, capsys, "--sort", "oldest", "--limit", "3")] == ["s00", "s01", "s02"]
    assert [row["id"] for row in _json_rows(monkeypatch, capsys, "--tag", "batch", "--sort", "saved", "--limit", "2")] == ["s10", "s03"]

    _invoke(monkeypatch, "--list-sessions", "--limit", "2")
    lines = [line for line in capsys.readouterr().out.splitlines() if "fixture-model" in line]
    assert [line.split()[0] for line in lines] == ["s24", "s23"]

    assert len(session.list_sessions(limit=0)) == 25
    assert len(session.list_sessions(limit=None)) == 25
    assert len(session.list_sessions()) == 20
    assert [row["id"] for row in session.list_sessions(sort="oldest", limit=2)] == ["s00", "s01"]


@pytest.mark.parametrize("argv,message", [
    (["--sort", "saved"], "--sort requires --list-sessions"),
    (["--limit", "5"], "--limit requires --list-sessions"),
    (["--sort", "saved", "--inspect-session", "one"], "--sort requires --list-sessions"),
    (["--limit", "1", "--usage-report"], "--limit requires --list-sessions"),
    (["--sort", "saved", "--resume", "one"], "--sort requires --list-sessions"),
    (["--list-sessions", "--sort", "newest"], "invalid choice"),
    (["--list-sessions", "--limit", "-1"], "--limit must be zero or positive"),
    (["--list-sessions", "--limit", "many"], "invalid int value"),
])
def test_sort_and_limit_options_validate_before_reading_sessions(
    isolated_sessions, monkeypatch, capsys, argv, message
):
    _write(isolated_sessions, "one", "2026-01-01 08:00:00")
    before = {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")}

    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, *argv)

    output = capsys.readouterr()
    assert error.value.code == 2
    assert output.out == ""
    assert message in output.err
    assert {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")} == before


def test_sort_and_limit_accept_an_empty_session_directory(isolated_sessions, monkeypatch, capsys):
    assert _json_rows(monkeypatch, capsys, "--sort", "saved", "--limit", "3") == []
    _invoke(monkeypatch, "--list-sessions", "--sort", "oldest", "--limit", "0")
    assert "No saved sessions." in capsys.readouterr().out


def test_list_sessions_api_validates_sort_and_limit(isolated_sessions):
    _write(isolated_sessions, "one", "2026-01-01 08:00:00")
    with pytest.raises(ValueError, match="sort must be one of"):
        session.list_sessions(sort="newest")
    with pytest.raises(ValueError, match="limit must be zero or positive"):
        session.list_sessions(limit=-1)
    assert [path.name for path in isolated_sessions.iterdir()] == ["one.json"]
