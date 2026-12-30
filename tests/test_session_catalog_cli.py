import json
import sys
from types import SimpleNamespace

import pytest

from corecoder import cli, session
from corecoder.context import ContextManager, estimate_tokens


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


@pytest.mark.parametrize("as_json", [False, True])
def test_inspect_context_reports_only_estimates_for_the_saved_buffer(isolated_sessions, monkeypatch, capsys, as_json):
    calls = [{"id": "fixture", "function": {"name": "private call", "arguments": "{}"}}]
    messages = [
        {"role": "user", "content": ContextManager._SUMMARY_MARKER + "\nprivate summary"},
        {"role": "assistant", "content": ContextManager._SUMMARY_ACK},
        {"role": "user", "content": "这段正文不能回显"},
        {"role": "assistant", "content": None, "tool_calls": calls, "reasoning_content": "private thought"},
        {"role": "tool", "content": "private tool result"},
        {"role": "system", "content": "private stored instruction"},
        {"role": "user", "content": [{"type": "text", "text": "private structured body"}]},
    ]
    session.save_session(messages, "fixture-model", "buffer")
    path = isolated_sessions / "buffer.json"
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "buffer", "--context", *(["--json"] if as_json else [])])

    cli.main()

    output = capsys.readouterr()
    counts = {
        "dialogue": estimate_tokens(messages[2:3]),
        "summary": estimate_tokens(messages[:2]),
        "tool_calls": estimate_tokens(messages[3:4]),
        "tool_results": estimate_tokens(messages[4:5]),
        "other": estimate_tokens(messages[5:6]),
    }
    assert output.err == "" and "private" not in output.out and "这段正文" not in output.out
    if as_json:
        report = json.loads(output.out)
        assert report["stored_messages"] == 7 and report["retained_turns"] == 2
        assert report["context"] == {
            "estimated_tokens": estimate_tokens(messages[:6]), "by_component": counts,
            "unestimated_content_messages": 1,
        }
    else:
        assert f"Estimated context: {sum(counts.values()):,} tokens" in output.out
        assert "Structured message bodies not estimated: 1" in output.out
        assert "thresholds" not in output.out.lower()
    assert path.read_bytes() == before


def test_inspect_context_of_an_empty_session_and_missing_session(isolated_sessions, monkeypatch, capsys):
    session.save_session([], "fixture-model", "empty")
    args = ["corecoder", "--inspect-session", "empty", "--context", "--json"]
    monkeypatch.setattr(sys, "argv", args)
    cli.main()
    assert json.loads(capsys.readouterr().out)["context"]["estimated_tokens"] == 0

    args[2] = "missing"
    with pytest.raises(SystemExit) as error:
        cli.main()
    result = capsys.readouterr()
    assert error.value.code == 1 and not result.out and "not found" in result.err


@pytest.mark.parametrize("other", [[], ["--list-sessions"], ["--resume", "old"]])
def test_context_option_is_only_valid_for_session_inspection(isolated_sessions, monkeypatch, capsys, other):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--context", *other])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2 and "--context requires --inspect-session" in capsys.readouterr().err


def _file_activity_history():
    return [
        {"role": "user", "content": "please fix"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "dup", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"file_path": "src/中文.py"})}},
            {"id": "w1", "type": "function", "function": {"name": "write_file", "arguments": json.dumps({"file_path": "./out.txt"})}},
            {"id": "b1", "type": "function", "function": {"name": "bash", "arguments": json.dumps({"command": "ls"})}},
            {"id": "bad", "type": "function", "function": {"name": "edit_file", "arguments": "not json"}},
            {"id": "empty", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"file_path": ""})}},
            {"type": "function", "function": {"name": "edit_file", "arguments": json.dumps({"file_path": "README.md"})}},
        ]},
        {"role": "tool", "tool_call_id": "dup", "content": "private refusal"},
        {"role": "tool", "tool_call_id": "w1", "content": "private write reply"},
        {"role": "tool", "tool_call_id": "dup", "content": "private duplicate reply"},
        {"role": "tool", "tool_call_id": "b1", "content": "private bash output"},
        {"role": "user", "content": "next"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "dup", "type": "function", "function": {"name": "edit_file", "arguments": json.dumps({"file_path": "src/中文.py"})}},
        ]},
        {"role": "tool", "tool_call_id": "dup", "content": "private second reply"},
        {"role": "user", "content": "after"},
        {"role": "tool", "tool_call_id": "w1", "content": "private late reply"},
    ]


def test_inspect_file_activity_counts_requests_and_batch_replies(isolated_sessions, monkeypatch, capsys):
    session.save_session(_file_activity_history(), "fixture-model", "activity")
    path = isolated_sessions / "activity.json"
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "activity", "--file-activity", "--json"])

    cli.main()

    output = capsys.readouterr()
    assert output.err == "" and "private" not in output.out
    report = json.loads(output.out)
    assert report["stored_messages"] == len(_file_activity_history()) and report["retained_turns"] == 3
    assert report["file_activity"] == [
        {"file_path": "./out.txt", "tool": "write_file", "requests": 1, "recorded_replies": 1},
        {"file_path": "README.md", "tool": "edit_file", "requests": 1, "recorded_replies": 0},
        {"file_path": "src/中文.py", "tool": "edit_file", "requests": 1, "recorded_replies": 1},
        {"file_path": "src/中文.py", "tool": "read_file", "requests": 1, "recorded_replies": 1},
    ]
    assert path.read_bytes() == before


def test_inspect_file_activity_text_is_offline_and_escaped(isolated_sessions, monkeypatch, capsys):
    history = _file_activity_history()
    history[1]["tool_calls"][0]["function"]["arguments"] = json.dumps({"file_path": "line\nbreak.py"})
    session.save_session(history, "fixture-model", "escaped")
    path = isolated_sessions / "escaped.json"
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "escaped", "--file-activity"])

    cli.main()

    output = capsys.readouterr()
    assert output.err == ""
    lines = output.out.splitlines()
    assert "line\\nbreak.py" in output.out and "\nbreak.py" not in output.out
    assert any('read_file "line\\nbreak.py": 1 request, 1 recorded reply' in line for line in lines)
    assert any('write_file "./out.txt": 1 request, 1 recorded reply' in line for line in lines)
    assert "private" not in output.out and "dup" not in output.out
    assert not any("b1" in line or "bash" in line for line in lines)
    assert path.read_bytes() == before


def test_inspect_file_activity_empty_report(isolated_sessions, monkeypatch, capsys):
    session.save_session([{"role": "user", "content": "no tools"}, {"role": "assistant", "content": "answer"}],
                         "fixture-model", "quiet")
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "quiet", "--file-activity", "--json"])
    cli.main()
    assert json.loads(capsys.readouterr().out)["file_activity"] == []


@pytest.mark.parametrize("other", [[], ["--list-sessions"], ["--resume", "old"]])
def test_file_activity_option_is_only_valid_for_session_inspection(isolated_sessions, monkeypatch, capsys, other):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--file-activity", *other])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2 and "--file-activity requires --inspect-session" in capsys.readouterr().err


def test_inspect_tool_activity_counts_requests_and_batch_replies(isolated_sessions, monkeypatch, capsys):
    history = _file_activity_history()
    session.save_session(history, "fixture-model", "tool-activity")
    path = isolated_sessions / "tool-activity.json"
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "tool-activity", "--tool-activity", "--json"])

    cli.main()

    output = capsys.readouterr()
    assert output.err == "" and "private" not in output.out
    report = json.loads(output.out)
    assert report["stored_messages"] == len(history) and report["retained_turns"] == 3
    assert report["tool_activity"] == [
        {"tool": "bash", "requests": 1, "recorded_replies": 1},
        {"tool": "edit_file", "requests": 3, "recorded_replies": 1},
        {"tool": "read_file", "requests": 2, "recorded_replies": 1},
        {"tool": "write_file", "requests": 1, "recorded_replies": 1},
    ]
    assert "dup" not in output.out
    assert path.read_bytes() == before


