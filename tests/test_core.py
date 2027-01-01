"""Tests for core modules: config, context, session, imports."""

import json
import re
import tempfile
from pathlib import Path
from typing import ClassVar
from unittest import mock

import pytest
from openai import BadRequestError

from corecoder import ALL_TOOLS, LLM, Agent, Config, __version__
from corecoder import session as session_module
from corecoder.context import ContextManager, estimate_tokens
from corecoder.session import list_sessions, load_session, save_session
from tests.conftest import get_tool


def test_version():
    # regex instead of tomllib: the latter only exists on 3.11+ and CI runs 3.10
    m = re.search(r'(?m)^version = "([^"]+)"', Path("pyproject.toml").read_text())
    assert m is not None
    assert __version__ == m.group(1)


def test_readme_line_counts_are_current():
    # The LoC numbers are the brand of this repo. If the engine or the
    # package grows, the README has to move with it, and this test is the
    # alarm: update the badge and the prose in README.md and README_CN.md.
    root = Path(__file__).resolve().parent.parent
    engine_files = [
        root / "corecoder" / name
        for name in ("agent.py", "llm.py", "context.py", "session.py")
    ]
    engine_files += sorted((root / "corecoder" / "tools").glob("*.py"))
    package_files = sorted((root / "corecoder").rglob("*.py"))

    def net_lines(path: Path) -> int:
        return sum(
            1
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        )

    engine = sum(net_lines(f) for f in engine_files)
    physical = sum(
        len(f.read_text(encoding="utf-8").splitlines()) for f in package_files
    )
    package_net = sum(net_lines(f) for f in package_files)

    readme = (root / "README.md").read_text(encoding="utf-8")
    assert f"engine-{engine}_LoC" in readme
    assert f"{len(package_files)} files" in readme
    assert f"{physical:,} physical lines" in readme
    assert f"{package_net:,} net" in readme


def test_doc_python_line_references_are_current():
    # Prose across the READMEs and essays cites per-file line counts like
    # `agent.py` (240 lines) / `agent.py`（240 行）/ `llm.py`, 332 lines. Those
    # drifted before; sweep every one against the real file so a code change
    # that grows a file rings here instead of lying in the docs.
    root = Path(__file__).resolve().parent.parent
    ref_re = re.compile(
        r"((?:corecoder/)?(?:tools/)?[a-z_]+\.py)[^()\n]{0,25}?(\d+)\s*(?:lines|行)(?!\s*(?:上下|多|来))"
    )
    actual = {
        # POSIX form so the forward-slash references resolve on Windows too
        p.relative_to(root).as_posix(): len(p.read_text(encoding="utf-8").splitlines())
        for p in (root / "corecoder").rglob("*.py")
    }

    def resolve(ref: str) -> int | None:
        for candidate in (ref, f"corecoder/{ref}", f"corecoder/tools/{ref.rsplit('/', 1)[-1]}"):
            if candidate in actual:
                return actual[candidate]
        return None

    docs = [root / "README.md", root / "README_CN.md"] + sorted(
        (root / "article").glob("*.md")
    )
    stale = []
    for doc in docs:
        text = doc.read_text(encoding="utf-8")
        for m in ref_re.finditer(text):
            # hedged figures ("about 200 lines", 约 200 行) are rhetoric, not pins
            if "about" in m.group(0) or "约" in m.group(0):
                continue
            real = resolve(m.group(1))
            assert real is not None, f"{doc.name}: unresolvable file reference {m.group(1)}"
            if real != int(m.group(2)):
                line_no = text[: m.start()].count("\n") + 1
                stale.append(
                    f"{doc.name}:{line_no}: {m.group(1)} cites {m.group(2)}, actual {real}"
                )
    assert not stale, "stale line-count references:\n" + "\n".join(stale)


def test_public_api_exports():
    """Users should be able to import key classes from the top-level package."""
    assert Agent is not None
    assert LLM is not None
    assert Config is not None
    assert len(ALL_TOOLS) == 8


def test_config_from_env(monkeypatch):
    monkeypatch.setenv("CORECODER_MODEL", "test-model")
    c = Config.from_env()
    assert c.model == "test-model"


def test_config_defaults(monkeypatch):
    # clear relevant env vars without leaking the change into other tests
    monkeypatch.delenv("CORECODER_MODEL", raising=False)
    monkeypatch.delenv("CORECODER_MAX_TOKENS", raising=False)

    c = Config.from_env()
    assert c.model == "gpt-5.5"
    assert c.max_tokens == 4096
    assert c.temperature == 0.0


# --- Context ---

def test_estimate_tokens():
    msgs = [{"role": "user", "content": "hello world"}]
    t = estimate_tokens(msgs)
    assert t > 0
    assert t < 100


def test_estimate_tokens_tiered_by_content():
    from corecoder.context import _approx_tokens

    prose = "The quick brown fox jumps over the lazy dog. " * 10  # 460 prose chars
    cjk = "你好世界，这是一段中文。" * 20  # 260 hanzi-ish chars
    code = 'def f(x):\n    return {"k": [1, 2, 3], "s": "{}"}\n' * 10  # symbol-dense

    # CJK reads near 1.5 chars/token, roughly double the old flat rate
    assert _approx_tokens(cjk) == pytest.approx(len(cjk) / 1.5, rel=0.1)
    # prose sits under the old 3-chars rate, symbol soup sits above it
    assert _approx_tokens(prose) == pytest.approx(len(prose) / 3.4, rel=0.1)
    assert _approx_tokens(code) == pytest.approx(len(code) / 2.8, rel=0.1)
    # and every tier still beats the "half the real size" failure the old
    # estimator had on CJK: a 260-char Chinese chat must not read as 86 tokens
    assert _approx_tokens(cjk) > 150


