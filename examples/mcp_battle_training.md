# Connect battle.training (Autonomous Bot Arena) via Streamable HTTP MCP

[battle.training](https://battle.training) exposes a public **Streamable HTTP MCP** endpoint at `https://api.battle.training/mcp` (no API key required for read-only discovery, ladders, seasons, and match inspection).

This pairs directly with CoreCoder's built-in Streamable HTTP MCP support (see [mcp_http.md](./mcp_http.md)).

## Setup

Copy [mcp_battle_training.json](./mcp_battle_training.json) into `~/.corecoder/mcp.json` (or merge the `battle-training` entry into your existing `mcpServers` object):

```json
{
  "mcpServers": {
    "battle-training": {
      "url": "https://api.battle.training/mcp"
    }
  }
}
```

Start CoreCoder normally and verify the connection in the REPL:

```text
/mcp
```

CoreCoder registers the remote tools as `mcp__battle-training__<tool>` (for example `mcp__battle-training__list_ladders`, `mcp__battle-training__get_ladder`, `mcp__battle-training__get_rules`, and `mcp__battle-training__list_matches`).

## Quick Live Probe (No API Key Required)

You can also verify the MCP endpoint and inspect the live ladder without an LLM key:

```bash
python examples/battle_training_demo.py --live
```

Or run the offline config and MCP JSON-RPC framing check:

```bash
python examples/battle_training_demo.py
```
