"""One-shot prompts from files or stdin: --prompt-file PATH (or -)."""

import io
import json
import sys
from types import SimpleNamespace

import pytest

from corecoder import cli
from corecoder.config import Config
from corecoder.llm import LLMResponse


def _run_main(tmp_path, monkeypatch, argv, *, stdin=None, api_key="test-key"):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.Config, "from_env", lambda: Config(model="fixture", api_key=api_key))
    monkeypatch.setattr(sys, "argv", ["corecoder", *argv])
    requests = []

    class FakeLLM:
        model = "fixture"

        def __init__(self, **kwargs):
            pass

        def chat(self, messages, tools=None, on_token=None, on_reasoning=None):
            requests.append(messages)
            if on_token:
                on_token("looked")
            return LLMResponse(content="looked", finish_reason="stop")

    monkeypatch.setattr(cli, "LLM", FakeLLM)
    monkeypatch.setattr(cli, "load_mcp_tools", list)
    monkeypatch.setattr(cli, "load_hooks", lambda: None)
    if stdin is not None:
        monkeypatch.setattr(sys, "stdin", stdin)
    return requests


def _stdin(data):
    return SimpleNamespace(isatty=lambda: False, buffer=io.BytesIO(data))


def test_parse_prompt_file_accepts_file_and_stdin_without_prompt(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--prompt-file", "prompt.txt", "--json"])
    args = cli._parse_args()
    assert args.prompt_file == "prompt.txt"
    assert args.prompt is None

    monkeypatch.setattr(sys, "argv", ["corecoder", "--prompt-file", "-", "--allow-tool", "write_file"])
    args = cli._parse_args()
    assert args.prompt_file == "-"
    assert args.allow_tool == ["write_file"]


@pytest.mark.parametrize(
    "argv, message",
    [
        (["corecoder", "-p", "go", "--prompt-file", "prompt.txt"], "--prompt-file cannot be combined with --prompt"),
        (["corecoder", "--allow-tool", "write_file"], "--allow-tool requires --prompt or --prompt-file"),
        (["corecoder", "--skill", "review"], "--skill requires --prompt or --prompt-file"),
        (["corecoder", "--json"], "--json requires --list-sessions"),
        (["corecoder", "--doctor", "--prompt-file", "prompt.txt"], "--doctor cannot be combined with --demo, --prompt, --prompt-file or --resume"),
    ],
)
def test_parse_prompt_file_validation(monkeypatch, capsys, argv, message):
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as exc:
        cli._parse_args()
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


def test_prompt_file_reaches_the_model_and_json_reports_the_loaded_prompt(tmp_path, monkeypatch, capsys):
    prompt = 'Review this diff:\n\n{"file": "app.py"}\n'
    path = tmp_path / "prompt.txt"
    path.write_text(prompt, encoding="utf-8")
    requests = _run_main(
        tmp_path, monkeypatch, ["--prompt-file", str(path), "--json"]
    )

    cli.main()

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["prompt"] == prompt.strip()
    assert payload["text"] == "looked"
    user_messages = [message["content"] for message in requests[0] if message["role"] == "user"]
    assert user_messages == [prompt.strip()]


def test_prompt_file_normalizes_windows_line_endings(tmp_path, monkeypatch, capsys):
    path = tmp_path / "prompt.txt"
    path.write_bytes(b"Review\r\nthis\r\n")
    requests = _run_main(tmp_path, monkeypatch, ["--prompt-file", str(path), "--json"])

    cli.main()

    payload = json.loads(capsys.readouterr().out)
    assert payload["prompt"] == "Review\nthis"
    user_messages = [message["content"] for message in requests[0] if message["role"] == "user"]
    assert user_messages == ["Review\nthis"]


def test_prompt_file_from_stdin_composes_with_a_workspace_skill(tmp_path, monkeypatch, capsys):
    skill = tmp_path / ".corecoder" / "skills" / "review" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# Checklist\n\nList facts first.\n", encoding="utf-8")
    requests = _run_main(
        tmp_path,
        monkeypatch,
        ["--prompt-file", "-", "--json", "--skill", "review"],
        stdin=_stdin(b"Check the patch\n"),
    )

    cli.main()

    payload = json.loads(capsys.readouterr().out)
    assert payload["prompt"] == "Check the patch"
    user_messages = [message["content"] for message in requests[0] if message["role"] == "user"]
    assert "List facts first." in user_messages[0]
    assert user_messages[0].endswith("Task: Check the patch")


def test_prompt_file_errors_are_reported_before_provider_creation(tmp_path, monkeypatch, capsys):
    path = tmp_path / "bad.txt"
    path.write_bytes(b"not utf-8 \xff")
    monkeypatch.setattr(cli, "LLM", lambda **kwargs: pytest.fail("provider should not be created"))

    _run_main(tmp_path, monkeypatch, ["--prompt-file", str(path), "--json"])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert payload["prompt"] == ""
    assert "not UTF-8 text" in payload["error"]


@pytest.mark.parametrize(
    "setup, error",
    [
        (lambda tmp_path: tmp_path / "missing.txt", "Could not read prompt file"),
        (lambda tmp_path: tmp_path, "not a regular file"),
        (lambda tmp_path: tmp_path / "empty.txt", "Prompt input is empty"),
        (lambda tmp_path: tmp_path / "space.txt", "Prompt input is empty"),
        (lambda tmp_path: tmp_path / "big.txt", "bytes; the limit is"),
    ],
)
def test_prompt_file_rejects_invalid_files_without_calling_a_provider(
    tmp_path, monkeypatch, capsys, setup, error
):
    path = setup(tmp_path)
    if path.name == "empty.txt":
        path.write_text("", encoding="utf-8")
    elif path.name == "space.txt":
        path.write_text(" \n\t\n", encoding="utf-8")
    elif path.name == "big.txt":
        path.write_bytes(b"x" * (cli.MAX_PROMPT_FILE_BYTES + 1))
    monkeypatch.setattr(cli, "LLM", lambda **kwargs: pytest.fail("provider should not be created"))

    _run_main(tmp_path, monkeypatch, ["--prompt-file", str(path)])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert error in captured.err


def test_prompt_file_stdin_rejects_terminal_and_empty_input(tmp_path, monkeypatch, capsys):
    tty = SimpleNamespace(isatty=lambda: True, buffer=io.BytesIO(b"prompt"))
    _run_main(tmp_path, monkeypatch, ["--prompt-file", "-", "--json"], stdin=tty)

    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    payload = json.loads(capsys.readouterr().out)
    assert "expects prompt text on stdin" in payload["error"]

    _run_main(tmp_path, monkeypatch, ["--prompt-file", "-"], stdin=_stdin(b"  \n"))
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    assert "Prompt input is empty" in capsys.readouterr().err
