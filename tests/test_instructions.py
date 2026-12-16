"""Project instructions: one CORECODER.md at the working directory root."""

import json
import os
import sys
from pathlib import Path

import pytest

from corecoder import Agent, Config, cli
from corecoder import session as session_module
from corecoder.demo import ScriptedLLM
from corecoder.hooks import Hooks
from corecoder.instructions import (
    INSTRUCTIONS_FILE,
    MAX_INSTRUCTIONS_BYTES,
    ProjectInstructionsError,
    load_project_instructions,
)
from corecoder.llm import LLMResponse, ToolCall
from corecoder.permissions import Permission
from corecoder.prompt import system_prompt
from corecoder.tools.agent import AgentTool
from corecoder.tools.write import WriteFileTool
from tests.conftest import repl_with


class RecordingLLM(ScriptedLLM):
    """Scripted LLM that also records every request's message list."""

    def __init__(self, script=()):
        super().__init__(list(script))
        self.requests = []

    def chat(self, messages, tools=None, on_token=None, on_reasoning=None):
        self.requests.append([dict(message) for message in messages])
        return super().chat(messages, tools=tools, on_token=on_token, on_reasoning=on_reasoning)


def _write_instructions(directory: Path, body: str) -> Path:
    path = directory / INSTRUCTIONS_FILE
    path.write_text(body, encoding="utf-8")
    return path


def test_missing_file_leaves_the_system_prompt_unchanged(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    assert load_project_instructions() is None
    agent = Agent(llm=ScriptedLLM([]), tools=[])

    content = agent._full_messages()[0]["content"]
    assert content == system_prompt([])
    assert "# Project instructions" not in content


def test_blank_file_adds_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_instructions(tmp_path, " \n\t\n")

    assert load_project_instructions() is None
    agent = Agent(llm=ScriptedLLM([]), tools=[])
    assert agent._full_messages()[0]["content"] == system_prompt([])


def test_instructions_enter_the_system_prompt_sent_to_the_model(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_instructions(tmp_path, "# House rules\n\n- Run pytest before reporting.\n")
    llm = RecordingLLM([LLMResponse(content="done")])
    agent = Agent(llm=llm, tools=[])

    assert agent.chat("hello") == "done"

    request = llm.requests[0]
    assert len(request) == 2 and request[0]["role"] == "system"
    assert request[1] == {"role": "user", "content": "hello"}
    system = request[0]["content"]
    assert "# Project instructions" in system
    assert "CORECODER.md" in system
    assert "Run pytest before reporting." in system
    assert agent.messages == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "done"},
    ]
    assert "Run pytest before reporting." not in json.dumps(agent.messages)


