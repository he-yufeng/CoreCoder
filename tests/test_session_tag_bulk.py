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


def _write(root, session_id, saved_at, *, cwd=None, tags=()):
    data = {
        "id": session_id,
        "model": "fixture-model",
        "saved_at": saved_at,
        "messages": [{"role": "user", "content": f"private {session_id}"}],
    }
    if cwd is not None:
        data["cwd"] = str(cwd)
    if tags:
        data["tags"] = list(tags)
    (root / f"{session_id}.json").write_text(json.dumps(data), encoding="utf-8")


def _invoke(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["corecoder", *args])
    cli.main()


def test_export_all_sessions_filters_case_insensitively_by_tag(
    isolated_sessions, monkeypatch, tmp_path, capsys
):
    _write(isolated_sessions, "alpha", "2026-01-03 00:00:00", tags=["Work"])
    _write(isolated_sessions, "beta", "2026-01-02 00:00:00", tags=["work", "urgent"])
    _write(isolated_sessions, "gamma", "2026-01-01 00:00:00", tags=["other"])
    _write(isolated_sessions, "untagged", "2026-01-04 00:00:00")
    before = {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")}
    destination = tmp_path / "exported"

    _invoke(monkeypatch, "--export-all-sessions", str(destination), "--tag", "WORK")

    output = capsys.readouterr()
    assert output.err == ""
    assert "Exported 2 sessions" in output.out
    assert "private alpha" not in output.out
    assert "private beta" not in output.out
    records = json.loads((destination / "index.json").read_text(encoding="utf-8"))
    assert [record["id"] for record in records] == ["beta", "alpha"]
    assert [record["tags"] for record in records] == [["work", "urgent"], ["Work"]]
    assert {path.name for path in destination.iterdir()} == {
        "index.json", "alpha.md", "beta.md",
    }
    assert {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")} == before


def test_backup_all_sessions_filters_by_tag_and_here(
    isolated_sessions, monkeypatch, tmp_path, capsys
):
    here = tmp_path / "project-a"
    other = tmp_path / "project-b"
    here.mkdir()
    other.mkdir()
    _write(isolated_sessions, "here-work", "2026-01-03 00:00:00", cwd=here, tags=["Work"])
    _write(isolated_sessions, "here-other", "2026-01-02 00:00:00", cwd=here, tags=["other"])
    _write(isolated_sessions, "here-untagged", "2026-01-01 00:00:00", cwd=here)
    _write(isolated_sessions, "other-work", "2026-01-04 00:00:00", cwd=other, tags=["work"])
    before = {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")}
    destination = tmp_path / "backup"

    monkeypatch.chdir(here)
    _invoke(monkeypatch, "--backup-sessions", str(destination), "--here", "--tag", "work")

    output = capsys.readouterr()
    assert output.err == ""
    assert "Backed up 1 sessions" in output.out
    records = json.loads((destination / "index.json").read_text(encoding="utf-8"))
    assert [record["id"] for record in records] == ["here-work"]
    assert {path.name for path in destination.iterdir()} == {"index.json", "here-work.json"}
    assert (destination / "here-work.json").read_bytes() == (isolated_sessions / "here-work.json").read_bytes()
    assert {path.name: path.read_bytes() for path in isolated_sessions.glob("*.json")} == before


def test_export_all_sessions_tag_with_since_window(
    isolated_sessions, monkeypatch, tmp_path, capsys
):
    _write(isolated_sessions, "old", "2026-01-01 00:00:00", tags=["work"])
    _write(isolated_sessions, "new", "2026-02-01 00:00:00", tags=["work"])
    destination = tmp_path / "exported"

    _invoke(
        monkeypatch, "--export-all-sessions", str(destination),
        "--tag", "work", "--since", "2026-02-01",
    )

    output = capsys.readouterr()
    assert output.err == ""
    records = json.loads((destination / "index.json").read_text(encoding="utf-8"))
    assert [record["id"] for record in records] == ["new"]
    assert {path.name for path in destination.iterdir()} == {"index.json", "new.md"}
