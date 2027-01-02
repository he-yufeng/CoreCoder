import hashlib
import json
import shutil
import sys
from pathlib import Path

import pytest

from corecoder import cli, session


@pytest.fixture
def isolated_sessions(monkeypatch, tmp_path):
    root = tmp_path / "sessions"
    monkeypatch.setattr(session, "SESSIONS_DIR", root)

    def unexpected_init(*args, **kwargs):
        pytest.fail("offline backup commands must not start an agent")

    monkeypatch.setattr(cli.Config, "from_env", unexpected_init)
    for name in ("LLM", "LiteLLM", "load_mcp_tools", "load_hooks"):
        monkeypatch.setattr(cli, name, unexpected_init)
    return root


def _invoke(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["corecoder", *args])
    cli.main()


def _archive_bytes(root):
    return {path.name: path.read_bytes() for path in root.iterdir() if path.is_file()}


def test_backup_then_restore_preserves_raw_archives_and_metadata(
    isolated_sessions, tmp_path, monkeypatch, capsys,
):
    project = tmp_path / "project"
    project.mkdir()
    session.save_session(
        [
            {"role": "user", "content": "private first prompt"},
            {"role": "assistant", "content": "private first answer"},
        ],
        "fixture-model", "alpha", cwd=str(project.resolve()),
        usage=session.SessionUsage(12, 5, {"fixture-model": (12, 5)}),
    )
    session.set_session_title("alpha", "Release checklist")
    session.set_session_pinned("alpha", True)
    session.save_session(
        [{"role": "user", "content": "中文问题"}, {"role": "assistant", "content": "中文回答"}],
        "second-model", "beta",
    )
    legacy = isolated_sessions / "legacy.json"
    legacy_raw = (
        b'{\n  "id": "old-embedded-name",\n  "model": "legacy-model",\n'
        b'  "saved_at": "2025-01-02 03:04:05",\n'
        b'  "messages": [{"role": "user", "content": "legacy prompt"}],\n'
        b'  "future_field": {"keep": true}\n}\n'
    )
    legacy.write_bytes(legacy_raw)
    (isolated_sessions / "corrupt.json").write_text(
        '{"model": "m", "messages": null}', encoding="utf-8",
    )
    sources = _archive_bytes(isolated_sessions)
    sources.pop("corrupt.json")
    destination = tmp_path / "raw-backup"

    _invoke(monkeypatch, "--backup-sessions", str(destination))

    result = capsys.readouterr()
    assert result.err == ""
    assert result.out.strip() == f"Backed up 3 sessions to {destination}"
    assert "first prompt" not in result.out and "中文" not in result.out
    assert not (destination / "corrupt.json").exists()
    for name, raw in sources.items():
        assert (destination / name).read_bytes() == raw
    index = json.loads((destination / "index.json").read_text(encoding="utf-8"))
    assert [row["id"] for row in index] == ["alpha", "legacy", "beta"]
    alpha = index[0]
    saved_alpha = session.read_session("alpha")
    assert alpha == {
        "id": "alpha",
        "model": "fixture-model",
        "saved_at": saved_alpha.saved_at,
        "file": "alpha.json",
        "sha256": hashlib.sha256(sources["alpha.json"]).hexdigest(),
        "bytes": len(sources["alpha.json"]),
        "stored_messages": 2,
        "retained_turns": 1,
    }
    assert index[1]["stored_messages"] == 1 and index[1]["retained_turns"] == 1
    assert _archive_bytes(isolated_sessions) == {**sources, "corrupt.json": b'{"model": "m", "messages": null}'}

    restored_root = tmp_path / "restored"
    monkeypatch.setattr(session, "SESSIONS_DIR", restored_root)
    _invoke(monkeypatch, "--restore-sessions", str(destination))

    result = capsys.readouterr()
    assert result.err == ""
    assert result.out.strip() == f"Restored 3 sessions (0 existing skipped) from {destination}"
    assert "first prompt" not in result.out and "中文" not in result.out
    assert _archive_bytes(restored_root) == sources
    restored = session.read_session("alpha")
    assert restored.title == "Release checklist"
    assert restored.pinned_at is not None and restored.cwd == str(project.resolve())
    assert restored.usage == session.SessionUsage(12, 5, {"fixture-model": (12, 5)})
    assert (restored_root / "legacy.json").read_bytes() == legacy_raw
    legacy_saved = session.read_session("legacy")
    assert legacy_saved.model == "legacy-model" and legacy_saved.session_id == "legacy"