def test_system_prompt_loads_instructions_when_called_directly(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_instructions(tmp_path, "DIRECT_RULE")

    assert "DIRECT_RULE" in system_prompt([])


def test_utf8_instructions_are_preserved(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    body = "# 项目约定\n\n改完先跑测试。\n"
    _write_instructions(tmp_path, body)

    assert load_project_instructions() == body
    agent = Agent(llm=ScriptedLLM([]), tools=[])
    assert "改完先跑测试。" in agent._full_messages()[0]["content"]


def test_parent_directory_instructions_are_not_read(tmp_path, monkeypatch):
    _write_instructions(tmp_path, "PARENT_ONLY_RULE")
    project = tmp_path / "nested" / "project"
    project.mkdir(parents=True)
    monkeypatch.chdir(project)

    assert load_project_instructions() is None
    agent = Agent(llm=ScriptedLLM([]), tools=[])
    assert "PARENT_ONLY_RULE" not in agent._full_messages()[0]["content"]


def test_exact_size_limit_is_accepted_and_one_byte_more_is_rejected(tmp_path):
    path = _write_instructions(tmp_path, "a" * MAX_INSTRUCTIONS_BYTES)

    assert load_project_instructions(tmp_path) == "a" * MAX_INSTRUCTIONS_BYTES

    path.write_text("a" * (MAX_INSTRUCTIONS_BYTES + 1), encoding="utf-8")
    with pytest.raises(ProjectInstructionsError, match="limit"):
        load_project_instructions(tmp_path)


def test_non_utf8_instructions_are_rejected(tmp_path):
    (tmp_path / INSTRUCTIONS_FILE).write_bytes(b"\xff\xfe\x00bad")

    with pytest.raises(ProjectInstructionsError, match="not UTF-8"):
        load_project_instructions(tmp_path)


@pytest.mark.parametrize("target_parent", ["inside", "outside"])
def test_symlinked_instructions_are_rejected(tmp_path, target_parent):
    project = tmp_path / "project"
    project.mkdir()
    target_dir = project if target_parent == "inside" else tmp_path
    target = target_dir / "rules.md"
    target.write_text("LINKED_RULE", encoding="utf-8")
    os.symlink(target, project / INSTRUCTIONS_FILE)

    with pytest.raises(ProjectInstructionsError, match="symlink"):
        load_project_instructions(project)


def test_dangling_symlink_is_rejected_not_treated_as_missing(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    os.symlink(tmp_path / "missing.md", project / INSTRUCTIONS_FILE)

    with pytest.raises(ProjectInstructionsError, match="symlink"):
        load_project_instructions(project)


def test_non_regular_instructions_are_rejected(tmp_path):
    (tmp_path / INSTRUCTIONS_FILE).mkdir()

    with pytest.raises(ProjectInstructionsError, match="not a regular file"):
        load_project_instructions(tmp_path)


def test_unreadable_instructions_fail_with_a_clear_error(tmp_path, monkeypatch):
    path = _write_instructions(tmp_path, "READ_RULE")
    real_read_text = Path.read_text

    def deny(self, *args, **kwargs):
        if self == path:
            raise PermissionError("permission denied")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny)
    with pytest.raises(ProjectInstructionsError, match="Could not read CORECODER.md"):
        load_project_instructions(tmp_path)


def test_agent_refuses_unsafe_instructions(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / INSTRUCTIONS_FILE).write_bytes(b"\xff")

    with pytest.raises(ProjectInstructionsError, match="not UTF-8"):
        Agent(llm=ScriptedLLM([]), tools=[])


def test_reset_keeps_project_instructions(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_instructions(tmp_path, "RESET_SURVIVES")
    llm = RecordingLLM([LLMResponse(content="first"), LLMResponse(content="second")])
    agent = Agent(llm=llm, tools=[])

    agent.chat("one")
    agent.reset()
    agent.chat("two")

    assert "RESET_SURVIVES" in llm.requests[0][0]["content"]
    assert "RESET_SURVIVES" in llm.requests[1][0]["content"]


def test_plan_mode_still_refuses_writes_with_instructions_present(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_instructions(tmp_path, "PLAN_PROJECT_RULE")
    target = tmp_path / "a.txt"
    llm = RecordingLLM(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="write_file",
                        arguments={"file_path": str(target), "content": "x\n"},
                    )
                ]
            ),
            LLMResponse(content="here is the plan"),
        ]
    )
    agent = Agent(llm=llm, tools=[WriteFileTool()], permission=Permission(allow_all=True))
    agent.plan_mode = True

    assert agent.chat("go") == "here is the plan"
    assert not target.exists()
    assert agent.messages[2]["role"] == "tool"
    assert "Plan mode is on" in agent.messages[2]["content"]
    for request in llm.requests:
        system = request[0]["content"]
        assert "PLAN_PROJECT_RULE" in system
        assert "# Plan mode" in system


def test_permissions_still_gate_writes_with_instructions_present(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_instructions(tmp_path, "PERM_PROJECT_RULE")
    allowed = tmp_path / "allowed.txt"
    denied = tmp_path / "denied.txt"
    asked = []
    calls = [
        ToolCall(id="c1", name="write_file", arguments={"file_path": str(allowed), "content": "ok\n"}),
        ToolCall(id="c2", name="write_file", arguments={"file_path": str(denied), "content": "no\n"}),
    ]
    llm = RecordingLLM([LLMResponse(tool_calls=calls), LLMResponse(content="done")])

    def ask(tool_name, arguments):
        asked.append(arguments["file_path"])
        return "once" if arguments["file_path"] == str(allowed) else "deny"

    agent = Agent(llm=llm, tools=[WriteFileTool()], permission=Permission(ask=ask))

    assert agent.chat("go") == "done"
    assert asked == [str(allowed), str(denied)]
    assert allowed.read_text(encoding="utf-8") == "ok\n"
    assert not denied.exists()
    results = {m["tool_call_id"]: m["content"] for m in agent.messages if m.get("role") == "tool"}
    assert "Permission denied" in results["c2"]
    assert "PERM_PROJECT_RULE" in llm.requests[0][0]["content"]


def test_hooks_still_fire_with_instructions_present(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_instructions(tmp_path, "HOOK_PROJECT_RULE")
    target = tmp_path / "blocked.txt"
    llm = RecordingLLM(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="write_file",
                        arguments={"file_path": str(target), "content": "x\n"},
                    )
                ]
            ),
            LLMResponse(content="done"),
        ]
    )
    hooks = Hooks(pre=[{"matcher": "*", "command": "echo blocked by hook >&2; exit 2"}], post=[])
    agent = Agent(llm=llm, tools=[WriteFileTool()], hooks=hooks)

    assert agent.chat("go") == "done"
    assert not target.exists()
    assert "Blocked by hook: blocked by hook" in agent.messages[2]["content"]
    assert "HOOK_PROJECT_RULE" in llm.requests[0][0]["content"]


