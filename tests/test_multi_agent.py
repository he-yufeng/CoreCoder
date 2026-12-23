"""Multi-agent fan-out and the shared state it must keep safe."""

import concurrent.futures
import threading
import time
from types import SimpleNamespace

from corecoder.agent import Agent
from corecoder.llm import LLM
from corecoder.permissions import Permission
from corecoder.tools.agent import AgentTool
from corecoder.tools.todo import TodoWriteTool
from examples.multi_agent_demo import run_demo


def parent_agent():
    tool = AgentTool()
    todo = TodoWriteTool()
    todo.execute(tasks=[{"content": "parent task", "status": "pending"}])
    parent = Agent(llm=LLM.__new__(LLM), tools=[tool, todo])
    return parent, tool, todo


def test_multi_agent_schema_accepts_named_tasks():
    schema = AgentTool().schema()["function"]["parameters"]
    tasks = schema["properties"]["tasks"]
    assert tasks["type"] == "array"
    assert tasks["maxItems"] == 8
    assert tasks["items"]["required"] == ["task"]
    assert "name" in tasks["items"]["properties"]
    assert tasks["items"]["properties"]["depends_on"]["type"] == "array"
    assert tasks["items"]["properties"]["depends_on"]["items"] == {"type": "string"}
    assert schema["anyOf"] == [{"required": ["task"]}, {"required": ["tasks"]}]


def test_offline_multi_agent_demo(capsys):
    assert run_demo() == 0
    output = capsys.readouterr().out
    assert "### researcher" in output
    assert "### implementer" in output
    assert "### reviewer" in output
    assert "unhashable records" in output
    assert "Dependent pipeline" in output


def test_single_sub_agent_keeps_its_existing_contract(monkeypatch):
    parent, tool, parent_todo = parent_agent()
    captured = {}

    def fake_chat(self, text, **kwargs):
        captured["text"] = text
        captured["todo"] = self._todo
        captured["has_agent_tool"] = any(isinstance(t, AgentTool) for t in self.tools)
        return "done"

    monkeypatch.setattr(Agent, "chat", fake_chat)
    assert tool.execute(task="inspect the parser") == "[Sub-agent completed]\ndone"
    assert captured["text"] == "inspect the parser"
    assert captured["todo"] is not parent_todo
    assert captured["todo"]._tasks == []
    assert captured["has_agent_tool"] is False
    assert parent.messages == []
    assert parent_todo.render() == "1. [pending] parent task"


def test_named_sub_agents_overlap_and_report_in_input_order(monkeypatch):
    parent, tool, parent_todo = parent_agent()
    barrier = threading.Barrier(3)
    completed = {role: threading.Event() for role in ("researcher", "implementer", "reviewer")}
    events = []
    children = {}

    def fake_chat(self, text, **kwargs):
        role = text.split("\n", 1)[0].removeprefix("You are ").removesuffix(".")
        children[role] = {
            "id": id(self),
            "has_agent_tool": any(isinstance(t, AgentTool) for t in self.tools),
            "todo_tasks": self._todo._tasks.copy(),
            "messages": self.messages + [{"role": "user", "content": text}],
        }
        barrier.wait(timeout=2)
        if role == "implementer":
            assert completed["reviewer"].wait(timeout=2)
        elif role == "researcher":
            assert completed["implementer"].wait(timeout=2)
        events.append(role)
        completed[role].set()
        return f"{role} report"

    monkeypatch.setattr(Agent, "chat", fake_chat)
    tasks = [
        {"name": "researcher", "task": "inspect"},
        {"name": "implementer", "task": "fix"},
        {"name": "reviewer", "task": "check"},
    ]
    result = tool.execute(tasks=tasks)

    assert events == ["reviewer", "implementer", "researcher"]
    assert result.index("### researcher") < result.index("### implementer") < result.index("### reviewer")
    assert "### researcher\nresearcher report" in result
    assert set(children) == {"researcher", "implementer", "reviewer"}
    assert len({child["id"] for child in children.values()}) == 3
    expected_tasks = {"researcher": "inspect", "implementer": "fix", "reviewer": "check"}
    for role, task in expected_tasks.items():
        child = children[role]
        assert child["has_agent_tool"] is False
        assert child["todo_tasks"] == []
        assert child["messages"] == [{"role": "user", "content": f"You are {role}.\n\n{task}"}]
    assert parent.messages == []
    assert parent_todo.render() == "1. [pending] parent task"