def test_restore_skips_existing_sessions_without_overwriting(
    isolated_sessions, tmp_path, monkeypatch, capsys,
):
    session.save_session([{"role": "user", "content": "new alpha"}], "m", "alpha")
    session.save_session([{"role": "user", "content": "new beta"}], "m", "beta")
    destination = tmp_path / "backup"
    _invoke(monkeypatch, "--backup-sessions", str(destination))
    capsys.readouterr()

    restored_root = tmp_path / "restored"
    restored_root.mkdir()
    existing = restored_root / "alpha.json"
    existing_raw = json.dumps({
        "model": "local-model", "messages": [{"role": "user", "content": "keep local"}],
    }).encode("utf-8")
    existing.write_bytes(existing_raw)
    monkeypatch.setattr(session, "SESSIONS_DIR", restored_root)

    _invoke(monkeypatch, "--restore-sessions", str(destination))

    result = capsys.readouterr()
    assert result.err == ""
    assert result.out.strip() == f"Restored 1 sessions (1 existing skipped) from {destination}"
    assert existing.read_bytes() == existing_raw
    assert (restored_root / "beta.json").read_bytes() == (destination / "beta.json").read_bytes()

    before = _archive_bytes(restored_root)
    _invoke(monkeypatch, "--restore-sessions", str(destination))
    result = capsys.readouterr()
    assert result.err == ""
    assert result.out.strip() == f"Restored 0 sessions (2 existing skipped) from {destination}"
    assert _archive_bytes(restored_root) == before


def test_restore_rejects_invalid_backups_before_writing_any_archive(
    isolated_sessions, tmp_path, monkeypatch, capsys,
):
    session.save_session([{"role": "user", "content": "alpha"}], "m", "alpha")
    session.save_session([{"role": "user", "content": "beta"}], "m", "beta")
    base = tmp_path / "base-backup"
    _invoke(monkeypatch, "--backup-sessions", str(base))
    capsys.readouterr()

    cases = [
        ("tampered", "does not match its index"),
        ("bad_size", "does not match its index"),
        ("bad_checksum", "invalid checksum"),
        ("duplicate", "duplicate session id"),
        ("bad_id", "invalid session id"),
        ("bad_file", "invalid archive file name"),
        ("missing_archive", "backup archive not found"),
        ("symlink_archive", "backup archive not found"),
        ("bad_session", "invalid session archive"),
        ("not_list", "expected a list"),
    ]
    for name, expected in cases:
        case_dir = tmp_path / f"case-{name}"
        shutil.copytree(base, case_dir)
        index_path = case_dir / "index.json"
        index = json.loads(index_path.read_text(encoding="utf-8"))
        if name == "tampered":
            (case_dir / "beta.json").write_bytes((case_dir / "beta.json").read_bytes() + b" ")
        elif name == "bad_size":
            index[0]["bytes"] += 1
            index_path.write_text(json.dumps(index), encoding="utf-8")
        elif name == "bad_checksum":
            index[0]["sha256"] = "not-a-digest"
            index_path.write_text(json.dumps(index), encoding="utf-8")
        elif name == "duplicate":
            index[1]["id"] = index[0]["id"]
            index[1]["file"] = index[0]["file"]
            index_path.write_text(json.dumps(index), encoding="utf-8")
        elif name == "bad_id":
            index[0]["id"] = "../escape"
            index_path.write_text(json.dumps(index), encoding="utf-8")
        elif name == "bad_file":
            index[0]["file"] = "../escape.json"
            index_path.write_text(json.dumps(index), encoding="utf-8")
        elif name == "missing_archive":
            (case_dir / "beta.json").unlink()
        elif name == "symlink_archive":
            (case_dir / "beta.json").unlink()
            (case_dir / "beta.json").symlink_to(case_dir / "alpha.json")
        elif name == "bad_session":
            raw = b'{"model": "m", "messages": null}'
            (case_dir / "beta.json").write_bytes(raw)
            next(row for row in index if row["id"] == "beta").update({
                "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
            })
            index_path.write_text(json.dumps(index), encoding="utf-8")
        elif name == "not_list":
            index_path.write_text("{}", encoding="utf-8")

        target = tmp_path / f"target-{name}"
        target.mkdir()
        keep = target / "keep.json"
        keep_raw = b'{"model": "m", "messages": []}\n'
        keep.write_bytes(keep_raw)
        monkeypatch.setattr(session, "SESSIONS_DIR", target)

        with pytest.raises(SystemExit) as error:
            _invoke(monkeypatch, "--restore-sessions", str(case_dir))

        result = capsys.readouterr()
        assert error.value.code == 1, name
        assert result.out == "", name
        assert "could not restore sessions" in result.err.lower(), name
        assert expected in result.err.lower(), name
        assert _archive_bytes(target) == {"keep.json": keep_raw}, name
        assert not (tmp_path / "escape.json").exists() and not (tmp_path / "escape").exists()


