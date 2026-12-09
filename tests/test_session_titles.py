import json
import sys

import pytest

from corecoder import cli, session


@pytest.fixture
def isolated_sessions(monkeypatch, tmp_path):
    root = tmp_path / "sessions"
    monkeypatch.setattr(session, "SESSIONS_DIR", root)

    def unexpected_init(*args, **kwargs):
        pytest.fail("offline title commands must not start an agent")

    monkeypatch.setattr(cli.Config, "from_env", unexpected_init)
    for name in ("LLM", "LiteLLM", "load_mcp_tools", "load_hooks"):
        monkeypatch.setattr(cli, name, unexpected_init)
    return root


def _invoke(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["corecoder", *args])
    cli.main()


def test_title_is_offline_searchable_metadata_without_changing_history(isolated_sessions, monkeypatch, capsys):
    history = [
        {"role": "user", "content": "private opening prompt"},
        {"role": "assistant", "content": "private answer"},
    ]
    session.save_session(history, "fixture-model", "release", cwd="/fixture/project")
    session.set_session_pinned("release", True)
    before = json.loads((isolated_sessions / "release.json").read_text(encoding="utf-8"))

    _invoke(monkeypatch, "--rename-session", "release", "--title", "发布 检查")
    renamed = capsys.readouterr()
    assert renamed.err == "" and "发布 检查" in renamed.out and "release" in renamed.out

    archived = json.loads((isolated_sessions / "release.json").read_text(encoding="utf-8"))
    assert archived["title"] == "发布 检查"
    assert archived["messages"] == before["messages"] == history
    assert archived["pinned_at"] == before["pinned_at"]
    assert archived["cwd"] == before["cwd"]
    assert archived["model"] == before["model"]

    _invoke(monkeypatch, "--list-sessions", "发布", "--json")
    listed = capsys.readouterr()
    assert listed.err == ""
    assert json.loads(listed.out) == [{
        "id": "release", "title": "发布 检查", "model": "fixture-model",
        "saved_at": archived["saved_at"], "preview": "private opening prompt",
    }]

    _invoke(monkeypatch, "--inspect-session", "release", "--json")
    inspected = json.loads(capsys.readouterr().out)
    assert inspected["title"] == "发布 检查" and inspected["stored_messages"] == 2
    assert "private opening prompt" not in json.dumps(inspected, ensure_ascii=False)

    _invoke(monkeypatch, "--list-sessions", "发布")
    text_catalog = capsys.readouterr().out
    assert "发布 检查 | private opening prompt" in " ".join(text_catalog.split())
    _invoke(monkeypatch, "--inspect-session", "release")
    assert "Title: 发布 检查" in " ".join(capsys.readouterr().out.split())

    _invoke(monkeypatch, "--list-sessions", "发布", "--search-content", "--json")
    assert json.loads(capsys.readouterr().out) == []


def test_title_survives_save_and_pin_changes_but_fork_starts_untitled(isolated_sessions, monkeypatch, capsys):
    session.save_session([{"role": "user", "content": "first"}], "m", "parent")
    _invoke(monkeypatch, "--rename-session", "parent", "--title", "Keep this name")
    capsys.readouterr()

    session.save_session([{"role": "user", "content": "updated"}], "m", "parent")
    session.set_session_pinned("parent", True)
    session.set_session_pinned("parent", False)
    saved = session.read_session("parent")
    assert saved.title == "Keep this name" and saved.pinned_at is None
    assert saved.messages == [{"role": "user", "content": "updated"}]

    _invoke(monkeypatch, "--fork-session", "parent", "--before-turn", "1")
    child = capsys.readouterr().out.strip().removeprefix("Forked session: ")
    assert session.read_session(child).title is None
    assert session.read_session("parent").title == "Keep this name"


def test_empty_title_clears_only_the_optional_metadata(isolated_sessions, monkeypatch, capsys):
    session.save_session([{"role": "user", "content": "keep"}], "m", "saved")
    _invoke(monkeypatch, "--rename-session", "saved", "--title", "Temporary")
    capsys.readouterr()
    _invoke(monkeypatch, "--rename-session", "saved", "--title", "  ")
    result = capsys.readouterr()
    assert result.err == "" and "Removed session title: saved" in result.out
    archived = json.loads((isolated_sessions / "saved.json").read_text(encoding="utf-8"))
    assert "title" not in archived and archived["messages"] == [{"role": "user", "content": "keep"}]

    _invoke(monkeypatch, "--list-sessions", "--json")
    [row] = json.loads(capsys.readouterr().out)
    assert set(row) == {"id", "model", "saved_at", "preview"}


@pytest.mark.parametrize("title", ["line one\nline two", "x" * 121, "\x1b[31mred"])
def test_invalid_title_leaves_the_archive_byte_identical(isolated_sessions, monkeypatch, capsys, title):
    session.save_session([], "m", "saved")
    path = isolated_sessions / "saved.json"
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["corecoder", "--rename-session", "saved", "--title", title])
    with pytest.raises(SystemExit) as error:
        cli.main()
    result = capsys.readouterr()
    assert error.value.code == 1 and not result.out and "title" in result.err.lower()
    assert path.read_bytes() == before


@pytest.mark.parametrize("args", [
    ["--rename-session", "saved"],
    ["--title", "orphan"],
    ["--rename-session", "saved", "--title", "name", "--resume", "saved"],
    ["--rename-session", "saved", "--title", "name", "--list-sessions"],
])
def test_title_options_reject_incomplete_or_conflicting_modes(args, isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", *args])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2 and "error:" in capsys.readouterr().err
    assert not isolated_sessions.exists()


@pytest.mark.parametrize("session_id", ["missing", "corrupt"])
def test_rename_errors_do_not_print_success_or_start_a_run(isolated_sessions, monkeypatch, capsys, session_id):
    if session_id == "corrupt":
        isolated_sessions.mkdir()
        (isolated_sessions / "corrupt.json").write_text('{"model": "m", "messages": null}', encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["corecoder", "--rename-session", session_id, "--title", "name"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    result = capsys.readouterr()
    assert error.value.code == 1 and not result.out and "Session" in result.err
