"""Configurable tool-call round limits across the agent, CLI and one-shot modes."""

import json
import sys

import pytest

from corecoder import cli
from corecoder.agent import Agent
from corecoder.config import Config
from corecoder.demo import ScriptedLLM
from corecoder.llm import LLMResponse, ToolCall
from corecoder.permissions import Permission
from corecoder.tools.todo import TodoWriteTool


def _loop_responses(count):
    return [
        LLMResponse(
            content="",
            tool_calls=[
                ToolCall(
                    id=f"c{index}",
                    name="todo_write",
                    arguments={"tasks": [{"content": "step", "status": "in_progress"}]},
                )
            ],
            finish_reason="tool_calls",
        )
        for index in range(count)
    ]


def test_config_reads_max_rounds(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CORECODER_MAX_ROUNDS", raising=False)
    assert Config.from_env().max_rounds == 50
    monkeypatch.setenv("CORECODER_MAX_ROUNDS", "7")
    assert Config.from_env().max_rounds == 7


@pytest.mark.parametrize("value", ["0", "-1", "not-a-number", "1.5"])
def test_config_rejects_invalid_max_rounds(monkeypatch, tmp_path, value):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CORECODER_MAX_ROUNDS", value)
    with pytest.raises(ValueError, match="CORECODER_MAX_ROUNDS"):
        Config.from_env()


def test_parse_accepts_positive_max_rounds(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--max-rounds", "3"])
    assert cli._parse_args().max_rounds == 3


@pytest.mark.parametrize("value", ["0", "-2"])
def test_parse_rejects_nonpositive_max_rounds(monkeypatch, capsys, value):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--max-rounds", value])
    with pytest.raises(SystemExit) as exc:
        cli._parse_args()
    assert exc.value.code == 2
    assert "--max-rounds must be a positive integer" in capsys.readouterr().err


def test_agent_marks_round_limit_and_resets_between_turns():
    agent = Agent(
        llm=ScriptedLLM([*_loop_responses(2), LLMResponse(content="done", finish_reason="stop")]),
        tools=[TodoWriteTool()],
        max_rounds=3,
        permission=Permission(allow_all=True),
    )
    assert agent.chat("finish this") == "done"
    assert agent.round_limit_reached is False

    limited = Agent(
        llm=ScriptedLLM(_loop_responses(2)),
        tools=[TodoWriteTool()],
        max_rounds=2,
        permission=Permission(allow_all=True),
    )
    assert limited.chat("loop forever") == "(reached maximum tool-call rounds)"
    assert limited.round_limit_reached is True


def test_run_once_json_reports_round_limit(capsys):
    agent = Agent(
        llm=ScriptedLLM(_loop_responses(2)),
        tools=[TodoWriteTool()],
        max_rounds=2,
        permission=Permission(allow_all=True),
    )

    with pytest.raises(SystemExit) as exc:
        cli._run_once(agent, "loop", json_output=True)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert payload["text"] == "(reached maximum tool-call rounds)"
    assert payload["error"] == "the agent reached the max_rounds limit and is incomplete."
    assert len(payload["tool_calls"]) == 2
    assert captured.err == ""


def test_run_once_text_reports_round_limit(capsys):
    agent = Agent(
        llm=ScriptedLLM(_loop_responses(1)),
        tools=[TodoWriteTool()],
        max_rounds=1,
        permission=Permission(allow_all=True),
    )

    with pytest.raises(SystemExit) as exc:
        cli._run_once(agent, "loop")

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "max_rounds" in captured.err


def test_run_once_succeeds_before_round_limit(capsys):
    agent = Agent(
        llm=ScriptedLLM(
            [*_loop_responses(2), LLMResponse(content="done", finish_reason="stop")]
        ),
        tools=[TodoWriteTool()],
        max_rounds=3,
        permission=Permission(allow_all=True),
    )

    cli._run_once(agent, "finish", json_output=True)

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["text"] == "done"
    assert payload["error"] is None
    assert agent.round_limit_reached is False


class _ToolLoopLLM:
    total_prompt_tokens = 0
    total_completion_tokens = 0
    estimated_cost = None

    def __init__(self, **kwargs):
        self.model = kwargs.get("model")
        self.calls = 0

    def chat(self, messages, tools=None, on_token=None, on_reasoning=None):
        self.calls += 1
        return LLMResponse(
            content="",
            tool_calls=[
                ToolCall(
                    id=f"c{self.calls}",
                    name="todo_write",
                    arguments={"tasks": [{"content": "step", "status": "pending"}]},
                )
            ],
            finish_reason="tool_calls",
        )


def _run_main(monkeypatch, tmp_path, argv, *, env=None):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("CORECODER_MAX_ROUNDS", raising=False)
    if env:
        monkeypatch.setenv("CORECODER_MAX_ROUNDS", env)
    monkeypatch.setattr(sys, "argv", ["corecoder", *argv])
    return cli.main()


def test_main_wires_max_rounds_flag(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "LLM", _ToolLoopLLM)
    with pytest.raises(SystemExit) as exc:
        _run_main(monkeypatch, tmp_path, ["-p", "loop", "--yes", "--json", "--max-rounds", "2"])

    assert exc.value.code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert "max_rounds" in payload["error"]
    assert len(payload["tool_calls"]) == 2


def test_main_wires_max_rounds_env(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "LLM", _ToolLoopLLM)
    with pytest.raises(SystemExit) as exc:
        _run_main(monkeypatch, tmp_path, ["-p", "loop", "--yes", "--json"], env="1")

    assert exc.value.code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert len(payload["tool_calls"]) == 1
