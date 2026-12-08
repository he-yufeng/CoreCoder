import json
import sys

import pytest

from corecoder import Agent, Config, cli, session
from corecoder.demo import ScriptedLLM
from tests.conftest import repl_with


@pytest.fixture
def isolated_sessions(monkeypatch, tmp_path):
    root = tmp_path / "sessions"
    monkeypatch.setattr(session, "SESSIONS_DIR", root)

    def unexpected_init(*args, **kwargs):
        pytest.fail("offline pin commands must not start an agent")

    monkeypatch.setattr(cli.Config, "from_env", unexpected_init)
    for name in ("LLM", "LiteLLM", "load_mcp_tools", "load_hooks"):
        monkeypatch.setattr(cli, name, unexpected_init)
    return root


def test_pin_survives_later_save_and_unpin_removes_only_the_marker(isolated_sessions):
    original = [{"role": "user", "content": "first version"}]
    session.save_session(original, "fixture-model", "important")

    session.set_session_pinned("important", True)
    pinned = session.read_session("important")
    assert pinned.pinned_at
    updated = [{"role": "user", "content": "newer version"}]
    session.save_session(updated, "fixture-model", "important")
    assert session.read_session("important").pinned_at == pinned.pinned_at

    session.set_session_pinned("important", False)
    unpinned = session.read_session("important")
    assert unpinned.pinned_at is None and unpinned.messages == updated
    assert "pinned_at" not in json.loads((isolated_sessions / "important.json").read_text())


def test_pinned_sessions_sort_first_without_changing_catalog_json(isolated_sessions):
    session.save_session([{"role": "user", "content": "older"}], "m", "aaa-older")
    session.save_session([{"role": "user", "content": "newer"}], "m", "zzz-newer")
    session.set_session_pinned("aaa-older", True)

    saved_at = session.read_session("aaa-older").saved_at
    assert session.list_sessions(limit=1)[0] == {
        "id": "aaa-older",
        "model": "m",
        "saved_at": saved_at,
        "preview": "older",
    }
    assert session.list_sessions(pinned=True) == [
        {
            "id": "aaa-older",
            "model": "m",
            "saved_at": saved_at,
            "preview": "older",
        }
    ]
    session.set_session_pinned("aaa-older", False)
    assert session.list_sessions(limit=1)[0]["id"] == "zzz-newer"


def test_cli_pin_filter_and_unpin_are_offline(isolated_sessions, monkeypatch, capsys):
    session.save_session([], "m", "important")
    session.save_session([], "m", "other")
    monkeypatch.setattr(sys, "argv", ["corecoder", "--pin-session", "important"])
    cli.main()
    assert "Pinned session: important" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--pinned", "--json"])
    cli.main()
    result = capsys.readouterr()
    assert not result.err and json.loads(result.out) == [
        {"id": "important", "model": "m", "saved_at": session.read_session("important").saved_at, "preview": ""},
    ]

    monkeypatch.setattr(sys, "argv", ["corecoder", "--unpin-session", "important"])
    cli.main()
    assert "Unpinned session: important" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--pinned", "--json"])
    cli.main()
    assert json.loads(capsys.readouterr().out) == []


def test_fork_does_not_inherit_a_pin(isolated_sessions):
    session.save_session([{"role": "user", "content": "keep"}], "m", "parent")
    session.set_session_pinned("parent", True)

    child = session.fork_session(session.read_session("parent"), 1)

    assert session.read_session("parent").pinned_at
    assert session.read_session(child).pinned_at is None


def test_repl_can_pin_the_just_saved_session_and_filter_it(isolated_sessions, monkeypatch, capsys):
    agent = Agent(llm=ScriptedLLM([]))

    repl_with(monkeypatch, agent, ["/save", "/pin", "/sessions --pinned", "/unpin", "/sessions --pinned", "quit"], Config())

    out = capsys.readouterr().out
    assert "Pinned session: session_" in out and "Unpinned session: session_" in out
    assert out.count("No saved sessions match.") == 1
    [saved] = isolated_sessions.glob("session_*.json")
    assert "pinned_at" not in json.loads(saved.read_text())


@pytest.mark.parametrize(
    "args",
    [
        ["--pinned"],
        ["--pin-session", "one", "--resume", "one"],
        ["--unpin-session", "one", "--demo"],
    ],
)
def test_pin_options_reject_conflicting_modes(args, isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", *args])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert "error:" in capsys.readouterr().err
