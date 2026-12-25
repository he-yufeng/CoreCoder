"""Offline permission store inspection and revocation, plus the REPL commands."""

import json
import os
import stat
import sys

import pytest

from corecoder import Agent, cli
from corecoder import permissions as permissions_module
from corecoder.demo import ScriptedLLM
from corecoder.permissions import Permission
from tests.conftest import repl_with


@pytest.fixture
def isolated_store(monkeypatch, tmp_path):
    target = tmp_path / ".corecoder" / "permissions.json"
    monkeypatch.setattr(cli, "DEFAULT_STORE", target)
    monkeypatch.setattr(permissions_module, "DEFAULT_STORE", target)

    def unexpected_init(*args, **kwargs):
        pytest.fail("offline permission commands must not boot a run")

    monkeypatch.setattr(cli.Config, "from_env", unexpected_init)
    for name in ("LLM", "LiteLLM", "load_mcp_tools", "load_hooks"):
        monkeypatch.setattr(cli, name, unexpected_init)
    return target


def _run(monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["corecoder", *argv])
    cli.main()


def test_permissions_lists_saved_grants_without_changing_the_file(isolated_store, monkeypatch, capsys):
    isolated_store.parent.mkdir(parents=True)
    isolated_store.write_text(
        json.dumps({"always": ["write_file", "bash"], "extra": "kept"}),
        encoding="utf-8",
    )
    before = isolated_store.read_bytes()

    _run(monkeypatch, ["--permissions", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"path": str(isolated_store), "always": ["bash", "write_file"]}

    _run(monkeypatch, ["--permissions"])
    out = capsys.readouterr().out
    assert "bash" in out and "write_file" in out
    assert isolated_store.read_bytes() == before


def test_permissions_without_a_store_reports_none(isolated_store, monkeypatch, capsys):
    _run(monkeypatch, ["--permissions", "--json"])
    assert json.loads(capsys.readouterr().out) == {
        "path": str(isolated_store),
        "always": [],
    }

    _run(monkeypatch, ["--permissions"])
    assert "No tools are always allowed." in capsys.readouterr().out
    assert not isolated_store.exists()


def test_revoke_tool_removes_one_grant_and_preserves_other_fields(isolated_store, monkeypatch, capsys):
    isolated_store.parent.mkdir(parents=True)
    isolated_store.write_text(
        json.dumps({"always": ["bash", "write_file"], "extra": "kept"}),
        encoding="utf-8",
    )

    _run(monkeypatch, ["--revoke-tool", "write_file"])
    assert "Revoked saved permission for write_file" in capsys.readouterr().out
    assert json.loads(isolated_store.read_text(encoding="utf-8")) == {
        "always": ["bash"],
        "extra": "kept",
    }
    if os.name == "posix":
        assert stat.S_IMODE(isolated_store.stat().st_mode) == 0o600

    with pytest.raises(SystemExit) as error:
        _run(monkeypatch, ["--revoke-tool", "edit_file"])
    assert error.value.code == 1
    assert "No saved permission for edit_file." in capsys.readouterr().err
    assert json.loads(isolated_store.read_text(encoding="utf-8")) == {
        "always": ["bash"],
        "extra": "kept",
    }


def test_permission_commands_refuse_malformed_store_without_touching_it(
    isolated_store, monkeypatch, capsys
):
    cases = [
        "{not json",
        "[]",
        '{"always": "bash"}',
        '{"always": ["bash", 1]}',
        '{"always": [""]}',
    ]
    for text in cases:
        isolated_store.parent.mkdir(parents=True, exist_ok=True)
        isolated_store.write_text(text, encoding="utf-8")
        for argv in (["--permissions"], ["--revoke-tool", "bash"]):
            with pytest.raises(SystemExit) as error:
                _run(monkeypatch, argv)
            assert error.value.code == 1
            assert "permissions" in capsys.readouterr().err
            assert isolated_store.read_text(encoding="utf-8") == text


def test_permission_cli_validates_arguments_and_conflicts(isolated_store, monkeypatch, capsys):
    bad_arguments = [
        ["--revoke-tool", "  "],
        ["--revoke-tool", "bad name"],
        ["--revoke-tool", "bash", "--json"],
        ["--permissions", "--pricing"],
        ["--permissions", "--prompt", "hi"],
        ["--demo", "--revoke-tool", "bash"],
    ]
    for argv in bad_arguments:
        with pytest.raises(SystemExit) as error:
            _run(monkeypatch, argv)
        assert error.value.code == 2
        capsys.readouterr()
    assert not isolated_store.exists()


def test_repl_permissions_and_revoke_commands(monkeypatch, capsys, tmp_path):
    store = tmp_path / ".corecoder" / "permissions.json"
    Permission(ask=lambda name, args: "always", persist_path=store).check("bash", {})
    agent = Agent(llm=ScriptedLLM([]), permission=Permission(persist_path=store))

    repl_with(monkeypatch, agent, ["/permissions", "/revoke bash", "/permissions", "quit"])

    out = capsys.readouterr().out
    assert "Always allowed: bash" in out
    assert "Revoked saved permission for bash" in out
    assert "No tools are always allowed." in out
    assert json.loads(store.read_text(encoding="utf-8")) == {"always": []}


def test_repl_revoke_reports_usage_and_missing_tool(monkeypatch, capsys, tmp_path):
    store = tmp_path / ".corecoder" / "permissions.json"
    agent = Agent(llm=ScriptedLLM([]), permission=Permission(persist_path=store))

    repl_with(monkeypatch, agent, ["/revoke", "/revoke missing", "quit"])

    out = capsys.readouterr().out
    assert "Usage: /revoke TOOL" in out
    assert "No saved permission for missing." in out
