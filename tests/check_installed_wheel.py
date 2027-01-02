"""Run after installing the built wheel, not an editable checkout."""

import base64
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from importlib import metadata
from pathlib import Path, PurePosixPath


def main():
    wheel = Path(sys.argv[1]).resolve()
    checkout = Path(__file__).resolve().parent.parent
    import corecoder

    package = Path(corecoder.__file__).resolve().parent
    assert not package.is_relative_to(checkout / "corecoder"), "checkout shadows the installed wheel"
    assert corecoder.__version__ == metadata.version("corecoder")
    with zipfile.ZipFile(wheel) as archive:
        sources = [name for name in archive.namelist() if name.startswith("corecoder/") and name.endswith(".py")]
        expected = {path.relative_to(checkout).as_posix() for path in (checkout / "corecoder").rglob("*.py")}
        assert set(sources) == expected and len(sources) == len(expected), "wheel source inventory differs"
        for name in sources:
            relative = PurePosixPath(name)
            assert ".." not in relative.parts
            assert (checkout / relative).read_bytes() == archive.read(name), name
            assert (package.parent / relative).read_bytes() == archive.read(name), name
    with tempfile.TemporaryDirectory(prefix="corecoder-wheel-") as work:
        cli = shutil.which("corecoder")
        assert cli, "installed console entry point is missing"
        help_result = subprocess.run([cli, "--help"], cwd=work, capture_output=True, text=True, check=True)
        assert "corecoder" in help_result.stdout.lower()
        assert "--allow-tool" in help_result.stdout
        assert "--json" in help_result.stdout
        assert "--repo-map" in help_result.stdout
        assert "--permissions" in help_result.stdout
        assert "--revoke-tool" in help_result.stdout
        assert "--tag-session" in help_result.stdout
        assert "--untag-session" in help_result.stdout
        assert "--file" in help_result.stdout
        assert "--tool" in help_result.stdout
        assert "--sort" in help_result.stdout
        assert "--limit" in help_result.stdout
        assert "--skill" in help_result.stdout
        assert "--prompt-file" in help_result.stdout
        assert "--max-rounds" in help_result.stdout
        assert "--verify-backup" in help_result.stdout
        env = os.environ.copy()
        for key in ("OPENAI_API_KEY", "DEEPSEEK_API_KEY", "CORECODER_API_KEY", "PYTHONPATH"):
            env.pop(key, None)
        env.update(HOME=work, USERPROFILE=work)
        from corecoder.permissions import Permission as InstalledPermission
        scoped = InstalledPermission(allowed_tools={"write_file"})
        assert scoped.check("write_file", {}) is None
        assert "non-interactive" in scoped.check("bash", {})
        scoped_conflict = subprocess.run(
            [cli, "-p", "go", "--yes", "--allow-tool", "write_file"], cwd=work, env=env,
            capture_output=True, text=True, check=False, timeout=20,
        )
        assert scoped_conflict.returncode == 2 and "--allow-tool cannot be combined with --yes" in scoped_conflict.stderr
        scoped_missing = subprocess.run(
            [cli, "--allow-tool", "write_file"], cwd=work, env=env,
            capture_output=True, text=True, check=False, timeout=20,
        )
        assert scoped_missing.returncode == 2 and "--allow-tool requires --prompt" in scoped_missing.stderr
        skill_without_prompt = subprocess.run(
            [cli, "--skill", "review"], cwd=work, env=env,
            capture_output=True, text=True, check=False, timeout=20,
        )
        assert skill_without_prompt.returncode == 2 and "--skill requires --prompt" in skill_without_prompt.stderr
        skill_missing = subprocess.run(
            [cli, "-p", "hi", "--json", "--skill", "missing"], cwd=work, env=env,
            capture_output=True, text=True, check=False, timeout=20,
        )
        assert skill_missing.returncode == 1 and not skill_missing.stderr
        skill_missing_payload = json.loads(skill_missing.stdout)
        assert skill_missing_payload["ok"] is False
        assert "Skill error: No skill named 'missing'" in skill_missing_payload["error"]
        permissions_store = Path(work) / ".corecoder" / "permissions.json"
        permissions_store.parent.mkdir(parents=True, exist_ok=True)
        permissions_store.write_text(
            json.dumps({"always": ["bash", "write_file"]}), encoding="utf-8"
        )
        listed_permissions = subprocess.run(
            [cli, "--permissions", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        permissions_payload = json.loads(listed_permissions.stdout)
        assert Path(permissions_payload["path"]).resolve() == permissions_store.resolve()
        assert permissions_payload["always"] == ["bash", "write_file"]
        revoked_permission = subprocess.run(
            [cli, "--revoke-tool", "write_file"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert "Revoked saved permission for write_file" in revoked_permission.stdout
        assert json.loads(permissions_store.read_text(encoding="utf-8")) == {"always": ["bash"]}
        missing_permission = subprocess.run(
            [cli, "--revoke-tool", "write_file"], cwd=work, env=env,
            capture_output=True, text=True, check=False, timeout=20,
        )
        assert missing_permission.returncode == 1
        assert "No saved permission for write_file." in missing_permission.stderr
        oneshot_no_key = subprocess.run(
            [cli, "-p", "hi", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=False, timeout=20,
        )
        assert oneshot_no_key.returncode == 1 and not oneshot_no_key.stderr, oneshot_no_key
        missing_key_payload = json.loads(oneshot_no_key.stdout)
        assert missing_key_payload["ok"] is False
        assert missing_key_payload["prompt"] == "hi"
        assert "No API key found" in missing_key_payload["error"]
        assert missing_key_payload["tool_calls"] == [] and missing_key_payload["usage"] is None
        prompt_file = Path(work) / "prompt.txt"
        prompt_file.write_text("Review this diff\n", encoding="utf-8")
        prompt_file_result = subprocess.run(
            [cli, "--prompt-file", str(prompt_file), "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=False, timeout=20,
        )
        assert prompt_file_result.returncode == 1 and not prompt_file_result.stderr
        prompt_file_payload = json.loads(prompt_file_result.stdout)
        assert prompt_file_payload["prompt"] == "Review this diff"
        assert "No API key found" in prompt_file_payload["error"]
        stdin_result = subprocess.run(
            [cli, "--prompt-file", "-", "--json"], cwd=work, env=env, input="From stdin\n",
            capture_output=True, text=True, check=False, timeout=20,
        )
        assert stdin_result.returncode == 1 and not stdin_result.stderr
        assert json.loads(stdin_result.stdout)["prompt"] == "From stdin"
        prompt_file_conflict = subprocess.run(
            [cli, "-p", "go", "--prompt-file", str(prompt_file)], cwd=work, env=env,
            capture_output=True, text=True, check=False, timeout=20,
        )
        assert prompt_file_conflict.returncode == 2
        assert "--prompt-file cannot be combined with --prompt" in prompt_file_conflict.stderr
        oneshot_parse_error = subprocess.run(
            [cli, "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=False, timeout=20,
        )
        assert oneshot_parse_error.returncode == 2
        assert "--json requires --list-sessions" in oneshot_parse_error.stderr
        assert "--prompt" in oneshot_parse_error.stderr
        from corecoder.permissions import Permission

        malformed_store = Path(work) / "malformed-permissions.json"
        malformed_store.write_text('{"always": 123}', encoding="utf-8")
        assert "non-interactive" in Permission(persist_path=malformed_store).check("bash", {})
        malformed_store.write_text('{"always": ["bash", "", 42]}', encoding="utf-8")
        permission = Permission(persist_path=malformed_store)
        assert permission.check("bash", {}) is None
        assert "non-interactive" in permission.check("edit_file", {})
        from corecoder.agent import Agent as InstalledAgent
        from corecoder.cli import _run_once as installed_run_once
        from corecoder.demo import ScriptedLLM
        from corecoder.llm import LLMResponse
        from corecoder.repomap import build_repo_map as installed_repo_map

        map_dir = Path(work) / "mapdemo"
        map_dir.mkdir()
        (map_dir / "demo.py").write_text("class Demo:\n    pass\n\ndef run():\n    return Demo()\n", encoding="utf-8")
        repo_map = installed_repo_map(map_dir)
        repo_map_ok = "demo.py" in repo_map and "class Demo@1" in repo_map and "def run@4" in repo_map
        assert repo_map_ok, repo_map

        oneshot_agent = InstalledAgent(
            llm=ScriptedLLM([LLMResponse(content="hello", finish_reason="stop")], model="scripted-demo")
        )
        oneshot_out = io.StringIO()
        with contextlib.redirect_stdout(oneshot_out):
            installed_run_once(oneshot_agent, "say hi", json_output=True)
        oneshot_payload = json.loads(oneshot_out.getvalue())
        assert oneshot_payload["ok"] is True and oneshot_payload["text"] == "hello"
        assert oneshot_payload["model"] == "scripted-demo"
        assert oneshot_payload["finish_reason"] == "stop" and oneshot_payload["tool_calls"] == []
        assert set(oneshot_payload["usage"]) == {
            "prompt_tokens", "completion_tokens", "total_tokens", "estimated_cost_usd", "models",
        }

        truncated = InstalledAgent(
            llm=ScriptedLLM([LLMResponse(content="part", finish_reason="length")]),
        )
        assert truncated.chat("hi") == "part" and truncated.last_finish_reason == "length"
        sessions = Path(work) / ".corecoder" / "sessions"
        sessions.mkdir(parents=True)
        original = sessions / "wheel-session.json"
        prefix = [
            {"role": "user", "content": "saved before the restart"},
            {"role": "assistant", "content": "first answer"},
        ]
        original.write_text(json.dumps({
            "id": "wheel-session",
            "model": "fixture-model",
            "saved_at": "2026-01-01 12:00:00",
            "messages": [*prefix, {"role": "user", "content": "try another approach"}],
        }), encoding="utf-8")
        before = original.read_bytes()
        (sessions / "corrupt-session.json").write_text('{"model": "m", "messages": null}', encoding="utf-8")
        catalog = subprocess.run([cli, "--list-sessions"], cwd=work, env=env,
                                 capture_output=True, text=True, check=True)
        assert "wheel-session" in catalog.stdout and "saved before the restart" in " ".join(catalog.stdout.split())
        assert "corrupt-session" not in catalog.stdout
        filtered = subprocess.run(
            [cli, "--list-sessions", "BEFORE THE RESTART"], cwd=work, env=env, capture_output=True, text=True, check=True, timeout=20
        )
        assert "wheel-session" in filtered.stdout and not filtered.stderr
        as_json = subprocess.run(
            [cli, "--list-sessions", "BEFORE THE RESTART", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not as_json.stderr
        assert json.loads(as_json.stdout) == [{
            "id": "wheel-session", "model": "fixture-model", "saved_at": "2026-01-01 12:00:00",
            "preview": "saved before the restart",
        }]
        assert original.read_bytes() == before
        project = Path(work) / "project"
        project.mkdir()
        (sessions / "project-session.json").write_text(json.dumps({
            "model": "fixture-model", "cwd": str(project.resolve()), "messages": [],
        }), encoding="utf-8")
        here_args = [cli, "--list-sessions", "--here", "--json"]
        here = subprocess.run(here_args, cwd=project, env=env, capture_output=True, text=True, check=True, timeout=20)
        elsewhere = subprocess.run(here_args, cwd=work, env=env, capture_output=True, text=True, check=True, timeout=20)
        assert not here.stderr and not elsewhere.stderr
        assert json.loads(here.stdout) == [{"id": "project-session", "model": "fixture-model", "saved_at": "?", "preview": ""}]
        assert json.loads(elsewhere.stdout) == []
        renamed = subprocess.run(
            [cli, "--rename-session", "project-session", "--title", "Wheel release"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert "Renamed session: project-session" in renamed.stdout and not renamed.stderr
        titled_catalog = subprocess.run(
            [cli, "--list-sessions", "WHEEL RELEASE", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert json.loads(titled_catalog.stdout) == [{
            "id": "project-session", "title": "Wheel release", "model": "fixture-model",
            "saved_at": json.loads((sessions / "project-session.json").read_text(encoding="utf-8"))["saved_at"],
            "preview": "",
        }]
        titled_inspect = subprocess.run(
            [cli, "--inspect-session", "project-session", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert json.loads(titled_inspect.stdout)["title"] == "Wheel release"
        cleared = subprocess.run(
            [cli, "--rename-session", "project-session", "--title", ""], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert "Removed session title: project-session" in cleared.stdout and not cleared.stderr
        assert "title" not in json.loads((sessions / "project-session.json").read_text(encoding="utf-8"))
        inspected = subprocess.run([cli, "--inspect-session", "wheel-session"], cwd=work, env=env,
                                   capture_output=True, text=True, check=True)
        assert "Session: wheel-session" in inspected.stdout and "Model: fixture-model" in inspected.stdout
        assert "Messages: 3" in inspected.stdout and "Retained turns: 2" in inspected.stdout
        assert prefix[0]["content"] not in inspected.stdout
        inspected_json = subprocess.run(
            [cli, "--inspect-session", original.stem, "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not inspected_json.stderr
        assert json.loads(inspected_json.stdout) == {
            "id": "wheel-session", "model": "fixture-model", "saved_at": "2026-01-01 12:00:00",
            "stored_messages": 3, "retained_turns": 2,
        }
        assert original.read_bytes() == before
        (sessions / "activity-session.json").write_text(json.dumps({
            "model": "fixture-model",
            "messages": [
                {"role": "user", "content": "touch files"},
                {"role": "assistant", "content": None, "tool_calls": [
                    {"id": "r1", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"file_path": "src/app.py"})}},
                    {"id": "w1", "type": "function", "function": {"name": "write_file", "arguments": json.dumps({"file_path": "out.txt"})}},
                    {"id": "b1", "type": "function", "function": {"name": "bash", "arguments": json.dumps({"command": "ls"})}},
                ]},
                {"role": "tool", "tool_call_id": "r1", "content": "file body"},
                {"role": "tool", "tool_call_id": "b1", "content": "listing"},
            ],
        }), encoding="utf-8")
        activity = subprocess.run(
            [cli, "--inspect-session", "activity-session", "--file-activity", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not activity.stderr
        report = json.loads(activity.stdout)
        assert report["file_activity"] == [
            {"file_path": "out.txt", "tool": "write_file", "requests": 1, "recorded_replies": 0},
            {"file_path": "src/app.py", "tool": "read_file", "requests": 1, "recorded_replies": 1},
        ]
        assert "file body" not in activity.stdout
        file_filtered = subprocess.run(
            [cli, "--list-sessions", "--file", "src/app.py", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not file_filtered.stderr
        assert [row["id"] for row in json.loads(file_filtered.stdout)] == ["activity-session"]
        tool_filtered = subprocess.run(
            [cli, "--list-sessions", "--tool", "bash", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not tool_filtered.stderr
        assert [row["id"] for row in json.loads(tool_filtered.stdout)] == ["activity-session"]
        (sessions / "dated-session.json").write_text(json.dumps({
            "model": "fixture-model",
            "saved_at": "2026-02-01 00:00:00",
            "messages": [],
        }), encoding="utf-8")
        date_filtered = subprocess.run(
            [cli, "--list-sessions", "--since", "2026-02-01", "--until", "2026-02-01", "--json"],
            cwd=work, env=env, capture_output=True, text=True, check=True, timeout=20,
        )
        assert not date_filtered.stderr
        assert [row["id"] for row in json.loads(date_filtered.stdout)] == ["dated-session"]
        bad_window = subprocess.run(
            [cli, "--list-sessions", "--since", "2026-2-1"],
            cwd=work, env=env, capture_output=True, text=True, check=False, timeout=20,
        )
        assert bad_window.returncode == 2 and "since must be YYYY-MM-DD" in bad_window.stderr
        older = sessions / "older-session.json"
        older.write_text(json.dumps({
            "model": "fixture-model",
            "saved_at": "2026-01-15 00:00:00",
            "messages": [],
        }), encoding="utf-8")
        sorted_saved = subprocess.run(
            [cli, "--list-sessions", "--sort", "saved", "--limit", "2", "--since", "2025-12-01",
             "--until", "2026-02-28", "--json"],
            cwd=work, env=env, capture_output=True, text=True, check=True, timeout=20,
        )
        assert not sorted_saved.stderr
        assert [row["id"] for row in json.loads(sorted_saved.stdout)] == ["dated-session", "older-session"]
        sorted_oldest = subprocess.run(
            [cli, "--list-sessions", "--sort", "oldest", "--limit", "0", "--json"],
            cwd=work, env=env, capture_output=True, text=True, check=True, timeout=20,
        )
        assert not sorted_oldest.stderr
        assert [row["id"] for row in json.loads(sorted_oldest.stdout)] == [
            "wheel-session", "older-session", "dated-session", "project-session", "activity-session",
        ]
        bad_limit = subprocess.run(
            [cli, "--list-sessions", "--limit", "-1"], cwd=work, env=env,
            capture_output=True, text=True, check=False, timeout=20,
        )
        assert bad_limit.returncode == 2 and "--limit must be zero or positive" in bad_limit.stderr
        prune_dated = subprocess.run(
            [cli, "--prune-sessions", "0", "--since", "2026-02-01", "--until", "2026-02-01", "--dry-run", "--json"],
            cwd=work, env=env, capture_output=True, text=True, check=True, timeout=20,
        )
        assert not prune_dated.stderr
        prune_payload = json.loads(prune_dated.stdout)
        assert prune_payload["matched"] == 1
        assert prune_payload["would_remove"] == ["dated-session"]
        assert prune_payload["removed"] == []
        assert (sessions / "dated-session.json").exists() and older.exists()
        older.unlink()
        (sessions / "dated-session.json").unlink()
        tool_activity = subprocess.run(
            [cli, "--inspect-session", "activity-session", "--tool-activity", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not tool_activity.stderr
        report = json.loads(tool_activity.stdout)
        assert report["tool_activity"] == [
            {"tool": "bash", "requests": 1, "recorded_replies": 1},
            {"tool": "read_file", "requests": 1, "recorded_replies": 1},
            {"tool": "write_file", "requests": 1, "recorded_replies": 0},
        ]
        assert "listing" not in tool_activity.stdout and "file body" not in tool_activity.stdout
        (sessions / "failure-session.json").write_text(json.dumps({"model": "fixture-model", "messages": [
            {"role": "assistant", "tool_calls": [
                {"id": "b1", "type": "function", "function": {"name": "bash", "arguments": json.dumps({"command": "false"})}},
                {"id": "r1", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"file_path": "missing"})}},
                {"id": "b2", "type": "function", "function": {"name": "bash", "arguments": json.dumps({"command": "echo error"})}},
            ]},
            {"role": "tool", "tool_call_id": "b1", "content": "[exit code: 1]"},
            {"role": "tool", "tool_call_id": "r1", "content": "Error: missing not found"},
            {"role": "tool", "tool_call_id": "b2", "content": "error"},
        ]}), encoding="utf-8")
        failures = subprocess.run(
            [cli, "--inspect-session", "failure-session", "--tool-failures", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not failures.stderr
        assert json.loads(failures.stdout)["tool_failures"] == [
            {"tool": "bash", "failed_replies": 1, "exit_codes": [1]},
            {"tool": "read_file", "failed_replies": 1, "exit_codes": []},
        ]
        assert "[exit code: 1]" not in failures.stdout
        usage_fixture = sessions / "usage-session.json"
        usage_fixture.write_text(json.dumps({
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "usage check"}],
            "usage": {
                "prompt_tokens": 1000,
                "completion_tokens": 500,
                "models": {"gpt-4o-mini": {"prompt_tokens": 1000, "completion_tokens": 500}},
            },
        }), encoding="utf-8")
        usage_before = usage_fixture.read_bytes()
        usage_json = subprocess.run(
            [cli, "--inspect-session", "usage-session", "--usage", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not usage_json.stderr
        usage_report = json.loads(usage_json.stdout)["usage"]
        assert usage_report["prompt_tokens"] == 1000
        assert usage_report["completion_tokens"] == 500
        assert usage_report["total_tokens"] == 1500
        assert abs(usage_report["estimated_cost_usd"] - 0.00045) < 1e-12
        assert usage_report["models"] == {
            "gpt-4o-mini": {"prompt_tokens": 1000, "completion_tokens": 500},
        }
        usage_text = subprocess.run(
            [cli, "--inspect-session", "usage-session", "--usage"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert "Usage: 1000 prompt + 500 completion = 1500 total" in usage_text.stdout
        assert "gpt-4o-mini: 1000 prompt + 500 completion" in usage_text.stdout
        assert usage_fixture.read_bytes() == usage_before
        legacy_usage = subprocess.run(
            [cli, "--inspect-session", "wheel-session", "--usage", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert json.loads(legacy_usage.stdout)["usage"] is None
        aggregate_json = subprocess.run(
            [cli, "--usage-report", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not aggregate_json.stderr
        aggregate = json.loads(aggregate_json.stdout)
        assert aggregate["sessions_without_usage"] == 4
        assert [row["id"] for row in aggregate["sessions"]] == ["usage-session"]
        assert aggregate["sessions"][0]["total_tokens"] == 1500
        assert abs(aggregate["sessions"][0]["estimated_cost_usd"] - 0.00045) < 1e-12
        assert aggregate["totals"]["sessions"] == 1
        assert aggregate["totals"]["prompt_tokens"] == 1000 and aggregate["totals"]["completion_tokens"] == 500
        assert abs(aggregate["totals"]["estimated_cost_usd"] - 0.00045) < 1e-12
        assert aggregate["totals"]["models"] == {
            "gpt-4o-mini": {"prompt_tokens": 1000, "completion_tokens": 500},
        }
        aggregate_text = subprocess.run(
            [cli, "--usage-report"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not aggregate_text.stderr
        assert "Usage report: 1 session with recorded usage (4 without recorded usage)" in aggregate_text.stdout
        assert "usage-session (gpt-4o-mini, ?): 1000 prompt + 500 completion = 1500 total, ~$" in aggregate_text.stdout
        assert "Total: 1000 prompt + 500 completion = 1500 total" in aggregate_text.stdout
        assert "Estimated cost: ~$" in aggregate_text.stdout
        assert "gpt-4o-mini: 1000 prompt + 500 completion" in aggregate_text.stdout
        assert "usage check" not in aggregate_text.stdout and "usage check" not in aggregate_json.stdout
        assert usage_fixture.read_bytes() == usage_before
        window_fixture = sessions / "window-session.json"
        window_fixture.write_text(json.dumps({
            "model": "gpt-4o-mini",
            "saved_at": "2026-02-15 12:00:00",
            "messages": [{"role": "user", "content": "window check"}],
            "usage": {
                "prompt_tokens": 40,
                "completion_tokens": 20,
                "models": {"gpt-4o-mini": {"prompt_tokens": 40, "completion_tokens": 20}},
            },
        }), encoding="utf-8")
        window_report = subprocess.run(
            [cli, "--usage-report", "--since", "2026-02-01", "--until", "2026-02-28", "--json"],
            cwd=work, env=env, capture_output=True, text=True, check=True, timeout=20,
        )
        windowed = json.loads(window_report.stdout)
        assert [row["id"] for row in windowed["sessions"]] == ["window-session"]
        assert windowed["since"] == "2026-02-01" and windowed["until"] == "2026-02-28"
        assert windowed["totals"]["total_tokens"] == 60
        daily_report = subprocess.run(
            [cli, "--usage-report", "--daily", "--since", "2026-02-01", "--until", "2026-02-28", "--json"],
            cwd=work, env=env, capture_output=True, text=True, check=True, timeout=20,
        )
        assert not daily_report.stderr
        daily = json.loads(daily_report.stdout)
        assert daily["days"] == [{
            "date": "2026-02-15", "sessions": 1, "prompt_tokens": 40,
            "completion_tokens": 20, "total_tokens": 60,
            "estimated_cost_usd": daily["days"][0]["estimated_cost_usd"],
            "models": {"gpt-4o-mini": {"prompt_tokens": 40, "completion_tokens": 20}},
        }]
        assert abs(daily["days"][0]["estimated_cost_usd"] - 0.000018) < 1e-12
        assert "window check" not in daily_report.stdout
        project_fixture = sessions / "project-session.json"
        project_fixture.write_text(json.dumps({
            "model": "gpt-4o-mini",
            "saved_at": "2026-02-16 09:00:00",
            "cwd": str(work),
            "tags": ["Work"],
            "messages": [{"role": "user", "content": "project check"}],
            "usage": {
                "prompt_tokens": 40,
                "completion_tokens": 20,
                "models": {"gpt-4o-mini": {"prompt_tokens": 40, "completion_tokens": 20}},
            },
        }), encoding="utf-8")
        by_project = subprocess.run(
            [cli, "--usage-report", "--by-project", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not by_project.stderr
        project_rows = json.loads(by_project.stdout)["projects"]
        assert project_rows == [{
            "path": str(work), "sessions": 1, "prompt_tokens": 40,
            "completion_tokens": 20, "total_tokens": 60,
            "estimated_cost_usd": project_rows[0]["estimated_cost_usd"],
            "models": {"gpt-4o-mini": {"prompt_tokens": 40, "completion_tokens": 20}},
        }]
        assert "project check" not in by_project.stdout
        by_model = subprocess.run(
            [cli, "--usage-report", "--by-model", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not by_model.stderr
        model_rows = json.loads(by_model.stdout)["models"]
        assert model_rows == [{
            "model": "gpt-4o-mini", "sessions": 3, "prompt_tokens": 1080,
            "completion_tokens": 540, "total_tokens": 1620,
            "estimated_cost_usd": model_rows[0]["estimated_cost_usd"],
        }]
        assert abs(model_rows[0]["estimated_cost_usd"] - 0.000486) < 1e-12
        assert "project check" not in by_model.stdout
        by_model_text = subprocess.run(
            [cli, "--usage-report", "--by-model"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert "Model usage:" in by_model_text.stdout
        assert "gpt-4o-mini: 3 sessions, 1080 prompt + 540 completion = 1620 total, ~$" in by_model_text.stdout
        assert "project check" not in by_model_text.stdout
        by_tag = subprocess.run(
            [cli, "--usage-report", "--by-tag", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not by_tag.stderr
        tag_rows = json.loads(by_tag.stdout)["tags"]
        assert [row["tag"] for row in tag_rows] == ["Work", None]
        assert tag_rows[0]["sessions"] == 1 and tag_rows[0]["total_tokens"] == 60
        assert tag_rows[1]["sessions"] == 2 and tag_rows[1]["total_tokens"] == 1560
        assert "project check" not in by_tag.stdout
        by_tag_text = subprocess.run(
            [cli, "--usage-report", "--by-tag"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert "Tag usage (untagged sessions last; a session with multiple tags counts once per tag):" in by_tag_text.stdout
        assert "  Work: 1 session, 40 prompt + 20 completion = 60 total, ~$" in by_tag_text.stdout
        assert "  (untagged): 2 sessions, 1040 prompt + 520 completion = 1560 total, ~$" in by_tag_text.stdout
        tag_filtered = subprocess.run(
            [cli, "--usage-report", "--tag", "work", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not tag_filtered.stderr
        tag_filtered_payload = json.loads(tag_filtered.stdout)
        assert [row["id"] for row in tag_filtered_payload["sessions"]] == ["project-session"]
        assert tag_filtered_payload["totals"]["total_tokens"] == 60
        bad_by_tag = subprocess.run(
            [cli, "--by-tag"], cwd=work, env=env,
            capture_output=True, text=True, check=False, timeout=20,
        )
        assert bad_by_tag.returncode == 2 and "--by-tag requires --usage-report" in bad_by_tag.stderr
        bad_by_model = subprocess.run(
            [cli, "--by-model"], cwd=work, env=env,
            capture_output=True, text=True, check=False, timeout=20,
        )
        assert bad_by_model.returncode == 2 and "--by-model requires --usage-report" in bad_by_model.stderr
        pricing_file = Path(work) / ".corecoder" / "pricing.json"
        assert not pricing_file.exists()
        pricing_file.write_text('{"gpt-4o-mini": "not-a-pair"}', encoding="utf-8")
        malformed_override = subprocess.run(
            [cli, "--usage-report", "--by-model", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert abs(json.loads(malformed_override.stdout)["models"][0]["estimated_cost_usd"] - 0.000486) < 1e-12
        assert pricing_file.read_text(encoding="utf-8") == '{"gpt-4o-mini": "not-a-pair"}'
        pricing_file.unlink()
        pricing_conflict = subprocess.run(
            [cli, "--pricing", "--doctor"], cwd=work, env=env,
            capture_output=True, text=True, check=False, timeout=20,
        )
        assert pricing_conflict.returncode == 2 and "not allowed with argument" in pricing_conflict.stderr
        set_price_conflict = subprocess.run(
            [cli, "--set-price", "wheel-custom", "0.5", "2", "--remove-price", "wheel-custom"],
            cwd=work, env=env, capture_output=True, text=True, check=False, timeout=20,
        )
        assert set_price_conflict.returncode == 2 and "not allowed with argument" in set_price_conflict.stderr
        assert not pricing_file.exists()
        set_price = subprocess.run(
            [cli, "--set-price", "wheel-custom", "0.5", "2"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert "Saved pricing override for wheel-custom: input $0.5, output $2" in set_price.stdout
        pricing_report = subprocess.run(
            [cli, "--pricing", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not pricing_report.stderr
        pricing_payload = json.loads(pricing_report.stdout)
        assert pricing_payload["path"] == str(pricing_file)
        pricing_rows = {row["model"]: row for row in pricing_payload["models"]}
        assert pricing_rows["wheel-custom"] == {
            "model": "wheel-custom", "input": 0.5, "output": 2.0, "source": "override",
        }
        assert pricing_rows["gpt-4o-mini"]["source"] == "builtin"
        remove_price = subprocess.run(
            [cli, "--remove-price", "wheel-custom"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert "Removed pricing override for wheel-custom" in remove_price.stdout
        assert json.loads(pricing_file.read_text(encoding="utf-8")) == {}
        provider_file = Path(work) / ".corecoder" / "config.json"
        provider_env = env.copy()
        for key in ("CORECODER_MODEL", "CORECODER_BASE_URL", "OPENAI_BASE_URL", "CORECODER_PROVIDER"):
            provider_env.pop(key, None)
        provider_env["OPENAI_API_KEY"] = "wheel-provider-secret"
        save_provider = subprocess.run(
            [cli, "--save-provider", "--model", "wheel-saved-model", "--base-url", "https://saved.example/v1", "--provider", "openai"],
            cwd=work, env=provider_env, capture_output=True, text=True, check=True, timeout=20,
        )
        assert "Saved provider defaults" in save_provider.stdout and not save_provider.stderr
        provider_bytes = provider_file.read_bytes()
        assert b"wheel-provider-secret" not in provider_bytes and b"api_key" not in provider_bytes
        assert json.loads(provider_bytes) == {
            "model": "wheel-saved-model", "base_url": "https://saved.example/v1", "provider": "openai",
        }
        saved_doctor = subprocess.run(
            [cli, "--doctor", "--json"], cwd=work, env=provider_env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        saved_config = json.loads(saved_doctor.stdout)["config"]
        assert saved_config["model"] == "wheel-saved-model"
        assert saved_config["base_url"] == "https://saved.example/v1"
        assert saved_config["provider"] == "openai"
        provider_env["CORECODER_MODEL"] = "environment-model"
        override_doctor = subprocess.run(
            [cli, "--doctor", "--json"], cwd=work, env=provider_env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert json.loads(override_doctor.stdout)["config"]["model"] == "environment-model"
        assert provider_file.read_bytes() == provider_bytes
        clear_provider = subprocess.run(
            [cli, "--clear-provider"], cwd=work, env=provider_env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert "Removed saved provider defaults" in clear_provider.stdout and not provider_file.exists()
        pinned_fixture = sessions / "pinned-session.json"
        pinned_fixture.write_text(json.dumps({"model": "fixture-model", "messages": []}), encoding="utf-8")
        pin = subprocess.run([cli, "--pin-session", "pinned-session"], cwd=work, env=env,
                             capture_output=True, text=True, check=True, timeout=20)
        assert pin.stdout.strip() == "Pinned session: pinned-session" and not pin.stderr
        pinned_catalog = subprocess.run(
            [cli, "--list-sessions", "--pinned", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert json.loads(pinned_catalog.stdout) == [
            {
                "id": "pinned-session", "model": "fixture-model",
                "saved_at": json.loads(pinned_fixture.read_text(encoding="utf-8"))["saved_at"],
                "preview": "",
            },
        ]
        unpin = subprocess.run([cli, "--unpin-session", "pinned-session"], cwd=work, env=env,
                               capture_output=True, text=True, check=True, timeout=20)
        assert unpin.stdout.strip() == "Unpinned session: pinned-session" and not unpin.stderr
        empty_pins = subprocess.run(
            [cli, "--list-sessions", "--pinned", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert json.loads(empty_pins.stdout) == []
        assert "pinned_at" not in json.loads(pinned_fixture.read_text(encoding="utf-8"))
        tagged = subprocess.run(
            [cli, "--tag-session", "pinned-session", "Release"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert tagged.stdout.strip() == "Tagged session: pinned-session\nTags: Release" and not tagged.stderr
        tagged_catalog = subprocess.run(
            [cli, "--list-sessions", "--tag", "release", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert json.loads(tagged_catalog.stdout)[0]["tags"] == ["Release"]
        untagged = subprocess.run(
            [cli, "--untag-session", "pinned-session", "release"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert untagged.stdout.strip() == "Untagged session: pinned-session\nTags: (none)" and not untagged.stderr
        assert "tags" not in json.loads(pinned_fixture.read_text(encoding="utf-8"))
        forked = subprocess.run([cli, "--fork-session", "wheel-session", "--before-turn", "2"], cwd=work, env=env,
                                 capture_output=True, text=True, check=True, timeout=20)
        assert forked.stdout.startswith("Forked session: ") and not forked.stderr
        fork_id = forked.stdout.strip().removeprefix("Forked session: ")
        assert fork_id != original.stem and original.read_bytes() == before
        child = json.loads((sessions / f"{fork_id}.json").read_text(encoding="utf-8"))
        assert child["id"] == fork_id and child["model"] == "fixture-model" and child["messages"] == prefix
        fork_inspected = subprocess.run([cli, "--inspect-session", fork_id], cwd=work, env=env,
                                        capture_output=True, text=True, check=True, timeout=20)
        assert "Messages: 2" in fork_inspected.stdout and "Retained turns: 1" in fork_inspected.stdout
        assert prefix[0]["content"] not in fork_inspected.stdout
        archives = {path.name: path.read_bytes() for path in sessions.iterdir()}
        compared = subprocess.run([cli, "--compare-sessions", original.stem, fork_id], cwd=work, env=env,
                                  capture_output=True, text=True, check=True, timeout=20)
        assert "Shared stored messages: 2" in compared.stdout
        assert "Remaining messages: 1 left, 0 right" in compared.stdout
        assert prefix[0]["content"] not in compared.stdout and not compared.stderr
        assert {path.name: path.read_bytes() for path in sessions.iterdir()} == archives
        transcript = sessions / "dialogue.json"
        transcript.write_text(json.dumps({"model": "fixture-model", "messages": [
            {"role": "user", "content": "请继续"},
            {"role": "assistant", "content": "Visible answer", "reasoning_content": "private reasoning",
             "tool_calls": [{"id": "fixture", "function": {"name": "synthetic", "arguments": "{}"}}]},
            {"role": "tool", "content": "private tool output"},
            {"role": "user", "content": [{"type": "text", "text": "private structured body"}]},
        ]}, ensure_ascii=False), encoding="utf-8")
        original_transcript = transcript.read_bytes()
        exported = subprocess.run(
            [cli, "--export-session", transcript.stem], cwd=work, env=env | {"PYTHONIOENCODING": "ascii"},
            capture_output=True, check=True, timeout=20,
        )
        expected_transcript = "# Session dialogue\n\n## User\n\n请继续\n\n## Assistant\n\nVisible answer\n"
        assert exported.stdout == expected_transcript.encode("utf-8")
        assert not exported.stderr and transcript.read_bytes() == original_transcript
        exported_json = subprocess.run(
            [cli, "--export-session", transcript.stem, "--format", "json"],
            cwd=work, env=env, capture_output=True, encoding="utf-8", check=True, timeout=20,
        )
        exported_payload = json.loads(exported_json.stdout)
        assert exported_payload["session_id"] == "dialogue"
        assert exported_payload["model"] == "fixture-model"
        assert exported_payload["messages"] == [
            {"role": "user", "content": "请继续"},
            {"role": "assistant", "content": "Visible answer"},
        ]
        assert not exported_json.stderr and transcript.read_bytes() == original_transcript
        content_search = subprocess.run(
            [cli, "--list-sessions", "visible ANSWER", "--search-content", "--json"],
            cwd=work, env=env, capture_output=True, encoding="utf-8", check=True, timeout=20,
        )
        assert json.loads(content_search.stdout) == [
            {"id": "dialogue", "model": "fixture-model", "saved_at": "?", "preview": "请继续"},
        ]
        assert not content_search.stderr and transcript.read_bytes() == original_transcript
        context = subprocess.run(
            [cli, "--inspect-session", transcript.stem, "--context", "--json"],
            cwd=work, env=env, capture_output=True, encoding="utf-8", check=True, timeout=20,
        )
        usage = json.loads(context.stdout)["context"]
        assert usage["unestimated_content_messages"] == 1
        assert usage["by_component"]["tool_calls"] > 0 and usage["by_component"]["tool_results"] > 0
        assert usage["estimated_tokens"] == sum(usage["by_component"].values())
        assert "private" not in context.stdout and not context.stderr
        assert transcript.read_bytes() == original_transcript
        backup = Path(work) / "backup"
        exported_all = subprocess.run(
            [cli, "--export-all-sessions", str(backup)], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        index = json.loads((backup / "index.json").read_text(encoding="utf-8"))
        assert {row["id"] for row in index} == {
            "wheel-session", "project-session", "dialogue", "pinned-session", "activity-session", "failure-session",
            "usage-session", "window-session", fork_id,
        }
        assert all((backup / row["file"]).is_file() for row in index)
        assert "Visible answer" in (backup / "dialogue.md").read_text(encoding="utf-8")
        assert "private" not in (backup / "dialogue.md").read_text(encoding="utf-8")
        assert "Exported 9 sessions" in exported_all.stdout and not exported_all.stderr
        assert original.read_bytes() == before and transcript.read_bytes() == original_transcript
        raw_backup = Path(work) / "raw-backup"
        backed_up = subprocess.run(
            [cli, "--backup-sessions", str(raw_backup)], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        raw_index = json.loads((raw_backup / "index.json").read_text(encoding="utf-8"))
        assert {row["id"] for row in raw_index} == {
            "wheel-session", "project-session", "dialogue", "pinned-session", "activity-session", "failure-session",
            "usage-session", "window-session", fork_id,
        }
        assert (raw_backup / "dialogue.json").read_bytes() == transcript.read_bytes()
        assert (raw_backup / "wheel-session.json").read_bytes() == before
        assert not (raw_backup / "corrupt-session.json").exists()
        assert "Backed up 9 sessions" in backed_up.stdout and not backed_up.stderr
        verified = subprocess.run(
            [cli, "--verify-backup", str(raw_backup), "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        verify_payload = json.loads(verified.stdout)
        assert verify_payload == {
            "backup": str(raw_backup.resolve()), "valid": True,
            "sessions": 9, "bytes": sum(row["bytes"] for row in raw_index),
        } and not verified.stderr
        restore_home = Path(work) / "restore-home"
        restore_home.mkdir()
        restore_env = env | {"HOME": str(restore_home), "USERPROFILE": str(restore_home)}
        restored = subprocess.run(
            [cli, "--restore-sessions", str(raw_backup)], cwd=work, env=restore_env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        restored_sessions = restore_home / ".corecoder" / "sessions"
        assert "Restored 9 sessions (0 existing skipped)" in restored.stdout and not restored.stderr
        assert (restored_sessions / "dialogue.json").read_bytes() == transcript.read_bytes()
        assert (restored_sessions / "wheel-session.json").read_bytes() == before
        assert not (restored_sessions / "corrupt-session.json").exists()
        restored_list = subprocess.run(
            [cli, "--list-sessions", "--json"], cwd=work, env=restore_env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert {row["id"] for row in json.loads(restored_list.stdout)} == {
            "wheel-session", "project-session", "dialogue", "pinned-session", "activity-session", "failure-session",
            "usage-session", "window-session", fork_id,
        }
        restored_again = subprocess.run(
            [cli, "--restore-sessions", str(raw_backup)], cwd=work, env=restore_env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert "Restored 0 sessions (9 existing skipped)" in restored_again.stdout and not restored_again.stderr
        assert original.read_bytes() == before and transcript.read_bytes() == original_transcript
        deleted = subprocess.run(
            [cli, "--delete-session", "window-session"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert deleted.stdout.strip() == "Deleted session: window-session" and not deleted.stderr
        assert not (sessions / "window-session.json").exists()
        assert (sessions / "wheel-session.json").exists()
        after_delete = subprocess.run(
            [cli, "--list-sessions", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert all(row["id"] != "window-session" for row in json.loads(after_delete.stdout))
        missing_delete = subprocess.run(
            [cli, "--delete-session", "window-session"], cwd=work, env=env,
            capture_output=True, text=True, check=False, timeout=20,
        )
        assert missing_delete.returncode == 1 and "not found" in missing_delete.stderr.lower()
        checkpoint_edited = Path(work) / "checkpoint-edited.txt"
        checkpoint_created = Path(work) / "checkpoint-created.txt"
        checkpoint_edited.write_bytes(b"after\n")
        checkpoint_created.write_bytes(b"created\n")
        checkpoint_store = Path(work) / ".corecoder" / "checkpoints.json"
        checkpoint_store.write_text(json.dumps([
            {
                "path": str(checkpoint_edited),
                "prior": base64.b64encode(b"before\n").decode("ascii"),
                "after": base64.b64encode(b"after\n").decode("ascii"),
            },
            {
                "path": str(checkpoint_created),
                "prior": None,
                "after": base64.b64encode(b"created\n").decode("ascii"),
            },
        ]), encoding="utf-8")
        checkpoint_before = checkpoint_store.read_bytes()
        checkpoints_json = subprocess.run(
            [cli, "--list-checkpoints", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not checkpoints_json.stderr
        assert json.loads(checkpoints_json.stdout) == [
            {"index": 1, "path": str(checkpoint_created), "action": "remove", "state": "ready"},
            {"index": 2, "path": str(checkpoint_edited), "action": "restore", "state": "ready"},
        ]
        assert "created\n" not in checkpoints_json.stdout and "after\n" not in checkpoints_json.stdout
        assert checkpoint_store.read_bytes() == checkpoint_before
        checkpoints_text = subprocess.run(
            [cli, "--list-checkpoints"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert "Pending checkpoints (2, newest first):" in checkpoints_text.stdout and not checkpoints_text.stderr
        checkpoints_undone = subprocess.run(
            [cli, "--undo-checkpoints", "2"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert "Restored" in checkpoints_undone.stdout and "Removed" in checkpoints_undone.stdout
        assert not checkpoints_undone.stderr
        assert checkpoint_edited.read_bytes() == b"before\n"
        assert not checkpoint_created.exists()
        assert json.loads(checkpoint_store.read_text(encoding="utf-8")) == []
        checkpoints_empty = subprocess.run(
            [cli, "--undo-checkpoints", "1"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert "Nothing to undo." in checkpoints_empty.stdout and not checkpoints_empty.stderr
        checkpoint_store.write_bytes(checkpoint_before)
        checkpoint_edited.write_bytes(b"after\n")
        checkpoint_created.write_bytes(b"created\n")
        checkpoints_discarded = subprocess.run(
            [cli, "--discard-checkpoints", "1"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert "Discarded 1 checkpoint; 1 pending" in checkpoints_discarded.stdout
        assert not checkpoints_discarded.stderr
        assert checkpoint_edited.read_bytes() == b"after\n"
        assert checkpoint_created.read_bytes() == b"created\n"
        assert [row["path"] for row in json.loads(checkpoint_store.read_text(encoding="utf-8"))] == [
            str(checkpoint_edited)
        ]
        checkpoints_discarded_rest = subprocess.run(
            [cli, "--discard-checkpoints", "1"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert "Discarded 1 checkpoint; 0 pending" in checkpoints_discarded_rest.stdout
        assert not checkpoints_discarded_rest.stderr
        checkpoints_discarded_empty = subprocess.run(
            [cli, "--discard-checkpoints", "1"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert "Nothing to discard." in checkpoints_discarded_empty.stdout
        assert not checkpoints_discarded_empty.stderr
        doctor_json = subprocess.run(
            [cli, "--doctor", "--json"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not doctor_json.stderr
        doctor_report = json.loads(doctor_json.stdout)
        assert doctor_report["ok"] is True
        assert doctor_report["config"]["api_key"] is False
        assert doctor_report["config"]["dotenv"] is None
        assert doctor_report["hooks"]["status"] == "absent"
        assert doctor_report["mcp"]["status"] == "absent"
        assert doctor_report["sessions"]["status"] == "ok" and doctor_report["sessions"]["count"] > 0
        assert doctor_report["checkpoints"]["pending"] == 0
        doctor_text = subprocess.run(
            [cli, "--doctor"], cwd=work, env=env,
            capture_output=True, text=True, check=True, timeout=20,
        )
        assert not doctor_text.stderr
        assert "CoreCoder" in doctor_text.stdout
        assert "API key: missing" in doctor_text.stdout and "Status: ok with 1 warning(s)" in doctor_text.stdout
        version = subprocess.run([cli, "--version"], cwd=work, env=env, capture_output=True, text=True, check=True)
        assert version.stdout.strip() == f"corecoder {corecoder.__version__}"
        invalid = subprocess.run([cli, "--resume", "corrupt-session"], cwd=work, env=env,
                                 capture_output=True, text=True, check=False)
        assert invalid.returncode == 1 and "invalid session file" in invalid.stderr.lower(), invalid
        continue_home = Path(work) / "continue-home"
        continue_home.mkdir()
        no_session = subprocess.run(
            [cli, "--continue"], cwd=work, env=env | {"HOME": str(continue_home), "USERPROFILE": str(continue_home)},
            capture_output=True, text=True, check=False, timeout=20,
        )
        assert no_session.returncode == 1 and not no_session.stdout
        assert "No saved sessions found." in no_session.stderr
        paged_server = Path(work) / "paged_mcp.py"
        paged_server.write_text(
            "import json, sys\n"
            "for line in sys.stdin:\n"
            "    msg = json.loads(line)\n"
            "    if 'id' not in msg:\n"
            "        continue\n"
            "    if msg['method'] == 'initialize':\n"
            "        result = {'protocolVersion': '2025-06-18', 'capabilities': {'tools': {}}}\n"
            "    elif msg['method'] == 'tools/list':\n"
            "        cursor = (msg.get('params') or {}).get('cursor')\n"
            "        if cursor is None:\n"
            "            result = {'tools': [{'name': 'first'}], 'nextCursor': 'page-2'}\n"
            "        else:\n"
            "            result = {'tools': [{'name': 'second'}]}\n"
            "    else:\n"
            "        result = {}\n"
            "    print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': result}), flush=True)\n",
            encoding="utf-8",
        )
        paged_config = Path(work) / "mcp.json"
        paged_config.write_text(json.dumps({"mcpServers": {"paged": {
            "command": sys.executable, "args": [str(paged_server)],
        }}}), encoding="utf-8")
        from corecoder import mcp as installed_mcp

        loaded_tools = installed_mcp.load_mcp_tools(paged_config)
        assert [tool.name for tool in loaded_tools] == ["mcp__paged__first", "mcp__paged__second"]
        for client in installed_mcp._live_clients:
            client.close()
        installed_mcp._live_clients.clear()
        # The package is already imported from site-packages; this path is only for test fixtures.
        sys.path.insert(0, str(checkout))
        import pytest

        result = int(
            pytest.main(
                [
                    "-q",
                    "--import-mode=importlib",
                    str(checkout / "tests/test_mcp_resources.py"),
                    str(checkout / "tests/test_session_lifecycle.py"),
                    str(checkout / "tests/test_session_continue_cli.py"),
                    str(checkout / "tests/test_session_list_sort_limit.py"),
                    str(checkout / "tests/test_session_prune.py"),
                    str(checkout / "tests/test_checkpoint_discard.py"),
                    str(checkout / "tests/test_budget.py"),
                    str(checkout / "tests/test_run_limits.py"),
                    str(checkout / "tests/test_multi_agent.py"),
                    str(checkout / "tests/test_instructions.py"),
                    str(checkout / "tests/test_skills.py"),
                    str(checkout / "tests/test_repl.py") + "::test_skills_lists_workspace_skills_without_touching_the_model",
                    str(checkout / "tests/test_repl.py") + "::test_skill_preview_prints_the_markdown_and_keeps_the_session_untouched",
                    str(checkout / "tests/test_repl.py") + "::test_skill_with_a_task_runs_through_the_ordinary_chat_entry",
                    str(checkout / "tests/test_repl.py") + "::test_checkpoints_lists_pending_without_touching_the_model",
                    str(checkout / "tests/test_repl.py") + "::test_undo_accepts_count_and_stops_at_conflict",
                    str(checkout / "tests/test_repl.py") + "::test_repl_renames_and_tags_the_saved_session",
                    str(checkout / "tests/test_repl.py") + "::test_repl_sessions_filters_by_content_tag_and_here",
                    str(checkout / "tests/test_checkpoints.py") + "::test_pending_entries_report_newest_first_action_and_state",
                    str(checkout / "tests/test_session.py") + "::test_failed_save_preserves_the_last_complete_session",
                    str(checkout / "tests/test_session.py") + "::test_successful_save_replaces_the_complete_session",
                    "--basetemp=" + str(Path(work) / "pytest"),
                    "-o",
                    "cache_dir=" + str(Path(work) / "cache"),
                ]
            )
        )
        loaded = {name: Path(module.__file__).resolve() for name, module in list(sys.modules.items())
                  if (name == "corecoder" or name.startswith("corecoder.")) and getattr(module, "__file__", None)}
        assert all(path.is_relative_to(package) for path in loaded.values()), loaded
    print(json.dumps({"version": corecoder.__version__, "wheelSha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
                      "packageRoot": str(package), "matchingPythonFiles": len(sources),
                      "consoleExit": help_result.returncode, "scopedConflictExit": scoped_conflict.returncode,
                      "scopedMissingExit": scoped_missing.returncode,
                      "skillWithoutPromptExit": skill_without_prompt.returncode,
                      "skillMissingExit": skill_missing.returncode,
                      "oneshotJsonNoKeyExit": oneshot_no_key.returncode,
                      "oneshotJsonParseErrorExit": oneshot_parse_error.returncode,
                      "oneshotJsonOk": oneshot_payload["ok"],
                      "repoMapOk": repo_map_ok,
                      "sessionCatalogExit": catalog.returncode,
                      "sessionFilterExit": filtered.returncode, "sessionHereExit": here.returncode,
                      "sessionSortExit": sorted_saved.returncode, "sessionLimitExit": sorted_oldest.returncode,
                      "sessionInspectExit": inspected.returncode, "sessionInspectJsonExit": inspected_json.returncode,
                      "sessionRenameExit": renamed.returncode, "sessionTitleCatalogExit": titled_catalog.returncode,
                      "sessionTitleInspectExit": titled_inspect.returncode, "sessionTitleClearExit": cleared.returncode,
                      "sessionPinExit": pin.returncode, "sessionPinnedCatalogExit": pinned_catalog.returncode,
                      "sessionUnpinExit": unpin.returncode, "sessionEmptyPinsExit": empty_pins.returncode,
                      "invalidSessionExit": invalid.returncode,
                      "sessionContinueEmptyExit": no_session.returncode,
                      "sessionForkExit": forked.returncode, "forkInspectExit": fork_inspected.returncode,
                      "sessionCompareExit": compared.returncode, "sessionExportExit": exported.returncode,
                      "sessionExportJsonExit": exported_json.returncode,
                      "sessionDeleteExit": deleted.returncode, "sessionMissingDeleteExit": missing_delete.returncode,
                      "checkpointListJsonExit": checkpoints_json.returncode,
                      "checkpointListTextExit": checkpoints_text.returncode,
                      "checkpointUndoExit": checkpoints_undone.returncode,
                      "checkpointEmptyUndoExit": checkpoints_empty.returncode,
                      "checkpointDiscardExit": checkpoints_discarded.returncode,
                      "checkpointDiscardRestExit": checkpoints_discarded_rest.returncode,
                      "checkpointDiscardEmptyExit": checkpoints_discarded_empty.returncode,
                      "doctorJsonExit": doctor_json.returncode,
                      "doctorTextExit": doctor_text.returncode,
                      "doctorStatus": doctor_report["ok"],
                      "sessionContentExit": content_search.returncode, "sessionContextExit": context.returncode,
                      "usageReportJsonExit": aggregate_json.returncode, "usageReportTextExit": aggregate_text.returncode,
                      "usageByModelExit": by_model.returncode, "usageByModelTextExit": by_model_text.returncode,
                      "usageByModelBadExit": bad_by_model.returncode,
                      "pricingSetExit": set_price.returncode, "pricingJsonExit": pricing_report.returncode,
                      "pricingRemoveExit": remove_price.returncode,
                      "pricingConflictExit": pricing_conflict.returncode,
                      "pricingSetConflictExit": set_price_conflict.returncode,
                      "sessionExportAllExit": exported_all.returncode, "mcpPaginationTools": len(loaded_tools),
                      "sessionBackupExit": backed_up.returncode, "sessionVerifyExit": verified.returncode,
                      "sessionVerifyValid": verify_payload["valid"], "sessionRestoreExit": restored.returncode,
                      "sessionRestoreAgainExit": restored_again.returncode,
                      "resourceTestsExit": result}, indent=2))
    raise SystemExit(result)


if __name__ == "__main__":
    main()
