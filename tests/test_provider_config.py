import json
import os
import stat
import sys

import pytest

from corecoder import cli
from corecoder import config as config_module


@pytest.fixture
def isolated_provider_config(monkeypatch, tmp_path):
    target = tmp_path / ".corecoder" / "config.json"
    monkeypatch.setattr(config_module, "CONFIG_FILE", target, raising=False)
    monkeypatch.setattr(config_module, "_load_dotenv", lambda: None)
    for name in (
        "CORECODER_MODEL",
        "CORECODER_BASE_URL",
        "OPENAI_BASE_URL",
        "CORECODER_PROVIDER",
        "CORECODER_API_KEY",
        "OPENAI_API_KEY",
        "DEEPSEEK_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)

    def unexpected_init(*args, **kwargs):
        pytest.fail("offline provider config commands must not boot a run")

    for name in ("LLM", "LiteLLM", "load_mcp_tools", "load_hooks"):
        monkeypatch.setattr(cli, name, unexpected_init)
    return target


def _run(monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["corecoder", *argv])
    cli.main()


def test_save_provider_persists_non_secret_defaults(isolated_provider_config, monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_API_KEY", "never-write-this-secret")

    _run(monkeypatch, [
        "--save-provider",
        "--model", "deepseek-chat",
        "--base-url", "https://api.deepseek.com/v1",
        "--provider", "openai",
    ])

    out = capsys.readouterr().out
    assert "Saved provider defaults" in out
    payload = json.loads(isolated_provider_config.read_text(encoding="utf-8"))
    assert payload == {
        "model": "deepseek-chat",
        "base_url": "https://api.deepseek.com/v1",
        "provider": "openai",
    }
    assert "never-write-this-secret" not in isolated_provider_config.read_text(encoding="utf-8")
    assert "api_key" not in payload
    if os.name == "posix":
        assert stat.S_IMODE(isolated_provider_config.stat().st_mode) == 0o600

    loaded = config_module.Config.from_env()
    assert loaded.model == "deepseek-chat"
    assert loaded.base_url == "https://api.deepseek.com/v1"
    assert loaded.provider == "openai"
    assert loaded.api_key == "never-write-this-secret"


def test_environment_and_cli_values_override_saved_defaults(isolated_provider_config, monkeypatch, capsys):
    _run(monkeypatch, ["--save-provider", "--model", "saved-model", "--base-url", "https://saved.example/v1"])
    capsys.readouterr()

    monkeypatch.setenv("CORECODER_MODEL", "environment-model")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://environment.example/v1")
    monkeypatch.setenv("CORECODER_PROVIDER", "litellm")
    loaded = config_module.Config.from_env()
    assert loaded.model == "environment-model"
    assert loaded.base_url == "https://environment.example/v1"
    assert loaded.provider == "litellm"

    _run(monkeypatch, ["--save-provider", "--model", "cli-model"])
    capsys.readouterr()
    payload = json.loads(isolated_provider_config.read_text(encoding="utf-8"))
    assert payload["model"] == "cli-model"
    assert payload["base_url"] == "https://environment.example/v1"
    assert payload["provider"] == "litellm"


def test_clear_provider_removes_only_saved_file(isolated_provider_config, monkeypatch, capsys):
    _run(monkeypatch, ["--save-provider", "--model", "saved-model"])
    capsys.readouterr()
    sessions = isolated_provider_config.parent / "sessions"
    sessions.mkdir()
    archive = sessions / "keep.json"
    archive.write_text("keep", encoding="utf-8")

    _run(monkeypatch, ["--clear-provider"])

    assert "Removed saved provider defaults" in capsys.readouterr().out
    assert not isolated_provider_config.exists()
    assert archive.read_text(encoding="utf-8") == "keep"
    with pytest.raises(SystemExit) as error:
        _run(monkeypatch, ["--clear-provider"])
    assert error.value.code == 1
    assert "No saved provider defaults" in capsys.readouterr().err


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        "[]",
        '{"model": ""}',
        '{"model": 42}',
        '{"provider": "unknown"}',
        '{"provider": []}',
        '{"provider": {}}',
        '{"base_url": 42}',
        '{"api_key": "must-not-be-here"}',
    ],
)
def test_malformed_provider_file_is_never_silently_used_or_overwritten(
    isolated_provider_config, monkeypatch, capsys, text,
):
    isolated_provider_config.parent.mkdir(parents=True)
    isolated_provider_config.write_text(text, encoding="utf-8")

    for argv in (["--save-provider", "--model", "new-model"], ["--clear-provider"]):
        with pytest.raises(SystemExit) as error:
            _run(monkeypatch, argv)
        assert error.value.code == 1
        assert "provider config" in capsys.readouterr().err
        assert isolated_provider_config.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("text", ["{not json", '{"provider": []}', '{"provider": {}}'])
def test_malformed_provider_file_stops_normal_start_cleanly(
    isolated_provider_config, monkeypatch, capsys, text,
):
    isolated_provider_config.parent.mkdir(parents=True)
    isolated_provider_config.write_text(text, encoding="utf-8")

    with pytest.raises(SystemExit) as error:
        _run(monkeypatch, ["--model", "new-model"])

    assert error.value.code == 1
    output = capsys.readouterr()
    assert "provider config" in output.err
    assert output.out == ""
    assert isolated_provider_config.read_text(encoding="utf-8") == text


@pytest.mark.parametrize(
    "url",
    [
        "https://user:secret@example.com/v1",
        "https://example.com/v1?api_key=secret",
        "https://example.com/v1#secret",
        "not-a-url",
        "",
    ],
)
def test_save_provider_rejects_unsafe_or_invalid_urls(
    isolated_provider_config, monkeypatch, capsys, url,
):
    with pytest.raises(SystemExit) as error:
        _run(monkeypatch, ["--save-provider", "--base-url", url])
    assert error.value.code == 1
    assert "base URL" in capsys.readouterr().err
    assert not isolated_provider_config.exists()


def test_provider_edit_modes_reject_conflicts(isolated_provider_config, monkeypatch, capsys):
    cases = [
        ["--save-provider", "--api-key", "secret"],
        ["--save-provider", "--doctor"],
        ["--clear-provider", "--model", "other"],
        ["--save-provider", "--prompt", "hello"],
        ["--clear-provider", "--pricing"],
    ]
    for argv in cases:
        with pytest.raises(SystemExit) as error:
            _run(monkeypatch, argv)
        assert error.value.code == 2
        capsys.readouterr()
    assert not isolated_provider_config.exists()