def test_backup_here_exports_only_current_directory(
    isolated_sessions, tmp_path, monkeypatch, capsys,
):
    project = tmp_path / "project"
    project.mkdir()
    session.save_session([{"role": "user", "content": "local"}], "m", "local", cwd=str(project.resolve()))
    session.save_session([{"role": "user", "content": "other"}], "m", "other", cwd=str(tmp_path / "elsewhere"))
    (isolated_sessions / "corrupt.json").write_text('{"model": "m", "messages": null}', encoding="utf-8")
    destination = tmp_path / "backup-here"
    monkeypatch.chdir(project)

    _invoke(monkeypatch, "--backup-sessions", str(destination), "--here")

    result = capsys.readouterr()
    assert result.err == "" and "Backed up 1 sessions" in result.out
    assert [row["id"] for row in json.loads((destination / "index.json").read_text(encoding="utf-8"))] == ["local"]
    assert (destination / "local.json").is_file()
    assert not (destination / "other.json").exists() and not (destination / "corrupt.json").exists()


def test_backup_rejects_existing_destination_and_cleans_staging_on_failure(
    isolated_sessions, tmp_path, monkeypatch, capsys,
):
    session.save_session([{"role": "user", "content": "source"}], "m", "source")
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    keep = occupied / "keep.txt"
    keep.write_text("do not replace", encoding="utf-8")

    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, "--backup-sessions", str(occupied))

    result = capsys.readouterr()
    assert error.value.code == 1 and result.out == ""
    assert "already exists" in result.err
    assert keep.read_text(encoding="utf-8") == "do not replace"
    assert not (occupied / "index.json").exists()

    destination = tmp_path / "failed-backup"
    original_write_bytes = Path.write_bytes

    def fail_one(path, data):
        if path.name == "source.json":
            raise OSError("fixture disk full")
        return original_write_bytes(path, data)

    monkeypatch.setattr(Path, "write_bytes", fail_one)

    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, "--backup-sessions", str(destination))

    result = capsys.readouterr()
    assert error.value.code == 1 and result.out == ""
    assert "could not back up sessions" in result.err.lower()
    assert not destination.exists() and not list(tmp_path.glob(".failed-backup.tmp-*"))


