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


def test_list_sessions_tool_filter_matches_exact_names_without_leaking_arguments(
    isolated_sessions, monkeypatch, capsys
):
    _save(
        "s01-bash",
        ("bash", {"command": "echo private-command"}),
        ("read_file", {"file_path": "src/app.py"}),
        cwd="/repo",
    )
    session.set_session_pinned("s01-bash", True)
    session.set_session_title("s01-bash", "Shell session")
    _save(
        "s02-mcp",
        ("mcp__demo__search", {"query": "private-query"}),
        user="mcp work",
    )
    _save("s03-read", ("read_file", {"file_path": "src/app.py"}))
    session.save_session(
        [
            {"role": "user", "content": "malformed call"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "bad", "type": "function", "function": {"name": "bash", "arguments": "not json"}},
            ]},
        ],
        "fixture-model",
        "s04-malformed",
    )
    session.save_session(
        [
            {"role": "user", "content": "only output mentions bash"},
            {"role": "assistant", "content": None},
            {"role": "tool", "tool_call_id": "none", "content": "bash private output"},
        ],
        "fixture-model",
        "s05-output-only",
    )
    paths = sorted(isolated_sessions.glob("*.json"))
    before = {path.name: path.read_bytes() for path in paths}

    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--tool", "bash", "--json"])
    cli.main()

    output = capsys.readouterr()
    assert output.err == ""
    for private in ("private-command", "private-query", "private tool output", "not json"):
        assert private not in output.out
    rows = json.loads(output.out)
    assert [row["id"] for row in rows] == ["s01-bash", "s04-malformed"]
    assert rows[0]["title"] == "Shell session"
    assert set(rows[0]) == {"id", "title", "model", "saved_at", "preview"}

    monkeypatch.setattr(sys, "argv", [
        "corecoder", "--list-sessions", "--tool", "mcp__demo__search", "--json",
    ])
    cli.main()
    assert [row["id"] for row in json.loads(capsys.readouterr().out)] == ["s02-mcp"]

    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--tool", "Bash", "--json"])
    cli.main()
    assert json.loads(capsys.readouterr().out) == []

    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--tool", "read_file"])
    cli.main()
    text = capsys.readouterr().out
    assert "s01-bash" in text and "s03-read" in text and "s02-mcp" not in text
    assert {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")} == before


def test_list_sessions_tool_filter_combines_with_existing_filters(
    isolated_sessions, tmp_path, monkeypatch, capsys
):
    project = tmp_path.resolve()
    monkeypatch.chdir(project)
    _save(
        "one",
        ("bash", {"command": "echo one"}),
        ("edit_file", {"file_path": "src/widget.py"}),
        cwd=str(project),
        user="fix widget import",
    )
    _save(
        "two",
        ("bash", {"command": "echo two"}),
        ("edit_file", {"file_path": "src/widget.py"}),
        cwd=str(project / "other"),
        user="fix widget import",
    )
    _save(
        "three",
        ("read_file", {"file_path": "src/other.py"}),
        cwd=str(project),
        user="fix widget import",
    )
    session.add_session_tag("one", "work")
    session.add_session_tag("two", "work")
    session.add_session_tag("three", "work")

    monkeypatch.setattr(sys, "argv", [
        "corecoder", "--list-sessions", "widget", "--tool", "bash",
        "--file", "src/widget.py", "--here", "--tag", "WORK", "--search-content", "--json",
    ])
    cli.main()
    rows = json.loads(capsys.readouterr().out)
    assert [row["id"] for row in rows] == ["one"]

    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--tool", "missing"])
    cli.main()
    assert "No saved sessions match." in capsys.readouterr().out


def test_list_sessions_tool_filter_runs_before_the_recent_limit(
    isolated_sessions, monkeypatch, capsys
):
    for index in range(22):
        _save(f"m{index:02d}", ("report", {}))
    for index in range(25):
        _save(f"z{index:02d}", ("read_file", {"file_path": "src/other.py"}))

    monkeypatch.setattr(sys, "argv", [
        "corecoder", "--list-sessions", "--tool", "report", "--json",
    ])
    cli.main()
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 20
    assert [row["id"] for row in rows] == [f"m{index:02d}" for index in range(21, 1, -1)]


@pytest.mark.parametrize("argv", [
    ["corecoder", "--tool", "bash"],
    ["corecoder", "--list-sessions", "--tool", "  "],
    ["corecoder", "--prune-sessions", "1", "--tool", "bash"],
    ["corecoder", "--list-sessions", "--tool", "bash", "--prompt", "hi"],
])
def test_tool_filter_requires_list_sessions_and_nonempty_name(
    isolated_sessions, monkeypatch, capsys, argv
):
    _save("one", ("bash", {"command": "ls"}))
    before = (isolated_sessions / "one.json").read_bytes()
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as error:
        cli.main()
    result = capsys.readouterr()
    assert error.value.code == 2
    assert result.out == "" and "--tool" in result.err
    assert (isolated_sessions / "one.json").read_bytes() == before
