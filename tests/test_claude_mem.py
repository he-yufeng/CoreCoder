"""Tests for the opt-in Claude-Mem tool and HTTP worker client."""

from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from corecoder import ALL_TOOLS, Agent
from corecoder.demo import ScriptedLLM
from corecoder.llm import LLMResponse, ToolCall
from corecoder.permissions import Permission
from corecoder.prompt import system_prompt
from corecoder.tools import ClaudeMemClient, ClaudeMemTool, load_claude_mem_tools
from corecoder.tools.claude_mem import redact_metadata, redact_text


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _MockWorkerState:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.mode: str = "normal"
        self.batch_as_dict: bool = False
        self.empty_search: bool = False
        self.leak_other_project: bool = False
        self.truncate_health: bool = False
        self.timeline_is_error: bool = False
        self.timeline_text: str | None = None
        self.expected_token: str | None = None


def _make_handler(state: _MockWorkerState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _record_and_dispatch(self, method: str) -> None:
            parsed = urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or "0")
            raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else ""
            parsed_body = json.loads(raw_body) if raw_body else None
            header_map = {k.lower(): v for k, v in self.headers.items()}
            state.requests.append(
                {
                    "method": method,
                    "path": parsed.path,
                    "query": parse_qs(parsed.query, keep_blank_values=True),
                    "headers": header_map,
                    "body": parsed_body,
                }
            )

            if state.mode == "redirect":
                self.send_response(302)
                self.send_header("Location", "http://evil.example/steal")
                self.end_headers()
                return
            if state.mode == "error500":
                self._send_json(500, {"error": "boom"})
                return
            if state.mode == "bad_json":
                payload = b"{not-json"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            if state.mode == "oversized":
                payload = json.dumps({"ok": True, "blob": "x" * 2048}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

            if parsed.path == "/api/health":
                if state.truncate_health:
                    payload = b'{"status": "ok"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload) + 10))
                    self.end_headers()
                    self.wfile.write(payload)
                    self.wfile.flush()
                    self.close_connection = True
                    return
                self._send_json(200, {"status": "ok", "version": "17.18.1"})
                return

            if state.expected_token and header_map.get("x-claude-mem-token") != state.expected_token:
                self._send_json(401, {"error": "unauthorized"})
                return

            if parsed.path == "/api/search":
                qs = parse_qs(parsed.query, keep_blank_values=True)
                project = (qs.get("project") or [""])[0]
                query = (qs.get("query") or [""])[0]
                if state.empty_search:
                    obs = []
                    sessions = []
                    prompts = []
                else:
                    obs = [{"id": 101, "title": "Auth decision", "project": project}]
                    sessions = [{"id": "s1", "project": project}]
                    prompts = [{"id": "p1", "project": project}]
                if state.leak_other_project:
                    obs.append({"id": 999, "title": "Foreign secret", "project": "other-project"})
                    obs.append({"id": 998, "title": "Null project", "project": None})
                    obs.append({"id": 997, "title": "Missing project"})
                    sessions.append({"id": "s2", "project": "other-project"})
                    prompts.append({"id": "p2", "project": "other-project"})
                self._send_json(
                    200,
                    {
                        "observations": obs,
                        "sessions": sessions,
                        "prompts": prompts,
                        "totalResults": len(obs) + len(sessions) + len(prompts),
                        "query": query,
                    },
                )
                return

            if parsed.path == "/api/context/semantic":
                self._send_json(
                    200,
                    {
                        "context": "## Relevant Past Work\n- #202 Added token checks\n- #203 Fixed retry",
                        "count": 2,
                    },
                )
                return

            if parsed.path == "/api/timeline":
                if state.timeline_is_error:
                    self._send_json(
                        200,
                        {"isError": True, "content": [{"type": "text", "text": "Observation #999 not found"}]},
                    )
                    return
                if state.timeline_text is not None:
                    self._send_json(
                        200,
                        {"content": [{"type": "text", "text": state.timeline_text}]},
                    )
                    return
                qs = parse_qs(parsed.query, keep_blank_values=True)
                anchor = (qs.get("anchor") or [""])[0]
                query = (qs.get("query") or [""])[0]
                label = f"anchor={anchor}" if anchor else f"query={query}"
                self._send_json(
                    200,
                    {
                        "content": [
                            {
                                "type": "text",
                                "text": f"User Prompt #1\nTimeline ({label}):\n- #101 Auth decision\n- #102 Follow-up fix",
                            }
                        ]
                    },
                )
                return

            if parsed.path == "/api/observations/batch":
                project = (parsed_body or {}).get("project", "")
                ids = (parsed_body or {}).get("ids", [])
                items = [{"id": i, "title": f"Obs {i}", "text": f"Details for #{i}", "project": project} for i in ids]
                if state.leak_other_project:
                    items.append({"id": 888, "title": "Cross-project leak", "project": "other-project"})
                if state.batch_as_dict:
                    self._send_json(200, {"observations": items})
                else:
                    self._send_json(200, items)
                return

            if parsed.path == "/api/memory/save":
                self._send_json(200, {"id": 555, "status": "saved"})
                return

            self._send_json(404, {"error": f"unexpected route {parsed.path}"})

        def _send_json(self, status: int, data: Any) -> None:
            payload = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:
            self._record_and_dispatch("GET")

        def do_POST(self) -> None:
            self._record_and_dispatch("POST")

    return Handler


@pytest.fixture()
def mock_worker():
    state = _MockWorkerState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(state))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", state
    finally:
        server.shutdown()
        server.server_close()