def test_inspect_tool_activity_text_lists_each_tool(isolated_sessions, monkeypatch, capsys):
    session.save_session(_file_activity_history(), "fixture-model", "tool-text")
    path = isolated_sessions / "tool-text.json"
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "tool-text", "--tool-activity"])

    cli.main()

    output = capsys.readouterr()
    assert output.err == ""
    lines = output.out.splitlines()
    assert any(line == "  bash: 1 request, 1 recorded reply" for line in lines)
    assert any(line == "  edit_file: 3 requests, 1 recorded reply" for line in lines)
    assert any(line == "  read_file: 2 requests, 1 recorded reply" for line in lines)
    assert any(line == "  write_file: 1 request, 1 recorded reply" for line in lines)
    assert "private" not in output.out and "dup" not in output.out
    assert path.read_bytes() == before


def test_inspect_tool_activity_empty_report(isolated_sessions, monkeypatch, capsys):
    session.save_session([{"role": "user", "content": "no tools"}, {"role": "assistant", "content": "answer"}],
                         "fixture-model", "quiet-tools")
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "quiet-tools", "--tool-activity", "--json"])
    cli.main()
    assert json.loads(capsys.readouterr().out)["tool_activity"] == []


def test_inspect_tool_activity_combines_with_file_activity(isolated_sessions, monkeypatch, capsys):
    session.save_session(_file_activity_history(), "fixture-model", "both")
    monkeypatch.setattr(
        sys, "argv",
        ["corecoder", "--inspect-session", "both", "--tool-activity", "--file-activity", "--json"],
    )

    cli.main()

    report = json.loads(capsys.readouterr().out)
    assert len(report["tool_activity"]) == 4 and len(report["file_activity"]) == 4


@pytest.mark.parametrize("other", [[], ["--list-sessions"], ["--resume", "old"]])
def test_tool_activity_option_is_only_valid_for_session_inspection(isolated_sessions, monkeypatch, capsys, other):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--tool-activity", *other])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2 and "--tool-activity requires --inspect-session" in capsys.readouterr().err


def _tool_failure_history():
    return [
        {"role": "user", "content": "run checks"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "b1", "type": "function", "function": {"name": "bash", "arguments": json.dumps({"command": "false"})}},
            {"id": "r1", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"file_path": "missing"})}},
            {"id": "b2", "type": "function", "function": {"name": "bash", "arguments": json.dumps({"command": "echo error"})}},
        ]},
        {"role": "tool", "tool_call_id": "b1", "content": "[exit code: 1]"},
        {"role": "tool", "tool_call_id": "r1", "content": "Error: missing not found"},
        {"role": "tool", "tool_call_id": "b2", "content": "error"},
        {"role": "user", "content": "again"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "b1", "type": "function", "function": {"name": "bash", "arguments": json.dumps({"command": "rm old"})}},
        ]},
        {"role": "tool", "tool_call_id": "b1", "content": "Permission denied: user refused"},
    ]


def test_inspect_tool_failures_counts_only_failed_replies(isolated_sessions, monkeypatch, capsys):
    session.save_session(_tool_failure_history(), "fixture-model", "failures")
    path = isolated_sessions / "failures.json"
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "failures", "--tool-failures", "--json"])

    cli.main()

    output = capsys.readouterr()
    assert output.err == "" and "Permission denied" not in output.out and "[exit code: 1]" not in output.out
    assert json.loads(output.out)["tool_failures"] == [
        {"tool": "bash", "failed_replies": 2, "exit_codes": [1]},
        {"tool": "read_file", "failed_replies": 1, "exit_codes": []},
    ]
    assert path.read_bytes() == before


def test_inspect_tool_failures_ignores_shell_markers_in_file_content(isolated_sessions, tmp_path, monkeypatch, capsys):
    from corecoder.tools.read import ReadFileTool

    path = tmp_path / "example.log"
    path.write_text("[exit code: 9]\n", encoding="utf-8")
    reply = ReadFileTool().execute(str(path))
    assert reply == "1\t[exit code: 9]"
    history = [
        {"role": "user", "content": "read the log"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "read", "function": {"name": "read_file", "arguments": json.dumps({"file_path": str(path)})}},
        ]},
        {"role": "tool", "tool_call_id": "read", "content": reply},
    ]
    session.save_session(history, "fixture-model", "read-log")
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "read-log", "--tool-failures", "--json"])
    cli.main()
    assert json.loads(capsys.readouterr().out)["tool_failures"] == []


def test_inspect_tool_failures_uses_only_the_shell_exit_suffix(isolated_sessions, monkeypatch, capsys):
    from corecoder.tools.bash import BashTool

    bash = BashTool()
    commands = ["printf '[exit code: 9]\\ncompleted\\n'", "printf '[exit code: 9]\\n'; exit 7"]
    replies = [bash.execute(command=command) for command in commands]
    assert replies[0] == "[exit code: 9]\ncompleted"
    assert replies[1].endswith("[exit code: 7]")

    history = [
        {"role": "user", "content": "run commands"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": str(i), "function": {"name": "bash", "arguments": json.dumps({"command": command})}}
            for i, command in enumerate(commands)
        ]},
        *[{"role": "tool", "tool_call_id": str(i), "content": reply} for i, reply in enumerate(replies)],
    ]
    session.save_session(history, "fixture-model", "shell-log")
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "shell-log", "--tool-failures", "--json"])
    cli.main()
    assert json.loads(capsys.readouterr().out)["tool_failures"] == [
        {"tool": "bash", "failed_replies": 1, "exit_codes": [7]},
    ]


def test_inspect_tool_failures_text_and_empty(isolated_sessions, monkeypatch, capsys):
    session.save_session(_tool_failure_history(), "fixture-model", "failure-text")
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "failure-text", "--tool-failures"])
    cli.main()
    output = capsys.readouterr()
    assert output.err == ""
    assert "bash: 2 failed replies (exit codes: 1)" in output.out
    assert "read_file: 1 failed replies" in output.out
    assert "Permission denied" not in output.out and "[exit code: 1]" not in output.out

    session.save_session([{"role": "user", "content": "no tools"}, {"role": "assistant", "content": "answer"}],
                         "fixture-model", "quiet-failures")
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "quiet-failures", "--tool-failures", "--json"])
    cli.main()
    assert json.loads(capsys.readouterr().out)["tool_failures"] == []


@pytest.mark.parametrize("other", [[], ["--list-sessions"], ["--resume", "old"]])
def test_tool_failures_option_is_only_valid_for_session_inspection(isolated_sessions, monkeypatch, capsys, other):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--tool-failures", *other])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2 and "--tool-failures requires --inspect-session" in capsys.readouterr().err


