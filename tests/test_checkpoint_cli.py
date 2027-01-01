import json
import sys
from pathlib import Path

import pytest

from corecoder import checkpoints, cli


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


def _edit_checkpoint(path, before="old body\n", after="new body\n"):
    path.write_bytes(before.encode("utf-8"))
    checkpoints.record(path)
    payload = after.encode("utf-8")
    path.write_bytes(payload)
    checkpoints.wrote(path, payload)


def _create_checkpoint(path, body="created body\n"):
    checkpoints.record(path)
    payload = body.encode("utf-8")
    path.write_bytes(payload)
    checkpoints.wrote(path, payload)


def test_list_checkpoints_text_and_json_are_offline_and_do_not_change_files(
    offline,
    tmp_path,
    monkeypatch,
    capsys,
):
    edited = tmp_path / "edited.py"
    created = tmp_path / "created.py"
    _edit_checkpoint(edited)
    _create_checkpoint(created)
    edited.write_text("manual change\n", encoding="utf-8")
    before = {path.name: path.read_bytes() for path in (edited, created)}

    _invoke(monkeypatch, "--list-checkpoints", "--json")
    result = capsys.readouterr()
    assert result.err == ""
    entries = json.loads(result.out)
    assert entries == [
        {
            "index": 1,
            "path": str(created),
            "action": "remove",
            "state": "ready",
        },
        {
            "index": 2,
            "path": str(edited),
            "action": "restore",
            "state": "modified",
        },
    ]
    assert "body" not in result.out

    _invoke(monkeypatch, "--list-checkpoints")
    result = capsys.readouterr()
    assert result.err == ""
    output = " ".join(result.out.split())
    assert "Pending checkpoints (2, newest first):" in output
    assert "remove created file" in output
    assert "restore previous contents" in output
    assert "modified since the edit" in output
    assert "corecoder --undo-checkpoints N" in output
    assert "old body" not in output and "new body" not in output and "created body" not in output
    assert {path.name: path.read_bytes() for path in (edited, created)} == before


def test_list_checkpoints_empty_is_offline_and_json_returns_empty_array(
    offline,
    monkeypatch,
    capsys,
):
    _invoke(monkeypatch, "--list-checkpoints", "--json")
    assert json.loads(capsys.readouterr().out) == []

    _invoke(monkeypatch, "--list-checkpoints")
    result = capsys.readouterr()
    assert result.err == "" and "No pending checkpoints." in result.out


def test_undo_checkpoints_restores_multiple_and_removes_created_files(
    offline,
    tmp_path,
    monkeypatch,
    capsys,
):
    edited = tmp_path / "edited.py"
    created = tmp_path / "created.py"
    _edit_checkpoint(edited)
    _create_checkpoint(created)

    _invoke(monkeypatch, "--undo-checkpoints", "2")

    result = capsys.readouterr()
    assert result.err == ""
    assert "Removed" in result.out and "Restored" in result.out
    assert edited.read_text(encoding="utf-8") == "old body\n"
    assert not created.exists()
    assert checkpoints.pending() == 0

    _invoke(monkeypatch, "--undo-checkpoints", "2")
    result = capsys.readouterr()
    assert result.err == "" and "Nothing to undo." in result.out


def test_undo_checkpoints_stops_on_conflict_and_returns_nonzero(
    offline,
    tmp_path,
    monkeypatch,
    capsys,
):
    first = tmp_path / "first.py"
    latest = tmp_path / "latest.py"
    _edit_checkpoint(first, "v1\n", "v2\n")
    _create_checkpoint(latest, "agent\n")
    latest.write_text("manual\n", encoding="utf-8")

    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, "--undo-checkpoints", "2")

    result = capsys.readouterr()
    assert error.value.code == 1
    output = " ".join(result.out.split())
    assert "changed after the edit" in output
    assert "2 more checkpoint(s) on the stack." in output
    assert first.read_text(encoding="utf-8") == "v2\n"
    assert latest.read_text(encoding="utf-8") == "manual\n"
    assert checkpoints.pending() == 2

    latest.write_bytes(b"agent\n")
    _invoke(monkeypatch, "--undo-checkpoints", "2")
    assert first.read_text(encoding="utf-8") == "v1\n"
    assert not latest.exists()
    assert checkpoints.pending() == 0


@pytest.mark.parametrize("steps", ["0", "101"])
def test_undo_checkpoints_requires_a_bounded_positive_count(offline, monkeypatch, capsys, steps):
    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, "--undo-checkpoints", steps)

    result = capsys.readouterr()
    assert error.value.code == 2
    assert "--undo-checkpoints must be between 1 and 100" in result.err


def test_checkpoint_options_reject_conflicting_modes(offline, monkeypatch, capsys):
    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, "--undo-checkpoints", "1", "--json")
    assert error.value.code == 2
    assert "--json cannot be combined with --undo-checkpoints" in capsys.readouterr().err

    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, "--list-checkpoints", "--prompt", "hello")
    assert error.value.code == 2
    assert "--list-checkpoints cannot be combined" in capsys.readouterr().err


@pytest.mark.parametrize("action", ["read", "restore", "remove"])
def test_undo_checkpoints_stops_on_filesystem_error_and_can_retry(
    offline, tmp_path, monkeypatch, capsys, action,
):
    first = tmp_path / "first.py"
    latest = tmp_path / "latest.py"
    _edit_checkpoint(first)
    if action == "remove":
        _create_checkpoint(latest)
    else:
        _edit_checkpoint(latest)

    method_name = {"read": "read_bytes", "restore": "write_bytes", "remove": "unlink"}[action]
    original = getattr(Path, method_name)

    def fail_for_latest(path, *args, **kwargs):
        if path == latest:
            raise PermissionError("simulated temporary file access error")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, method_name, fail_for_latest)
        with pytest.raises(SystemExit) as error:
            _invoke(monkeypatch, "--undo-checkpoints", "2")
        assert error.value.code == 1

    output = " ".join(capsys.readouterr().out.split())
    assert "checkpoint was kept" in output
    assert "simulated temporary file access error" in output
    assert "2 more checkpoint(s) on the stack." in output
    assert checkpoints.pending() == 2
    assert first.read_bytes() == b"new body\n"
    assert latest.read_bytes() == (b"created body\n" if action == "remove" else b"new body\n")

    _invoke(monkeypatch, "--undo-checkpoints", "2")
    assert checkpoints.pending() == 0
    assert first.read_bytes() == b"old body\n"
    if action == "remove":
        assert not latest.exists()
    else:
        assert latest.read_bytes() == b"old body\n"


def test_undo_checkpoints_stops_when_file_is_replaced_by_directory(
    offline, tmp_path, monkeypatch, capsys,
):
    path = tmp_path / "edited.py"
    _edit_checkpoint(path)
    path.unlink()
    path.mkdir()
    child = path / "keep.txt"
    child.write_text("keep this directory", encoding="utf-8")

    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, "--undo-checkpoints", "1")

    assert error.value.code == 1
    output = " ".join(capsys.readouterr().out.split())
    assert "checkpoint was kept" in output
    assert checkpoints.pending() == 1
    assert child.read_text(encoding="utf-8") == "keep this directory"
    assert len(json.loads(checkpoints.CHECKPOINTS_FILE.read_text(encoding="utf-8"))) == 1