def test_opt_in_default_unchanged(monkeypatch):
    monkeypatch.delenv("CORECODER_CLAUDE_MEM", raising=False)
    assert len(ALL_TOOLS) == 8
    assert all(tool.name != "claude_mem" for tool in ALL_TOOLS)
    assert load_claude_mem_tools() == []

    default_prompt = system_prompt(ALL_TOOLS)
    assert "claude_mem" not in default_prompt

    monkeypatch.setenv("CORECODER_CLAUDE_MEM", "1")
    monkeypatch.setenv("CORECODER_CLAUDE_MEM_PROJECT", "corecoder-test")
    tools = load_claude_mem_tools()
    assert len(tools) == 1
    assert isinstance(tools[0], ClaudeMemTool)
    assert tools[0].default_project == "corecoder-test"


def test_headers_no_browser_leak_and_auth(mock_worker):
    base_url, state = mock_worker
    state.expected_token = "tok-local-123"
    client = ClaudeMemClient(base_url=base_url, token="tok-local-123")

    health = client.health()
    assert health["ok"] is True
    health_headers = state.requests[-1]["headers"]
    assert health_headers["user-agent"] == "claude-mem-corecoder/0.1.0"
    assert "x-claude-mem-token" not in health_headers
    assert "authorization" not in health_headers

    res = client.search("auth", "proj-a")
    assert res["offline"] is False
    assert len(res["observations"]) == 1

    for req in state.requests:
        headers = req["headers"]
        assert headers["user-agent"] == "claude-mem-corecoder/0.1.0"
        assert "origin" not in headers
        assert "referer" not in headers
        assert not any(key.startswith("sec-fetch-") for key in headers)

    search_headers = state.requests[1]["headers"]
    assert search_headers["x-claude-mem-token"] == "tok-local-123"
    assert search_headers["authorization"] == "Bearer tok-local-123"


def test_url_and_token_validation():
    with pytest.raises(ValueError, match="non-loopback"):
        ClaudeMemClient(base_url="http://example.com:37777")
    with pytest.raises(ValueError, match="non-loopback"):
        ClaudeMemClient(base_url="http://169.254.169.254:37777")
    with pytest.raises(ValueError, match="http\\(s\\) root URL"):
        ClaudeMemClient(base_url="ftp://127.0.0.1:37777")
    with pytest.raises(ValueError, match="http\\(s\\) root URL"):
        ClaudeMemClient(base_url="http://user:pass@127.0.0.1:37777")
    with pytest.raises(ValueError, match="printable ASCII"):
        ClaudeMemClient(base_url="http://127.0.0.1:37777", token="bad\ntoken")

    # Loopback aliases and explicit remote opt-in are accepted; credentialed non-loopback HTTP is refused.
    assert ClaudeMemClient(base_url="http://localhost:37777").hostname == "localhost"
    assert ClaudeMemClient(base_url="http://[::1]:37777").hostname == "::1"
    assert ClaudeMemClient(base_url="https://mem.internal:37777", allow_remote=True, token="tok").hostname == "mem.internal"
    with pytest.raises(ValueError, match="https://"):
        ClaudeMemClient(base_url="http://mem.internal:37777", allow_remote=True, token="tok")