@pytest.mark.parametrize("left_tail,right_tail,shared,difference", [
    ([], [], 1, None),
    ([{"role": "assistant", "content": "private left"}], [], 1, None),
    ([], [{"role": "assistant", "content": "private right"}], 1, None),
    ([{"role": "assistant", "content": "private left"}],
     [{"role": "assistant", "content": "private right"}], 1, 2),
    ([{"role": "tool", "content": {"enabled": True}}],
     [{"role": "tool", "content": {"enabled": 1}}], 1, 2),
])
def test_compare_sessions_reports_only_the_stored_prefix(
    isolated_sessions, monkeypatch, capsys, left_tail, right_tail, shared, difference,
):
    left = [{"role": "user", "content": {"note": "private start", "step": 1}}, *left_tail]
    right = [{"content": {"step": 1, "note": "private start"}, "role": "user"}, *right_tail]
    session.save_session(left, "private-model-a", "left")
    session.save_session(right, "private-model-b", "right")
    before = {p.name: p.read_bytes() for p in isolated_sessions.iterdir()}
    monkeypatch.setattr(sys, "argv", ["corecoder", "--compare-sessions", "left", "right"])

    cli.main()

    result = capsys.readouterr()
    assert result.err == ""
    assert f"Shared stored messages: {shared}" in result.out
    assert f"Remaining messages: {len(left) - shared} left, {len(right) - shared} right" in result.out
    assert "Left: left" in result.out and "Right: right" in result.out
    assert "private" not in result.out
    if difference is None:
        assert "First different stored message:" not in result.out
    else:
        assert f"First different stored message: {difference}" in result.out
    assert {p.name: p.read_bytes() for p in isolated_sessions.iterdir()} == before


@pytest.mark.parametrize("args,reason", [
    (["missing", "valid"], "not found"),
    (["valid", "corrupt"], "invalid session file"),
])
def test_compare_sessions_reports_bad_inputs_without_partial_output(
    isolated_sessions, monkeypatch, capsys, args, reason,
):
    session.save_session([], "m", "valid")
    (isolated_sessions / "corrupt.json").write_text('{"model": "private", "messages": null}', encoding="utf-8")
    before = {p.name: p.read_bytes() for p in isolated_sessions.iterdir()}
    monkeypatch.setattr(sys, "argv", ["corecoder", "--compare-sessions", *args])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 1
    result = capsys.readouterr()
    assert result.out == "" and reason in result.err and "private" not in result.err
    assert {p.name: p.read_bytes() for p in isolated_sessions.iterdir()} == before


@pytest.mark.parametrize("other", [
    ["--list-sessions"], ["--inspect-session", "one"], ["--resume", "one"],
    ["--fork-session", "one", "--before-turn", "1"], ["--before-turn", "1"], ["-p", ""], ["--demo"],
])
def test_compare_sessions_cannot_start_another_mode(other, isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--compare-sessions", "left", "right", *other])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 2
    assert "error:" in capsys.readouterr().err
    assert not isolated_sessions.exists()


def test_list_sessions_offline(isolated_sessions, monkeypatch, capsys):
    sid = session.save_session([
        {"role": "user", "content": "[note] 看上次的结果"},
        {"role": "assistant", "content": "not shown in a preview"},
    ], "research-model")
    path = isolated_sessions / f"{sid}.json"
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions"])

    cli.main()

    output = capsys.readouterr().out
    assert sid in output
    assert "research-model" in output
    assert "[note] 看上次的结果" in " ".join(output.split())
    assert "not shown" not in output
    assert path.read_bytes() == before


@pytest.mark.parametrize("query", ["OLDER-SNAPSHOT", "QWEN-LEGACY", "翻上次"])
def test_list_sessions_searches_before_the_recent_limit(isolated_sessions, monkeypatch, capsys, query):
    session.save_session([{"role": "user", "content": "翻上次的结果"}], "qwen-legacy", "older-snapshot")
    for i in range(22):
        session.save_session([], "latest-model", f"recent-{i:02}")
    before = {p.name: p.read_bytes() for p in isolated_sessions.iterdir()}
    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", query])

    cli.main()

    output = capsys.readouterr()
    assert output.err == ""
    assert "older-snapshot" in output.out
    assert "recent-" not in output.out
    assert {p.name: p.read_bytes() for p in isolated_sessions.iterdir()} == before


def _directory_archive(root, name, cwd, prompt="release checks"):
    root.mkdir(exist_ok=True)
    path = root / f"{name}.json"
    path.write_text(json.dumps({
        "model": "local-model", "saved_at": "2026-01-01 12:00:00",
        "cwd": cwd, "messages": [{"role": "user", "content": prompt}],
    }), encoding="utf-8")
    return path


def test_list_sessions_here_intersects_query_before_limit(isolated_sessions, tmp_path, monkeypatch, capsys):
    project = tmp_path / "local"
    project.mkdir()
    monkeypatch.chdir(project)
    _directory_archive(isolated_sessions, "earlier-local", str(project.resolve()))
    _directory_archive(isolated_sessions, "unrelated-local", str(project.resolve()), "draft docs")
    for i in range(22):
        _directory_archive(isolated_sessions, f"recent-{i:02}", str(tmp_path / "elsewhere"))
    before = {p.name: p.read_bytes() for p in isolated_sessions.iterdir()}
    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "RELEASE", "--here", "--json"])

    cli.main()

    result = capsys.readouterr()
    assert not result.err
    assert json.loads(result.out) == [{
        "id": "earlier-local", "model": "local-model", "saved_at": "2026-01-01 12:00:00", "preview": "release checks",
    }]
    assert {p.name: p.read_bytes() for p in isolated_sessions.iterdir()} == before


def test_list_sessions_here_excludes_unknown_and_child_directories(isolated_sessions, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _directory_archive(isolated_sessions, "this-project", str(tmp_path.resolve()))
    _directory_archive(isolated_sessions, "child-project", str(tmp_path / "child"))
    _directory_archive(isolated_sessions, "invalid-field", [str(tmp_path)])
    _directory_archive(isolated_sessions, "relative-field", ".")
    session.save_session([], "legacy-model", "old-format")
    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--here"])

    cli.main()

    result = capsys.readouterr()
    assert not result.err
    assert "this-project" in result.out
    assert all(name not in result.out for name in ("child-project", "invalid-field", "relative-field", "old-format"))
    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--json"])
    cli.main()
    assert {row["id"] for row in json.loads(capsys.readouterr().out)} == {
        "this-project", "child-project", "invalid-field", "relative-field", "old-format",
    }

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--here", "--json"])
    cli.main()
    assert json.loads(capsys.readouterr().out) == []


def test_fork_keeps_the_original_directory_when_run_elsewhere(isolated_sessions, tmp_path, monkeypatch, capsys):
    origin = tmp_path / "original-project"
    origin.mkdir()
    parent = _directory_archive(isolated_sessions, "source", str(origin.resolve()))
    before = parent.read_bytes()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["corecoder", "--fork-session", "source", "--before-turn", "1"])

    cli.main()

    sid = capsys.readouterr().out.strip().removeprefix("Forked session: ")
    child = json.loads((isolated_sessions / f"{sid}.json").read_text(encoding="utf-8"))
    assert child["cwd"] == str(origin.resolve())
    assert not child["messages"] and parent.read_bytes() == before


@pytest.mark.parametrize("mode", [[], ["--inspect-session", "saved"], ["--resume", "saved"]])
def test_here_requires_the_catalog_mode(mode, isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--here", *mode])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert "--here requires --list-sessions" in capsys.readouterr().err
    assert not isolated_sessions.exists()


def test_list_sessions_does_not_search_hidden_message_content(isolated_sessions, monkeypatch, capsys):
    session.save_session([
        {"role": "user", "content": "A" * 80 + "hidden-value"},
        {"role": "assistant", "content": "hidden-value"},
    ], "model", "saved")
    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "hidden-value"])

    cli.main()

    output = capsys.readouterr()
    assert "No saved sessions match." in output.out
    assert "hidden-value" not in output.out + output.err


