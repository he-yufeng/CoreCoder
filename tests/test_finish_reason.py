"""Provider finish_reason: truncated output and streams that never finish."""

import types
from unittest import mock

import pytest

from corecoder import Agent, cli
from corecoder.demo import ScriptedLLM
from corecoder.llm import LLM, IncompleteStreamError, LLMResponse, ToolCall
from corecoder.permissions import Permission
from corecoder.tools.write import WriteFileTool
from tests.conftest import repl_with


def _chunk(content=None, finish_reason=None):
    delta = types.SimpleNamespace(content=content, tool_calls=None)
    return types.SimpleNamespace(
        usage=None,
        choices=[types.SimpleNamespace(delta=delta, finish_reason=finish_reason)],
    )


def _llm_returning(streams):
    llm = LLM(model="gpt-4o-mini", api_key="sk-test")
    llm.client = mock.Mock()
    llm.client.chat.completions.create.side_effect = streams
    return llm


def test_finish_reason_is_kept_on_the_response():
    llm = _llm_returning([iter([_chunk("hi", finish_reason="stop")])])
    result = llm.chat(messages=[{"role": "user", "content": "hi"}])
    assert result.finish_reason == "stop"


def test_length_finish_reason_is_kept_on_the_response():
    llm = _llm_returning([iter([_chunk("cut", finish_reason="length")])])
    result = llm.chat(messages=[{"role": "user", "content": "hi"}])
    assert result.finish_reason == "length"
    assert result.content == "cut"


def test_stream_without_finish_reason_is_retried_like_a_transport_error():
    llm = _llm_returning([
        iter([_chunk("part")]),
        iter([_chunk("full", finish_reason="stop")]),
    ])
    with mock.patch("corecoder.llm.time.sleep"):
        result = llm.chat(messages=[{"role": "user", "content": "hi"}])
    assert result.content == "full"
    assert llm.client.chat.completions.create.call_count == 2


def test_stream_without_finish_reason_raises_after_retries():
    llm = _llm_returning([iter([_chunk("part")]) for _ in range(3)])
    with mock.patch("corecoder.llm.time.sleep"), pytest.raises(IncompleteStreamError):
        llm.chat(messages=[{"role": "user", "content": "hi"}])
    assert llm.client.chat.completions.create.call_count == 3


def test_text_reply_at_the_limit_is_returned_and_flagged():
    agent = Agent(llm=ScriptedLLM([
        LLMResponse(content="partial answer", finish_reason="length"),
    ]))
    assert agent.chat("go") == "partial answer"
    assert agent.last_finish_reason == "length"


def test_last_finish_reason_resets_between_turns():
    agent = Agent(llm=ScriptedLLM([
        LLMResponse(content="partial", finish_reason="length"),
        LLMResponse(content="ok", finish_reason="stop"),
    ]))
    agent.chat("one")
    assert agent.last_finish_reason == "length"
    agent.chat("two")
    assert agent.last_finish_reason == "stop"


def test_tool_call_cut_by_the_limit_is_not_executed(tmp_path):
    target = tmp_path / "report.md"
    call = ToolCall(
        id="c1", name="write_file", arguments={"file_path": str(target), "content": "x"},
    )
    agent = Agent(
        llm=ScriptedLLM([
            LLMResponse(tool_calls=[call], finish_reason="length"),
            LLMResponse(content="done", finish_reason="stop"),
        ]),
        tools=[WriteFileTool()],
        permission=Permission(allow_all=True),
    )

    assert agent.chat("write the report") == "done"
    assert not target.exists()
    tool_reply = next(m for m in agent.messages if m.get("role") == "tool")
    assert tool_reply["tool_call_id"] == "c1"
    assert "max_tokens" in tool_reply["content"]
    assert "not executed" in tool_reply["content"]
    assert agent.last_finish_reason == "stop"


def test_every_cut_tool_call_gets_its_own_reply(tmp_path):
    calls = [
        ToolCall(id="c1", name="write_file", arguments={"file_path": str(tmp_path / "a"), "content": "x"}),
        ToolCall(id="c2", name="write_file", arguments={"file_path": str(tmp_path / "b"), "content": "y"}),
    ]
    agent = Agent(
        llm=ScriptedLLM([
            LLMResponse(tool_calls=calls, finish_reason="length"),
            LLMResponse(content="done", finish_reason="stop"),
        ]),
        tools=[WriteFileTool()],
        permission=Permission(allow_all=True),
    )

    assert agent.chat("write two files") == "done"
    replies = [m for m in agent.messages if m.get("role") == "tool"]
    assert [reply["tool_call_id"] for reply in replies] == ["c1", "c2"]
    assert all("max_tokens" in reply["content"] for reply in replies)
    assert not (tmp_path / "a").exists()
    assert not (tmp_path / "b").exists()


def test_one_shot_exits_nonzero_when_the_reply_is_truncated(capsys):
    agent = Agent(llm=ScriptedLLM([
        LLMResponse(content="partial", finish_reason="length"),
    ]))

    with pytest.raises(SystemExit) as exc:
        cli._run_once(agent, "hi")

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "partial" in captured.out
    assert "max_tokens" in captured.err


def test_one_shot_completes_when_the_reply_is_complete(capsys):
    agent = Agent(llm=ScriptedLLM([
        LLMResponse(content="complete", finish_reason="stop"),
    ]))

    cli._run_once(agent, "hi")

    assert "complete" in capsys.readouterr().out


def test_repl_warns_when_the_reply_is_truncated(monkeypatch, capsys):
    agent = Agent(llm=ScriptedLLM([
        LLMResponse(content="partial", finish_reason="length"),
    ]))

    repl_with(monkeypatch, agent, ["hi", "quit"])

    assert "max_tokens" in capsys.readouterr().out
