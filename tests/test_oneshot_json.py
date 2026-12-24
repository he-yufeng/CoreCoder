"""Structured one-shot output: `corecoder -p PROMPT --json` prints one JSON object."""

import json
import sys

import pytest

from corecoder import cli
from corecoder.agent import Agent
from corecoder.demo import ScriptedLLM
from corecoder.llm import LLMResponse, ToolCall
from corecoder.permissions import Permission
from corecoder.tools.write import WriteFileTool


def _parse(monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["corecoder", *argv])
    return cli._parse_args()


class ExplodingLLM:
    model = "boom-model"
    total_prompt_tokens = 0
    total_completion_tokens = 0
    estimated_cost = None

    def __init__(self, exc):
        self.exc = exc

    def chat(self, *args, **kwargs):
        raise self.exc


def test_parse_accepts_json_with_prompt_and_scoped_tools(monkeypatch):
    args = _parse(monkeypatch, ["-p", "hi", "--json", "--allow-tool", "write_file"])
    assert args.json is True
    assert args.prompt == "hi"
    assert args.allow_tool == ["write_file"]


def test_parse_json_alone_names_prompt_in_error(monkeypatch, capsys):
    with pytest.raises(SystemExit) as exc:
        _parse(monkeypatch, ["--json"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "--json requires --list-sessions" in err
    assert "--prompt" in err


def test_run_once_json_returns_structured_result(capsys):
    agent = Agent(llm=ScriptedLLM([LLMResponse(content="hello", finish_reason="stop")], model="scripted-demo"))

    cli._run_once(agent, "say hi", json_output=True)

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["ok"] is True
    assert payload["prompt"] == "say hi"
    assert payload["text"] == "hello"
    assert payload["model"] == "scripted-demo"
    assert payload["finish_reason"] == "stop"
    assert payload["error"] is None
    assert payload["tool_calls"] == []
    assert set(payload["usage"]) == {
        "prompt_tokens", "completion_tokens", "total_tokens", "estimated_cost_usd", "models",
    }
    assert captured.err == ""


def test_run_once_json_records_tool_calls(tmp_path, capsys):
    target = tmp_path / "out.txt"
    call = ToolCall(id="c1", name="write_file", arguments={"file_path": str(target), "content": "payload"})
    agent = Agent(
        llm=ScriptedLLM([
            LLMResponse(content="", tool_calls=[call]),
            LLMResponse(content="done", finish_reason="stop"),
        ]),
        tools=[WriteFileTool()],
        permission=Permission(allow_all=True),
    )

    cli._run_once(agent, "write it", json_output=True)

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert target.read_text(encoding="utf-8") == "payload"
    assert payload["ok"] is True and payload["text"] == "done"
    assert payload["finish_reason"] == "stop"
    assert payload["tool_calls"] == [{
        "name": "write_file",
        "arguments": {"file_path": str(target), "content": "payload"},
    }]
    assert "write_file(" not in captured.out


def test_run_once_json_reports_truncated_reply(capsys):
    agent = Agent(llm=ScriptedLLM([LLMResponse(content="partial", finish_reason="length")]))

    with pytest.raises(SystemExit) as exc:
        cli._run_once(agent, "hi", json_output=True)

    assert exc.value.code == 1
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert payload["text"] == "partial"
    assert payload["finish_reason"] == "length"
    assert "max_tokens" in payload["error"]
    assert captured.err == ""


def test_run_once_json_reports_run_error(capsys):
    agent = Agent(llm=ExplodingLLM(RuntimeError("boom")))

    with pytest.raises(SystemExit) as exc:
        cli._run_once(agent, "hi", json_output=True)

    assert exc.value.code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error"] == "boom"
    assert payload["text"] == ""
    assert payload["model"] == "boom-model"
    assert payload["tool_calls"] == []


def test_run_once_json_reports_interrupt(capsys):
    agent = Agent(llm=ExplodingLLM(KeyboardInterrupt()))

    with pytest.raises(SystemExit) as exc:
        cli._run_once(agent, "hi", json_output=True)

    assert exc.value.code == 130
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error"] == "Interrupted."


def test_main_json_reports_missing_api_key(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    for key in ("CORECODER_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(sys, "argv", ["corecoder", "-p", "hi", "--json"])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 1
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert payload["prompt"] == "hi"
    assert "No API key found" in payload["error"]
    assert payload["tool_calls"] == []
    assert captured.err == ""