def test_saved_sessions_do_not_include_project_instructions(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    sessions = tmp_path / "sessions"
    monkeypatch.setattr(session_module, "SESSIONS_DIR", sessions)
    _write_instructions(tmp_path, "SESSION_PROJECT_RULE")
    llm = RecordingLLM([LLMResponse(content="saved reply")])
    agent = Agent(llm=llm, tools=[])

    repl_with(monkeypatch, agent, ["keep this", "/save", "quit"])

    [saved_file] = sessions.glob("*.json")
    raw = saved_file.read_text(encoding="utf-8")
    saved = json.loads(raw)
    expected = [
        {"role": "user", "content": "keep this"},
        {"role": "assistant", "content": "saved reply"},
    ]
    assert saved["messages"] == expected
    assert saved["cwd"] == str(Path.cwd())
    assert "SESSION_PROJECT_RULE" not in raw
    assert "SESSION_PROJECT_RULE" in llm.requests[0][0]["content"]
    assert agent.messages == expected

    resumed_llm = RecordingLLM([LLMResponse(content="next")])
    resumed = Agent(llm=resumed_llm, tools=[])
    resumed.messages = saved["messages"]
    resumed.chat("again")
    request = resumed_llm.requests[0]
    assert "SESSION_PROJECT_RULE" in request[0]["content"]
    assert "SESSION_PROJECT_RULE" not in json.dumps(request[1:])


def test_repl_chat_sends_project_instructions(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_instructions(tmp_path, "REPL_PROJECT_RULE")
    llm = RecordingLLM([LLMResponse(content="pong")])
    agent = Agent(llm=llm, tools=[])

    repl_with(monkeypatch, agent, ["ping", "quit"])

    assert "REPL_PROJECT_RULE" in llm.requests[0][0]["content"]
    assert agent.messages == [
        {"role": "user", "content": "ping"},
        {"role": "assistant", "content": "pong"},
    ]


def test_cli_one_shot_includes_project_instructions(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _write_instructions(tmp_path, "CLI_PROJECT_RULE")
    monkeypatch.setattr(cli.Config, "from_env", lambda: Config(model="fixture", api_key="test-key"))
    monkeypatch.setattr(sys, "argv", ["corecoder", "-p", "hi"])
    created = []

    class FakeLLM:
        def __init__(self, **kwargs):
            self.requests = []
            created.append(self)

        def chat(self, messages, tools=None, on_token=None, on_reasoning=None):
            self.requests.append(messages)
            if on_token:
                on_token("cli answer")
            return LLMResponse(content="cli answer")

    monkeypatch.setattr(cli, "LLM", FakeLLM)
    monkeypatch.setattr(cli, "load_mcp_tools", list)
    monkeypatch.setattr(cli, "load_hooks", lambda: None)

    cli.main()

    assert len(created) == 1
    request = created[0].requests[0]
    assert request[0]["role"] == "system"
    assert "CLI_PROJECT_RULE" in request[0]["content"]
    assert {"role": "user", "content": "hi"} in request
    assert "cli answer" in capsys.readouterr().out


def test_cli_stops_with_a_clear_error_for_invalid_instructions(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / INSTRUCTIONS_FILE).write_bytes(b"\xff\xfe\x00bad")
    monkeypatch.setattr(cli.Config, "from_env", lambda: Config(model="fixture", api_key="test-key"))
    monkeypatch.setattr(sys, "argv", ["corecoder", "-p", "hi"])

    def unexpected(*args, **kwargs):
        raise AssertionError("startup must stop before building the LLM or loading MCP")

    monkeypatch.setattr(cli, "LLM", unexpected)
    monkeypatch.setattr(cli, "load_mcp_tools", unexpected)

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Project instructions error" in captured.err
    assert "CORECODER.md" in captured.err and "not UTF-8" in captured.err


def test_sub_agents_receive_project_instructions(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_instructions(tmp_path, "SUBAGENT_PROJECT_RULE")
    llm = RecordingLLM(
        [
            LLMResponse(tool_calls=[ToolCall(id="c1", name="agent", arguments={"task": "do the subtask"})]),
            LLMResponse(content="subagent done"),
            LLMResponse(content="parent done"),
        ]
    )
    agent = Agent(llm=llm, tools=[AgentTool()])

    assert agent.chat("delegate") == "parent done"
    assert len(llm.requests) == 3
    for request in llm.requests:
        assert "SUBAGENT_PROJECT_RULE" in request[0]["content"]