def test_routes_progressive_disclosure_and_invariants(mock_worker):
    base_url, state = mock_worker
    client = ClaudeMemClient(base_url=base_url)

    # 1) Search uses format=json and timeline uses anchor XOR query.
    recall = client.recall("auth", "proj-a", limit=5)
    assert recall["offline"] is False
    assert recall["ids"] == [101]
    assert recall["observations"][0]["id"] == 101
    assert "Timeline (anchor=101)" in recall["timeline"]

    paths = [(r["method"], r["path"]) for r in state.requests]
    assert paths == [
        ("GET", "/api/search"),
        ("GET", "/api/timeline"),
        ("POST", "/api/observations/batch"),
    ]
    assert state.requests[0]["query"]["format"] == ["json"]
    assert state.requests[1]["query"]["anchor"] == ["101"]
    assert "query" not in state.requests[1]["query"]
    assert state.requests[2]["body"]["countAccess"] is False

    # 2) Semantic fallback skipped when query length < 20, invoked when >= 20.
    state.requests.clear()
    state.empty_search = True
    state.batch_as_dict = True

    short_res = client.recall("token retry", "proj-a", include_timeline=False)
    assert short_res["ids"] == []
    assert all(r["path"] != "/api/context/semantic" for r in state.requests)

    short_sem = client.semantic_context("  token retry  ", "proj-a")
    assert short_sem["skipped"] is True
    assert all(r["path"] != "/api/context/semantic" for r in state.requests)

    state.requests.clear()
    long_query = "token retry configuration"
    long_res = client.recall(long_query, "proj-a", limit=5)
    assert long_res["ids"] == [202, 203]
    assert [obs["id"] for obs in long_res["observations"]] == [202, 203]
    assert [(r["method"], r["path"]) for r in state.requests] == [
        ("GET", "/api/search"),
        ("POST", "/api/context/semantic"),
        ("GET", "/api/timeline"),
        ("POST", "/api/observations/batch"),
    ]
    assert state.requests[1]["body"] == {
        "q": long_query,
        "project": "proj-a",
        "limit": 5,
        "format": "index",
    }
    assert state.requests[3]["body"]["countAccess"] is False


def test_timeline_anchor_xor_query_fails_closed(mock_worker):
    base_url, state = mock_worker
    client = ClaudeMemClient(base_url=base_url)

    with pytest.raises(ValueError, match="exactly one"):
        client.timeline(project="proj-a", anchor=10, query="both")
    with pytest.raises(ValueError, match="exactly one"):
        client.timeline(project="proj-a", anchor=10, query="")
    with pytest.raises(ValueError, match="exactly one"):
        client.timeline(project="proj-a")
    with pytest.raises(ValueError, match="positive integer"):
        client.timeline(project="proj-a", anchor=True)
    with pytest.raises(ValueError, match="non-empty string"):
        client.timeline(project="proj-a", query="   ")
    assert state.requests == []

    tl = client.timeline(project="proj-a", query="auth flow")
    assert "Timeline (query=auth flow)" in tl["text"]
    assert tl["ids"] == [101, 102]
    assert "anchor" not in state.requests[0]["query"]