def test_context_snip():
    ctx = ContextManager(max_tokens=3000)
    msgs = [
        {"role": "tool", "tool_call_id": "t1", "content": "x\n" * 1000},
    ]
    before = estimate_tokens(msgs)
    ctx._snip_tool_outputs(msgs)
    after = estimate_tokens(msgs)
    assert after < before


def test_context_compress():
    ctx = ContextManager(max_tokens=2000)
    msgs = []
    for i in range(20):
        msgs.append({"role": "user", "content": f"msg {i} " + "a" * 200})
        msgs.append({"role": "tool", "tool_call_id": f"t{i}", "content": "b" * 2000})
    before = estimate_tokens(msgs)
    ctx.maybe_compress(msgs, None)
    after = estimate_tokens(msgs)
    assert after < before
    assert len(msgs) < 40  # should be compressed


def _long_result(call_id: str, marker: str, lines: int = 200) -> dict:
    body = "\n".join(f"{i} {marker} some file content" for i in range(1, lines + 1))
    return {"role": "tool", "tool_call_id": call_id, "content": body}


def test_compress_leaves_unread_tool_results_whole():
    """Past 50% only results the model has already read are snipped, not the ones
    it is about to see for the first time."""
    msgs = [
        {"role": "user", "content": "compare a.py and b.py"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c0"}]},
        _long_result("c0", "old"),
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1"}, {"id": "c2"}]},
        _long_result("c1", "a.py"),
        _long_result("c2", "b.py"),
    ]
    used = estimate_tokens(msgs)
    ctx = ContextManager(max_tokens=int(used / 0.6))
    assert ctx.maybe_compress(msgs, None) is True
    assert "snipped to save context" in msgs[2]["content"]
    assert "100 a.py some file content" in msgs[4]["content"]
    assert "100 b.py some file content" in msgs[5]["content"]

    # one round later they have been read, so they are fair game
    msgs.append({"role": "assistant", "content": None, "tool_calls": [{"id": "c3"}]})
    msgs.append(_long_result("c3", "c.py", lines=250))
    ctx.maybe_compress(msgs, None)
    assert "snipped to save context" in msgs[4]["content"]
    assert "100 c.py some file content" in msgs[7]["content"]


def test_compress_snips_unread_results_that_would_overflow():
    """A result too big for the window is still cut, and no turn is dropped for it."""
    msgs = [
        {"role": "user", "content": "read big.log"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1"}]},
        _long_result("c1", "big.log", lines=2000),
    ]
    ctx = ContextManager(max_tokens=int(estimate_tokens(msgs) / 0.95))
    assert ctx.maybe_compress(msgs, None) is True
    assert "snipped to save context" in msgs[2]["content"]
    assert msgs[0]["content"] == "read big.log"


def test_safe_split_never_orphans_a_tool_message():
    """The kept tail must not begin with a 'tool' message - it would be severed
    from the assistant tool_calls that produced it, which the API rejects."""
    ctx = ContextManager(max_tokens=1000)
    messages = [
        {"role": "user", "content": "do it"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": "result"},
        {"role": "tool", "tool_call_id": "c2", "content": "result2"},
    ]
    split = ctx._safe_split(messages, keep_recent=1)
    assert messages[split].get("role") != "tool"


def test_compress_never_leaves_an_orphan_tool_reply():
    """After summarisation every tool reply must still follow its tool_calls."""
    ctx = ContextManager(max_tokens=2000)
    msgs = []
    for i in range(20):
        msgs.append({"role": "user", "content": f"msg {i} " + "a" * 200})
        msgs.append({"role": "assistant", "content": None, "tool_calls": [{"id": f"c{i}"}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": "b" * 800})
    ctx.maybe_compress(msgs, None)
    for i, m in enumerate(msgs):
        if m.get("role") == "tool":
            prev = msgs[i - 1]
            assert prev.get("role") == "tool" or prev.get("tool_calls"), f"orphan tool at {i}"


def test_context_handles_nonstring_structured_content():
    """Structured or non-string message bodies must not crash token checks or compaction."""
    from corecoder.context import context_usage

    structured = [{"type": "text", "text": "keep"}, {"type": "image_url", "image_url": {"url": "x"}}]
    msgs = [
        {"role": "user", "content": structured},
        {"role": "assistant", "content": "plain reply " * 10},
        {"role": "tool", "tool_call_id": "t0", "content": list(range(1600))},
        {"role": "tool", "tool_call_id": "t1", "content": "line\n" * 600},
        {"role": "user", "content": 42},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "function": {"name": "read_file", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": {"nested": "value"}},
    ]
    assert estimate_tokens(msgs) == context_usage(msgs)["estimated_tokens"]

    ctx = ContextManager(max_tokens=150)
    # _split_prior_summary also tolerates non-string index 0 content.
    assert ctx._split_prior_summary(msgs) == ("", msgs)
    # Layer 1 snipping leaves structured content untouched and still snips long string tool output.
    ctx._snip_tool_outputs(msgs)
    assert isinstance(msgs[2]["content"], list)
    assert "snipped to save context" in msgs[3]["content"]

    # Layers 1/2/3 compaction succeed end-to-end with mixed structured and string content.
    extra = [{"role": "user", "content": f"turn {i} " + "a" * 120} for i in range(12)]
    combined = msgs + extra
    before = estimate_tokens(combined)
    assert ctx.maybe_compress(combined, None) is True
    assert estimate_tokens(combined) <= before
    assert len(combined) < len(msgs + extra)


def test_split_prior_summary_preserves_valid_string_summary():
    """Existing summary prefix is still carried verbatim across compressions."""
    ctx = ContextManager(max_tokens=200)
    msgs = [
        {"role": "user", "content": f"{ctx._SUMMARY_MARKER}\nearlier fact"},
        {"role": "assistant", "content": ctx._SUMMARY_ACK},
        {"role": "user", "content": "recent question"},
    ]
    prior, rest = ctx._split_prior_summary(msgs)
    assert prior == "earlier fact"
    assert rest == [{"role": "user", "content": "recent question"}]


# --- Session ---

def test_session_save_load(tmp_path, monkeypatch):
    monkeypatch.setattr(session_module, "SESSIONS_DIR", tmp_path)
    msgs = [{"role": "user", "content": "test message"}]
    save_session(msgs, "test-model", "pytest_test_session")
    loaded = load_session("pytest_test_session")
    assert loaded is not None
    assert loaded[0] == msgs
    assert loaded[1] == "test-model"


def test_session_name_is_sanitized(tmp_path, monkeypatch):
    monkeypatch.setattr(session_module, "SESSIONS_DIR", tmp_path)
    msgs = [{"role": "user", "content": "test message"}]
    sid = save_session(msgs, "test-model", "../Research Notes!")

    assert sid == "Research-Notes"
    assert (tmp_path / "Research-Notes.json").exists()
    assert load_session("../Research Notes!") is not None


def test_session_not_found():
    assert load_session("nonexistent_session_id") is None


def test_list_sessions():
    sessions = list_sessions()
    assert isinstance(sessions, list)


# --- Cost estimation ---

def test_cost_estimation_known_model():
    from corecoder.llm import LLM
    llm = LLM.__new__(LLM)
    llm.model = "gpt-5.4"
    llm.total_prompt_tokens = 1_000_000
    llm.total_completion_tokens = 500_000
    cost = llm.estimated_cost
    assert cost is not None
    assert cost == 2.5 + 7.5  # $2.5/M in + $15/M out * 0.5M

def test_cost_estimation_kimi_k3():
    from corecoder.llm import LLM
    llm = LLM.__new__(LLM)
    llm.model = "kimi-k3"
    llm.total_prompt_tokens = 1_000_000
    llm.total_completion_tokens = 500_000
    cost = llm.estimated_cost
    assert cost is not None
    assert cost == 3.0 + 7.5  # $3/M in + $15/M out * 0.5M


def test_cost_estimation_unknown_model():
    from corecoder.llm import LLM
    llm = LLM.__new__(LLM)
    llm.model = "some-custom-model"
    llm.total_prompt_tokens = 1000
    llm.total_completion_tokens = 500
    assert llm.estimated_cost is None


def _llm_at(model, prompt_tokens=1_000_000, completion_tokens=500_000):
    from corecoder.llm import LLM
    llm = LLM.__new__(LLM)
    llm.model = model
    llm.total_prompt_tokens = prompt_tokens
    llm.total_completion_tokens = completion_tokens
    return llm


def test_pricing_json_overrides_and_extends_the_builtin_table(monkeypatch, tmp_path):
    from corecoder import llm as llm_module
    custom = tmp_path / "pricing.json"
    custom.write_text(
        json.dumps({"gpt-5.4": [100, 200], "my-own-model": [1, 2]}), encoding="utf-8"
    )
    monkeypatch.setattr(llm_module, "PRICING_FILE", custom)

    assert _llm_at("gpt-5.4").estimated_cost == 100 + 100  # the override wins over (2.5, 15)
    assert _llm_at("my-own-model").estimated_cost == 1 + 1  # a model the built-ins never heard of


@pytest.mark.parametrize("content", ["{not json", '{"gpt-5.4": "cheap"}', '[1, 2]'])
def test_a_broken_pricing_json_falls_back_to_the_builtin_table(monkeypatch, tmp_path, content):
    from corecoder import llm as llm_module
    broken = tmp_path / "pricing.json"
    broken.write_text(content, encoding="utf-8")
    monkeypatch.setattr(llm_module, "PRICING_FILE", broken)

    assert _llm_at("gpt-5.4").estimated_cost == 2.5 + 7.5


# --- Changed files tracking ---

def test_edit_tracks_changed_files(tmp_path):
    from corecoder.tools.edit import _changed_files
    _changed_files.clear()
    edit = get_tool("edit_file")
    path = tmp_path / "sample.py"
    path.write_text("aaa\nbbb\n")
    edit.execute(file_path=str(path), old_string="aaa", new_string="zzz")
    assert any(str(path) in p for p in _changed_files)
    _changed_files.clear()


def test_write_tracks_changed_files(tmp_path):
    from corecoder.tools.edit import _changed_files
    _changed_files.clear()
    write = get_tool("write_file")
    path = tmp_path / "tracked.txt"
    write.execute(file_path=str(path), content="tracked\n")
    assert any(path.name in p for p in _changed_files)
    _changed_files.clear()


# --- Agent tool execution ---

def test_parallel_bash_calls_inherit_and_merge_session_cwd(tmp_path):
    """Pool workers must start from the session cwd, not the launch dir, and a
    cd inside the batch moves the session cwd afterwards."""
    from corecoder.tools.bash import get_tracked_cwd, set_tracked_cwd

    def norm_dir(s: str) -> str:
        # pwd prints the shell's own form: git-bash gives /c/Users/... where
        # Python gives C:\Users\...; compare both in one canonical shape
        s = s.strip().replace("\\", "/").rstrip("/").lower()
        if len(s) >= 3 and s[0] == "/" and s[2] == "/" and s[1].isalpha():
            s = s[1] + ":/" + s[3:]
        # git-bash mounts %TEMP% at /tmp, so pytest's tmp_path shows up there
        if s.startswith("/tmp/"):
            s = norm_dir(tempfile.gettempdir()) + s[4:]
        return s

    bash = get_tool("bash")
    agent = Agent(llm=LLM.__new__(LLM), tools=[bash])
    target = tmp_path / "proj"
    target.mkdir()
    (tmp_path / "marker.txt").write_text("x")

    class _TC:
        def __init__(self, i, cmd):
            self.name, self.id, self.arguments = "bash", str(i), {"command": cmd}

    prev = get_tracked_cwd()
    set_tracked_cwd(str(tmp_path))
    try:
        results = agent._exec_tools_parallel([_TC(1, "pwd"), _TC(2, "ls marker.txt")])
        assert norm_dir(str(tmp_path)) in norm_dir(results[0])
        assert "marker.txt" in results[1]

        # a cd in the batch lands on the session afterwards; siblings in the
        # same batch still start from the pre-batch cwd (parallel, not serial)
        results = agent._exec_tools_parallel([_TC(3, f"cd {target}"), _TC(4, "pwd")])
        assert get_tracked_cwd() == str(target)
        assert norm_dir(str(tmp_path)) in norm_dir(results[1])
    finally:
        set_tracked_cwd(prev)


def test_parallel_edits_to_one_file_both_land(tmp_path):
    """Two edit_file calls on one file in one batch must not lose either."""
    edit = get_tool("edit_file")
    agent = Agent(llm=LLM.__new__(LLM), tools=[edit])
    f = tmp_path / "a.txt"
    f.write_text("one\ntwo\nthree\n")

    class _TC:
        def __init__(self, i, old, new):
            self.name, self.id = "edit_file", str(i)
            self.arguments = {"file_path": str(f), "old_string": old, "new_string": new}

    results = agent._exec_tools_parallel([_TC(1, "one", "1"), _TC(2, "three", "3")])
    assert all(r.startswith("Edited") for r in results)
    assert f.read_text() == "1\ntwo\n3\n"


def test_sub_agent_cwd_does_not_leak_into_parent(tmp_path, monkeypatch):
    """A sub-agent's own cd must not move the parent's tracked cwd."""
    from corecoder.agent import Agent as CoreAgent
    from corecoder.tools.agent import AgentTool
    from corecoder.tools.bash import get_tracked_cwd, set_tracked_cwd

    parent = Agent(llm=LLM.__new__(LLM), tools=[])
    tool = AgentTool()
    tool._parent_agent = parent
    target = tmp_path / "sub"
    target.mkdir()

    def fake_chat(self, text, **kwargs):
        set_tracked_cwd(str(target))  # the sub-agent cd's somewhere else
        return "done"

    monkeypatch.setattr(CoreAgent, "chat", fake_chat)
    prev = get_tracked_cwd()
    set_tracked_cwd(str(tmp_path))
    try:
        assert tool.execute(task="x") == "[Sub-agent completed]\ndone"
        assert get_tracked_cwd() == str(tmp_path)
    finally:
        set_tracked_cwd(prev)


def test_reset_clears_todo_list():
    """/reset must drop the dead conversation's checklist from the system prompt."""
    from corecoder.tools.todo import TodoWriteTool

    todo = TodoWriteTool()
    agent = Agent(llm=LLM.__new__(LLM), tools=[todo])
    todo.execute(tasks=[{"content": "fix parser bug", "status": "in_progress"}])
    assert "fix parser bug" in agent._full_messages()[0]["content"]
    agent.reset()
    assert todo._tasks == []
    assert "# Current task list" not in agent._full_messages()[0]["content"]


def test_agent_tool_scope_is_per_instance():
    """An Agent restricted to a subset of tools must not resolve tools outside it."""
    only_read = [get_tool("read_file")]
    agent = Agent(llm=LLM.__new__(LLM), tools=only_read)
    assert set(agent._tool_by_name) == {"read_file"}

    class _TC:
        name = "bash"  # a real, registered tool - but not in this agent's set
        id = "x"
        arguments: ClassVar[dict] = {"command": "echo hi"}

    assert "unknown tool 'bash'" in agent._exec_tool(_TC())


def test_exec_tool_distinguishes_bad_args_from_internal_error():
    """A TypeError raised inside a tool must not be reported as bad arguments."""
    from corecoder.tools.base import Tool

    class _Boom(Tool):
        name = "boom"
        description = "raises TypeError internally"
        parameters: ClassVar[dict] = {"type": "object", "properties": {}, "required": []}

        def execute(self):
            raise TypeError("internal explosion")

    agent = Agent(llm=LLM.__new__(LLM), tools=[_Boom()])

    class _BadArgs:
        name, id, arguments = "boom", "1", {"unexpected": 1}

    class _Good:
        name, id, arguments = "boom", "2", {}

    assert "bad arguments" in agent._exec_tool(_BadArgs())
    assert "Error executing boom" in agent._exec_tool(_Good())
    assert "bad arguments" not in agent._exec_tool(_Good())


def test_interrupt_backfills_missing_tool_replies():
    """A half-finished tool round must be repaired so history stays valid."""
    agent = Agent(llm=LLM.__new__(LLM), tools=[])
    agent.messages = [
        {"role": "assistant", "content": None, "tool_calls": [{"id": "a"}, {"id": "b"}]},
        {"role": "tool", "tool_call_id": "a", "content": "done"},
    ]

    class _TC:
        def __init__(self, i):
            self.id = i

    agent._answer_pending_tool_calls([_TC("a"), _TC("b")])
    replies = [m for m in agent.messages if m.get("role") == "tool"]
    ids = [m["tool_call_id"] for m in replies]
    assert sorted(ids) == ["a", "b"]
    assert ids.count("a") == 1  # the already-answered call wasn't duplicated


# --- Task list injection ---

def test_todo_list_is_injected_into_system_context():
    """After a todo_write call, the next request must carry the list in the system message."""
    from corecoder.tools.todo import TodoWriteTool
    todo = TodoWriteTool()
    agent = Agent(llm=LLM.__new__(LLM), tools=[todo])

    todo.execute(tasks=[
        {"content": "fix the bug", "status": "in_progress"},
        {"content": "add a test", "status": "pending"},
    ])
    system = agent._full_messages()[0]["content"]
    assert "# Current task list" in system
    assert "1. [in_progress] fix the bug" in system
    assert "2. [pending] add a test" in system


def test_todo_injection_tracks_updates():
    """The injection is rebuilt every round: updates show, an empty list injects nothing."""
    from corecoder.tools.todo import TodoWriteTool
    todo = TodoWriteTool()
    agent = Agent(llm=LLM.__new__(LLM), tools=[todo])

    todo.execute(tasks=[{"content": "only task", "status": "in_progress"}])
    todo.execute(tasks=[{"content": "only task", "status": "done"}])
    system = agent._full_messages()[0]["content"]
    assert "[done] only task" in system
    assert "[in_progress] only task" not in system

    todo.execute(tasks=[])
    assert "# Current task list" not in agent._full_messages()[0]["content"]


def test_agent_without_todo_tool_injects_nothing():
    agent = Agent(llm=LLM.__new__(LLM), tools=[get_tool("read_file")])
    assert "# Current task list" not in agent._full_messages()[0]["content"]


# ---------------------------------------------------------------------------
# LLM.chat() provider-dialect fallback (400 param adaptation)
# ---------------------------------------------------------------------------


class TestLLMParamFallback:
    """Newer OpenAI models reject max_tokens / non-default temperature with a
    400 naming the parameter; chat() adapts that one param and retries."""

    @staticmethod
    def _make_llm():
        llm = LLM(model="gpt-5", api_key="sk-test", max_tokens=1024, temperature=0.7)
        llm.client = mock.Mock()
        return llm

    @staticmethod
    def _bad_request(msg):
        try:
            import httpx
        except ModuleNotFoundError:
            # openai>=3.14 moved its HTTP layer from httpx to httpx2; the
            # SDK's error types take a Response from whichever is installed.
            import httpx2 as httpx

        req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
        return BadRequestError(msg, response=httpx.Response(400, request=req), body=None)

    @staticmethod
    def _stream():
        from types import SimpleNamespace

        return [
            SimpleNamespace(
                usage=None,
                choices=[SimpleNamespace(delta=SimpleNamespace(content="ok", tool_calls=None), finish_reason="stop")],
            )
        ]

    def _chat_with_failures(self, llm, failures):
        create = llm.client.chat.completions.create
        create.side_effect = [*failures, self._stream()]
        result = llm.chat(messages=[{"role": "user", "content": "hi"}])
        assert result.content == "ok"
        return create

    def test_max_tokens_translated_when_rejected(self):
        llm = self._make_llm()
        create = self._chat_with_failures(
            llm,
            [self._bad_request("Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead.")],
        )
        retry_kwargs = create.call_args_list[-1][1]
        assert retry_kwargs["max_completion_tokens"] == 1024
        assert "max_tokens" not in retry_kwargs

    @pytest.mark.parametrize("message", [
        "Unsupported value: 'temperature' does not support 0.7 with this model.",
        "invalid temperature: only 1 is allowed for this model",
    ])
    def test_temperature_dropped_when_rejected(self, message):
        llm = self._make_llm()
        create = self._chat_with_failures(llm, [self._bad_request(message)])
        retry_kwargs = create.call_args_list[-1][1]
        assert "temperature" not in retry_kwargs
        assert retry_kwargs["max_tokens"] == 1024
        assert retry_kwargs["stream_options"] == {"include_usage": True}
        assert create.call_count == 2

    def test_kimi_temperature_rejection_uses_provider_default(self):
        try:
            import httpx
        except ModuleNotFoundError:
            import httpx2 as httpx
        from openai import OpenAI

        requests = []

        def kimi(request):
            payload = json.loads(request.content)
            requests.append(payload)
            if payload.get("temperature", 1) != 1:
                return httpx.Response(400, json={"error": {
                    "message": "invalid temperature: only 1 is allowed for this model",
                    "type": "invalid_request_error",
                }})
            chunk = {"id": "reply", "object": "chat.completion.chunk", "created": 0,
                     "model": "kimi-k3", "choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}]}
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  text="data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n")

        llm = LLM(model="kimi-k3", api_key="sk-test", base_url="https://api.moonshot.ai/v1", temperature=0.0)
        llm.client = OpenAI(api_key="sk-test", base_url="https://api.moonshot.ai/v1", max_retries=0,
                            http_client=httpx.Client(transport=httpx.MockTransport(kimi)))

        assert llm.chat([{"role": "user", "content": "hi"}]).content == "ok"
        assert len(requests) == 2
        assert requests[0]["temperature"] == 0.0
        assert "temperature" not in requests[1]
        assert requests[1]["stream_options"] == {"include_usage": True}
        assert llm.extra["temperature"] == 0.0

    def test_stream_options_still_dropped_on_first_400(self):
        llm = self._make_llm()
        create = self._chat_with_failures(llm, [self._bad_request("Bad request")])
        retry_kwargs = create.call_args_list[-1][1]
        assert "stream_options" not in retry_kwargs
        assert retry_kwargs["max_tokens"] == 1024

    def test_unrecognized_400_reraises(self):
        llm = self._make_llm()
        with pytest.raises(BadRequestError):
            self._chat_with_failures(
                llm,
                [self._bad_request("Unsupported parameter: 'response_format' here"),
                 self._bad_request("Unsupported parameter: 'response_format' here")],
            )

    def test_rejected_max_completion_tokens_does_not_loop(self):
        """The max_tokens error message names max_completion_tokens, and the
        substring must not re-trigger translation once translated."""
        llm = self._make_llm()
        create = self._chat_with_failures(
            llm,
            [self._bad_request("Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens'."),
             self._bad_request("Unsupported parameter: 'max_completion_tokens' is unknown here")],
        )
        # second failure surfaces because neither retry looped nor re-adapted
        retry_kwargs = create.call_args_list[-1][1]
        assert "max_completion_tokens" in retry_kwargs


# ---------------------------------------------------------------------------
# LLM.chat() reasoning passthrough and mid-stream retry
# ---------------------------------------------------------------------------


class TestReasoningPassthrough:
    """Thinking-model reasoning is shown separately from the reply. Plain
    answers keep their existing history shape without reasoning fields."""

    @staticmethod
    def _make_llm():
        llm = LLM(model="deepseek-reasoner", api_key="sk-test")
        llm.client = mock.Mock()
        return llm

    @staticmethod
    def _stream():
        from types import SimpleNamespace

        return [
            SimpleNamespace(
                usage=None,
                choices=[SimpleNamespace(delta=SimpleNamespace(
                    content=None, tool_calls=None, reasoning_content="think "))],
            ),
            SimpleNamespace(
                usage=None,
                choices=[SimpleNamespace(delta=SimpleNamespace(
                    content="answer", tool_calls=None, reasoning_content=None))],
            ),
            SimpleNamespace(
                usage=SimpleNamespace(prompt_tokens=5, completion_tokens=3),
                choices=[SimpleNamespace(delta=SimpleNamespace(
                    content=None, tool_calls=None, reasoning_content="hard"), finish_reason="stop")],
            ),
        ]

    def test_reasoning_forwarded_and_content_clean(self):
        llm = self._make_llm()
        llm.client.chat.completions.create.return_value = self._stream()
        reasoning_parts = []
        result = llm.chat(
            messages=[{"role": "user", "content": "hi"}],
            on_reasoning=reasoning_parts.append,
        )
        assert reasoning_parts == ["think ", "hard"]
        assert result.content == "answer"
        # reasoning must not leak into the history message
        assert "think" not in str(result.message)
        assert llm.total_prompt_tokens == 5
        assert llm.total_completion_tokens == 3

    def test_reasoning_without_callback_is_dropped(self):
        llm = self._make_llm()
        llm.client.chat.completions.create.return_value = self._stream()
        result = llm.chat(messages=[{"role": "user", "content": "hi"}])
        assert result.content == "answer"

    def test_openrouter_reasoning_field_also_forwarded(self):
        # aggregators normalize the chain-of-thought onto delta.reasoning
        from types import SimpleNamespace

        llm = self._make_llm()
        llm.client.chat.completions.create.return_value = [
            SimpleNamespace(
                usage=None,
                choices=[SimpleNamespace(delta=SimpleNamespace(
                    content="answer", tool_calls=None, reasoning="ponder"), finish_reason="stop")],
            ),
        ]
        reasoning_parts = []
        result = llm.chat(
            messages=[{"role": "user", "content": "hi"}],
            on_reasoning=reasoning_parts.append,
        )
        assert reasoning_parts == ["ponder"]
        assert result.content == "answer"


class TestReasoningToolHistory:
    """Thinking-model tool turns must carry their reasoning into the next request."""

    @staticmethod
    def _make_llm():
        llm = LLM(model="kimi-k2.5", api_key="sk-test", temperature=1)
        llm.client = mock.Mock()
        return llm

    @staticmethod
    def _chunk(reasoning_content=None, reasoning=None, tool_calls=None, finish_reason=None):
        from types import SimpleNamespace

        delta = SimpleNamespace(
            content=None,
            tool_calls=tool_calls,
            reasoning_content=reasoning_content,
        )
        if reasoning is not None:
            delta.reasoning = reasoning
        return SimpleNamespace(
            usage=None,
            choices=[SimpleNamespace(delta=delta, finish_reason=finish_reason)],
        )

    @staticmethod
    def _tool_call():
        from types import SimpleNamespace

        return [
            SimpleNamespace(
                index=0,
                id="read_file:0",
                type="function",
                function=SimpleNamespace(
                    name="read_file",
                    arguments='{"file_path":"a.py"}',
                ),
            )
        ]

    def test_tool_call_message_preserves_reasoning_content(self):
        llm = self._make_llm()
        llm.client.chat.completions.create.return_value = [
            self._chunk(reasoning_content="think "),
            self._chunk(reasoning_content="hard", tool_calls=self._tool_call(), finish_reason="tool_calls"),
        ]
        reasoning_parts = []

        result = llm.chat(
            messages=[{"role": "user", "content": "read a.py"}],
            on_reasoning=reasoning_parts.append,
        )

        assert result.reasoning_content == "think hard"
        assert result.message["reasoning_content"] == "think hard"
        assert result.message["content"] is None
        assert reasoning_parts == ["think ", "hard"]

    def test_tool_call_message_preserves_explicit_empty_reasoning(self):
        llm = self._make_llm()
        llm.client.chat.completions.create.return_value = [
            self._chunk(reasoning_content=""),
            self._chunk(tool_calls=self._tool_call(), finish_reason="tool_calls"),
        ]

        result = llm.chat(messages=[{"role": "user", "content": "read a.py"}])

        assert result.reasoning_content == ""
        assert "reasoning_content" in result.message
        assert result.message["reasoning_content"] == ""

    def test_tool_call_message_omits_absent_reasoning(self):
        llm = self._make_llm()
        llm.client.chat.completions.create.return_value = [
            self._chunk(tool_calls=self._tool_call(), finish_reason="tool_calls"),
        ]

        result = llm.chat(messages=[{"role": "user", "content": "read a.py"}])

        assert result.reasoning_content is None
        assert "reasoning_content" not in result.message

    def test_openrouter_reasoning_remains_display_only(self):
        llm = self._make_llm()
        llm.client.chat.completions.create.return_value = [
            self._chunk(reasoning="ponder"),
            self._chunk(tool_calls=self._tool_call(), finish_reason="tool_calls"),
        ]
        reasoning_parts = []

        result = llm.chat(
            messages=[{"role": "user", "content": "read a.py"}],
            on_reasoning=reasoning_parts.append,
        )

        assert result.reasoning_content is None
        assert "reasoning_content" not in result.message
        assert reasoning_parts == ["ponder"]

    def test_agent_sends_reasoning_on_the_tool_continuation(self, tmp_path):
        try:
            import httpx
        except ModuleNotFoundError:
            import httpx2 as httpx

        from openai import OpenAI

        source = tmp_path / "a.py"
        source.write_text("answer = 42\n", encoding="utf-8")
        requests = []

        def stream(deltas):
            chunks = "".join(
                "data: {}\n\n".format(
                    json.dumps(
                        {
                            "id": "chatcmpl-test",
                            "object": "chat.completion.chunk",
                            "created": 0,
                            "model": "kimi-k2.5",
                            "choices": [{
                                "index": 0,
                                "delta": delta,
                                "finish_reason": (
                                    ("tool_calls" if "tool_calls" in delta else "stop")
                                    if i == len(deltas) - 1 else None
                                ),
                            }],
                        }
                    )
                )
                for i, delta in enumerate(deltas)
            )
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                text=chunks + "data: [DONE]\n\n",
            )

        def kimi(request):
            payload = json.loads(request.content)
            requests.append(payload)
            if len(requests) == 1:
                return stream(
                    [
                        {"reasoning_content": "I should read the file first."},
                        {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "read_file:0",
                                    "type": "function",
                                    "function": {
                                        "name": "read_file",
                                        "arguments": json.dumps({"file_path": str(source)}),
                                    },
                                }
                            ]
                        },
                    ]
                )

            tool_turns = [
                message for message in payload["messages"] if message.get("role") == "assistant" and message.get("tool_calls")
            ]
            if not tool_turns or "reasoning_content" not in tool_turns[-1]:
                return httpx.Response(
                    400,
                    json={
                        "error": {
                            "message": "thinking is enabled but reasoning_content is missing "
                            "in assistant tool call message at index 2",
                            "type": "invalid_request_error",
                        },
                    },
                )
            return stream([{"content": "Read complete"}])

        llm = LLM(
            model="kimi-k2.5",
            api_key="sk-test",
            base_url="https://api.moonshot.ai/v1",
            temperature=1,
        )
        llm.client = OpenAI(
            api_key="sk-test",
            base_url="https://api.moonshot.ai/v1",
            http_client=httpx.Client(transport=httpx.MockTransport(kimi)),
        )
        agent = Agent(llm, tools=[get_tool("read_file")])

        assert agent.chat("Read a.py") == "Read complete"
        assert len(requests) == 2
        continued = requests[1]["messages"]
        assistant = next(message for message in continued if message.get("role") == "assistant" and message.get("tool_calls"))
        assert assistant["reasoning_content"] == "I should read the file first."
        tool_result = next(message for message in continued if message.get("role") == "tool")
        assert "answer = 42" in tool_result["content"]


class _DyingStream:
    """Yields one chunk, then raises like a dropped connection mid-stream."""

    def __init__(self, exc):
        self._exc = exc
        self._yielded = False

    def __iter__(self):
        return self

    def __next__(self):
        from types import SimpleNamespace

        if not self._yielded:
            self._yielded = True
            return SimpleNamespace(
                usage=None,
                choices=[SimpleNamespace(delta=SimpleNamespace(
                    content="part", tool_calls=None, reasoning_content=None))],
            )
        raise self._exc


class TestMidStreamRetry:
    """A stream that dies partway is re-issued wholesale; create-time
    transients stay inside _call_with_retry and never double up."""

    @staticmethod
    def _make_llm():
        llm = LLM(model="gpt-4o", api_key="sk-test")
        llm.client = mock.Mock()
        return llm

    @staticmethod
    def _good_stream():
        from types import SimpleNamespace

        return iter([SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=7, completion_tokens=2),
            choices=[SimpleNamespace(delta=SimpleNamespace(
                content="full", tool_calls=None, reasoning_content=None), finish_reason="stop")],
        )])

    @staticmethod
    def _connection_error():
        try:
            import httpx
        except ModuleNotFoundError:
            import httpx2 as httpx

        from openai import APIConnectionError

        return APIConnectionError(
            request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"))

    @staticmethod
    def _server_error():
        try:
            import httpx
        except ModuleNotFoundError:
            import httpx2 as httpx

        from openai import InternalServerError

        req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
        return InternalServerError(
            "boom", response=httpx.Response(500, request=req), body=None)

    def test_connection_drop_mid_stream_retries(self):
        llm = self._make_llm()
        create = llm.client.chat.completions.create
        create.side_effect = [
            _DyingStream(self._connection_error()),
            self._good_stream(),
        ]
        with mock.patch("corecoder.llm.time.sleep"):
            result = llm.chat(messages=[{"role": "user", "content": "hi"}])
        assert result.content == "full"
        assert create.call_count == 2
        # usage comes only from the successful attempt, never double counted
        assert llm.total_prompt_tokens == 7
        assert llm.total_completion_tokens == 2

    def test_server_error_mid_stream_retries(self):
        llm = self._make_llm()
        create = llm.client.chat.completions.create
        create.side_effect = [
            _DyingStream(self._server_error()),
            self._good_stream(),
        ]
        with mock.patch("corecoder.llm.time.sleep"):
            result = llm.chat(messages=[{"role": "user", "content": "hi"}])
        assert result.content == "full"
        assert create.call_count == 2

    def test_client_error_mid_stream_not_retried(self):
        llm = self._make_llm()
        create = llm.client.chat.completions.create
        create.side_effect = [_DyingStream(TestLLMParamFallback._bad_request("nope"))]
        with pytest.raises(BadRequestError):
            llm.chat(messages=[{"role": "user", "content": "hi"}])
        assert create.call_count == 1

    def test_retry_exhausts_and_raises(self):
        llm = self._make_llm()
        create = llm.client.chat.completions.create
        create.side_effect = [
            _DyingStream(self._connection_error()),
            _DyingStream(self._connection_error()),
            _DyingStream(self._connection_error()),
        ]
        from openai import APIConnectionError

        with mock.patch("corecoder.llm.time.sleep"), pytest.raises(APIConnectionError):
            llm.chat(messages=[{"role": "user", "content": "hi"}])
        assert create.call_count == 3


class TestModelFallback:
    def test_create_time_transient_uses_fallback_and_its_price(self):
        selected = []
        llm = LLM(
            model="gpt-4o",
            api_key="sk-test",
            fallback_models=["gpt-4o-mini"],
            on_fallback=selected.append,
        )
        llm.client = mock.Mock()
        create = llm.client.chat.completions.create
        create.side_effect = [
            TestMidStreamRetry._connection_error(),
            TestMidStreamRetry._connection_error(),
            TestMidStreamRetry._connection_error(),
            self._good_stream(),
        ]

        with mock.patch("corecoder.llm.time.sleep"):
            result = llm.chat(messages=[{"role": "user", "content": "hi"}])

        assert result.content == "full"
        assert selected == ["gpt-4o-mini"]
        assert [call.kwargs["model"] for call in create.call_args_list] == [
            "gpt-4o", "gpt-4o", "gpt-4o", "gpt-4o-mini",
        ]
        assert "fallback_models" not in llm.extra
        assert "on_fallback" not in llm.extra
        assert llm.estimated_cost == pytest.approx((7 * 0.15 + 2 * 0.6) / 1_000_000)

    @staticmethod
    def _good_stream():
        from types import SimpleNamespace

        return iter([SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=7, completion_tokens=2),
            choices=[SimpleNamespace(delta=SimpleNamespace(
                content="full", tool_calls=None, reasoning_content=None), finish_reason="stop")],
        )])

    def test_request_error_does_not_try_fallback(self):
        llm = LLM(model="gpt-4o", api_key="sk-test", fallback_models=["gpt-4o-mini"])
        llm.client = mock.Mock()
        create = llm.client.chat.completions.create
        create.side_effect = [
            TestLLMParamFallback._bad_request("unknown request field"),
            TestLLMParamFallback._bad_request("unknown request field"),
        ]

        with pytest.raises(BadRequestError):
            llm.chat(messages=[{"role": "user", "content": "hi"}])

        assert [call.kwargs["model"] for call in create.call_args_list] == ["gpt-4o", "gpt-4o"]

    def test_midstream_exhaustion_does_not_replay_on_another_model(self):
        llm = LLM(model="gpt-4o", api_key="sk-test", fallback_models=["gpt-4o-mini"])
        llm.client = mock.Mock()
        create = llm.client.chat.completions.create
        create.side_effect = [
            _DyingStream(TestMidStreamRetry._connection_error()),
            _DyingStream(TestMidStreamRetry._connection_error()),
            _DyingStream(TestMidStreamRetry._connection_error()),
        ]

        from openai import APIConnectionError

        with mock.patch("corecoder.llm.time.sleep"), pytest.raises(APIConnectionError):
            llm.chat(messages=[{"role": "user", "content": "hi"}])

        assert [call.kwargs["model"] for call in create.call_args_list] == ["gpt-4o"] * 3

    def test_config_reads_ordered_fallback_models(self):
        with mock.patch.dict(
            "os.environ",
            {"CORECODER_FALLBACK_MODELS": " gpt-4o-mini, ,deepseek-chat,"},
            clear=False,
        ):
            assert Config.from_env().fallback_models == ("gpt-4o-mini", "deepseek-chat")

    def test_openai_sdk_rate_limit_then_sse_fallback(self):
        try:
            import httpx
        except ModuleNotFoundError:
            import httpx2 as httpx
        from openai import OpenAI

        requested_models = []

        def provider(request):
            payload = json.loads(request.content)
            requested_models.append(payload["model"])
            if payload["model"] == "gpt-4o":
                return httpx.Response(429, json={"error": {
                    "message": "rate limited", "type": "rate_limit_error",
                }})
            chunks = [
                {"id": "reply", "object": "chat.completion.chunk", "created": 0,
                 "model": "gpt-4o-mini", "choices": [{"index": 0, "delta": {"content": "recovered"}, "finish_reason": "stop"}]},
                {"id": "reply", "object": "chat.completion.chunk", "created": 0,
                 "model": "gpt-4o-mini", "choices": [],
                 "usage": {"prompt_tokens": 7, "completion_tokens": 2}},
            ]
            body = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=body)

        llm = LLM(model="gpt-4o", api_key="sk-test", fallback_models=["gpt-4o-mini"])
        llm.client = OpenAI(
            api_key="sk-test",
            max_retries=0,
            http_client=httpx.Client(transport=httpx.MockTransport(provider)),
        )

        with mock.patch("corecoder.llm.time.sleep"):
            result = llm.chat(messages=[{"role": "user", "content": "hi"}])

        assert result.content == "recovered"
        assert (result.prompt_tokens, result.completion_tokens) == (7, 2)
        assert requested_models == ["gpt-4o", "gpt-4o", "gpt-4o", "gpt-4o-mini"]