@pytest.mark.parametrize("query,json_output", [("STRASSE", True), ("随后说明", False)])
def test_search_content_matches_later_dialogue(query, json_output, isolated_sessions, monkeypatch, capsys):
    session.save_session([
        {"role": "user", "content": "Opening prompt"},
        {"role": "assistant", "content": "Straße details", "tool_calls": [{"id": "fixture"}]},
        {"role": "user", "content": "随后说明"},
    ], "model", "matching")
    before = (isolated_sessions / "matching.json").read_bytes()
    args = ["corecoder", "--list-sessions", query, "--search-content"]
    monkeypatch.setattr(sys, "argv", args + (["--json"] if json_output else []))

    cli.main()

    result = capsys.readouterr()
    assert result.err == ""
    if json_output:
        [row] = json.loads(result.out)
        assert set(row) == {"id", "model", "saved_at", "preview"}
        assert row["id"] == "matching" and row["preview"] == "Opening prompt"
    else:
        assert "matching" in result.out and "Opening prompt" in result.out
    assert "Straße" not in result.out and "随后说明" not in result.out
    assert (isolated_sessions / "matching.json").read_bytes() == before


def test_search_content_excludes_summary_and_hidden_fields(isolated_sessions, monkeypatch, capsys):
    marker = "[Context compressed - conversation summary]"
    session.save_session([
        {"role": "user", "content": f"{marker}\nhidden value"},
        {"role": "assistant", "content": "Got it, I have the context from our earlier conversation."},
        {"role": "system", "content": "hidden value"},
        {"role": "tool", "content": "hidden value"},
        {"role": "user", "content": {"body": "hidden value"}},
        {"role": "user", "content": "First retained prompt"},
        {"role": "assistant", "content": "Next step", "reasoning_content": "hidden value",
         "tool_calls": [{"function": {"arguments": "hidden value"}}]},
        {"role": "user", "content": f"{marker}\nQuoted during discussion"},
    ], "metadata-only", "fixture")
    for query in ("hidden value", "earlier conversation", "metadata-only", "prompt Next"):
        monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", query, "--search-content", "--json"])
        cli.main()
        assert json.loads(capsys.readouterr().out) == []

    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", marker, "--search-content", "--json"])
    cli.main()
    [row] = json.loads(capsys.readouterr().out)
    assert row["preview"] == "First retained prompt"


def test_search_content_combines_directory_match_and_limit(isolated_sessions, tmp_path, monkeypatch, capsys):
    here, elsewhere = tmp_path / "here", tmp_path / "elsewhere"
    here.mkdir()
    elsewhere.mkdir()
    history = [{"role": "assistant", "content": "build receipt"}]
    for i in range(21):
        session.save_session(history, "m", f"here_{i:02}", cwd=str(here))
        session.save_session(history, "m", f"z_away_{i:02}", cwd=str(elsewhere))
    session.save_session(history, "m", "z_old")
    monkeypatch.chdir(here)
    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "build receipt", "--search-content", "--here", "--json"])

    cli.main()

    rows = json.loads(capsys.readouterr().out)
    assert [row["id"] for row in rows] == [f"here_{i:02}" for i in range(20, 0, -1)]
    assert all(row["preview"] == "" for row in rows)


@pytest.mark.parametrize("args", [[], ["--list-sessions"], ["--list-sessions", "  "]])
def test_search_content_requires_a_query(args, isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--search-content", *args])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert "--search-content requires --list-sessions QUERY" in capsys.readouterr().err
    assert not isolated_sessions.exists()


def test_list_sessions_skips_non_object_record(isolated_sessions, monkeypatch, capsys):
    sid = session.save_session([{"role": "user", "content": "keep this"}], "m")
    unreadable = isolated_sessions / "zz_not_a_session.json"
    unreadable.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions"])

    cli.main()

    output = capsys.readouterr().out
    assert sid in output
    assert "zz_not_a_session" not in output
    assert unreadable.read_text(encoding="utf-8") == "[]"


def test_list_sessions_empty_is_read_only(isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions"])

    cli.main()

    assert "No saved sessions." in capsys.readouterr().out
    assert not isolated_sessions.exists()


def test_json_session_catalog_has_only_visible_fields(isolated_sessions, monkeypatch, capsys):
    session.save_session([
        {"role": "user", "content": "检查发布"},
        {"role": "assistant", "content": "not in the catalog"},
    ], "local-model", "keep")
    session.save_session([], "other-model", "skip")
    before = {p.name: p.read_bytes() for p in isolated_sessions.iterdir()}
    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "发布", "--json"])

    cli.main()

    result = capsys.readouterr()
    assert result.err == ""
    [row] = json.loads(result.out)
    assert set(row) == {"id", "model", "saved_at", "preview"}
    assert row["id"] == "keep" and row["model"] == "local-model"
    assert row["preview"] == "检查发布"
    assert "not in the catalog" not in result.out
    assert {p.name: p.read_bytes() for p in isolated_sessions.iterdir()} == before


def test_json_session_catalog_returns_empty_array(isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--json"])

    cli.main()

    assert json.loads(capsys.readouterr().out) == []
    assert not isolated_sessions.exists()


def test_session_catalog_json_cannot_start_an_agent(isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--json"])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 2
    assert "--json requires --list-sessions" in capsys.readouterr().err


@pytest.mark.parametrize("other", [["--resume", "old-id"], ["--prompt", "hello"], ["--demo"]])
def test_list_sessions_cannot_start_another_mode(other, isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", *other])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 2
    stderr = capsys.readouterr().err
    assert "--list-sessions" in stderr
    assert "not allowed with" in stderr or "cannot be combined" in stderr
    assert not isolated_sessions.exists()


def test_inspect_session_only_prints_metadata(isolated_sessions, monkeypatch, capsys):
    isolated_sessions.mkdir()
    path = isolated_sessions / "restored.json"
    history = [
        {"role": "user", "content": "private question from yesterday"},
        {"role": "assistant", "content": None, "tool_calls": [{
            "id": "call_fixture", "type": "function", "function": {"name": "read_file", "arguments": "{}"},
        }]},
        {"role": "tool", "tool_call_id": "call_fixture", "content": "private tool response"},
    ]
    path.write_text(json.dumps({
        "model": "saved-model", "saved_at": "2026-11-25 09:00:00", "messages": history,
    }), encoding="utf-8")
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "restored"])

    cli.main()

    result = capsys.readouterr()
    assert result.err == ""
    assert "Session: restored" in result.out
    assert "Model: saved-model" in result.out
    assert "Saved: 2026-11-25 09:00:00" in result.out
    assert "Messages: 3" in result.out
    assert "Retained turns: 1" in result.out
    assert "private" not in result.out and "call_fixture" not in result.out
    assert session.load_session("restored") == (history, "saved-model")
    assert path.read_bytes() == before


@pytest.mark.parametrize("summarized", [False, True])
def test_inspect_session_json_reports_counts_without_dialogue(isolated_sessions, monkeypatch, capsys, summarized):
    history = [
        {"role": "user", "content": "private question"},
        {"role": "assistant", "content": "private answer", "reasoning_content": "private reasoning"},
        {"role": "tool", "tool_call_id": "fixture_call", "content": "private tool output"},
    ]
    if summarized:
        history[:0] = [
            {"role": "user", "content": "[Hard context reset]\nprivate recap"},
            {"role": "assistant", "content": "Context restored. Continuing from where we left off."},
        ]
    isolated_sessions.mkdir()
    path = isolated_sessions / "saved.json"
    path.write_text(json.dumps({"model": "研究模型", "messages": history}), encoding="utf-8")
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "saved", "--json"])

    cli.main()

    result = capsys.readouterr()
    assert result.err == ""
    assert json.loads(result.out) == {
        "id": "saved", "model": "研究模型", "saved_at": "?",
        "stored_messages": len(history), "retained_turns": 1,
    }
    assert list(isolated_sessions.iterdir()) == [path] and path.read_bytes() == before