def test_multi_agent_failure_does_not_cancel_siblings(monkeypatch):
    _, tool, _ = parent_agent()

    def fake_chat(self, text, **kwargs):
        if "broken" in text:
            raise RuntimeError("synthetic failure")
        return "healthy report"

    monkeypatch.setattr(Agent, "chat", fake_chat)
    result = tool.execute(tasks=[{"task": "healthy"}, {"task": "broken"}])
    assert "healthy report" in result
    assert "Sub-agent error: synthetic failure" in result


def test_multi_agent_dependencies_share_results_in_dependency_order(monkeypatch):
    _, tool, _ = parent_agent()
    events = []
    prompts = {}

    def fake_chat(self, text, **kwargs):
        role = text.split("\n", 1)[0].removeprefix("You are ").removesuffix(".")
        prompts[role] = text
        events.append(("start", role))
        if role == "implementer":
            assert ("end", "researcher") in events
            assert "researcher report" in text
        elif role == "reviewer":
            assert ("end", "implementer") in events
            assert "implementer report" in text
        events.append(("end", role))
        return f"{role} report"

    monkeypatch.setattr(Agent, "chat", fake_chat)
    result = tool.execute(
        tasks=[
            {"name": "reviewer", "task": "Review both outputs", "depends_on": ["implementer"]},
            {"name": "implementer", "task": "Use the research", "depends_on": ["researcher"]},
            {"name": "researcher", "task": "Inspect first"},
        ]
    )

    assert events.index(("end", "researcher")) < events.index(("start", "implementer"))
    assert events.index(("end", "implementer")) < events.index(("start", "reviewer"))
    assert result.index("### reviewer") < result.index("### implementer") < result.index("### researcher")
    assert "researcher report" in prompts["implementer"]
    assert "implementer report" in prompts["reviewer"]


def test_multi_agent_failed_dependency_skips_downstream_but_not_independent_work(monkeypatch):
    _, tool, _ = parent_agent()
    started = []

    def fake_chat(self, text, **kwargs):
        role = text.split("\n", 1)[0].removeprefix("You are ").removesuffix(".")
        started.append(role)
        if role == "researcher":
            raise RuntimeError("research failed")
        return f"{role} report"

    monkeypatch.setattr(Agent, "chat", fake_chat)
    result = tool.execute(
        tasks=[
            {"name": "researcher", "task": "fail"},
            {"name": "implementer", "task": "must not start", "depends_on": ["researcher"]},
            {"name": "reviewer", "task": "independent review"},
        ]
    )

    assert len(started) == 2 and set(started) == {"researcher", "reviewer"}
    assert "Sub-agent skipped: dependency 'researcher' failed" in result
    assert "reviewer report" in result


def test_multi_agent_rejects_invalid_dependencies_without_spawning(monkeypatch):
    _, tool, _ = parent_agent()

    def unexpected_chat(self, text, **kwargs):
        raise AssertionError("invalid work must not spawn")

    monkeypatch.setattr(Agent, "chat", unexpected_chat)
    invalid_calls = [
        {"tasks": [{"name": "same", "task": "one"}, {"name": "same", "task": "two"}]},
        {"tasks": [{"name": "one", "task": "one", "depends_on": ["missing"]}]},
        {"tasks": [{"name": "one", "task": "one", "depends_on": ["one"]}]},
        {
            "tasks": [
                {"name": "one", "task": "one", "depends_on": ["two"]},
                {"name": "two", "task": "two", "depends_on": ["one"]},
            ]
        },
        {"tasks": [{"name": "one", "task": "one", "depends_on": "researcher"}]},
        {"tasks": [{"name": "one", "task": "one", "depends_on": ["  "]}]},
    ]
    for kwargs in invalid_calls:
        assert tool.execute(**kwargs).startswith("Error:")


def test_multi_agent_rejects_ambiguous_or_unbounded_work(monkeypatch):
    _, tool, _ = parent_agent()

    def unexpected_chat(self, text, **kwargs):
        raise AssertionError("invalid work must not spawn")

    monkeypatch.setattr(Agent, "chat", unexpected_chat)
    invalid_calls = [
        {},
        {"task": "one", "tasks": [{"task": "two"}]},
        {"tasks": []},
        {"tasks": [{"task": str(i)} for i in range(9)]},
        {"tasks": [{"name": "missing task"}]},
        {"tasks": [{"task": "   "}]},
    ]
    for kwargs in invalid_calls:
        assert tool.execute(**kwargs).startswith("Error:")


