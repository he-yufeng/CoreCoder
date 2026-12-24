"""Bounded repository map injected with --repo-map."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from corecoder import cli
from corecoder.agent import Agent
from corecoder.config import Config
from corecoder.demo import ScriptedLLM
from corecoder.llm import LLMResponse
from corecoder.prompt import system_prompt
from corecoder.repomap import build_repo_map


def _write(root: Path, name: str, text: str):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _parse(monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["corecoder", *argv])
    return cli._parse_args()


class RecordingLLM(ScriptedLLM):
    def __init__(self):
        super().__init__([LLMResponse(content="done")])
        self.requests = []

    def chat(self, messages, tools=None, on_token=None, on_reasoning=None):
        self.requests.append([dict(message) for message in messages])
        return super().chat(messages, tools=tools, on_token=on_token, on_reasoning=on_reasoning)


def test_repo_map_lists_files_lines_and_python_definitions(tmp_path):
    _write(
        tmp_path,
        "app.py",
        "import os\n\n"
        "class Engine:\n"
        "    def run(self):\n"
        "        return os.getcwd()\n\n"
        "def main(argv):\n"
        "    return Engine()\n",
    )
    _write(tmp_path, "docs/guide.md", "# Guide\n\nRead this first.\n")
    _write(tmp_path, ".env", "SECRET=nope\n")
    _write(tmp_path, "package-lock.json", "{}\n")
    _write(tmp_path, "big.py", "x = 1\n" * 200_000)
    _write(tmp_path, "node_modules/pkg/index.js", "module.exports = 1\n")

    text = build_repo_map(tmp_path)

    assert text.startswith("Repository files (2 of 2):")
    assert "app.py (8 lines): class Engine@3, def main@7" in text
    assert "docs/guide.md (3 lines)" in text
    assert ".env" not in text and "SECRET" not in text
    assert "package-lock.json" not in text
    assert "big.py" not in text and "node_modules" not in text
    assert build_repo_map(tmp_path) == text


def test_repo_map_respects_gitignore_when_git_is_available(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "t@t.t"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "t"], check=True)
    _write(tmp_path, ".gitignore", "ignored.py\n")
    _write(tmp_path, "keep.py", "def kept():\n    return 1\n")
    _write(tmp_path, "ignored.py", "def ignored():\n    return 2\n")
    _write(tmp_path, "untracked.py", "VALUE = 1\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", ".gitignore", "keep.py"], check=True)

    text = build_repo_map(tmp_path)

    assert "keep.py" in text and "untracked.py" in text and ".gitignore" in text
    assert "ignored.py" not in text


def test_repo_map_truncates_by_file_count_and_char_budget(tmp_path):
    for index in range(5):
        _write(tmp_path, f"mod_{index}.py", f"def function_{index}():\n    return {index}\n")

    by_files = build_repo_map(tmp_path, max_files=2)
    assert by_files.startswith("Repository files (2 of 5):")
    assert "mod_0.py" in by_files and "mod_1.py" in by_files
    assert "mod_2.py" not in by_files
    assert "3 more file(s) not shown" in by_files

    by_chars = build_repo_map(tmp_path, max_files=5, max_chars=150)
    assert len(by_chars) <= 150
    assert "more file(s) not shown" in by_chars
    assert build_repo_map(tmp_path, max_files=0) == ""


def test_repo_map_adds_symbol_overflow_note(tmp_path):
    lines = "".join(f"def f{index}():\n    return {index}\n" for index in range(15))
    _write(tmp_path, "many.py", lines)
    text = build_repo_map(tmp_path)
    assert "def f0@1" in text and "def f11@23" in text
    assert "def f12@" not in text
    assert "+3 more" in text


def test_system_prompt_and_agent_only_include_repo_map_when_given(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    plain = system_prompt([], project_instructions="")
    assert "# Repository map" not in plain

    with_map = system_prompt([], project_instructions="", repo_map="app.py (2 lines)")
    assert "# Repository map" in with_map
    assert "app.py (2 lines)" in with_map

    llm = RecordingLLM()
    agent = Agent(llm=llm, tools=[], repo_map="MAP_BODY")
    agent.chat("hi")
    system = llm.requests[0][0]["content"]
    assert "# Repository map" in system and "MAP_BODY" in system

    plain_llm = RecordingLLM()
    Agent(llm=plain_llm, tools=[]).chat("hi")
    assert "# Repository map" not in plain_llm.requests[0][0]["content"]


def test_cli_parse_accepts_repo_map(monkeypatch):
    args = _parse(monkeypatch, ["-p", "hi", "--repo-map"])
    assert args.repo_map is True
    assert _parse(monkeypatch, ["-p", "hi"]).repo_map is False


def test_cli_one_shot_injects_repo_map(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "app.py", "class Engine:\n    pass\n\n\ndef main():\n    return Engine()\n")
    monkeypatch.setattr(cli.Config, "from_env", lambda: Config(model="fixture", api_key="test-key"))
    monkeypatch.setattr(sys, "argv", ["corecoder", "-p", "hi", "--repo-map", "--json"])
    created = []

    class FakeLLM:
        model = "fixture"

        def __init__(self, **kwargs):
            self.requests = []
            created.append(self)

        def chat(self, messages, tools=None, on_token=None, on_reasoning=None):
            self.requests.append(messages)
            if on_token:
                on_token("cli answer")
            return LLMResponse(content="cli answer", finish_reason="stop")

    monkeypatch.setattr(cli, "LLM", FakeLLM)
    monkeypatch.setattr(cli, "load_mcp_tools", list)
    monkeypatch.setattr(cli, "load_hooks", lambda: None)

    cli.main()

    assert len(created) == 1
    system = created[0].requests[0][0]["content"]
    assert "# Repository map" in system
    assert "app.py (6 lines): class Engine@1, def main@5" in system
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True and payload["text"] == "cli answer"