@pytest.mark.parametrize("exists,reason", [(False, "not found"), (True, "invalid session file")])
def test_inspect_session_json_errors_leave_stdout_empty(isolated_sessions, monkeypatch, capsys, exists, reason):
    if exists:
        isolated_sessions.mkdir()
        (isolated_sessions / "saved.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "saved", "--json"])

    with pytest.raises(SystemExit) as error:
        cli.main()

    result = capsys.readouterr()
    assert error.value.code == 1 and reason in result.err and not result.out


def test_fork_keeps_complete_prefix_without_starting_a_run(isolated_sessions, monkeypatch, capsys):
    prefix = [
        {"role": "user", "content": "private starting point"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": f"call_{i}", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
            for i in (1, 2)
        ]},
        {"role": "tool", "tool_call_id": "call_1", "content": "first note"},
        {"role": "tool", "tool_call_id": "call_2", "content": "second note"},
        {"role": "assistant", "content": "private answer"},
    ]
    original = [*prefix, {"role": "user", "content": "try the first approach"}]
    sid = session.save_session(original, "saved-model", "original")
    source = isolated_sessions / f"{sid}.json"
    before = source.read_bytes()
    monkeypatch.setattr(sys, "argv", ["corecoder", "--fork-session", sid, "--before-turn", "2"])

    cli.main()

    result = capsys.readouterr()
    assert result.err == ""
    child, = (path for path in isolated_sessions.iterdir() if path != source)
    assert result.out.strip() == f"Forked session: {child.stem}"
    assert child.suffix == ".json"
    assert session.load_session(child.stem) == (prefix, "saved-model")
    assert source.read_bytes() == before


@pytest.mark.parametrize("collapse", [False, True])
def test_fork_skips_generated_summary_for_numbering(isolated_sessions, monkeypatch, capsys, collapse):
    history = [
        message for turn in ("old", "keep", "drop") for message in (
            {"role": "user", "content": f"{turn} notes"},
            {"role": "assistant", "content": f"{turn} answer"},
        )
    ]
    context = ContextManager()
    if collapse:
        context._hard_collapse(history, llm=None)
    else:
        assert context._summarize_old(history, llm=None, keep_recent=4)
    sid = session.save_session(history, "saved-model", "original")
    source = isolated_sessions / f"{sid}.json"
    before = source.read_bytes()
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", sid])

    cli.main()

    assert "Retained turns: 2" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["corecoder", "--fork-session", sid, "--before-turn", "2"])
    cli.main()

    child, = (path.stem for path in isolated_sessions.glob("*.json") if path != source)
    assert session.load_session(child) == (history[:4], "saved-model")
    assert source.read_bytes() == before


@pytest.mark.parametrize("first_content", [
    "[Context compressed - conversation summary]\nExplain this documentation sample.",
    [{"type": "text", "text": "first question"}],
])
def test_fork_before_first_user_turn_can_start_empty(isolated_sessions, monkeypatch, capsys, first_content):
    sid = session.save_session([
        {"role": "user", "content": first_content},
        {"role": "assistant", "content": "This is a normal answer."},
    ], "saved-model")
    monkeypatch.setattr(sys, "argv", ["corecoder", "--fork-session", sid, "--before-turn", "1"])

    cli.main()

    child = capsys.readouterr().out.strip().removeprefix("Forked session: ")
    assert child != sid
    assert session.load_session(child) == ([], "saved-model")


@pytest.mark.parametrize("argv", [
    ["--fork-session", "id"],
    ["--before-turn", "1"],
    ["--fork-session", "id", "--before-turn", "0"],
    ["--fork-session", "id", "--before-turn", "two"],
    *[["--fork-session", "id", "--before-turn", "1", *option] for option in (
        ["--list-sessions"], ["--inspect-session", "id"], ["--resume", "id"], ["-p", ""], ["--demo"],
    )],
])
def test_fork_rejects_conflicting_or_incomplete_arguments(isolated_sessions, monkeypatch, capsys, argv):
    monkeypatch.setattr(sys, "argv", ["corecoder", *argv])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 2
    assert "error:" in capsys.readouterr().err
    assert not isolated_sessions.exists()


@pytest.mark.parametrize("history,turn,count", [
    ([], "1", 0),
    ([{"role": "user", "content": "only prompt"}], "2", 1),
    ([
        {"role": "user", "content": "[Hard context reset]\n"},
        {"role": "assistant", "content": "Context restored. Continuing from where we left off."},
    ], "1", 0),
])
def test_fork_rejects_turns_not_in_the_archive(isolated_sessions, monkeypatch, capsys, history, turn, count):
    sid = session.save_session(history, "saved-model", "original")
    source = isolated_sessions / f"{sid}.json"
    before = source.read_bytes()
    monkeypatch.setattr(sys, "argv", ["corecoder", "--fork-session", sid, "--before-turn", turn])

    with pytest.raises(SystemExit) as error:
        cli.main()

    result = capsys.readouterr()
    assert error.value.code == 1
    assert f"Retained turns: {count}" in result.err and not result.out
    assert list(isolated_sessions.iterdir()) == [source]
    assert source.read_bytes() == before


@pytest.mark.parametrize("failure", ["collision", "fsync", "link"])
def test_failed_fork_leaves_existing_archives_unchanged(isolated_sessions, monkeypatch, capsys, failure):
    sid = session.save_session([{"role": "user", "content": "first"}], "saved-model", "original")
    session.save_session([{"role": "user", "content": "not the fork"}], "other-model", "occupied")
    before = {path.name: path.read_bytes() for path in isolated_sessions.iterdir()}

    def fail(*args):
        raise OSError("fixture write refused")

    if failure == "collision":
        monkeypatch.setattr(session, "_new_session_id", lambda: "occupied")
    else:
        monkeypatch.setattr(session.os, failure, fail)
    monkeypatch.setattr(sys, "argv", ["corecoder", "--fork-session", sid, "--before-turn", "1"])

    with pytest.raises(SystemExit) as error:
        cli.main()

    result = capsys.readouterr()
    assert error.value.code == 1
    assert "Could not create a new session file" in result.err and not result.out
    assert {path.name: path.read_bytes() for path in isolated_sessions.iterdir()} == before


def test_fork_reports_created_session_even_if_staging_cleanup_fails(isolated_sessions, monkeypatch, capsys, caplog):
    sid = session.save_session([{"role": "user", "content": "first"}], "saved-model", "original")
    unlink = type(isolated_sessions).unlink

    def fail_staging_cleanup(path, *args, **kwargs):
        if path.parent == isolated_sessions.resolve() and path.suffix == ".tmp":
            raise PermissionError("fixture cleanup refused")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(type(isolated_sessions), "unlink", fail_staging_cleanup)
    monkeypatch.setattr(sys, "argv", ["corecoder", "--fork-session", sid, "--before-turn", "1"])

    cli.main()

    child = capsys.readouterr().out.strip().removeprefix("Forked session: ")
    assert session.load_session(child) == ([], "saved-model")
    assert "Could not remove temporary session file" in caplog.text


