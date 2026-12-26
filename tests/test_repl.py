"""REPL slash commands: the dispatch loop itself, driven with scripted input."""

import json
from pathlib import Path

from corecoder import Agent, Config, checkpoints
from corecoder import session as session_module
from corecoder.context import estimate_tokens
from corecoder.demo import ScriptedLLM
from corecoder.llm import LLMResponse
from corecoder.tools import bash as bash_module
from corecoder.tools import edit as edit_module
from tests.conftest import repl_with


def _agent(script=()):
    return Agent(llm=ScriptedLLM(list(script)))


def setup_function():
    # module-global in the edit tool; leftovers must not leak between tests
    edit_module._changed_files.clear()


def teardown_function():
    edit_module._changed_files.clear()


def test_help_prints_commands_and_never_touches_the_model(monkeypatch, capsys):
    agent = _agent()

    repl_with(monkeypatch, agent, ["/help", "quit"])

    out = capsys.readouterr().out
    assert "/undo" in out
    assert "/rename" in out and "--tag" in out
    assert agent.messages == []


def test_reset_clears_history(monkeypatch):
    agent = _agent([LLMResponse(content="hi")])
    agent.chat("hello")
    assert len(agent.messages) == 2

    repl_with(monkeypatch, agent, ["/reset", "quit"])

    assert agent.messages == []


def test_tokens_prints_usage(monkeypatch, capsys):
    agent = _agent([LLMResponse(content="two words")])
    agent.chat("hi")

    repl_with(monkeypatch, agent, ["/tokens", "quit"])

    out = capsys.readouterr().out
    assert "Tokens:" in out
    assert "2 completion" in out


def test_context_reports_the_agents_live_budget_without_changing_messages(monkeypatch, capsys):
    agent = Agent(llm=ScriptedLLM([]), tools=[], max_context_tokens=2_000)
    agent.messages = [
        {"role": "user", "content": "不要回显正文"},
        {"role": "tool", "content": "synthetic tool result that should stay private"},
    ]
    before = json.dumps(agent.messages)
    expected = estimate_tokens(agent.messages)

    def unexpected(*args, **kwargs):
        raise AssertionError("diagnostics must not chat or compact")

    monkeypatch.setattr(agent, "chat", unexpected)
    monkeypatch.setattr(agent.context, "maybe_compress", unexpected)
    repl_with(monkeypatch, agent, ["/context", "/help", "quit"], Config(max_context_tokens=5_000))

    out = capsys.readouterr().out
    assert f"Estimated context: {expected} / 2,000 tokens" in out
    assert "Tool trim > 1,000" in out and "Summary > 1,400" in out and "Hard collapse > 1,800" in out
    assert "Tool results:" in out and "/context" in out
    assert "should stay private" not in out and "不要回显正文" not in out
    assert "Unknown command" not in out and json.dumps(agent.messages) == before


def test_model_commands_show_and_switch(monkeypatch, capsys):
    agent = _agent()

    config = repl_with(monkeypatch, agent, ["/model", "/model gpt-5.5-mini", "quit"])

    assert "Current model:" in capsys.readouterr().out
    assert agent.llm.model == "gpt-5.5-mini"
    assert config.model == "gpt-5.5-mini"


def test_compact_on_empty_conversation_is_a_no_op(monkeypatch, capsys):
    agent = _agent()

    repl_with(monkeypatch, agent, ["/compact", "quit"])

    assert "Nothing to compress" in capsys.readouterr().out


