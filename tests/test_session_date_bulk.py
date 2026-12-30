import json
import sys

import pytest

from corecoder import cli, session


@pytest.fixture
def isolated_sessions(monkeypatch, tmp_path):
    root = tmp_path / "sessions"
    root.mkdir()
    monkeypatch.setattr(session, "SESSIONS_DIR", root)

    def unexpected_init(*args, **kwargs):
        pytest.fail("offline bulk session commands must not boot a run")

    monkeypatch.setattr(cli.Config, "from_env", unexpected_init)
    for name in ("LLM", "LiteLLM", "load_mcp_tools", "load_hooks"):
        monkeypatch.setattr(cli, name, unexpected_init)
    return root


def _write(root, session_id, saved_at, *, pinned=False):
    data = {
        "id": session_id,
        "model": "fixture-model",
        "saved_at": saved_at,
        "messages": [{"role": "user", "content": f"private {session_id}"}],
    }
    if pinned:
        data["pinned_at"] = "2026-01-01T00:00:00Z"
    (root / f"{session_id}.json").write_text(json.dumps(data), encoding="utf-8")


def _dated_fixture(root):
    _write(root, "pinned-old", "2025-12-31 23:00:00", pinned=True)
    _write(root, "alpha", "2026-01-31 23:00:00")
    _write(root, "beta", "2026-02-01 00:00:00")
    _write(root, "pinned-mid", "2026-02-15 12:00:00", pinned=True)
    _write(root, "gamma", "2026-02-28 23:59:59")
    _write(root, "delta", "2026-03-01 00:00:00")
    _write(root, "unknown", "?")


def _invoke(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["corecoder", *args])
    cli.main()


def test_prune_dry_run_honors_saved_date_window(isolated_sessions, monkeypatch, capsys):
    _dated_fixture(isolated_sessions)
    before = {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")}

    _invoke(
        monkeypatch, "--prune-sessions", "1", "--since", "2026-02-01",
        "--until", "2026-02-28", "--dry-run", "--json",
    )

    output = capsys.readouterr()
    assert output.err == ""
    payload = json.loads(output.out)
    assert payload == {
        "keep": 1,
        "matched": 3,
        "pinned": 1,
        "skipped": 0,
        "dry_run": True,
        "kept": ["gamma", "pinned-mid"],
        "removed": [],
        "would_remove": ["beta"],
        "failed": [],
    }
    assert "private" not in output.out
    assert {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")} == before


def test_prune_deletes_only_unpinned_sessions_inside_date_window(isolated_sessions, monkeypatch, capsys):
    _dated_fixture(isolated_sessions)

    _invoke(monkeypatch, "--prune-sessions", "1", "--since", "2026-02-01", "--until", "2026-02-28")

    output = capsys.readouterr()
    assert output.err == ""
    assert "Deleted 1 saved session(s), keeping newest 1 unpinned and 1 pinned:" in output.out
    assert "  beta" in output.out
    assert "private" not in output.out
    assert {path.name for path in isolated_sessions.iterdir()} == {
        "pinned-old.json", "alpha.json", "pinned-mid.json",
        "gamma.json", "delta.json", "unknown.json",
    }


def test_export_all_sessions_honors_saved_date_window(isolated_sessions, monkeypatch, tmp_path, capsys):
    _dated_fixture(isolated_sessions)
    before = {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")}
    destination = tmp_path / "exported"

    _invoke(monkeypatch, "--export-all-sessions", str(destination), "--since", "2026-02-01", "--until", "2026-02-28")

    output = capsys.readouterr()
    assert output.err == ""
    assert "Exported 3 sessions" in output.out
    records = json.loads((destination / "index.json").read_text(encoding="utf-8"))
    assert [record["id"] for record in records] == ["pinned-mid", "gamma", "beta"]
    assert {path.name for path in destination.iterdir()} == {
        "index.json", "pinned-mid.md", "gamma.md", "beta.md",
    }
    assert {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")} == before


def test_backup_all_sessions_honors_saved_date_window(isolated_sessions, monkeypatch, tmp_path, capsys):
    _dated_fixture(isolated_sessions)
    destination = tmp_path / "backup"

    _invoke(monkeypatch, "--backup-sessions", str(destination), "--since", "2026-02-01", "--until", "2026-02-01")

    output = capsys.readouterr()
    assert output.err == ""
    assert "Backed up 1 sessions" in output.out
    records = json.loads((destination / "index.json").read_text(encoding="utf-8"))
    assert [record["id"] for record in records] == ["beta"]
    assert {path.name for path in destination.iterdir()} == {"index.json", "beta.json"}
    assert (destination / "beta.json").read_bytes() == (isolated_sessions / "beta.json").read_bytes()


@pytest.mark.parametrize("command", ["prune", "export", "backup"])
def test_invalid_date_window_rejects_bulk_commands_without_side_effects(
    isolated_sessions, monkeypatch, tmp_path, capsys, command
):
    _dated_fixture(isolated_sessions)
    before = {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")}
    destination = tmp_path / f"out-{command}"
    if command == "prune":
        argv = ["--prune-sessions", "0", "--since", "2026-03-01", "--until", "2026-02-01"]
    elif command == "export":
        argv = ["--export-all-sessions", str(destination), "--since", "2026-03-01", "--until", "2026-02-01"]
    else:
        argv = ["--backup-sessions", str(destination), "--until", "2026-02-30"]

    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, *argv)

    output = capsys.readouterr()
    assert error.value.code == 1
    assert output.out == ""
    assert "must" in output.err
    assert not destination.exists()
    assert {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")} == before


def test_prune_api_validates_date_window(isolated_sessions):
    _dated_fixture(isolated_sessions)
    with pytest.raises(ValueError, match="since must be YYYY-MM-DD"):
        session.prune_sessions(0, since="2026-2-1")
    with pytest.raises(ValueError, match="since must not be after until"):
        session.prune_sessions(0, since="2026-03-01", until="2026-02-01")
    assert [path.name for path in isolated_sessions.iterdir()].count("beta.json") == 1