@pytest.mark.parametrize("prefix", [
    ("[Context compressed - conversation summary]", "Got it, I have the context from our earlier conversation."),
    ("[Hard context reset]", "Context restored. Continuing from where we left off."),
])
def test_export_keeps_only_retained_visible_text(prefix, isolated_sessions, monkeypatch, capsys):
    marker, ack = prefix
    history = [
        {"role": "user", "content": f"{marker}\nprivate summary"},
        {"role": "assistant", "content": ack},
        {"role": "system", "content": "private system message"},
        {"role": "user", "content": "你好\n\n`next step`"},
        {"role": "assistant", "content": "Visible answer.",
         "tool_calls": [{"function": {"arguments": "private arguments"}}], "reasoning_content": "private reasoning"},
        {"role": "tool", "content": "private tool response"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "private call"}]},
        {"role": "user", "content": {"note": "private structured data"}},
        {"role": "user", "content": f"{marker}\nQuoted in dialogue"},
    ]
    isolated_sessions.mkdir()
    (isolated_sessions / "fixture.json").write_text(
        json.dumps({"model": "fixture-model", "messages": history}, ensure_ascii=False), encoding="utf-8",
    )
    before = {p.name: p.read_bytes() for p in isolated_sessions.iterdir()}
    monkeypatch.setattr(sys, "argv", ["corecoder", "--export-session", "fixture"])

    for _ in range(2):
        cli.main()
        result = capsys.readouterr()
        assert result.err == ""
        assert result.out == (
            "# Session fixture\n\n## User\n\n你好\n\n`next step`\n\n"
            "## Assistant\n\nVisible answer.\n\n"
            f"## User\n\n{marker}\nQuoted in dialogue\n"
        )
    assert {p.name: p.read_bytes() for p in isolated_sessions.iterdir()} == before


def test_export_json_returns_machine_readable_dialogue(isolated_sessions, monkeypatch, capsys):
    history = [
        {"role": "user", "content": "你好"},
        {"role": "assistant", "content": "Visible answer.",
         "tool_calls": [{"function": {"arguments": "private arguments"}}], "reasoning_content": "private reasoning"},
        {"role": "tool", "content": "private tool response"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "private call"}]},
        {"role": "user", "content": {"note": "private structured data"}},
        {"role": "user", "content": "第二问"},
    ]
    session.save_session(history, "fixture-model", "fixture")
    path = isolated_sessions / "fixture.json"
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["corecoder", "--export-session", "fixture", "--format", "json"])

    cli.main()

    result = capsys.readouterr()
    assert result.err == ""
    payload = json.loads(result.out)
    assert payload["session_id"] == "fixture"
    assert payload["model"] == "fixture-model"
    assert payload["saved_at"]
    assert payload["messages"] == [
        {"role": "user", "content": "你好"},
        {"role": "assistant", "content": "Visible answer."},
        {"role": "user", "content": "第二问"},
    ]
    assert "private" not in result.out
    assert path.read_bytes() == before


def test_export_json_empty_dialogue_has_empty_messages(isolated_sessions, monkeypatch, capsys):
    session.save_session([{"role": "tool", "content": "hidden"}], "m", "empty")
    monkeypatch.setattr(sys, "argv", ["corecoder", "--export-session", "empty", "--format", "json"])

    cli.main()

    result = capsys.readouterr()
    assert result.err == ""
    assert json.loads(result.out)["messages"] == []
    assert "hidden" not in result.out


