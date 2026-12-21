import json
import sys
from types import SimpleNamespace

import pytest

from corecoder import cli, session


@pytest.fixture
def isolated_sessions(monkeypatch, tmp_path):
    root = tmp_path / "sessions"
    monkeypatch.setattr(session, "SESSIONS_DIR", root)
    return root


def _prepare_resume(monkeypatch, sessions_root):
    observed = {}
    monkeypatch.setattr(cli.Config, "from_env", lambda: cli.Config(model="configured", api_key="fixture"))
    monkeypatch.setattr(cli, "load_mcp_tools", list)
    monkeypatch.setattr(cli, "load_hooks", list)
    monkeypatch.setattr(cli, "DEFAULT_STORE", sessions_root / "permissions.json")
    monkeypatch.setattr(cli, "LLM", lambda **kwargs: SimpleNamespace(model=kwargs["model"]))

    def capture(agent, cfg):
        observed.update(
            session_id=agent.session_id,
            messages=agent.messages,
            model=cfg.model,
            prompt=getattr(agent.llm, "total_prompt_tokens", None),
            completion=getattr(agent.llm, "total_completion_tokens", None),
        )

    monkeypatch.setattr(cli, "_repl", capture)
    monkeypatch.setattr(cli, "_run_once", lambda agent, message: observed.update(
        session_id=getattr(agent, "session_id", None),
        messages=agent.messages,
        model=agent.llm.model,
        prompt=message,
    ))
    return observed


def test_continue_resumes_newest_valid_session_and_ignores_pins(isolated_sessions, monkeypatch, capsys):
    old_messages = [{"role": "user", "content": "old"}]
    new_messages = [{"role": "user", "content": "new"}]
    session.save_session(old_messages, "old-model", "session_20260101_000000_old")
    session.set_session_pinned("session_20260101_000000_old", True)
    session.save_session(
        new_messages, "new-model", "session_20260202_000000_new",
        usage=session.SessionUsage(12, 5, {"new-model": (12, 5)}),
    )
    isolated_sessions.mkdir(exist_ok=True)
    (isolated_sessions / "session_20260303_000000_bad.json").write_text("{not json", encoding="utf-8")
    observed = _prepare_resume(monkeypatch, isolated_sessions)
    monkeypatch.setattr(sys, "argv", ["corecoder", "--continue"])

    cli.main()

    output = capsys.readouterr()
    assert output.err == ""
    assert "Resumed session: session_20260202_000000_new (model: new-model)" in output.out
    assert observed == {
        "session_id": "session_20260202_000000_new",
        "messages": new_messages,
        "model": "new-model",
        "prompt": 12,
        "completion": 5,
    }


def test_continue_here_picks_newest_session_from_exact_directory(
    isolated_sessions, monkeypatch, capsys, tmp_path,
):
    here, child, elsewhere = tmp_path / "here", tmp_path / "here" / "child", tmp_path / "elsewhere"
    here.mkdir()
    child.mkdir()
    elsewhere.mkdir()
    session.save_session([], "here-model", "session_20260101_000000_here", cwd=str(here))
    session.save_session([], "child-model", "session_20260202_000000_child", cwd=str(child))
    away_messages = [{"role": "user", "content": "away context"}]
    session.save_session(away_messages, "away-model", "session_20260303_000000_away", cwd=str(elsewhere))
    observed = _prepare_resume(monkeypatch, isolated_sessions)
    monkeypatch.chdir(here)

    monkeypatch.setattr(sys, "argv", ["corecoder", "--continue", "--here"])
    cli.main()
    assert observed["session_id"] == "session_20260101_000000_here"
    assert observed["model"] == "here-model"

    observed.clear()
    monkeypatch.setattr(sys, "argv", ["corecoder", "--continue"])
    cli.main()
    assert observed["session_id"] == "session_20260303_000000_away"
    assert observed["model"] == "away-model"

    observed.clear()
    monkeypatch.setattr(sys, "argv", ["corecoder", "-c", "-p", "next step", "--model", "chosen"])
    cli.main()
    assert observed == {
        "session_id": None,
        "messages": away_messages,
        "model": "chosen",
        "prompt": "next step",
    }


def test_continue_without_a_readable_session_is_offline_and_exits_one(
    isolated_sessions, monkeypatch, capsys, tmp_path,
):
    def unexpected_init(*args, **kwargs):
        pytest.fail("--continue must resolve the archive before booting a run")

    monkeypatch.setattr(cli.Config, "from_env", unexpected_init)
    monkeypatch.setattr(sys, "argv", ["corecoder", "--continue"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    captured = capsys.readouterr()
    assert error.value.code == 1 and not captured.out
    assert "No saved sessions found." in captured.err
    assert not isolated_sessions.exists()

    isolated_sessions.mkdir()
    (isolated_sessions / "session_20260101_000000_bad.json").write_text(
        json.dumps({"model": "m", "messages": None}), encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["corecoder", "--continue", "--here"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    captured = capsys.readouterr()
    assert error.value.code == 1 and not captured.out
    assert "No saved sessions found in this directory." in captured.err


@pytest.mark.parametrize(
    "argv,message",
    [
        (["--continue", "--resume", "old"], "--continue cannot be combined with --resume"),
        (["--continue", "--demo"], "--continue cannot be combined with --demo"),
        (["--continue", "--list-sessions"], "not allowed with argument"),
        (["--continue", "--json"], "--json requires"),
    ],
)
def test_continue_rejects_conflicting_modes(isolated_sessions, monkeypatch, capsys, argv, message):
    monkeypatch.setattr(sys, "argv", ["corecoder", *argv])
    with pytest.raises(SystemExit) as error:
        cli.main()
    captured = capsys.readouterr()
    assert error.value.code == 2 and not captured.out
    assert message in captured.err
    assert not isolated_sessions.exists()
