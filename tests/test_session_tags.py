import json
import sys

import pytest

from corecoder import cli, session


@pytest.fixture
def isolated_sessions(monkeypatch, tmp_path):
    root = tmp_path / "sessions"
    monkeypatch.setattr(session, "SESSIONS_DIR", root)
    return root


def _save() -> str:
    return session.save_session([
        {"role": "user", "content": "release checklist"},
        {"role": "assistant", "content": "done"},
    ], "fixture-model", "tagged", cwd="/tmp/project")


def test_tag_and_untag_round_trip_preserves_session_data(monkeypatch, capsys, isolated_sessions):
    _save()
    session.set_session_title("tagged", "Release checklist")
    session.set_session_pinned("tagged", True)
    before = json.loads((isolated_sessions / "tagged.json").read_text(encoding="utf-8"))

    monkeypatch.setattr(sys, "argv", ["corecoder", "--tag-session", "tagged", "Release"])
    cli.main()
    result = capsys.readouterr()
    assert result.err == ""
    assert result.out.strip() == "Tagged session: tagged\nTags: Release"

    after = json.loads((isolated_sessions / "tagged.json").read_text(encoding="utf-8"))
    assert after["tags"] == ["Release"]
    for key in ("id", "model", "messages", "cwd", "title", "pinned_at", "saved_at"):
        assert after[key] == before[key]

    monkeypatch.setattr(sys, "argv", ["corecoder", "--tag-session", "tagged", "release"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 1
    assert "already has tag" in capsys.readouterr().err

    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--tag", "RELEASE", "--json"])
    cli.main()
    listed = json.loads(capsys.readouterr().out)
    assert listed == [{
        "id": "tagged", "title": "Release checklist", "tags": ["Release"],
        "model": "fixture-model", "saved_at": listed[0]["saved_at"], "preview": "release checklist",
    }]
    assert listed[0]["saved_at"] == before["saved_at"]

    monkeypatch.setattr(sys, "argv", ["corecoder", "--untag-session", "tagged", "release"])
    cli.main()
    result = capsys.readouterr()
    assert result.out.strip() == "Untagged session: tagged\nTags: (none)"
    final = json.loads((isolated_sessions / "tagged.json").read_text(encoding="utf-8"))
    assert "tags" not in final
    assert final["messages"] == before["messages"]
    assert final["title"] == "Release checklist" and final["pinned_at"] == before["pinned_at"]
    assert final["saved_at"] == before["saved_at"]


def test_list_sessions_tag_filter_and_tag_search(monkeypatch, capsys, isolated_sessions):
    session.save_session([{"role": "user", "content": "one"}], "m", "one")
    session.save_session([{"role": "user", "content": "two"}], "m", "two")
    session.add_session_tag("one", "work")
    session.add_session_tag("two", "later")
    session.add_session_tag("one", "urgent")

    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--tag", "WORK", "--json"])
    cli.main()
    rows = json.loads(capsys.readouterr().out)
    assert [row["id"] for row in rows] == ["one"]
    assert rows[0]["tags"] == ["work", "urgent"]

    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "URGENT"])
    cli.main()
    result = capsys.readouterr()
    assert result.err == ""
    assert "one" in result.out and "two" not in result.out
    assert "[work, urgent]" in result.out

    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--tag", "missing"])
    cli.main()
    assert "No saved sessions match." in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "URGENT", "--tag", "later", "--json"])
    cli.main()
    assert json.loads(capsys.readouterr().out) == []


def test_tag_commands_report_invalid_inputs_without_writing(monkeypatch, capsys, isolated_sessions):
    _save()
    before = (isolated_sessions / "tagged.json").read_bytes()

    monkeypatch.setattr(sys, "argv", ["corecoder", "--untag-session", "tagged", "missing"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 1
    assert "does not have tag" in capsys.readouterr().err
    assert (isolated_sessions / "tagged.json").read_bytes() == before

    for bad in ("with,comma", "x" * 33):
        monkeypatch.setattr(sys, "argv", ["corecoder", "--tag-session", "tagged", bad])
        with pytest.raises(SystemExit) as error:
            cli.main()
        assert error.value.code == 1
        assert "Invalid session tag" in capsys.readouterr().err
        assert (isolated_sessions / "tagged.json").read_bytes() == before

    for argv in (
        ["corecoder", "--tag", "work"],
        ["corecoder", "--list-sessions", "--tag", ""],
        ["corecoder", "--list-sessions", "--tag-session", "tagged", "work"],
        ["corecoder", "--tag-session", "tagged", "work", "--prompt", "hello"],
    ):
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit) as error:
            cli.main()
        assert error.value.code == 2
        capsys.readouterr()
    assert (isolated_sessions / "tagged.json").read_bytes() == before


def test_tag_limits_and_deduplication(isolated_sessions):
    _save()
    session.set_session_tags("tagged", ["Work", "work", "Urgent"])
    assert session.read_session("tagged").tags == ("Work", "Urgent")
    with pytest.raises(ValueError, match="at most 20"):
        session.set_session_tags("tagged", [f"t{i}" for i in range(21)])
    session.set_session_tags("tagged", [])
    assert session.read_session("tagged").tags == ()


def test_tags_surface_in_inspect_json_and_dialogue_export(monkeypatch, capsys, isolated_sessions):
    _save()
    session.add_session_tag("tagged", "infra")

    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "tagged", "--json"])
    cli.main()
    inspected = json.loads(capsys.readouterr().out)
    assert inspected["tags"] == ["infra"]

    monkeypatch.setattr(sys, "argv", ["corecoder", "--inspect-session", "tagged"])
    cli.main()
    assert "Tags: infra" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["corecoder", "--export-session", "tagged", "--format", "json"])
    cli.main()
    exported = json.loads(capsys.readouterr().out)
    assert exported["tags"] == ["infra"]

    monkeypatch.setattr(sys, "argv", ["corecoder", "--list-sessions", "--tag", "INFRA"])
    cli.main()
    assert "infra" in capsys.readouterr().out