def test_export_json_format_requires_export_session(isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--format", "json"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert "--format requires --export-session" in capsys.readouterr().err


def test_export_empty_dialogue_has_no_hidden_content(isolated_sessions, monkeypatch, capsys):
    session.save_session([{"role": "user", "content": "  "}, {"role": "tool", "content": "hidden"}], "m", "empty")
    monkeypatch.setattr(sys, "argv", ["corecoder", "--export-session", "empty"])

    cli.main()

    result = capsys.readouterr()
    assert result.err == ""
    assert result.out == "# Session empty\n\nNo retained dialogue.\n"


def test_export_all_sessions_writes_complete_archive_without_modifying_sources(isolated_sessions, tmp_path, monkeypatch, capsys):
    _directory_archive(isolated_sessions, "alpha", str(tmp_path), "Visible prompt")
    session.save_session([{"role": "tool", "content": "private tool output"}], "empty-model", "beta")
    (isolated_sessions / "corrupt.json").write_text('{"model": "m", "messages": null}', encoding="utf-8")
    before = {path.name: path.read_bytes() for path in isolated_sessions.iterdir()}
    destination = tmp_path / "backup"
    monkeypatch.setattr(sys, "argv", ["corecoder", "--export-all-sessions", str(destination)])

    cli.main()

    result = capsys.readouterr()
    assert result.err == "" and f"Exported 2 sessions to {destination}" in result.out
    assert (destination / "alpha.md").read_text(encoding="utf-8") == "# Session alpha\n\n## User\n\nVisible prompt\n"
    assert (destination / "beta.md").read_text(encoding="utf-8") == "# Session beta\n\nNo retained dialogue.\n"
    index = json.loads((destination / "index.json").read_text(encoding="utf-8"))
    assert [row["id"] for row in index] == ["beta", "alpha"]
    assert index[0] == {
        "id": "beta", "model": "empty-model", "saved_at": index[0]["saved_at"],
        "file": "beta.md", "stored_messages": 1, "retained_turns": 0,
    }
    assert index[1]["file"] == "alpha.md" and index[1]["stored_messages"] == 1 and index[1]["retained_turns"] == 1
    assert {path.name: path.read_bytes() for path in isolated_sessions.iterdir()} == before


def test_export_all_sessions_here_exports_only_the_current_directory(isolated_sessions, tmp_path, monkeypatch, capsys):
    project = tmp_path / "project"
    project.mkdir()
    _directory_archive(isolated_sessions, "local", str(project.resolve()))
    _directory_archive(isolated_sessions, "other", str(tmp_path / "elsewhere"))
    destination = tmp_path / "backup-here"
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", ["corecoder", "--export-all-sessions", str(destination), "--here"])

    cli.main()

    assert [row["id"] for row in json.loads((destination / "index.json").read_text(encoding="utf-8"))] == ["local"]
    assert (destination / "local.md").is_file() and not (destination / "other.md").exists()


def test_export_all_sessions_rejects_an_existing_destination_without_overwrite(isolated_sessions, tmp_path, monkeypatch, capsys):
    session.save_session([], "m", "source")
    destination = tmp_path / "occupied"
    destination.mkdir()
    keep = destination / "keep.txt"
    keep.write_text("do not replace", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["corecoder", "--export-all-sessions", str(destination)])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 1 and "already exists" in capsys.readouterr().err
    assert keep.read_text(encoding="utf-8") == "do not replace"
    assert not (destination / "index.json").exists()


def test_export_all_sessions_cleans_its_staging_directory_on_failure(isolated_sessions, tmp_path, monkeypatch, capsys):
    session.save_session([{"role": "user", "content": "kept"}], "m", "source")
    destination = tmp_path / "failed-backup"
    original_write_text = type(destination).write_text

    def fail_index(path, *args, **kwargs):
        if path.name == "index.json":
            raise OSError("fixture disk full")
        return original_write_text(path, *args, **kwargs)

    monkeypatch.setattr(type(destination), "write_text", fail_index)
    monkeypatch.setattr(sys, "argv", ["corecoder", "--export-all-sessions", str(destination)])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 1 and "could not export sessions" in capsys.readouterr().err.lower()
    assert not destination.exists() and not list(tmp_path.glob(".failed-backup.tmp-*"))


def test_export_all_sessions_empty_archive_has_an_empty_index(isolated_sessions, tmp_path, monkeypatch, capsys):
    destination = tmp_path / "empty-backup"
    monkeypatch.setattr(sys, "argv", ["corecoder", "--export-all-sessions", str(destination)])

    cli.main()

    assert json.loads((destination / "index.json").read_text(encoding="utf-8")) == []
    assert "Exported 0 sessions" in capsys.readouterr().out


@pytest.mark.parametrize("other", [["--resume", "id"], ["-p", ""], ["--demo"], ["--list-sessions"], ["--json"]])
def test_export_session_rejects_conflicting_modes(other, isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--export-session", "fixture", *other])
    with pytest.raises(SystemExit) as error:
        cli.main()
    result = capsys.readouterr()
    assert error.value.code == 2 and not result.out
    diagnostic = "requires --list-sessions" if other == ["--json"] else "--export-session"
    assert diagnostic in result.err
    assert not isolated_sessions.exists()


@pytest.mark.parametrize("mode", ["--inspect-session", "--resume", "--fork-session", "--export-session"])
@pytest.mark.parametrize("case,diagnostic", [
    ("missing", "not found"),
    ("unreadable", "could not read"),
    ("bad_json", "invalid session file"),
    ("bad_structure", "invalid session file"),
])
def test_offline_session_failure_precedes_configuration(mode, case, diagnostic, isolated_sessions, monkeypatch, capsys):
    isolated_sessions.mkdir()
    target = isolated_sessions / "fixture.json"
    if case == "bad_json":
        target.write_text("{", encoding="utf-8")
    elif case == "bad_structure":
        target.write_text('{"model": "m", "messages": null}', encoding="utf-8")
    elif case == "unreadable":
        target.write_text('{"model": "m", "messages": []}', encoding="utf-8")
        read_text = type(target).read_text

        def refuse_one(path, *args, **kwargs):
            if path == target.resolve():
                raise PermissionError("fixture denied")
            return read_text(path, *args, **kwargs)

        monkeypatch.setattr(type(target), "read_text", refuse_one)
    args = ["corecoder", mode, "fixture"]
    if mode == "--fork-session":
        args.extend(["--before-turn", "1"])
    monkeypatch.setattr(sys, "argv", args)

    with pytest.raises(SystemExit) as error:
        cli.main()

    result = capsys.readouterr()
    assert error.value.code == 1
    assert diagnostic in result.err.lower()
    assert "fixture" in result.err
    assert not result.out


@pytest.mark.parametrize("other", [["--resume", "old"], ["-p", "hello"], ["--demo"], ["--list-sessions"]])
def test_inspect_session_cannot_start_another_mode(other, isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "id", *other])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 2
    assert "--inspect-session" in capsys.readouterr().err
    assert not isolated_sessions.exists()


@pytest.mark.parametrize("prompt,override,model", [(None, [], "saved-model"), ("next step", ["--model", "chosen"], "chosen")])
def test_valid_resume_installs_history_and_selects_model_before_construction(
    prompt, override, model, isolated_sessions, monkeypatch,
):
    history = [{"role": "user", "content": "already here"}]
    sid = session.save_session(history, "saved-model")
    created = []
    handled = []
    args = ["corecoder", "--resume", sid, *override]
    if prompt:
        args.extend(["-p", prompt])
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr(cli.Config, "from_env", lambda: cli.Config(model="configured", api_key="fixture"))
    monkeypatch.setattr(cli, "load_mcp_tools", list)
    monkeypatch.setattr(cli, "load_hooks", list)
    monkeypatch.setattr(cli, "DEFAULT_STORE", isolated_sessions / "permissions.json")

    def make_llm(**kwargs):
        created.append(kwargs["model"])
        return SimpleNamespace(model=kwargs["model"])

    monkeypatch.setattr(cli, "LLM", make_llm)
    monkeypatch.setattr(cli, "_repl", lambda agent, cfg: handled.append((agent.messages, cfg.model, None)))
    monkeypatch.setattr(cli, "_run_once", lambda agent, message: handled.append((agent.messages, agent.llm.model, message)))

    cli.main()

    assert created == [model]
    assert handled == [(history, model, prompt)]


def test_inspect_usage_json_and_text(isolated_sessions, monkeypatch, capsys):
    usage = session.SessionUsage(
        1000, 500, {"gpt-4o-mini": (1000, 500)},
    )
    session.save_session([{"role": "user", "content": "cost check"}], "gpt-4o-mini", "cost", usage=usage)
    path = isolated_sessions / "cost.json"
    before = path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "cost", "--usage", "--json"])

    cli.main()

    output = capsys.readouterr()
    assert output.err == ""
    report = json.loads(output.out)
    assert report["usage"]["prompt_tokens"] == 1000
    assert report["usage"]["completion_tokens"] == 500
    assert report["usage"]["total_tokens"] == 1500
    assert report["usage"]["estimated_cost_usd"] == pytest.approx(0.00045)
    assert report["usage"]["models"] == {
        "gpt-4o-mini": {"prompt_tokens": 1000, "completion_tokens": 500},
    }
    assert path.read_bytes() == before

    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "cost", "--usage"])
    cli.main()
    text = capsys.readouterr().out
    assert "Usage: 1000 prompt + 500 completion = 1500 total" in text
    assert "Estimated cost: ~$0.0004" in text
    assert "gpt-4o-mini: 1000 prompt + 500 completion" in text


def test_inspect_usage_legacy_and_unpriced_models(isolated_sessions, monkeypatch, capsys):
    session.save_session([], "fixture-model", "legacy-cost")
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "legacy-cost", "--usage", "--json"])
    cli.main()
    assert json.loads(capsys.readouterr().out)["usage"] is None

    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "legacy-cost", "--usage"])
    cli.main()
    assert "Usage: not recorded" in capsys.readouterr().out

    session.save_session(
        [], "unpriced-model", "unpriced",
        usage=session.SessionUsage(10, 2, {"unpriced-model": (10, 2)}),
    )
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "unpriced", "--usage", "--json"])
    cli.main()
    assert json.loads(capsys.readouterr().out)["usage"]["estimated_cost_usd"] is None
    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "unpriced", "--usage"])
    cli.main()
    assert "Estimated cost: unavailable" in capsys.readouterr().out


@pytest.mark.parametrize("other", [[], ["--list-sessions"], ["--resume", "old"]])
def test_usage_option_is_only_valid_for_session_inspection(isolated_sessions, monkeypatch, capsys, other):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage", *other])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2 and "--usage requires --inspect-session" in capsys.readouterr().err


def test_resume_restores_saved_usage_counters(isolated_sessions, monkeypatch):
    history = [{"role": "user", "content": "continue"}]
    usage = session.SessionUsage(12, 5, {"saved-model": (12, 5)})
    sid = session.save_session(history, "saved-model", usage=usage)
    observed = {}
    monkeypatch.setattr(sys, "argv", ["corecoder", "--resume", sid])
    monkeypatch.setattr(cli.Config, "from_env", lambda: cli.Config(model="configured", api_key="fixture"))
    monkeypatch.setattr(cli, "load_mcp_tools", list)
    monkeypatch.setattr(cli, "load_hooks", list)
    monkeypatch.setattr(cli, "DEFAULT_STORE", isolated_sessions / "permissions.json")
    monkeypatch.setattr(cli, "LLM", lambda **kwargs: SimpleNamespace(model=kwargs["model"]))
    monkeypatch.setattr(cli, "_repl", lambda agent, cfg: observed.update(
        prompt=agent.llm.total_prompt_tokens,
        completion=agent.llm.total_completion_tokens,
        models=agent.llm._usage_by_model,
    ))

    cli.main()

    assert observed == {"prompt": 12, "completion": 5, "models": {"saved-model": [12, 5]}}


