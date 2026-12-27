"""One-shot workspace skills: `-p ... --skill NAME` prepends safe skill text."""

import json
import sys

import pytest

from corecoder import cli
from corecoder.config import Config
from corecoder.llm import LLMResponse
from corecoder.skills import SkillError, compose_skill_prompt


def _write_skill(cwd, name, body="# Checklist\n\nList facts before conclusions.\n"):
    path = cwd / ".corecoder" / "skills" / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def test_compose_skill_prompt_matches_the_repl_shape_for_one_skill(tmp_path):
    path = _write_skill(tmp_path, "review")
    original = path.read_bytes()

    composed = compose_skill_prompt(tmp_path, ["review"], "Check app.py")

    assert composed == (
        "Apply the workspace skill 'review' below to the task.\n\n"
        "# Checklist\n\nList facts before conclusions.\n\n\nTask: Check app.py"
    )
    assert path.read_bytes() == original


def test_compose_skill_prompt_keeps_multiple_skills_in_argument_order(tmp_path):
    _write_skill(tmp_path, "review", "# Review\n")
    _write_skill(tmp_path, "deploy", "# Deploy\n")

    composed = compose_skill_prompt(tmp_path, ["deploy", "review"], "Ship it")

    assert composed.index("skill 'deploy'") < composed.index("skill 'review'") < composed.index("Task: Ship it")
    assert composed.count("Task: Ship it") == 1


def test_compose_skill_prompt_rejects_missing_or_unsafe_names(tmp_path):
    with pytest.raises(SkillError, match="No skill named 'missing'"):
        compose_skill_prompt(tmp_path, ["missing"], "go")
    with pytest.raises(SkillError, match="Invalid skill name"):
        compose_skill_prompt(tmp_path, ["../outside"], "go")


def test_parse_skill_accepts_repeated_names_with_a_prompt(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["corecoder", "-p", "go", "--skill", "review", "--skill", "deploy"])

    args = cli._parse_args()

    assert args.prompt == "go"
    assert args.skill == ["review", "deploy"]


def test_parse_skill_requires_a_prompt(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["corecoder", "--skill", "review"])

    with pytest.raises(SystemExit) as exc:
        cli._parse_args()

    assert exc.value.code == 2
    assert "--skill requires --prompt" in capsys.readouterr().err


def test_skill_reaches_the_model_while_json_keeps_the_original_prompt(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _write_skill(tmp_path, "review")
    monkeypatch.setattr(cli.Config, "from_env", lambda: Config(model="fixture", api_key="test-key"))
    monkeypatch.setattr(sys, "argv", ["corecoder", "-p", "Check app.py", "--json", "--skill", "review"])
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

    cli.main()

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["ok"] is True
    assert payload["prompt"] == "Check app.py"
    assert payload["text"] == "looked"
    assert captured.err == ""
    user_messages = [message["content"] for message in requests[0] if message["role"] == "user"]
    assert len(user_messages) == 1
    assert "List facts before conclusions." in user_messages[0]
    assert user_messages[0].endswith("Task: Check app.py")


def test_invalid_skill_reports_a_json_error_before_the_api_key_check(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.Config, "from_env", lambda: Config(model="fixture", api_key=""))
    monkeypatch.setattr(sys, "argv", ["corecoder", "-p", "Check", "--json", "--skill", "missing"])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 1
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert payload["prompt"] == "Check"
    assert "Skill error: No skill named 'missing'" in payload["error"]
    assert captured.err == ""


def test_invalid_skill_reports_text_error_without_contacting_a_provider(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.Config, "from_env", lambda: Config(model="fixture", api_key="test-key"))
    monkeypatch.setattr(sys, "argv", ["corecoder", "-p", "Check", "--skill", "missing"])
    monkeypatch.setattr(cli, "LLM", lambda **kwargs: pytest.fail("provider should not be created"))
    monkeypatch.setattr(cli, "load_mcp_tools", list)
    monkeypatch.setattr(cli, "load_hooks", lambda: None)

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Skill error: No skill named 'missing'" in captured.err
