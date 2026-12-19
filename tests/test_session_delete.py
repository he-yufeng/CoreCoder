import json
import sys
from pathlib import Path

import pytest

from corecoder import cli, session


@pytest.fixture
def isolated_sessions(monkeypatch, tmp_path):
    root = tmp_path / "sessions"
    monkeypatch.setattr(session, "SESSIONS_DIR", root)

    def unexpected_init(*args, **kwargs):
        pytest.fail("offline delete commands must not start an agent")

    monkeypatch.setattr(cli.Config, "from_env", unexpected_init)
    for name in ("LLM", "LiteLLM", "load_mcp_tools", "load_hooks"):
        monkeypatch.setattr(cli, name, unexpected_init)
    return root


def _invoke(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["corecoder", *args])
    cli.main()


def test_delete_session_removes_only_the_archive_and_is_offline(isolated_sessions, monkeypatch, capsys):
    session.save_session([
        {"role": "user", "content": "private doomed prompt"},
        {"role": "assistant", "content": "private doomed answer"},
    ], "fixture-model", "doomed")
    session.save_session([{"role": "user", "content": "keep me"}], "fixture-model", "keep")
    session.set_session_pinned("doomed", True)
    kept = isolated_sessions / "keep.json"
    before_kept = kept.read_bytes()

    _invoke(monkeypatch, "--delete-session", "doomed")

    result = capsys.readouterr()
    assert result.err == "" and result.out.strip() == "Deleted session: doomed"
    assert "private" not in result.out
    assert not (isolated_sessions / "doomed.json").exists()
    assert kept.read_bytes() == before_kept

    _invoke(monkeypatch, "--list-sessions", "--json")
    listed = capsys.readouterr()
    assert listed.err == ""
    assert [row["id"] for row in json.loads(listed.out)] == ["keep"]


@pytest.mark.parametrize("session_id,reason", [("missing", "not found"), ("corrupt", "invalid session file")])
def test_delete_session_errors_leave_every_archive_untouched(
    isolated_sessions, monkeypatch, capsys, session_id, reason,
):
    session.save_session([{"role": "user", "content": "keep"}], "m", "keep")
    (isolated_sessions / "corrupt.json").write_text('{"model": "private", "messages": null}', encoding="utf-8")
    before = {path.name: path.read_bytes() for path in isolated_sessions.iterdir()}

    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, "--delete-session", session_id)

    result = capsys.readouterr()
    assert error.value.code == 1 and result.out == ""
    assert reason in result.err and "private" not in result.err
    assert {path.name: path.read_bytes() for path in isolated_sessions.iterdir()} == before


def test_delete_session_reports_unlink_failure_without_claiming_success(
    isolated_sessions, monkeypatch, capsys,
):
    session.save_session([], "m", "locked")
    target = isolated_sessions / "locked.json"
    original_unlink = Path.unlink

    def fail_unlink(self, *args, **kwargs):
        if self == target:
            raise PermissionError("locked")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_unlink)

    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, "--delete-session", "locked")

    result = capsys.readouterr()
    assert error.value.code == 1 and result.out == ""
    assert "could not delete the session file" in result.err.lower()
    assert target.exists()


@pytest.mark.parametrize("args", [
    ["--delete-session", "one", "--resume", "one"],
    ["--delete-session", "one", "--list-sessions"],
    ["--delete-session", "one", "--inspect-session", "one"],
    ["--delete-session", "one", "-p", ""],
    ["--delete-session", "one", "--demo"],
])
def test_delete_session_cannot_start_another_mode(args, isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", *args])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 2 and "error:" in capsys.readouterr().err
    assert not isolated_sessions.exists()