def test_usage_report_aggregates_saved_sessions(isolated_sessions, monkeypatch, capsys):
    session.save_session(
        [{"role": "user", "content": "first"}], "gpt-4o-mini", "alpha",
        usage=session.SessionUsage(1000, 500, {"gpt-4o-mini": (1000, 500)}),
    )
    session.save_session(
        [{"role": "user", "content": "second"}], "gpt-4.1-mini", "beta",
        usage=session.SessionUsage(200, 100, {"gpt-4.1-mini": (200, 100)}),
    )
    session.save_session([], "fixture-model", "legacy")
    before = {p.name: p.read_bytes() for p in isolated_sessions.iterdir()}
    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--json"])

    cli.main()

    output = capsys.readouterr()
    assert output.err == ""
    payload = json.loads(output.out)
    rows = {row["id"]: row for row in payload["sessions"]}
    assert set(rows) == {"alpha", "beta"}
    assert rows["alpha"] == {
        "id": "alpha", "model": "gpt-4o-mini", "saved_at": rows["alpha"]["saved_at"],
        "prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500,
        "estimated_cost_usd": pytest.approx(0.00045),
    }
    assert rows["beta"]["total_tokens"] == 300
    assert rows["beta"]["estimated_cost_usd"] == pytest.approx(0.00024)
    assert payload["sessions_without_usage"] == 1
    totals = payload["totals"]
    assert totals["sessions"] == 2
    assert (totals["prompt_tokens"], totals["completion_tokens"], totals["total_tokens"]) == (1200, 600, 1800)
    assert totals["estimated_cost_usd"] == pytest.approx(0.00069)
    assert totals["models"] == {
        "gpt-4.1-mini": {"prompt_tokens": 200, "completion_tokens": 100},
        "gpt-4o-mini": {"prompt_tokens": 1000, "completion_tokens": 500},
    }
    assert {p.name: p.read_bytes() for p in isolated_sessions.iterdir()} == before

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report"])
    cli.main()
    text = capsys.readouterr().out
    assert "Usage report: 2 sessions with recorded usage (1 without recorded usage)" in text
    assert "alpha (gpt-4o-mini," in text and "1500 total, ~$0.0004" in text
    assert "Total: 1200 prompt + 600 completion = 1800 total" in text
    assert "Estimated cost: ~$0.0007" in text
    assert "gpt-4.1-mini: 200 prompt + 100 completion" in text
    assert "first" not in text and "second" not in text


def test_usage_report_respects_here_and_reports_unpriced(isolated_sessions, monkeypatch, capsys, tmp_path):
    here, elsewhere = tmp_path / "here", tmp_path / "elsewhere"
    here.mkdir()
    elsewhere.mkdir()
    session.save_session(
        [], "unpriced-model", "here-session", cwd=str(here),
        usage=session.SessionUsage(10, 2, {"unpriced-model": (10, 2)}),
    )
    session.save_session(
        [], "gpt-4o-mini", "away-session", cwd=str(elsewhere),
        usage=session.SessionUsage(100, 50, {"gpt-4o-mini": (100, 50)}),
    )
    monkeypatch.chdir(here)
    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--here", "--json"])

    cli.main()

    payload = json.loads(capsys.readouterr().out)
    assert [row["id"] for row in payload["sessions"]] == ["here-session"]
    assert payload["sessions"][0]["estimated_cost_usd"] is None
    assert payload["totals"]["estimated_cost_usd"] is None
    assert payload["totals"]["total_tokens"] == 12

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--here"])
    cli.main()
    text = capsys.readouterr().out
    assert "Estimated cost: unavailable" in text


def test_usage_report_empty_and_invalid_combinations(isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--json"])
    cli.main()
    payload = json.loads(capsys.readouterr().out)
    assert payload["sessions"] == []
    assert payload["totals"]["sessions"] == 0
    assert payload["totals"]["estimated_cost_usd"] == 0.0
    assert not isolated_sessions.exists()

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report"])
    cli.main()
    assert "No saved sessions have recorded usage." in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--resume", "old"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert "--usage-report cannot be combined" in capsys.readouterr().err


def test_usage_report_since_until_filters_sessions_inclusively(isolated_sessions, monkeypatch, capsys):
    session.save_session(
        [], "gpt-4o-mini", "alpha",
        usage=session.SessionUsage(100, 50, {"gpt-4o-mini": (100, 50)}),
    )
    session.save_session(
        [], "gpt-4o-mini", "beta",
        usage=session.SessionUsage(200, 100, {"gpt-4o-mini": (200, 100)}),
    )
    session.save_session(
        [], "gpt-4o-mini", "gamma",
        usage=session.SessionUsage(300, 150, {"gpt-4o-mini": (300, 150)}),
    )
    session.save_session(
        [], "gpt-4o-mini", "delta",
        usage=session.SessionUsage(400, 200, {"gpt-4o-mini": (400, 200)}),
    )
    session.save_session([], "gpt-4o-mini", "legacy-feb")
    session.save_session(
        [], "gpt-4o-mini", "unknown",
        usage=session.SessionUsage(50, 25, {"gpt-4o-mini": (50, 25)}),
    )
    stamps = {
        "alpha": "2026-01-31 23:00:00",
        "beta": "2026-02-01 00:00:00",
        "gamma": "2026-02-28 23:59:59",
        "delta": "2026-03-01 00:00:00",
        "legacy-feb": "2026-02-15 12:00:00",
        "unknown": "?",
    }
    for sid, stamp in stamps.items():
        path = isolated_sessions / f"{sid}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["saved_at"] = stamp
        path.write_text(json.dumps(data), encoding="utf-8")

    monkeypatch.setattr(sys, "argv", [
        "corecoder", "--usage-report", "--since", "2026-02-01",
        "--until", "2026-02-28", "--json",
    ])
    cli.main()

    payload = json.loads(capsys.readouterr().out)
    assert [row["id"] for row in payload["sessions"]] == ["gamma", "beta"]
    assert payload["sessions_without_usage"] == 1
    assert payload["totals"]["sessions"] == 2
    assert (payload["totals"]["prompt_tokens"], payload["totals"]["completion_tokens"]) == (500, 250)
    assert payload["since"] == "2026-02-01"
    assert payload["until"] == "2026-02-28"

    monkeypatch.setattr(sys, "argv", [
        "corecoder", "--usage-report", "--since", "2026-02-01",
        "--until", "2026-02-01",
    ])
    cli.main()
    text = capsys.readouterr().out
    assert "Usage report [2026-02-01 to 2026-02-01]: 1 session with recorded usage" in text
    assert "beta (gpt-4o-mini," in text and "alpha" not in text and "gamma" not in text
    assert "legacy-feb" not in text and "unknown" not in text


def test_usage_report_rejects_bad_window_and_requires_usage_report(isolated_sessions, monkeypatch, capsys):
    for argv in (
        ["corecoder", "--since", "2026-01-01"],
        ["corecoder", "--until", "2026-01-31"],
    ):
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit) as error:
            cli.main()
        assert error.value.code == 2
        assert "requires --usage-report or --list-sessions" in capsys.readouterr().err

    for argv in (
        ["corecoder", "--usage-report", "--since", "2026-2-1"],
        ["corecoder", "--usage-report", "--since", "2026-02-30"],
        ["corecoder", "--usage-report", "--since", "2026-03-01", "--until", "2026-02-01"],
    ):
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit) as error:
            cli.main()
        assert error.value.code == 2
        captured = capsys.readouterr()
        assert not captured.out
        assert "since" in captured.err