def test_save_writes_a_session_file(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(session_module, "SESSIONS_DIR", tmp_path)
    agent = _agent([LLMResponse(content="saved reply")])
    agent.chat("keep this")

    repl_with(monkeypatch, agent, ["/save", "quit"])

    assert len(list(tmp_path.glob("*.json"))) == 1
    assert "Session saved:" in capsys.readouterr().out


def test_sessions_reports_empty_then_lists_saved(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(session_module, "SESSIONS_DIR", tmp_path)
    agent = _agent()

    repl_with(monkeypatch, agent, ["/sessions", "quit"])
    assert "No saved sessions." in capsys.readouterr().out

    session_module.save_session([{"role": "user", "content": "earlier chat"}], "m")
    repl_with(monkeypatch, agent, ["/sessions", "quit"])
    assert "earlier chat" in capsys.readouterr().out


def test_save_and_sessions_here_use_the_repl_directory(monkeypatch, tmp_path, capsys):
    archives = tmp_path / "sessions"
    monkeypatch.setattr(session_module, "SESSIONS_DIR", archives)
    own, other = tmp_path / "own-project", tmp_path / "other-project"
    own.mkdir()
    other.mkdir()
    monkeypatch.chdir(own)
    monkeypatch.setattr(bash_module._local, "cwd", str(other), raising=False)
    session_module.save_session([], "legacy-model", "legacy")
    agent = _agent()
    agent.messages = [{"role": "user", "content": "work in this project"}]

    repl_with(monkeypatch, agent, ["/save", "/sessions --here", "quit"])

    [saved] = archives.glob("session_*.json")
    data = json.loads(saved.read_text(encoding="utf-8"))
    assert data["cwd"] == str(Path.cwd()) == str(own.resolve())
    assert data["messages"] == agent.messages == [{"role": "user", "content": "work in this project"}]
    out = capsys.readouterr().out
    assert "work in this project" in " ".join(out.split()) and "legacy-model" not in out
    assert "Unknown command" not in out


def test_diff_lists_files_modified_this_session(monkeypatch, tmp_path, capsys):
    agent = _agent()

    repl_with(monkeypatch, agent, ["/diff", "quit"])
    assert "No files modified" in capsys.readouterr().out

    edit_module._changed_files.add(str(tmp_path / "a.py"))
    repl_with(monkeypatch, agent, ["/diff", "quit"])
    out = capsys.readouterr().out
    assert "Files modified this session" in out
    assert "a.py" in out


def test_undo_restores_then_reports_empty(monkeypatch, tmp_path, capsys):
    agent = _agent()
    f = tmp_path / "a.py"
    f.write_text("v1\n", encoding="utf-8")
    checkpoints.record(f)
    f.write_text("v2\n", encoding="utf-8")

    repl_with(monkeypatch, agent, ["/undo", "/undo", "quit"])

    out = capsys.readouterr().out
    # the full path wraps in an 80-col console, so check the verb not the line
    assert "Restored" in out
    assert "Nothing to undo." in out
    assert f.read_text(encoding="utf-8") == "v1\n"


def test_checkpoints_lists_pending_without_touching_the_model(monkeypatch, tmp_path, capsys):
    agent = _agent()
    f = tmp_path / "a.py"
    f.write_bytes(b"SECRET_OLD_BODY\n")
    checkpoints.record(f)
    f.write_bytes(b"SECRET_NEW_BODY\n")
    checkpoints.wrote(f, b"SECRET_NEW_BODY\n")
    created = tmp_path / "new.py"
    checkpoints.record(created)
    created.write_bytes(b"CREATED_BODY\n")
    checkpoints.wrote(created, b"CREATED_BODY\n")

    repl_with(monkeypatch, agent, ["/checkpoints", "/checkpoints", "quit"])

    out = " ".join(capsys.readouterr().out.split())
    assert "Pending checkpoints (2, newest first):" in out
    assert "restore previous contents" in out and "remove created file" in out
    assert "a.py" in out and "new.py" in out
    assert "SECRET_OLD_BODY" not in out and "SECRET_NEW_BODY" not in out and "CREATED_BODY" not in out
    assert agent.messages == []


def test_undo_accepts_count_and_stops_at_conflict(monkeypatch, tmp_path, capsys):
    agent = _agent()
    first = tmp_path / "first.py"
    latest = tmp_path / "latest.py"
    first.write_bytes(b"v1\n")
    checkpoints.record(first)
    first.write_bytes(b"v2\n")
    checkpoints.wrote(first, b"v2\n")
    checkpoints.record(latest)
    latest.write_bytes(b"agent\n")
    checkpoints.wrote(latest, b"agent\n")
    latest.write_bytes(b"manual\n")

    repl_with(monkeypatch, agent, ["/undo 2", "quit"])

    out = " ".join(capsys.readouterr().out.split())
    assert "changed after the edit" in out
    assert "2 more checkpoint(s) on the stack." in out
    assert first.read_bytes() == b"v2\n"
    assert latest.read_bytes() == b"manual\n"

    latest.write_bytes(b"agent\n")
    repl_with(monkeypatch, agent, ["/undo 2", "quit"])
    assert first.read_bytes() == b"v1\n"
    assert not latest.exists()
    assert checkpoints.pending() == 0


def test_unknown_slash_command_is_not_sent_to_the_model(monkeypatch, capsys):
    agent = _agent()

    repl_with(monkeypatch, agent, ["/frobnicate", "quit"])

    assert "Unknown command: /frobnicate" in capsys.readouterr().out
    assert agent.messages == []


def test_plain_input_reaches_the_model(monkeypatch):
    agent = _agent([LLMResponse(content="pong")])

    repl_with(monkeypatch, agent, ["ping", "quit"])

    assert [m["role"] for m in agent.messages] == ["user", "assistant"]
    assert agent.messages[1]["content"] == "pong"


def _write_skill(cwd, name, body="# Review checklist\n\nList facts before conclusions.\n"):
    path = cwd / ".corecoder" / "skills" / name / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(body, encoding="utf-8")
    return path


def test_skills_lists_workspace_skills_without_touching_the_model(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    _write_skill(tmp_path, "review")
    _write_skill(tmp_path, "deploy")
    agent = _agent()

    repl_with(monkeypatch, agent, ["/skills", "quit"])

    out = capsys.readouterr().out
    assert "deploy" in out and "review" in out
    assert agent.messages == []


def test_skills_on_an_empty_workspace_points_at_the_layout(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    agent = _agent()

    repl_with(monkeypatch, agent, ["/skills", "quit"])

    assert ".corecoder/skills/<name>/SKILL.md" in capsys.readouterr().out
    assert agent.messages == []


def test_skill_preview_prints_the_markdown_and_keeps_the_session_untouched(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    path = _write_skill(tmp_path, "review")
    original = path.read_bytes()
    agent = _agent()

    repl_with(monkeypatch, agent, ["/skill review", "quit"])

    out = capsys.readouterr().out
    assert "List facts before conclusions." in out
    assert "Preview only" in out
    assert agent.messages == []
    assert path.read_bytes() == original


def test_skill_with_a_task_runs_through_the_ordinary_chat_entry(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    path = _write_skill(tmp_path, "review")
    original = path.read_bytes()
    agent = _agent([LLMResponse(content="SCRIPTED_RESPONSE")])

    repl_with(monkeypatch, agent, ["/skill review Check the fixture", "quit"])

    assert [m["role"] for m in agent.messages] == ["user", "assistant"]
    sent = agent.messages[0]["content"]
    assert "List facts before conclusions." in sent
    assert "Check the fixture" in sent
    assert path.read_bytes() == original


def test_skill_without_a_name_prints_usage(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    agent = _agent()

    repl_with(monkeypatch, agent, ["/skill", "quit"])

    assert "Usage: /skill" in capsys.readouterr().out
    assert agent.messages == []


def test_skill_with_an_unknown_name_reports_the_error_locally(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    _write_skill(tmp_path, "review")
    agent = _agent()

    repl_with(monkeypatch, agent, ["/skill missing run it", "quit"])

    out = capsys.readouterr().out
    assert "No skill named 'missing'" in out
    assert agent.messages == []


def test_skill_preview_does_not_change_plan_mode(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    _write_skill(tmp_path, "review")
    agent = _agent()

    repl_with(monkeypatch, agent, ["/plan", "/skill review", "quit"])

    assert agent.plan_mode is True
    assert agent.messages == []
    assert "List facts before conclusions." in capsys.readouterr().out


def test_help_mentions_the_skill_commands(monkeypatch, capsys):
    agent = _agent()

    repl_with(monkeypatch, agent, ["/help", "quit"])

    out = capsys.readouterr().out
    assert "/skills" in out and "/skill <name>" in out


def test_save_persists_session_usage(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(session_module, "SESSIONS_DIR", tmp_path)
    agent = _agent([LLMResponse(content="two words")])
    agent.chat("hi")

    repl_with(monkeypatch, agent, ["/save", "quit"])

    [saved] = tmp_path.glob("*.json")
    record = session_module.read_session(saved.stem)
    assert record.usage is not None
    assert record.usage.completion_tokens == 2
    assert record.usage.models == {"scripted-demo": (0, 2)}

def test_export_writes_the_current_dialogue_as_markdown(monkeypatch, tmp_path, capsys):
    agent = _agent([LLMResponse(content="hi there")])
    agent.chat("hello")

    target = tmp_path / "dialogue.md"
    repl_with(monkeypatch, agent, [f"/export {target}", "quit"])

    text = target.read_text(encoding="utf-8")
    assert "## User" in text and "hello" in text
    assert "## Assistant" in text and "hi there" in text
    assert len(agent.messages) == 2
    assert "Unknown command" not in capsys.readouterr().out


def test_export_without_a_path_prints_markdown_to_stdout(monkeypatch, capsys):
    agent = _agent([LLMResponse(content="hi there")])
    agent.chat("hello")

    repl_with(monkeypatch, agent, ["/export", "quit"])

    out = capsys.readouterr().out
    assert "## User" in out and "hello" in out
    assert "## Assistant" in out and "hi there" in out


def test_export_reports_an_unwritable_path_without_crashing(monkeypatch, tmp_path, capsys):
    agent = _agent()
    missing = tmp_path / "missing" / "dialogue.md"

    repl_with(monkeypatch, agent, [f"/export {missing}", "quit"])

    assert "Could not export the dialogue" in capsys.readouterr().out
    assert agent.messages == []


def test_repl_renames_and_tags_the_saved_session(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(session_module, "SESSIONS_DIR", tmp_path)
    agent = _agent([LLMResponse(content="saved reply")])
    agent.chat("keep this")

    repl_with(monkeypatch, agent, [
        "/save",
        "/rename Release checklist",
        "/tag work",
        "/tag backend",
        "/sessions --tag work",
        "/untag work",
        "/sessions --tag work",
        "quit",
    ])

    out = capsys.readouterr().out
    assert "Renamed session" in out and "Release checklist" in out
    assert "Session tags: work, backend" in out
    assert "Session tags: backend" in out
    assert "No saved sessions match." in out
    [path] = tmp_path.glob("*.json")
    saved = session_module.read_session(path.stem)
    assert saved.title == "Release checklist"
    assert saved.tags == ("backend",)
    assert saved.messages[0]["content"] == "keep this"
    assert agent.session_id == path.stem


def test_repl_sessions_filters_by_content_tag_and_here(monkeypatch, tmp_path, capsys):
    archives = tmp_path / "sessions"
    monkeypatch.setattr(session_module, "SESSIONS_DIR", archives)
    work, other = tmp_path / "work", tmp_path / "other"
    work.mkdir()
    other.mkdir()
    session_module.save_session(
        [{"role": "user", "content": "find the needle later"}], "m", "work-session", cwd=str(work)
    )
    session_module.save_session(
        [{"role": "user", "content": "other thread"}], "m", "other-session", cwd=str(other)
    )
    session_module.set_session_title("work-session", "Release checklist")
    session_module.add_session_tag("work-session", "work")
    session_module.set_session_title("other-session", "Release notes")
    monkeypatch.chdir(work)

    repl_with(monkeypatch, _agent(), [
        "/sessions --search-content needle",
        "/sessions --tag work",
        "/sessions --tag work --here",
        "/sessions --pinned",
        "/sessions --tag",
        "/sessions --unknown",
        "quit",
    ])

    out = capsys.readouterr().out
    assert "work-session" in out
    assert "other-session" not in out
    assert "No saved sessions match." in out
    assert out.count("Usage: /sessions") == 2


def test_repl_session_commands_require_a_saved_session(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(session_module, "SESSIONS_DIR", tmp_path)

    repl_with(monkeypatch, _agent(), ["/rename New title", "/tag work", "/untag work", "quit"])

    out = capsys.readouterr().out
    assert out.count("No saved session. Use /save first.") == 3
    assert "Unknown command" not in out


def test_repl_session_metadata_errors_leave_the_archive_untouched(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(session_module, "SESSIONS_DIR", tmp_path)
    session_module.save_session([{"role": "user", "content": "keep"}], "m", "saved")
    path = tmp_path / "saved.json"
    before = path.read_bytes()
    agent = _agent()
    agent.session_id = "saved"

    repl_with(monkeypatch, agent, [
        f"/rename {'x' * 121}",
        "/tag bad,tag",
        "/tag",
        "/rename",
        "quit",
    ])

    out = capsys.readouterr().out
    assert "Could not rename the session" in out
    assert "Could not update session tags" in out
    assert "Usage: /tag TAG" in out and "Usage: /rename TITLE" in out
    assert path.read_bytes() == before