def test_backup_and_restore_empty_archives(isolated_sessions, tmp_path, monkeypatch, capsys):
    destination = tmp_path / "empty-backup"

    _invoke(monkeypatch, "--backup-sessions", str(destination))
    result = capsys.readouterr()
    assert result.err == "" and f"Backed up 0 sessions to {destination}" in result.out
    assert json.loads((destination / "index.json").read_text(encoding="utf-8")) == []

    _invoke(monkeypatch, "--restore-sessions", str(destination))
    result = capsys.readouterr()
    assert result.err == ""
    assert result.out.strip() == f"Restored 0 sessions (0 existing skipped) from {destination}"
    assert not isolated_sessions.exists()


def test_restore_rejects_missing_or_unusable_backup_directories(
    isolated_sessions, tmp_path, monkeypatch, capsys,
):
    for backup in (tmp_path / "missing", tmp_path / "file-backup"):
        if backup.name == "file-backup":
            backup.write_text("not a directory", encoding="utf-8")
        with pytest.raises(SystemExit) as error:
            _invoke(monkeypatch, "--restore-sessions", str(backup))
        result = capsys.readouterr()
        assert error.value.code == 1 and result.out == ""
        assert "could not restore sessions" in result.err.lower()
        assert not isolated_sessions.exists()


def test_verify_backup_reports_valid_backup_without_touching_sessions(
    isolated_sessions, tmp_path, monkeypatch, capsys,
):
    session.save_session([{"role": "user", "content": "alpha prompt"}], "m", "alpha")
    session.save_session([{"role": "user", "content": "beta prompt"}], "m", "beta")
    destination = tmp_path / "backup"
    _invoke(monkeypatch, "--backup-sessions", str(destination))
    capsys.readouterr()
    raw_sizes = {path.name: path.read_bytes() for path in destination.iterdir() if path.is_file()}
    total_bytes = sum(len(raw_sizes[name]) for name in ("alpha.json", "beta.json"))
    untouched_local = tmp_path / "fresh-local-sessions"
    monkeypatch.setattr(session, "SESSIONS_DIR", untouched_local)

    _invoke(monkeypatch, "--verify-backup", str(destination), "--json")
    result = capsys.readouterr()
    assert result.err == ""
    assert json.loads(result.out) == {
        "backup": str(destination.resolve()),
        "valid": True,
        "sessions": 2,
        "bytes": total_bytes,
    }
    assert not untouched_local.exists()
    assert {path.name: path.read_bytes() for path in destination.iterdir() if path.is_file()} == raw_sizes

    _invoke(monkeypatch, "--verify-backup", str(destination))
    result = capsys.readouterr()
    assert result.err == ""
    assert result.out.strip() == f"Backup OK: 2 sessions, {total_bytes} bytes in {destination.resolve()}"
    assert not untouched_local.exists()