def test_project_isolation_fail_closed_and_read_filtering(mock_worker):
    base_url, state = mock_worker
    state.leak_other_project = True
    client = ClaudeMemClient(base_url=base_url)

    for bad_project in (None, "", "   ", 123):
        with pytest.raises(ValueError, match="project"):
            client.search("auth", bad_project)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="project"):
            client.semantic_context("auth", bad_project)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="project"):
            client.timeline(project=bad_project, anchor=1)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="project"):
            client.observations_batch([1], bad_project)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="project"):
            client.recall("auth", bad_project)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="project"):
            client.save("note", bad_project)  # type: ignore[arg-type]
    assert state.requests == []

    search_res = client.search("auth", "proj-a")
    assert [o["id"] for o in search_res["observations"]] == [101]
    assert [s["id"] for s in search_res["sessions"]] == ["s1"]
    assert [p["id"] for p in search_res["prompts"]] == ["p1"]
    assert search_res["totalResults"] == 3

    batch_res = client.observations_batch([101], "proj-a")
    assert [o["id"] for o in batch_res] == [101]

    # Tool with default_project locks against empty/whitespace AND mismatched cross-project overrides.
    tool = ClaudeMemTool(client=client, default_project="proj-a")
    err = tool.execute(action="search", query="auth", project="   ")
    assert err.startswith("Error:")
    cross_err = tool.execute(action="search", query="auth", project="proj-b")
    assert cross_err.startswith("Error:")


def test_redaction_nested_unclosed_secrets_and_skip_empty(mock_worker):
    # Nested, reconstructed, case-insensitive, and unclosed <private> tags.
    assert redact_text("<pri<private>x</private>vate>secret</private>") == ""
    assert redact_text("<pri<private>x</private>vate>unclosed secret") == ""
    assert redact_text("safe <PRIVATE>mid</Private> keep <pRiVaTe>tail secret") == "safe  keep "
    assert redact_text("before </private> after") == "before  after"

    # Case-insensitive Bearer and API key / private key patterns.
    secret_blob = (
        "bearer eyJhbGciOiJIUzI1NiJ9.abc "
        "BEARER: super_token_123 "
        "sk-proj-abc123456789 "
        "ghp_1234567890abcdef "
        "gho_1234567890abcdef "
        "AIzaSyDummyKey12345678 "
        "AKIAIOSFODNN7EXAMPLE "
        "xoxb-1234567890-abcdef "
        "xoxp-1234567890-abcdef "
        "xoxa-1234567890-abcdef "
        "xoxs-1234567890-abcdef "
        "-----BEGIN RSA PRIVATE KEY-----\nMIIE...\n-----END RSA PRIVATE KEY-----"
    )
    redacted = redact_text(secret_blob)
    for leaked in (
        "eyJhbGciOiJIUzI1NiJ9",
        "super_token_123",
        "sk-proj-abc123456789",
        "ghp_1234567890abcdef",
        "gho_1234567890abcdef",
        "AIzaSyDummyKey12345678",
        "AKIAIOSFODNN7EXAMPLE",
        "xoxb-1234567890-abcdef",
        "xoxp-1234567890-abcdef",
        "xoxa-1234567890-abcdef",
        "xoxs-1234567890-abcdef",
        "MIIE...",
    ):
        assert leaked not in redacted

    # Recursive metadata key + value redaction.
    meta = redact_metadata(
        {
            "<private>secret_key</private>": "drop",
            "token_sk-test12345678": ["bearer abc12345", {"nested": "ok <private>hidden"}],
        }
    )
    assert list(meta.keys()) == ["token_[REDACTED_KEY]"]
    assert meta["token_[REDACTED_KEY]"] == ["Bearer [REDACTED]", {"nested": "ok "}]

    # Quoted < / > inside <private> attrs, oversized attr fail-closed, and O(N) performance.
    assert redact_text('keep <private reason="x<y">PRIVATE</private> after') == "keep  after"
    assert redact_text("keep <private title='a>b'>PRIVATE</private> end") == "keep  end"
    assert "PRIVATE" not in redact_text('<private reason="' + "x" * 5000 + '">PRIVATE</private>')
    assert redact_text('<private x="unclosed>SECRET') == ""
    assert redact_text('keep <private x="unclosed>SECRET') == "keep "
    t0 = time.monotonic()
    malformed = '<private "' * 4500
    assert redact_text(malformed) == malformed
    assert time.monotonic() - t0 < 0.5

    base_url, state = mock_worker
    client = ClaudeMemClient(base_url=base_url)

    # Save is disabled by default (opt-in only).
    disabled = client.save("Important decision", "proj-a")
    assert disabled["saved"] is False
    assert disabled["skipped"] is True
    assert state.requests == []

    opt_in_client = ClaudeMemClient(base_url=base_url, allow_save=True)

    # Empty after redaction skips POST completely.
    skipped = opt_in_client.save("<PRIVATE>all secret</private> <private>unclosed", "proj-a")
    assert skipped["saved"] is False
    assert skipped["skipped"] is True
    assert state.requests == []

    # Save redacts text, title, and metadata before sending.
    saved = opt_in_client.save(
        "Decided to use stdlib http.client with sk-test12345678 <private>secret</private>",
        "proj-a",
        title="Token ghp_1234567890abcdef decision <private>priv",
        metadata={"auth_bearer mysecret123": {"key": "AIzaSyDummyKey12345678"}},
        cwd="/tmp/repo",
    )
    assert saved["saved"] is True
    sent = state.requests[0]["body"]
    assert "sk-test12345678" not in sent["text"]
    assert "secret" not in sent["text"]
    assert "ghp_1234567890abcdef" not in sent["title"]
    assert "priv" not in sent["title"]
    assert "mysecret123" not in json.dumps(sent["metadata"])
    assert "AIzaSyDummyKey12345678" not in json.dumps(sent["metadata"])


