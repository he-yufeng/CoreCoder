"""Consent gating for mutating tools: the Permission layer and its wiring."""

import json

from corecoder import Agent
from corecoder.demo import ScriptedLLM
from corecoder.llm import LLMResponse, ToolCall
from corecoder.permissions import Permission
from corecoder.tools.agent import AgentTool
from corecoder.tools.write import WriteFileTool
from tests.conftest import get_tool


def _write_call(call_id, path):
    return ToolCall(id=call_id, name="write_file",
                    arguments={"file_path": str(path), "content": "x\n"})


def _two_writes_then_text(tmp_path):
    return [
        LLMResponse(tool_calls=[_write_call("c1", tmp_path / "a.txt")]),
        LLMResponse(tool_calls=[_write_call("c2", tmp_path / "b.txt")]),
        LLMResponse(content="done"),
    ]


def test_read_only_tools_run_without_consent(tmp_path):
    f = tmp_path / "note.txt"
    f.write_text("hello", encoding="utf-8")
    agent = Agent(
        llm=ScriptedLLM([
            LLMResponse(tool_calls=[ToolCall(id="c1", name="read_file", arguments={"file_path": str(f)})]),
            LLMResponse(content="read it"),
        ]),
        tools=[get_tool("read_file")],
        permission=Permission(),  # nobody to ask, and it doesn't matter
    )

    assert agent.chat("go") == "read it"
    assert "hello" in agent.messages[2]["content"]


def test_allow_once_asks_again_for_the_next_call(tmp_path):
    asked = []
    agent = Agent(
        llm=ScriptedLLM(_two_writes_then_text(tmp_path)),
        tools=[WriteFileTool()],
        permission=Permission(ask=lambda name, args: asked.append(name) or "once"),
    )

    assert agent.chat("go") == "done"
    assert asked == ["write_file", "write_file"]  # every call asks
    assert (tmp_path / "a.txt").exists() and (tmp_path / "b.txt").exists()


def test_always_allow_is_remembered_for_the_session(tmp_path):
    asked = []
    agent = Agent(
        llm=ScriptedLLM(_two_writes_then_text(tmp_path)),
        tools=[WriteFileTool()],
        permission=Permission(ask=lambda name, args: asked.append(name) or "always"),
    )

    assert agent.chat("go") == "done"
    assert asked == ["write_file"]  # the second call went straight through
    assert (tmp_path / "a.txt").exists() and (tmp_path / "b.txt").exists()


def test_deny_skips_execution_and_reports_back(tmp_path):
    agent = Agent(
        llm=ScriptedLLM([
            LLMResponse(tool_calls=[_write_call("c1", tmp_path / "a.txt")]),
            LLMResponse(content="understood"),
        ]),
        tools=[WriteFileTool()],
        permission=Permission(ask=lambda name, args: "deny"),
    )

    assert agent.chat("go") == "understood"  # the loop survived the refusal
    assert not (tmp_path / "a.txt").exists()
    refusal = agent.messages[2]
    assert refusal["role"] == "tool" and refusal["tool_call_id"] == "c1"
    assert "Permission denied" in refusal["content"]


def test_no_callback_means_auto_deny(tmp_path):
    # one-shot -p mode wires Permission() with no ask: refuse, never hang
    agent = Agent(
        llm=ScriptedLLM([
            LLMResponse(tool_calls=[_write_call("c1", tmp_path / "a.txt")]),
            LLMResponse(content="ok"),
        ]),
        tools=[WriteFileTool()],
        permission=Permission(),
    )

    assert agent.chat("go") == "ok"
    assert not (tmp_path / "a.txt").exists()
    assert "non-interactive" in agent.messages[2]["content"]


def test_allow_all_approves_without_any_callback(tmp_path):
    # what --yes wires in
    agent = Agent(
        llm=ScriptedLLM(_two_writes_then_text(tmp_path)),
        tools=[WriteFileTool()],
        permission=Permission(allow_all=True),
    )

    assert agent.chat("go") == "done"
    assert (tmp_path / "a.txt").exists() and (tmp_path / "b.txt").exists()


