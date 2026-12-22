import json
import sys

import pytest

from corecoder import cli, session


@pytest.fixture
def isolated_sessions(monkeypatch, tmp_path):
    root = tmp_path / "sessions"
    monkeypatch.setattr(session, "SESSIONS_DIR", root)

    def unexpected_init(*args, **kwargs):
        pytest.fail("offline session commands must not boot a run")

    monkeypatch.setattr(cli.Config, "from_env", unexpected_init)
    for name in ("LLM", "LiteLLM", "load_mcp_tools", "load_hooks"):
        monkeypatch.setattr(cli, name, unexpected_init)
    return root


def _save_with_usage(root, session_id, cwd, usage, models, text):
    session.save_session(
        [{"role": "user", "content": text}],
        next(iter(models)),
        session_id,
        cwd=cwd,
        usage=session.SessionUsage(usage[0], usage[1], models),
    )


def test_usage_report_by_project_groups_cwd_and_omits_unknown(
    isolated_sessions, monkeypatch, capsys, tmp_path
):
    project_a = tmp_path / "alpha"
    project_b = tmp_path / "beta"
    _save_with_usage(
        isolated_sessions, "a1", str(project_a), (1000, 500),
        {"gpt-4o-mini": (1000, 500)}, "secret alpha",
    )
    _save_with_usage(
        isolated_sessions, "a2", str(project_a), (200, 100),
        {"gpt-4.1-mini": (200, 100)}, "secret alpha two",
    )
    _save_with_usage(
        isolated_sessions, "b1", str(project_b), (300, 200),
        {"gpt-4o-mini": (300, 200)}, "secret beta",
    )
    _save_with_usage(
        isolated_sessions, "loose", None, (8, 4),
        {"gpt-4o-mini": (8, 4)}, "secret loose",
    )
    before = {path.name: path.read_bytes() for path in isolated_sessions.iterdir()}

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--by-project", "--json"])
    cli.main()

    output = capsys.readouterr()
    assert output.err == ""
    payload = json.loads(output.out)
    assert payload["totals"]["total_tokens"] == 2312
    assert payload["projects"] == [
        {
            "path": str(project_a),
            "sessions": 2,
            "prompt_tokens": 1200,
            "completion_tokens": 600,
            "total_tokens": 1800,
            "estimated_cost_usd": pytest.approx(0.00069),
            "models": {
                "gpt-4.1-mini": {"prompt_tokens": 200, "completion_tokens": 100},
                "gpt-4o-mini": {"prompt_tokens": 1000, "completion_tokens": 500},
            },
        },
        {
            "path": str(project_b),
            "sessions": 1,
            "prompt_tokens": 300,
            "completion_tokens": 200,
            "total_tokens": 500,
            "estimated_cost_usd": pytest.approx(0.000165),
            "models": {
                "gpt-4o-mini": {"prompt_tokens": 300, "completion_tokens": 200},
            },
        },
    ]
    assert "secret" not in output.out
    assert {path.name: path.read_bytes() for path in isolated_sessions.iterdir()} == before

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--by-project"])
    cli.main()
    text = capsys.readouterr().out
    assert "Project usage (unknown working directories omitted):" in text
    assert f"  {project_a}: 2 sessions, 1200 prompt + 600 completion = 1800 total, ~$0.0007" in text
    assert f"  {project_b}: 1 session, 300 prompt + 200 completion = 500 total, ~$0.0002" in text
    assert "secret" not in text

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--json"])
    cli.main()
    assert "projects" not in json.loads(capsys.readouterr().out)


def test_usage_report_by_project_failures_and_here(isolated_sessions, monkeypatch, capsys, tmp_path):
    project = tmp_path / "only"
    other = tmp_path / "other"
    project.mkdir()
    other.mkdir()
    _save_with_usage(
        isolated_sessions, "inside", str(project), (10, 5),
        {"gpt-4o-mini": (10, 5)}, "inside",
    )
    _save_with_usage(
        isolated_sessions, "outside", str(other), (100, 50),
        {"gpt-4o-mini": (100, 50)}, "outside",
    )

    monkeypatch.setattr(sys, "argv", ["corecoder", "--by-project"])
    with pytest.raises(SystemExit) as excinfo:
        cli.main()
    assert excinfo.value.code == 2
    assert "--by-project requires --usage-report" in capsys.readouterr().err

    monkeypatch.setattr(sys, "argv", ["corecoder", "--usage-report", "--by-project", "--json"])
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(project)
        cli.main()
    payload = json.loads(capsys.readouterr().out)
    assert [entry["path"] for entry in payload["projects"]] == [str(other), str(project)]

    monkeypatch.setattr(sys, "argv", [
        "corecoder", "--usage-report", "--by-project", "--here", "--json",
    ])
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(project)
        cli.main()
    payload = json.loads(capsys.readouterr().out)
    assert [entry["path"] for entry in payload["projects"]] == [str(project)]
    assert payload["projects"][0]["total_tokens"] == 15


def test_usage_by_project_empty(isolated_sessions):
    assert session.usage_by_project([]) == []