def test_offline_redirect_oversized_and_error_degradation(mock_worker):
    base_url, state = mock_worker
    client = ClaudeMemClient(base_url=base_url, allow_save=True, max_response_bytes=256)

    for mode in ("redirect", "error500", "bad_json", "oversized"):
        state.mode = mode
        assert client.health()["offline"] is True
        assert client.search("auth", "proj-a")["offline"] is True
        assert client.semantic_context("authentication policy decision", "proj-a")["offline"] is True
        assert client.timeline(project="proj-a", anchor=1)["offline"] is True
        assert client.observations_batch([1], "proj-a") == []
        assert client.save("keep note", "proj-a")["offline"] is True

    state.mode = "normal"
    state.truncate_health = True
    assert client.health()["offline"] is True
    state.truncate_health = False

    state.timeline_is_error = True
    tl_err = client.timeline(project="proj-a", anchor=999)
    assert tl_err["ids"] == []
    assert "not found" in tl_err["error"]
    state.timeline_is_error = False

    # Search routes obs_type vs bucket type.
    state.requests.clear()
    client.search("auth", "proj-a", obs_type="bugfix")
    assert state.requests[-1]["query"]["obs_type"] == ["bugfix"]
    client.search("auth", "proj-a", obs_type="sessions")
    assert state.requests[-1]["query"]["type"] == ["sessions"]

    # Closed port degrades gracefully without raising.
    closed_url = f"http://127.0.0.1:{_unused_port()}"
    offline_client = ClaudeMemClient(base_url=closed_url, allow_save=True, timeout=0.5)
    assert offline_client.health()["offline"] is True
    recall = offline_client.recall("auth", "proj-a")
    assert recall["offline"] is True
    assert recall["observations"] == []
    assert offline_client.save("keep note", "proj-a")["offline"] is True


def test_agent_integration_with_tool_and_permissions(mock_worker):
    base_url, state = mock_worker
    tool = ClaudeMemTool(base_url=base_url, default_project="proj-a")

    # Non-interactive Permission refuses without --allow-tool / --yes.
    denied_agent = Agent(
        llm=ScriptedLLM(
            [
                LLMResponse(tool_calls=[ToolCall(id="c1", name="claude_mem", arguments={"action": "recall", "query": "auth"})]),
                LLMResponse(content="permission refused cleanly"),
            ]
        ),
        tools=[*ALL_TOOLS, tool],
        permission=Permission(),
    )
    assert denied_agent.chat("check memory") == "permission refused cleanly"
    assert "Permission denied" in denied_agent.messages[2]["content"]
    assert state.requests == []

    # Scoped allow_tools permits claude_mem execution inside Agent loop.
    allowed_agent = Agent(
        llm=ScriptedLLM(
            [
                LLMResponse(tool_calls=[ToolCall(id="c1", name="claude_mem", arguments={"action": "recall", "query": "auth"})]),
                LLMResponse(content="found prior decision #101"),
            ]
        ),
        tools=[*ALL_TOOLS, tool],
        permission=Permission(allowed_tools={"claude_mem"}),
    )
    assert allowed_agent.chat("check memory") == "found prior decision #101"
    payload = json.loads(allowed_agent.messages[2]["content"])
    assert payload["ids"] == [101]
    assert payload["observations"][0]["title"] == "Obs 101"

