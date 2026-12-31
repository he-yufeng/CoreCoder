import json
import sys

import pytest

from corecoder import checkpoints, cli, hooks, mcp, session


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(hooks, "HOOKS_FILE", tmp_path / "hooks.json")
    monkeypatch.setattr(mcp, "CONFIG_FILE", tmp_path / "mcp.json")
    monkeypatch.setattr(session, "SESSIONS_DIR", tmp_path / "sessions")
    for name in (
        "CORECODER_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY",
        "CORECODER_MODEL", "OPENAI_BASE_URL", "CORECODER_BASE_URL",
        "CORECODER_MAX_TOKENS", "CORECODER_TEMPERATURE", "CORECODER_MAX_CONTEXT",
        "CORECODER_PROVIDER", "CORECODER_FALLBACK_MODELS", "CORECODER_MAX_COST_USD",
        "CORECODER_MAX_ROUNDS",
    ):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def _invoke(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["corecoder", *args])
    cli.main()


def test_doctor_reports_local_setup_without_side_effects(isolated, monkeypatch, capsys):
    (isolated / "CORECODER.md").write_text("Be brief.\n", encoding="utf-8")
    skill = isolated / ".corecoder" / "skills" / "review" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("Review carefully.\n", encoding="utf-8")
    (isolated / "hooks.json").write_text(json.dumps({
        "PreToolUse": [{"matcher": "bash", "command": "true"}],
        "PostToolUse": [{"matcher": "*", "command": "true"}],
    }), encoding="utf-8")
    (isolated / "mcp.json").write_text(json.dumps({
        "mcpServers": {
            "remote": {"url": "https://example.test/mcp", "headers": {"X-Key": "value"}},
            "local": {"command": "mcp-server", "args": ["--stdio"], "env": {"A": "B"}},
        },
    }), encoding="utf-8")
    sessions = isolated / "sessions"
    sessions.mkdir()
    (sessions / "one.json").write_text("{}", encoding="utf-8")
    (sessions / "two.json").write_text("{}", encoding="utf-8")
    edited = isolated / "edited.py"
    edited.write_text("old\n", encoding="utf-8")
    checkpoints.record(edited)
    edited.write_text("new\n", encoding="utf-8")
    checkpoints.wrote(edited, edited.read_bytes())

    def unexpected(*args, **kwargs):
        pytest.fail("doctor must not start an agent, hook or MCP server")

    monkeypatch.setattr(cli, "load_hooks", unexpected)
    monkeypatch.setattr(cli, "load_mcp_tools", unexpected)
    monkeypatch.setattr(cli, "Agent", unexpected)
    monkeypatch.setattr(hooks, "_fire", unexpected)

    _invoke(monkeypatch, "--doctor", "--json")
    result = capsys.readouterr()
    assert result.err == ""
    report = json.loads(result.out)
    assert report["ok"] is True
    assert report["cwd"] == str(isolated.resolve())
    assert report["config"]["model"] == "gpt-5.5"
    assert report["config"]["api_key"] is False
    assert report["config"]["dotenv"] is None
    assert report["config"]["max_rounds"] == 50
    assert report["instructions"] == {
        "path": str(isolated.resolve() / "CORECODER.md"),
        "status": "loaded",
        "bytes": 10,
    }
    assert report["hooks"]["status"] == "ok"
    assert report["hooks"]["pre"] == 1 and report["hooks"]["post"] == 1
    assert report["mcp"] == {
        "path": str(isolated / "mcp.json"),
        "status": "ok",
        "servers": [
            {"name": "local", "transport": "stdio", "valid": True},
            {"name": "remote", "transport": "http", "valid": True},
        ],
    }
    assert report["skills"] == {
        "path": str(isolated / ".corecoder" / "skills"),
        "status": "ok",
        "names": ["review"],
    }
    assert report["sessions"]["status"] == "ok" and report["sessions"]["count"] == 2
    assert report["checkpoints"] == {
        "file": str(isolated / "checkpoints.json"),
        "status": "ok",
        "pending": 1,
        "states": {"ready": 1},
    }
    assert report["issues"] == [{
        "level": "warning",
        "component": "config",
        "message": "No API key found; set CORECODER_API_KEY, OPENAI_API_KEY or DEEPSEEK_API_KEY",
    }]
    assert report["issues"][0]["level"] == "warning"
    assert "value" not in result.out and "mcp-server" not in result.out

    _invoke(monkeypatch, "--doctor")
    text = capsys.readouterr()
    assert text.err == ""
    assert "CoreCoder" in text.out
    assert "Config: model=gpt-5.5 provider=openai" in text.out
    assert "Max rounds: 50" in text.out
    assert "API key: missing" in text.out
    assert "Project instructions: loaded, 10 bytes" in text.out
    assert "Hooks: 1 pre, 1 post" in text.out
    assert "MCP: 2 server(s): local (stdio), remote (http)" in text.out
    assert "Skills: review" in text.out
    assert "Sessions: 2 archive(s)" in text.out
    assert "Checkpoints: 1 pending (1 ready)" in text.out
    assert "Status: ok with 1 warning(s)" in text.out
    assert "Be brief" not in text.out and "Review carefully" not in text.out


