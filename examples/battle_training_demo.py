"""CoreCoder + battle.training Streamable HTTP MCP integration demo.

Validates the Streamable HTTP MCP config (`examples/mcp_battle_training.json`)
and builds standard MCP JSON-RPC 2.0 requests (`initialize`, `tools/list`,
`tools/call`). Runs offline by default; pass `--live` to query
`https://api.battle.training/mcp` directly without an API key.
"""

from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_MCP_URL = "https://api.battle.training/mcp"
CONFIG_PATH = Path(__file__).with_name("mcp_battle_training.json")


def load_mcp_url(config_path: Path = CONFIG_PATH) -> str:
    """Load the battle.training Streamable HTTP MCP URL from config."""
    data = json.loads(config_path.read_text(encoding="utf-8"))
    servers = data.get("mcpServers", {})
    entry = servers.get("battle-training", {})
    url = entry.get("url", "")
    if not isinstance(url, str) or not url.startswith("https://"):
        raise ValueError(f"Invalid battle-training MCP URL in {config_path}: {url!r}")
    return url


def build_jsonrpc_request(method: str, params: dict[str, Any] | None = None, req_id: int = 1) -> dict[str, Any]:
    """Build a JSON-RPC 2.0 payload for Streamable HTTP MCP."""
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": method,
        "params": params or {},
    }


def parse_mcp_response(raw_body: str) -> dict[str, Any]:
    """Parse either plain JSON or SSE `data:` framed MCP responses."""
    text = raw_body.strip()
    for line in text.splitlines():
        if line.startswith("data:"):
            payload = line[5:].strip()
            if payload:
                return json.loads(payload)
    return json.loads(text)


def call_mcp(url: str, method: str, params: dict[str, Any] | None = None, req_id: int = 1) -> dict[str, Any]:
    """Send one Streamable HTTP MCP JSON-RPC call over HTTPS."""
    payload = json.dumps(build_jsonrpc_request(method, params, req_id)).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "CoreCoder-BattleTraining-Demo/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:  # nosec B310 - HTTPS URL validated
        return parse_mcp_response(resp.read().decode("utf-8"))


def run_offline_check() -> None:
    """Verify config and JSON-RPC framing without network access."""
    url = load_mcp_url()
    req = build_jsonrpc_request("tools/call", {"name": "list_ladders", "arguments": {}})
    parsed = parse_mcp_response('event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"tools":[]}}')
    assert url == DEFAULT_MCP_URL
    assert req["method"] == "tools/call"
    assert parsed["id"] == 1
    print(f"Offline check passed for {url}")


def run_live_check() -> None:
    """Query live battle.training Streamable HTTP MCP tools and ladders."""
    url = load_mcp_url()
    tools_resp = call_mcp(url, "tools/list", req_id=1)
    tools = tools_resp.get("result", {}).get("tools", [])
    print(f"Connected to {url}: {len(tools)} MCP tools available")
    ladder_resp = call_mcp(url, "tools/call", {"name": "list_ladders", "arguments": {}}, req_id=2)
    content = ladder_resp.get("result", {}).get("content", [])
    if content:
        print(content[0].get("text", "")[:400])


def main() -> None:
    parser = argparse.ArgumentParser(description="CoreCoder battle.training MCP integration demo")
    parser.add_argument("--live", action="store_true", help="Query https://api.battle.training/mcp live")
    args = parser.parse_args()
    if args.live:
        run_live_check()
    else:
        run_offline_check()


if __name__ == "__main__":
    main()