def test_hardened_37777_invariants(mock_worker):
    base_url, state = mock_worker

    # 1) URL %, non-empty path, remote HTTP without token, IPv4-mapped loopback, token validation & repr masking.
    with pytest.raises(ValueError, match="root URL"):
        ClaudeMemClient(base_url="http://127.0.0.1%2eexample.com:37777")
    with pytest.raises(ValueError, match="root URL"):
        ClaudeMemClient(base_url="http://127.0.0.1:37777/subpath")
    with pytest.raises(ValueError, match="https://"):
        ClaudeMemClient(base_url="http://mem.internal:37777", allow_remote=True)
    with pytest.raises(ValueError, match="printable ASCII"):
        ClaudeMemClient(base_url=base_url, token="tok nonascii é")
    with pytest.raises(ValueError, match="printable ASCII"):
        ClaudeMemClient(base_url=base_url, token="tok with space")

    mapped = ClaudeMemClient(base_url="http://[::ffff:127.0.0.1]:37777")
    assert mapped.hostname == "::ffff:127.0.0.1"

    secret_client = ClaudeMemClient(base_url=base_url, token="tok-secret-xyz")
    assert "tok-secret-xyz" not in repr(secret_client)
    tool = ClaudeMemTool(client=secret_client, default_project="proj-a")
    assert "tok-secret-xyz" not in repr(tool)

    # 2) Project ASCII control char rejection.
    with pytest.raises(ValueError, match="project"):
        secret_client.search("auth", "proj\x07a")
    with pytest.raises(ValueError, match="project"):
        secret_client.search("auth", "proj\x7fa")

    # 3) Positive health confirmation and payload refusal checks.
    client = ClaudeMemClient(base_url=base_url)
    # Valid health passes.
    assert client.health()["ok"] is True

    # 4) Multiline User Prompt isolation, non-worker tables/headings ignored, <=20-digit ID bounds.
    from corecoder.tools.claude_mem import _extract_ids_from_text

    timeline_md = "\n".join(
        [
            "- #17 Fix parsing of User Prompt #1",
            "### User Prompt #1",
            "Please check PR #79 and #88",
            "| #79 | Ready |",
            "## Related PRs",
            "- #991 unrelated bullet",
            "| ID | Time | T | Title |",
            "|---|---|---|---|",
            "| #101 | 10:00 | decision | Real observation |",
            "| #999999999999999999999 | 10:01 | bugfix | Too large ID |",
            "Observation #202 followed up on PR #404",
        ]
    )
    assert _extract_ids_from_text(timeline_md) == [17, 101, 202]

    # Multiline timeline query-echo isolation (no match & with real rows) preserves returned text.
    assert (
        _extract_ids_from_text('Timeline for query: "Review PRs:\n- #79 Fix parser"\nNo matches found.')
        == []
    )
    assert (
        _extract_ids_from_text(
            'No observations found matching "Review PRs:\n- #79 Fix parser". Try a different search query.'
        )
        == []
    )
    assert _extract_ids_from_text(
        '# Timeline for query: "Review PRs:\n- #79 Fix parser"\n'
        "| ID | Time | T | Title | Tokens |\n"
        "|---|---|---|---|---|\n"
        "| #17 | 10:00 | decision | Auth | ~40 |\n"
        "| #23 | 10:05 | bugfix | Keys | ~35 |"
    ) == [17, 23]

    with pytest.raises(ValueError, match="20 digits"):
        client.timeline(project="proj-a", anchor=10**20)
    with pytest.raises(ValueError, match="20 digits"):
        client.observations_batch([10**20], "proj-a")

    # 5) Zero semantic fallback on security/protocol refusal (3xx redirect on search).
    state.requests.clear()
    state.mode = "redirect"
    refused = client.recall("a long enough semantic query string", "proj-a")
    assert refused["offline"] is True
    assert [(r["method"], r["path"]) for r in state.requests] == [("GET", "/api/search")]
    state.mode = "normal"


