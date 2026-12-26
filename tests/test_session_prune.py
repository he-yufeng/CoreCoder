import json
import sys
from pathlib import Path

import pytest

from corecoder import cli, session


@pytest.fixture
def isolated_sessions(monkeypatch, tmp_path):
    root = tmp_path / "sessions"
    root.mkdir()
    monkeypatch.setattr(session, "SESSIONS_DIR", root)

    def unexpected_init(*args, **kwargs):
        pytest.fail("offline prune commands must not start an agent")

    monkeypatch.setattr(cli.Config, "from_env", unexpected_init)
    for name in ("LLM", "LiteLLM", "load_mcp_tools", "load_hooks"):
        monkeypatch.setattr(cli, name, unexpected_init)
    return root


def _write(root, session_id, saved_at, *, pinned=False, cwd=None, tags=()):
    data = {
        "id": session_id,
        "model": "fixture-model",
        "saved_at": saved_at,
        "messages": [{"role": "user", "content": f"private {session_id}"}],
    }
    if pinned:
        data["pinned_at"] = "2026-01-01T00:00:00Z"
    if cwd is not None:
        data["cwd"] = str(cwd)
    if tags:
        data["tags"] = list(tags)
    (root / f"{session_id}.json").write_text(json.dumps(data), encoding="utf-8")


def _invoke(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["corecoder", *args])
    cli.main()


def test_prune_dry_run_reports_selection_without_deleting(isolated_sessions, monkeypatch, capsys):
    _write(isolated_sessions, "pinned", "2025-12-31 00:00:00", pinned=True)
    _write(isolated_sessions, "old", "2026-01-01 00:00:00")
    _write(isolated_sessions, "mid", "2026-01-02 00:00:00")
    _write(isolated_sessions, "new", "2026-01-03 00:00:00")
    before = {path.name: path.read_bytes() for path in isolated_sessions.iterdir()}

    _invoke(monkeypatch, "--prune-sessions", "1", "--dry-run", "--json")

    result = capsys.readouterr()
    assert result.err == ""
    payload = json.loads(result.out)
    assert payload == {
        "keep": 1,
        "matched": 4,
        "pinned": 1,
        "skipped": 0,
        "dry_run": True,
        "kept": ["new", "pinned"],
        "removed": [],
        "would_remove": ["old", "mid"],
        "failed": [],
    }
    assert "private" not in result.out
    assert {path.name: path.read_bytes() for path in isolated_sessions.iterdir()} == before


def test_prune_deletes_only_old_unpinned_and_keeps_pinned(isolated_sessions, monkeypatch, capsys):
    _write(isolated_sessions, "pinned", "2025-12-31 00:00:00", pinned=True)
    _write(isolated_sessions, "old", "2026-01-01 00:00:00")
    _write(isolated_sessions, "mid", "2026-01-02 00:00:00")
    _write(isolated_sessions, "new", "2026-01-03 00:00:00")

    _invoke(monkeypatch, "--prune-sessions", "2")

    result = capsys.readouterr()
    assert result.err == ""
    assert "Deleted 1 saved session(s), keeping newest 2 unpinned and 1 pinned:" in result.out
    assert "  old" in result.out
    assert "private" not in result.out
    assert {path.name for path in isolated_sessions.iterdir()} == {"pinned.json", "mid.json", "new.json"}


def test_prune_honors_here_and_tag_filters(isolated_sessions, monkeypatch, tmp_path, capsys):
    here = tmp_path / "project-a"
    other = tmp_path / "project-b"
    here.mkdir()
    other.mkdir()
    _write(isolated_sessions, "a-old", "2026-01-01 00:00:00", cwd=here, tags=["Work"])
    _write(isolated_sessions, "a-new", "2026-01-03 00:00:00", cwd=here, tags=["work"])
    _write(isolated_sessions, "b-old", "2026-01-02 00:00:00", cwd=other, tags=["Work"])
    _write(isolated_sessions, "untagged", "2026-01-04 00:00:00", cwd=here)

    monkeypatch.chdir(here)
    _invoke(monkeypatch, "--prune-sessions", "0", "--here", "--tag", "WORK", "--dry-run", "--json")

    result = capsys.readouterr()
    assert result.err == ""
    payload = json.loads(result.out)
    assert payload["matched"] == 2
    assert payload["would_remove"] == ["a-old", "a-new"]
    assert payload["kept"] == []
    assert {path.name for path in isolated_sessions.iterdir()} == {
        "a-old.json",
        "a-new.json",
        "b-old.json",
        "untagged.json",
    }


def test_prune_skips_unreadable_archives_and_leaves_them(isolated_sessions, monkeypatch, capsys):
    _write(isolated_sessions, "old", "2026-01-01 00:00:00")
    corrupt = isolated_sessions / "corrupt.json"
    corrupt.write_text("{not json", encoding="utf-8")
    (isolated_sessions / "bad name!.json").write_text("{}", encoding="utf-8")

    _invoke(monkeypatch, "--prune-sessions", "0", "--json")

    result = capsys.readouterr()
    assert result.err == ""
    payload = json.loads(result.out)
    assert payload["matched"] == 1
    assert payload["removed"] == ["old"]
    assert payload["skipped"] == 2
    assert not (isolated_sessions / "old.json").exists()
    assert corrupt.exists()
    assert (isolated_sessions / "bad name!.json").exists()


def test_prune_reports_partial_delete_failure_without_hiding_it(isolated_sessions, monkeypatch, capsys):
    _write(isolated_sessions, "old", "2026-01-01 00:00:00")
    _write(isolated_sessions, "older", "2025-12-31 00:00:00")
    locked = isolated_sessions / "old.json"
    original_unlink = Path.unlink

    def fail_unlink(self, *args, **kwargs):
        if self == locked:
            raise PermissionError("locked")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_unlink)

    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, "--prune-sessions", "0")

    result = capsys.readouterr()
    assert error.value.code == 1
    assert "deleted 1 saved session" in result.out.lower()
    assert "older" in result.out
    assert "could not delete 1 session file" in result.err.lower()
    assert "old" in result.err
    assert locked.exists()
    assert not (isolated_sessions / "older.json").exists()


@pytest.mark.parametrize(
    "args,message",
    [
        (["--dry-run"], "--dry-run requires --prune-sessions"),
        (["--prune-sessions", "-1"], "--prune-sessions must be zero or positive"),
        (["--prune-sessions", "1", "--prompt", "hi"], "--prune-sessions cannot be combined"),
        (["--prune-sessions", "1", "--list-sessions"], "not allowed with argument"),
        (["--prune-sessions", "1", "--tag", "bad, tag"], "--tag must be a printable tag"),
    ],
)
def test_prune_rejects_invalid_modes(args, message, isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", *args])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 2
    assert message in capsys.readouterr().err