def test_verify_backup_reports_invalid_backup_and_leaves_it_unchanged(
    isolated_sessions, tmp_path, monkeypatch, capsys,
):
    session.save_session([{"role": "user", "content": "alpha"}], "m", "alpha")
    session.save_session([{"role": "user", "content": "beta"}], "m", "beta")
    base = tmp_path / "base-backup"
    _invoke(monkeypatch, "--backup-sessions", str(base))
    capsys.readouterr()
    untouched_local = tmp_path / "fresh-local-sessions"
    monkeypatch.setattr(session, "SESSIONS_DIR", untouched_local)

    cases = [
        ("tampered", "does not match its index"),
        ("missing_archive", "backup archive not found"),
        ("bad_checksum", "invalid checksum"),
        ("bad_session", "invalid session archive"),
        ("not_list", "expected a list"),
        ("missing_index", "index.json"),
    ]
    for name, expected in cases:
        case_dir = tmp_path / f"case-{name}"
        shutil.copytree(base, case_dir)
        index_path = case_dir / "index.json"
        index = json.loads(index_path.read_text(encoding="utf-8"))
        if name == "tampered":
            (case_dir / "beta.json").write_bytes((case_dir / "beta.json").read_bytes() + b" ")
        elif name == "missing_archive":
            (case_dir / "beta.json").unlink()
        elif name == "bad_checksum":
            index[0]["sha256"] = "not-a-digest"
            index_path.write_text(json.dumps(index), encoding="utf-8")
        elif name == "bad_session":
            raw = b'{"model": "m", "messages": null}'
            (case_dir / "beta.json").write_bytes(raw)
            next(row for row in index if row["id"] == "beta").update({
                "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
            })
            index_path.write_text(json.dumps(index), encoding="utf-8")
        elif name == "not_list":
            index_path.write_text("{}", encoding="utf-8")
        elif name == "missing_index":
            index_path.unlink()
        before = {path.name: path.read_bytes() for path in case_dir.iterdir() if path.is_file()}

        with pytest.raises(SystemExit) as error:
            _invoke(monkeypatch, "--verify-backup", str(case_dir), "--json")

        result = capsys.readouterr()
        assert error.value.code == 1, name
        assert result.err == "", name
        payload = json.loads(result.out)
        assert payload["valid"] is False and payload["sessions"] == 0 and payload["bytes"] == 0, name
        assert payload["backup"] == str(case_dir.resolve()), name
        assert expected in payload["error"].lower(), (name, payload)
        assert {path.name: path.read_bytes() for path in case_dir.iterdir() if path.is_file()} == before, name
        assert not untouched_local.exists(), name


def test_verify_backup_missing_or_unusable_directory_prints_text_error(
    isolated_sessions, tmp_path, monkeypatch, capsys,
):
    for backup in (tmp_path / "missing", tmp_path / "file-backup"):
        if backup.name == "file-backup":
            backup.write_text("not a directory", encoding="utf-8")
        with pytest.raises(SystemExit) as error:
            _invoke(monkeypatch, "--verify-backup", str(backup))
        result = capsys.readouterr()
        assert error.value.code == 1 and result.out == ""
        assert "could not verify backup" in result.err.lower()
        assert not isolated_sessions.exists()


@pytest.mark.parametrize("args", [
    ["--backup-sessions", "one", "--resume", "one"],
    ["--backup-sessions", "one", "--list-sessions"],
    ["--restore-sessions", "one", "--inspect-session", "one"],
    ["--restore-sessions", "one", "-p", ""],
    ["--backup-sessions", "one", "--demo"],
    ["--backup-sessions", "one", "--json"],
    ["--restore-sessions", "one", "--json"],
    ["--restore-sessions", "one", "--here"],
    ["--backup-sessions", "one", "--restore-sessions", "two"],
    ["--verify-backup", "one", "--resume", "one"],
    ["--verify-backup", "one", "--list-sessions"],
    ["--verify-backup", "one", "-p", ""],
    ["--verify-backup", "one", "--demo"],
    ["--verify-backup", "one", "--here"],
    ["--verify-backup", "one", "--backup-sessions", "two"],
    ["--verify-backup", "one", "--restore-sessions", "two"],
])
def test_backup_commands_reject_conflicting_modes(args, isolated_sessions, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", *args])

    with pytest.raises(SystemExit) as error:
        cli.main()

    result = capsys.readouterr()
    assert error.value.code == 2 and result.out == ""
    assert "error:" in result.err
    assert not isolated_sessions.exists()


def test_publish_session_bytes_never_replaces_an_existing_file(tmp_path):
    path = tmp_path / "existing.json"
    path.write_bytes(b"old bytes")

    with pytest.raises(FileExistsError):
        session._publish_session_bytes(path, b"new bytes", create_only=True)
    assert path.read_bytes() == b"old bytes"
    assert list(tmp_path.iterdir()) == [path]