def test_always_allow_persists_across_instances(tmp_path):
    store = tmp_path / "permissions.json"
    asked = []
    first = Permission(ask=lambda name, args: asked.append(name) or "always",
                       persist_path=store)
    assert first.check("bash", {}) is None

    second = Permission(persist_path=store)  # a fresh process, nobody to ask
    assert second.check("bash", {}) is None        # the grant survived
    assert second.check("edit_file", {}) is not None  # but only that tool
    assert asked == ["bash"]


def test_corrupt_permissions_store_is_ignored(tmp_path):
    store = tmp_path / "permissions.json"
    store.write_text("{ nope", encoding="utf-8")

    assert "non-interactive" in Permission(persist_path=store).check("bash", {})


def test_malformed_permissions_store_types_are_ignored(tmp_path):
    store = tmp_path / "permissions.json"
    for payload in (
        {"always": 123},
        {"always": None},
        {"always": True},
        {"always": "bash"},
        {"always": {"bash": False}},
        ["bash"],
        "bash",
        None,
    ):
        store.write_text(json.dumps(payload), encoding="utf-8")
        perm = Permission(persist_path=store)
        assert "non-interactive" in perm.check("bash", {})
        assert "non-interactive" in perm.check("b", {})

    store.write_text(json.dumps({"always": ["bash", "", 42]}), encoding="utf-8")
    perm = Permission(persist_path=store)
    assert perm.check("bash", {}) is None
    assert "non-interactive" in perm.check("edit_file", {})


def test_without_persist_path_nothing_is_written(tmp_path):
    p = Permission(ask=lambda name, args: "always")
    assert p.check("bash", {}) is None
    assert not (tmp_path / "permissions.json").exists()


def test_parallel_calls_each_get_their_own_decision(tmp_path):
    marker = tmp_path / "touched"
    calls = [
        ToolCall(id="c1", name="bash", arguments={"command": f"touch {marker}"}),
        _write_call("c2", tmp_path / "ok.txt"),
    ]
    agent = Agent(
        llm=ScriptedLLM([LLMResponse(tool_calls=calls), LLMResponse(content="done")]),
        tools=[get_tool("bash"), WriteFileTool()],
        permission=Permission(ask=lambda name, args: "deny" if name == "bash" else "once"),
    )

    assert agent.chat("go") == "done"
    assert not marker.exists()              # the denied bash never ran
    assert (tmp_path / "ok.txt").exists()   # the allowed write did
    results = {m["tool_call_id"]: m["content"] for m in agent.messages if m.get("role") == "tool"}
    assert "Permission denied" in results["c1"]
    assert results["c2"].startswith("Wrote")


def test_sub_agent_inherits_the_permission_layer(tmp_path):
    seen = []

    def ask(name, args):
        seen.append(name)
        return "once" if name == "agent" else "deny"

    target = tmp_path / "sub.txt"
    agent = Agent(
        llm=ScriptedLLM([
            LLMResponse(tool_calls=[ToolCall(id="c1", name="agent", arguments={"task": "write the file"})]),
            LLMResponse(tool_calls=[_write_call("c2", target)]),  # the sub-agent's move
            LLMResponse(content="could not write"),               # the sub-agent's reply
            LLMResponse(content="parent done"),
        ]),
        tools=[AgentTool(), WriteFileTool()],
        permission=Permission(ask=ask),
    )

    assert agent.chat("go") == "parent done"
    assert seen == ["agent", "write_file"]  # consent followed into the sub-agent
    assert not target.exists()


# --- the CLI side of the layer ---

def test_yes_flag_parses(monkeypatch):
    from corecoder.cli import _parse_args
    monkeypatch.setattr("sys.argv", ["corecoder", "--yes"])
    assert _parse_args().yes


