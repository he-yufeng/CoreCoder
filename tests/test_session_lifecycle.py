"""Session lifecycle regressions: save identity, reset usage, forced compact."""

import json

from corecoder import Agent
from corecoder import session as session_module
from corecoder.demo import ScriptedLLM
from corecoder.llm import LLMResponse
from tests.conftest import repl_with


def _agent(*responses):
    return Agent(llm=ScriptedLLM(list(responses)))


def test_save_twice_updates_one_session_and_one_usage_entry(monkeypatch, tmp_path):
    monkeypatch.setattr(session_module, "SESSIONS_DIR", tmp_path)
    agent = _agent(LLMResponse(content="two words"))
    agent.chat("hi")

    repl_with(monkeypatch, agent, ["/save", "/save", "quit"])

    files = list(tmp_path.glob("*.json"))
    assert len(files) == 1
    data = json.loads(files[0].read_text(encoding="utf-8"))
    assert data["id"] == agent.session_id
    assert data["usage"]["completion_tokens"] == 2
    report = session_module.session_usage_report()
    assert len(report.sessions) == 1
    assert report.completion_tokens == 2


def test_resumed_save_updates_original_archive_and_keeps_metadata(monkeypatch, tmp_path):
    monkeypatch.setattr(session_module, "SESSIONS_DIR", tmp_path)
    session_id = session_module.save_session(
        [{"role": "user", "content": "old question"},
         {"role": "assistant", "content": "old answer"}],
        "model-a",
    )
    session_module.set_session_title(session_id, "Keep my title")
    session_module.set_session_pinned(session_id, True)

    agent = _agent()
    agent.session_id = session_id
    agent.messages = session_module.read_session(session_id).messages
    repl_with(monkeypatch, agent, ["/save", "quit"])

    assert [p.stem for p in tmp_path.glob("*.json")] == [session_id]
    saved = session_module.read_session(session_id)
    assert saved.title == "Keep my title"
    assert saved.pinned_at is not None


def test_reset_clears_usage_and_does_not_leak_it_into_next_save(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(session_module, "SESSIONS_DIR", tmp_path)
    agent = _agent(LLMResponse(content="first reply"), LLMResponse(content="second reply"))
    agent.chat("first")

    repl_with(monkeypatch, agent, ["/save", "/reset", "/tokens", "second", "/save", "quit"])

    out = capsys.readouterr().out
    assert "Tokens: 0 prompt + 0 completion = 0 total" in out
    files = list(tmp_path.glob("*.json"))
    assert len(files) == 2
    saves = [json.loads(path.read_text(encoding="utf-8")) for path in files]
    assert len({save["id"] for save in saves}) == 2
    assert all(save["usage"]["completion_tokens"] == 2 for save in saves)
    second = next(
        save for save in saves
        if any(message["content"] == "second" for message in save["messages"])
    )
    assert [m["content"] for m in second["messages"]] == ["second", "second reply"]


def test_compact_forces_summary_below_automatic_threshold(monkeypatch, capsys):
    agent = _agent(LLMResponse(content="short summary"))
    agent.context.max_tokens = 1_000_000
    agent.messages = [
        message
        for i in range(6)
        for message in (
            {"role": "user", "content": f"question {i}"},
            {"role": "assistant", "content": f"answer {i}"},
        )
    ]
    before = len(agent.messages)

    repl_with(monkeypatch, agent, ["/compact", "quit"])

    out = capsys.readouterr().out
    assert "Compressed:" in out
    assert len(agent.messages) < before
    assert "short summary" in agent.messages[0]["content"]
    assert agent.messages[-1] == {"role": "assistant", "content": "answer 5"}


def test_compact_still_reports_short_conversation_without_calling_model(monkeypatch, capsys):
    agent = _agent()  # no scripted turns: any model call would raise
    agent.messages = [
        message
        for i in range(5)
        for message in (
            {"role": "user", "content": f"question {i}"},
            {"role": "assistant", "content": f"answer {i}"},
        )
    ]

    repl_with(monkeypatch, agent, ["/compact", "quit"])

    out = capsys.readouterr().out
    assert "Nothing to compress" in out
    assert len(agent.messages) == 10
