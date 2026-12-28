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


def _history(*calls, user="work", reply=True):
    messages = [
        {"role": "user", "content": user},
        {"role": "assistant", "content": None, "tool_calls": [
            {
                "id": f"c{index}",
                "type": "function",
                "function": {"name": tool, "arguments": json.dumps(arguments)},
            }
            for index, (tool, arguments) in enumerate(calls)
        ]},
    ]
    if reply:
        messages.append({"role": "tool", "tool_call_id": "c0", "content": "private tool output"})
    return messages


def _save(session_id, *calls, cwd=None, reply=True, user="work"):
    session.save_session(
        _history(*calls, user=user, reply=reply), "fixture-model", session_id, cwd=cwd,
    )


def test_list_sessions_file_filter_matches_requests_and_normalizes_paths(
    isolated_sessions, monkeypatch, capsys
):
    _save("s01-pinned", ("read_file", {"file_path": "/repo/src/app.py"}), cwd="/repo")
    session.set_session_pinned("s01-pinned", True)
    session.set_session_title("s01-pinned", "Release checklist")
    _save("s02-relative", ("edit_file", {"file_path": "./src/app.py"}), cwd="/repo")
    session.add_session_tag("s02-relative", "work")
    _save("s03-backslash", ("write_file", {"file_path": "C:\\repo\\src\\app.py"}))
    _save("s04-other-prefix", ("read_file", {"file_path": "othersrc/app.py"}))
    _save("s05-bash", ("bash", {"command": "cat src/app.py"}))
    _save("s06-absolute-other", ("read_file", {"file_path": "/repo/other/app.py"}))
    _save("s07-refused", ("read_file", {"file_path": "/repo/src/app.py"}), reply=False)
    paths = sorted(isolated_sessions.glob("*.json"))
    before = {path.name: path.read_bytes() for path in paths}

    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--file", "./src/app.py", "--json"])
    cli.main()

    output = capsys.readouterr()
    assert output.err == "" and "private" not in output.out
    rows = json.loads(output.out)
    assert [row["id"] for row in rows] == ["s01-pinned", "s07-refused", "s03-backslash", "s02-relative"]
    assert rows[0]["title"] == "Release checklist" and rows[3]["tags"] == ["work"]
    assert set(rows[0]) == {"id", "title", "model", "saved_at", "preview"}

    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--file", "/repo/src/app.py", "--json"])
    cli.main()
    absolute_rows = json.loads(capsys.readouterr().out)
    assert [row["id"] for row in absolute_rows] == ["s01-pinned", "s07-refused"]

    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "release", "--file", "src/app.py"])
    cli.main()
    text = capsys.readouterr().out
    assert "s01-pinned" in text and "s02-relative" not in text
    assert {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")} == before


def test_list_sessions_file_filter_combines_with_existing_filters(
    isolated_sessions, tmp_path, monkeypatch, capsys
):
    project = tmp_path.resolve()
    monkeypatch.chdir(project)
    _save("one", ("edit_file", {"file_path": "src/widget.py"}), cwd=str(project), user="fix widget import")
    _save("two", ("edit_file", {"file_path": "src/widget.py"}), cwd=str(project / "other"), user="fix widget import")
    _save("three", ("read_file", {"file_path": "src/other.py"}), cwd=str(project), user="fix widget import")
    session.add_session_tag("one", "work")
    session.add_session_tag("two", "work")
    session.add_session_tag("three", "work")

    monkeypatch.setattr(sys, "argv", [
        "corecoder", "--list-sessions", "widget", "--file", "src/widget.py",
        "--here", "--tag", "WORK", "--search-content", "--json",
    ])
    cli.main()
    rows = json.loads(capsys.readouterr().out)
    assert [row["id"] for row in rows] == ["one"]

    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--file", "docs/missing.md"])
    cli.main()
    assert "No saved sessions match." in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--file", "*.py", "--json"])
    cli.main()
    assert json.loads(capsys.readouterr().out) == []


def test_list_sessions_file_filter_runs_before_the_recent_limit(
    isolated_sessions, monkeypatch, capsys
):
    for index in range(22):
        _save(f"m{index:02d}", ("read_file", {"file_path": "src/long.py"}))
    for index in range(25):
        _save(f"z{index:02d}", ("read_file", {"file_path": "src/other.py"}))

    monkeypatch.setattr(sys, "argv", [
        "corecoder", "--list-sessions", "--file", "src/long.py", "--json",
    ])
    cli.main()
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 20
    assert [row["id"] for row in rows] == [f"m{index:02d}" for index in range(21, 1, -1)]


@pytest.mark.parametrize("argv", [
    ["corecoder", "--file", "src/app.py"],
    ["corecoder", "--list-sessions", "--file", "  "],
    ["corecoder", "--prune-sessions", "1", "--file", "src/app.py"],
    ["corecoder", "--list-sessions", "--file", "src/app.py", "--prompt", "hi"],
])
def test_file_filter_requires_list_sessions_and_nonempty_path(
    isolated_sessions, monkeypatch, capsys, argv
):
    _save("one", ("read_file", {"file_path": "src/app.py"}))
    before = (isolated_sessions / "one.json").read_bytes()
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert (isolated_sessions / "one.json").read_bytes() == before
    capsys.readouterr()