def test_ask_prompt_maps_answers(monkeypatch):
    from corecoder import cli
    answers = iter(["y", "a", "n", "garbage"])
    monkeypatch.setattr(cli, "pt_prompt", lambda *a, **k: next(answers))

    assert cli._ask_permission("bash", {"command": "ls"}) == "once"
    assert cli._ask_permission("bash", {}) == "always"
    assert cli._ask_permission("bash", {}) == "deny"
    assert cli._ask_permission("bash", {}) == "deny"  # junk input is a no


def test_ask_prompt_eof_denies(monkeypatch):
    from corecoder import cli

    def eof(*a, **k):
        raise EOFError

    monkeypatch.setattr(cli, "pt_prompt", eof)
    assert cli._ask_permission("bash", {}) == "deny"


def test_scoped_grants_only_allow_selected_tools_without_callback(tmp_path):
    marker = tmp_path / "touched"
    target = tmp_path / "allowed.txt"
    calls = [
        ToolCall(id="c1", name="bash", arguments={"command": f"touch {marker}"}),
        _write_call("c2", target),
    ]
    agent = Agent(
        llm=ScriptedLLM([LLMResponse(tool_calls=calls), LLMResponse(content="done")]),
        tools=[get_tool("bash"), WriteFileTool()],
        permission=Permission(allowed_tools={"write_file"}),
    )

    assert agent.chat("go") == "done"
    assert not marker.exists()
    assert target.exists()
    results = {m["tool_call_id"]: m["content"] for m in agent.messages if m.get("role") == "tool"}
    assert "non-interactive" in results["c1"]
    assert results["c2"].startswith("Wrote")


def test_scoped_grants_do_not_change_the_persistent_store(tmp_path):
    store = tmp_path / "permissions.json"
    store.write_text('{"always": ["bash"]}', encoding="utf-8")

    permission = Permission(allowed_tools={"write_file"}, persist_path=store)

    assert permission.check("write_file", {}) is None
    assert permission.check("edit_file", {}) is not None
    assert store.read_text(encoding="utf-8") == '{"always": ["bash"]}'


def test_allow_tool_flag_parses_repeated_scopes(monkeypatch):
    from corecoder.cli import _parse_args

    monkeypatch.setattr("sys.argv", [
        "corecoder", "-p", "write one file", "--allow-tool", "write_file", "--allow-tool", "read_file",
    ])

    assert _parse_args().allow_tool == ["write_file", "read_file"]


def test_allow_tool_requires_one_shot_and_excludes_yes(monkeypatch, capsys):
    import pytest

    from corecoder.cli import _parse_args

    cases = (
        (["corecoder", "--allow-tool", "write_file"], "--allow-tool requires --prompt"),
        (["corecoder", "-p", "go", "--yes", "--allow-tool", "write_file"], "--allow-tool cannot be combined with --yes"),
    )
    for argv, message in cases:
        monkeypatch.setattr("sys.argv", argv)
        with pytest.raises(SystemExit) as exc:
            _parse_args()
        assert exc.value.code == 2
        assert message in capsys.readouterr().err


def test_empty_prompt_with_allow_tool_uses_one_shot_wiring(monkeypatch):
    from corecoder import cli
    from corecoder.config import Config

    seen = {}
    monkeypatch.setattr("sys.argv", ["corecoder", "-p", "", "--allow-tool", "write_file"])
    monkeypatch.setattr(Config, "from_env", classmethod(lambda cls: Config(api_key="test")))
    monkeypatch.setattr(cli, "LLM", lambda **kwargs: ScriptedLLM([LLMResponse(content="done")]))
    monkeypatch.setattr(cli, "load_mcp_tools", list)
    monkeypatch.setattr(cli, "load_hooks", lambda: None)
    monkeypatch.setattr(cli, "_project_instructions_or_exit", lambda: None)
    monkeypatch.setattr(cli, "_run_once", lambda agent, prompt: seen.update(agent=agent, prompt=prompt))
    monkeypatch.setattr(cli, "_repl", lambda *args: seen.update(repl=True))

    cli.main()

    assert seen.get("repl") is None
    assert seen["prompt"] == ""
    assert seen["agent"].permission.check("write_file", {}) is None
    assert "non-interactive" in seen["agent"].permission.check("bash", {})