class InstrumentedInt(int):
    """Yield inside += so a missing usage lock cannot pass by luck."""

    active = 0
    maximum = 0
    guard = threading.Lock()

    def __add__(self, other):
        with self.guard:
            type(self).active += 1
            type(self).maximum = max(type(self).maximum, type(self).active)
        time.sleep(0.01)
        with self.guard:
            type(self).active -= 1
        return int(self) + other


def test_shared_llm_usage_accounting_is_serialized():
    llm = LLM(model="test", api_key="synthetic")
    llm.total_prompt_tokens = InstrumentedInt()
    llm.total_completion_tokens = InstrumentedInt()
    chunk = SimpleNamespace(
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
        choices=[SimpleNamespace(
            delta=SimpleNamespace(content=None, tool_calls=None),
            finish_reason="stop",
        )],
    )
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: llm._drain(iter([chunk]), None, None), range(4)))
    assert llm.total_prompt_tokens == 4
    assert llm.total_completion_tokens == 4
    assert InstrumentedInt.maximum == 1


def test_permission_prompt_is_serialized_for_agent_workers():
    active = 0
    maximum = 0
    guard = threading.Lock()

    def ask(name, arguments):
        nonlocal active, maximum
        with guard:
            active += 1
            maximum = max(maximum, active)
        time.sleep(0.01)
        with guard:
            active -= 1
        return "once"

    permission = Permission(ask=ask)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: permission.check("write_file", {}), range(4)))
    assert maximum == 1


def test_research_mode_exposes_only_read_only_tools(monkeypatch, tmp_path):
    from corecoder.tools.write import WriteFileTool

    agent_tool = AgentTool()
    Agent(llm=LLM.__new__(LLM), tools=[agent_tool, TodoWriteTool(), WriteFileTool()])
    target = tmp_path / "must-not-exist.txt"
    captured = {}

    def fake_chat(self, text, **kwargs):
        captured["tools"] = {tool.name for tool in self.tools}
        captured["write_result"] = self._exec_tool(
            SimpleNamespace(
                id="write-1",
                name="write_file",
                arguments={"path": str(target), "content": "not allowed"},
            )
        )
        return "done"

    monkeypatch.setattr(Agent, "chat", fake_chat)
    assert agent_tool.execute(task="inspect", mode="research") == "[Sub-agent completed]\ndone"
    assert captured["tools"] == {"todo_write"}
    assert "unknown tool 'write_file'" in captured["write_result"]
    assert not target.exists()


def test_coder_default_and_mixed_team_preserve_tool_boundaries(monkeypatch):
    from corecoder.tools.write import WriteFileTool

    agent_tool = AgentTool()
    Agent(llm=LLM.__new__(LLM), tools=[agent_tool, TodoWriteTool(), WriteFileTool()])
    children = {}

    def fake_chat(self, text, **kwargs):
        role = text.split("\n", 1)[0].removeprefix("You are ").removesuffix(".")
        children[role] = {tool.name for tool in self.tools}
        return f"{role} done"

    monkeypatch.setattr(Agent, "chat", fake_chat)
    agent_tool.execute(
        tasks=[
            {"name": "researcher", "task": "inspect", "mode": "research"},
            {"name": "implementer", "task": "fix"},
        ]
    )
    assert children["researcher"] == {"todo_write"}
    assert children["implementer"] == {"todo_write", "write_file"}


def test_agent_mode_schema_and_validation(monkeypatch):
    schema = AgentTool().schema()["function"]["parameters"]
    assert schema["properties"]["mode"]["enum"] == ["coder", "research"]
    assert schema["properties"]["tasks"]["items"]["properties"]["mode"]["enum"] == ["coder", "research"]

    def unexpected_chat(self, text, **kwargs):
        raise AssertionError("invalid mode must not spawn")

    monkeypatch.setattr(Agent, "chat", unexpected_chat)
    _, tool, _ = parent_agent()
    assert tool.execute(task="inspect", mode="writer").startswith("Error:")
    assert tool.execute(tasks=[{"task": "inspect", "mode": "writer"}]).startswith("Error:")