def test_doctor_hides_credentials_and_query_from_config_output(isolated, monkeypatch, capsys):
    monkeypatch.setenv("CORECODER_API_KEY", "sk-super-secret")
    monkeypatch.setenv(
        "CORECODER_BASE_URL",
        "https://user:pass@example.test:8443/v1?token=query-secret#fragment-secret",
    )
    monkeypatch.setenv("CORECODER_FALLBACK_MODELS", "model-b, model-c")
    monkeypatch.setenv("CORECODER_MAX_COST_USD", "2.5")

    _invoke(monkeypatch, "--doctor", "--json")
    result = capsys.readouterr()
    assert result.err == ""
    report = json.loads(result.out)
    assert report["ok"] is True and report["issues"] == []
    assert report["config"]["api_key"] is True
    assert report["config"]["base_url"] == "https://example.test:8443/v1"
    assert report["config"]["fallback_models"] == ["model-b", "model-c"]
    assert report["config"]["max_cost_usd"] == 2.5
    assert "sk-super-secret" not in result.out
    assert "user:pass" not in result.out
    assert "query-secret" not in result.out
    assert "fragment-secret" not in result.out


def test_doctor_reads_dotenv_without_printing_its_value(isolated, monkeypatch, capsys):
    (isolated / ".env").write_text("CORECODER_API_KEY=sk-dotenv-secret\n", encoding="utf-8")

    _invoke(monkeypatch, "--doctor", "--json")
    result = capsys.readouterr()
    report = json.loads(result.out)
    assert report["ok"] is True and report["issues"] == []
    assert report["config"]["api_key"] is True
    assert report["config"]["dotenv"] == str(isolated.resolve() / ".env")
    assert "sk-dotenv-secret" not in result.out


def test_doctor_reports_invalid_files_and_exits_nonzero(isolated, monkeypatch, capsys):
    monkeypatch.setenv("CORECODER_MAX_TOKENS", "not-a-number")
    (isolated / "CORECODER.md").mkdir()
    (isolated / "hooks.json").write_text('{"PreToolUse": [{"matcher": "*", "command": ""}]}', encoding="utf-8")
    (isolated / "mcp.json").write_text(json.dumps({
        "mcpServers": {
            "bad-http": {"url": "https://user:secret@example.test/mcp?token=x", "headers": {"A": 1}},
            "bad-stdio": {"command": "", "args": "nope", "env": {"A": "B"}},
            "bad-shape": [],
        },
    }), encoding="utf-8")
    (isolated / "checkpoints.json").write_text('{"not": "a list"}', encoding="utf-8")
    session_file = isolated / "sessions-file"
    session_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(session, "SESSIONS_DIR", session_file)

    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, "--doctor", "--json")

    result = capsys.readouterr()
    assert error.value.code == 1
    report = json.loads(result.out)
    assert report["ok"] is False
    components = [issue["component"] for issue in report["issues"] if issue["level"] == "error"]
    assert set(components) == {"config", "instructions", "hooks", "mcp", "sessions", "checkpoints"}
    assert report["hooks"]["status"] == "invalid" and report["hooks"]["invalid_entries"] == 1
    assert report["mcp"]["status"] == "invalid"
    assert [server["valid"] for server in report["mcp"]["servers"]] == [False, False, False]
    assert report["checkpoints"]["status"] == "invalid"
    assert "secret" not in result.out and "token=x" not in result.out


def test_doctor_reports_effective_max_rounds(isolated, monkeypatch, capsys):
    monkeypatch.setenv("CORECODER_MAX_ROUNDS", "7")

    _invoke(monkeypatch, "--doctor", "--json")
    result = capsys.readouterr()
    assert result.err == ""
    assert json.loads(result.out)["config"]["max_rounds"] == 7

    _invoke(monkeypatch, "--doctor")
    text = capsys.readouterr()
    assert text.err == ""
    assert "Max rounds: 7" in text.out


def test_doctor_reports_invalid_max_rounds(isolated, monkeypatch, capsys):
    monkeypatch.setenv("CORECODER_MAX_ROUNDS", "0")

    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, "--doctor", "--json")

    assert error.value.code == 1
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False
    assert report["config"]["error"] == "CORECODER_MAX_ROUNDS must be a positive integer"


def test_doctor_validates_flag_conflicts(isolated, monkeypatch, capsys):
    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, "--doctor", "--prompt", "hi")
    assert error.value.code == 2
    assert "--doctor cannot be combined with --demo, --prompt or --resume" in capsys.readouterr().err

    with pytest.raises(SystemExit) as error:
        _invoke(monkeypatch, "--doctor", "--list-sessions")
    assert error.value.code == 2
