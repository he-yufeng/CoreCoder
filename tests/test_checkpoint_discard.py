"""Offline discarding of pending undo checkpoints."""

import json
import sys

import pytest

from corecoder import Agent, checkpoints, cli
from corecoder.demo import ScriptedLLM
from corecoder.llm import LLMResponse
from tests.conftest import repl_with


@pytest.fixture
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("offline checkpoint commands must not start an agent")

    monkeypatch.setattr(cli.Config, "from_env", unexpected)
    for name in ("LLM", "LiteLLM", "load_mcp_tools", "load_hooks"):
        monkeypatch.setattr(cli, name, unexpected)


def _invoke(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["corecoder", *args])
    cli.main()


def _checkpoint(path, before="old body\n", after="new body\n"):
    if before is not None:
        path.write_bytes(before.encode("utf-8"))
    checkpoints.record(path)
    payload = after.encode("utf-8")
    path.write_bytes(payload)
    checkpoints.wrote(path, payload)


def test_discard_drops_newest_entries_without_touching_files(tmp_path):
    first = tmp_path / "first.py"
    latest = tmp_path / "latest.py"
    _checkpoint(first, "old\n", "new\n")
    _checkpoint(latest, None, "created\n")
    latest.write_text("manual\n", encoding="utf-8")

    assert checkpoints.discard(1) == 1

    assert checkpoints.pending() == 1
    assert [entry["path"] for entry in checkpoints.pending_entries()] == [str(first)]
    assert first.read_text(encoding="utf-8") == "new\n"
    assert latest.read_text(encoding="utf-8") == "manual\n"


def test_discard_is_persisted_and_bounded_by_pending_count(tmp_path):
    first = tmp_path / "first.py"
    latest = tmp_path / "latest.py"
    _checkpoint(first)
    _checkpoint(latest)

    assert checkpoints.discard(5) == 2
    assert checkpoints.pending() == 0

    checkpoints._stack.clear()
    checkpoints._loaded = False
    assert checkpoints.pending() == 0
    assert json.loads(checkpoints.CHECKPOINTS_FILE.read_text(encoding="utf-8")) == []


def test_discard_rejects_non_positive_counts(tmp_path):
    with pytest.raises(ValueError):
        checkpoints.discard(0)
    with pytest.raises(ValueError):
        checkpoints.discard(-1)


def test_discard_checkpoints_cli_drops_entries_and_leaves_files(
    offline, tmp_path, monkeypatch, capsys
):
    first = tmp_path / "first.py"
    latest = tmp_path / "latest.py"
    _checkpoint(first, "old\n", "new\n")
    _checkpoint(latest, None, "created\n")

    _invoke(monkeypatch, "--discard-checkpoints", "1")

    result = capsys.readouterr()
    assert result.err == ""
    output = " ".join(result.out.split())
    assert "Discarded 1 checkpoint" in output
    assert "1 pending" in output
    assert "No files were changed" in output
    assert first.read_text(encoding="utf-8") == "new\n"
    assert latest.read_text(encoding="utf-8") == "created\n"
    assert checkpoints.pending() == 1

    _invoke(monkeypatch, "--list-checkpoints", "--json")
    entries = json.loads(capsys.readouterr().out)
    assert [entry["path"] for entry in entries] == [str(first)]

    _invoke(monkeypatch, "--discard-checkpoints", "3")
    output = " ".join(capsys.readouterr().out.split())
    assert "Discarded 1 checkpoint" in output and "0 pending" in output
    assert checkpoints.pending() == 0

    _invoke(monkeypatch, "--discard-checkpoints", "1")
    result = capsys.readouterr()
    assert result.err == "" and "Nothing to discard." in result.out


@pytest.mark.parametrize("steps", ["0", "101"])
def test_discard_checkpoints_requires_a_bounded_positive_count(
    offline, monkeypatch, capsys, steps
):
    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, "--discard-checkpoints", steps)
    result = capsys.readouterr()
    assert error.value.code == 2
    assert "--discard-checkpoints must be between 1 and 100" in result.err


def test_discard_checkpoints_rejects_conflicting_modes(offline, monkeypatch, capsys):
    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, "--discard-checkpoints", "1", "--json")
    assert error.value.code == 2
    assert "--json cannot be combined with --discard-checkpoints" in capsys.readouterr().err

    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, "--discard-checkpoints", "1", "--prompt", "hello")
    assert error.value.code == 2
    assert "--discard-checkpoints cannot be combined" in capsys.readouterr().err


def test_repl_checkpoints_discard_and_validation(monkeypatch, tmp_path, capsys):
    first = tmp_path / "first.py"
    latest = tmp_path / "latest.py"
    _checkpoint(first)
    _checkpoint(latest)
    agent = Agent(llm=ScriptedLLM([LLMResponse(content="unused")]))

    repl_with(
        monkeypatch,
        agent,
        ["/checkpoints discard", "/checkpoints discard 0", "/checkpoints discard 5", "/checkpoints discard", "quit"],
    )

    output = " ".join(capsys.readouterr().out.split())
    assert "Discarded 1 checkpoint" in output and "1 pending" in output
    assert "Usage: /checkpoints discard [N]" in output
    assert "Discarded 1 checkpoint" in output and "0 pending" in output
    assert "Nothing to discard." in output
    assert agent.messages == []