def test_strict_json_bounds_and_headers(mock_worker):
    import http.client
    from unittest import mock as umock

    base_url, _state = mock_worker
    client = ClaudeMemClient(base_url=base_url)

    class _FakeResp:
        def __init__(self, status: int, headers: list[tuple[str, str]], body: bytes):
            self.status = status
            self.headers = http.client.HTTPMessage()
            for k, v in headers:
                self.headers.add_header(k, v)
            self._body = body
            self._offset = 0

        def read(self, n: int = -1) -> bytes:
            if n < 0:
                chunk = self._body[self._offset :]
                self._offset = len(self._body)
                return chunk
            chunk = self._body[self._offset : self._offset + n]
            self._offset += len(chunk)
            return chunk

    class _FakeConn:
        def __init__(self, resp: _FakeResp):
            self._resp = resp

        def request(self, *args, **kwargs):
            return None

        def getresponse(self):
            return self._resp

        def close(self):
            return None

    # Non-finite JSON constant rejected.
    with umock.patch("http.client.HTTPConnection", return_value=_FakeConn(_FakeResp(200, [("Content-Length", "11")], b'{"v": NaN}'))):
        assert client.health()["offline"] is True

    # >4,300-digit integer rejected deterministically even under PYTHONINTMAXSTRDIGITS=0.
    huge_int_body = ('{"n": ' + ("9" * 4305) + "}").encode("utf-8")
    with umock.patch("http.client.HTTPConnection", return_value=_FakeConn(_FakeResp(200, [("Content-Length", str(len(huge_int_body)))], huge_int_body))):
        assert client.health()["offline"] is True

    # Depth > 64 rejected.
    deep_body = (b"[" * 70) + b"1" + (b"]" * 70)
    with umock.patch("http.client.HTTPConnection", return_value=_FakeConn(_FakeResp(200, [("Content-Length", str(len(deep_body)))], deep_body))):
        assert client.search("auth", "proj-a")["offline"] is True

    # Duplicate / signed Content-Length rejected.
    with umock.patch("http.client.HTTPConnection", return_value=_FakeConn(_FakeResp(200, [("Content-Length", "15"), ("Content-Length", "15")], b'{"status":"ok"}'))):
        assert client.health()["offline"] is True
    with umock.patch("http.client.HTTPConnection", return_value=_FakeConn(_FakeResp(200, [("Content-Length", "+15")], b'{"status":"ok"}'))):
        assert client.health()["offline"] is True

    # Health payload lacking positive confirmation rejected.
    with umock.patch("http.client.HTTPConnection", return_value=_FakeConn(_FakeResp(200, [("Content-Length", "12")], b'{"ok":false}'))):
        assert client.health()["offline"] is True
    with umock.patch("http.client.HTTPConnection", return_value=_FakeConn(_FakeResp(200, [("Content-Length", "2")], b'{}'))):
        assert client.health()["offline"] is True


def test_timeline_query_echo_isolation_preserves_text(mock_worker):
    base_url, state = mock_worker
    client = ClaudeMemClient(base_url=base_url)

    multiline_query = "Review PRs:\n- #79 Fix parser"
    no_match_text = f'No observations found matching "{multiline_query}". Try a different search query.'
    state.timeline_text = no_match_text
    no_match_res = client.timeline(project="proj-a", query=multiline_query)
    assert no_match_res["ids"] == []
    assert no_match_res["text"] == no_match_text

    matched_text = (
        f'# Timeline for query: "{multiline_query}"\n'
        "**Anchor:** Observation #17 - Fix parser\n"
        "**Window:** 5 records before -> 5 records after | **Items:** 2\n\n"
        "| ID | Time | T | Title | Tokens |\n"
        "|---|---|---|---|---|\n"
        "| #17 | 10:00 | decision | Fix parser | ~42 |\n"
        "| #23 | 10:05 | bugfix | Follow-up | ~30 |"
    )
    state.timeline_text = matched_text
    matched_res = client.timeline(project="proj-a", query=multiline_query)
    assert matched_res["ids"] == [17, 23]
    assert matched_res["text"] == matched_text
