<div align="center">

# CoreCoder

**The nanoGPT of coding agents. A 3.7k-line engine inside 8,458 readable lines of pure Python: understand how a coding agent actually works, then fork your own.**

*learn from it · fork it · ship something better*

[中文](README_CN.md) | English | [Source-reading series · 8 bilingual essays](article/00-index_EN.md)

[![PyPI](https://img.shields.io/pypi/v/corecoder)](https://pypi.org/project/corecoder/)
[![Python](https://img.shields.io/badge/python-3.10+-blue)](https://python.org)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Tests](https://github.com/he-yufeng/CoreCoder/actions/workflows/ci.yml/badge.svg)](https://github.com/he-yufeng/CoreCoder/actions)
[![engine](https://img.shields.io/badge/engine-3726_LoC-blue)](article/00-index_EN.md)
[![essays](https://img.shields.io/badge/source--reading-8_bilingual-orange)](article/00-index_EN.md)

</div>

- **Readable end to end.** Read the whole engine in an afternoon, with no magic hidden anywhere you can't follow it.
- **Hackable.** Set a breakpoint on any line, change it, rerun, all on your own machine. It genuinely works, which makes this a living reference rather than a diagram.
- **The gaps are the point.** It deliberately keeps only the minimal core; what's missing isn't half-finished, it's where you branch off and make it your own.

## How it compares

| | CoreCoder | Claude Code | aider | nanoGPT |
|---|---|---|---|---|
| Lines of code | ~3,726 engine / 8,458 total | hundreds of thousands (closed) | tens of thousands of Python | ~600 (two files) |
| Time to read it all | one afternoon | can't (closed) | a few days of slogging | one afternoon |
| Breakpoint, change, rerun? | yes, every line | no | yes, but there's a lot | yes |
| What it's for | understand one, then fork your own | production coding assistant | terminal pair-programming | minimal GPT for teaching |

CoreCoder is the foundation you stand on while learning from production agents, not a competitor in their race.

## What this is

Strip a coding agent down and the core is a `while` loop around a model, plus a few tools that let it act. The hard part is everything the loop has to cope with once it meets the real world. CoreCoder writes that core out honestly in as little code as possible.

The engine (loop, model interface, context, tools, sessions) is 3,726 lines once you drop blank lines and comments. With the outer CLI, config, MCP and packaging, the whole package is 32 files: 8,458 physical lines, 7,393 net. It really runs: it reads and writes files, executes shell, spawns sub-agents, compacts context in three tiers, and reports token and dollar usage. Mutating calls stop for your consent first, and the offline suite runs on Linux, macOS and Windows.

<p align="center">
  <img src="https://raw.githubusercontent.com/he-yufeng/CoreCoder/main/assets/demo-plan-hooks.gif" width="760"
       alt="Plan mode in action: the agent reads fib.py, gets an edit refused while plan mode is on, presents a plan, and only after approval edits, tests, and reports, with Pre/PostToolUse hooks firing around every call.">
</p>

## Run it once first (five minutes before you read)

```bash
git clone https://github.com/he-yufeng/CoreCoder
cd CoreCoder
pip install -e .
```

`pip install corecoder` also works. Give it a model and a key; providers are usually just two environment variables:

| Provider | Example env vars |
|---|---|
| OpenAI (default `gpt-5.5`) | `OPENAI_API_KEY=sk-...` |
| DeepSeek | `OPENAI_API_KEY=sk-... OPENAI_BASE_URL=https://api.deepseek.com CORECODER_MODEL=deepseek-chat` |
| OmniRoute | `OPENAI_API_KEY=your-key OPENAI_BASE_URL=http://localhost:20128/v1 CORECODER_MODEL=auto` |
| Local Ollama | `OPENAI_API_KEY=ollama OPENAI_BASE_URL=http://localhost:11434/v1 CORECODER_MODEL=qwen2.5-coder` |

Fallback chains, saved non-secret provider defaults, local spend ceilings, LiteLLM and reasoning streams are covered in the [reference](docs/REFERENCE.md). A `.env` at the project root is loaded automatically.

```bash
corecoder                                             # interactive REPL
corecoder -p "add error handling to parse_config()"   # one-shot mode, exits when done
corecoder -p "summarize this repo" --yes --json       # one-shot with a JSON result object
corecoder -p "find the retry path" --repo-map         # add a bounded file and symbol map
corecoder -p "review this change" --skill review      # prepend a workspace skill
```

One-shot runs refuse mutating tools unless you pass `--yes` or `--allow-tool`. `--json` writes exactly one object with `ok`, `prompt`, `text`, `model`, `finish_reason`, `error`, `usage` and `tool_calls`; failures still return that object with `ok: false` and a nonzero exit. `--repo-map` adds a bounded static map of the launch directory to the system prompt without reading file bodies. Workspace skills in `.corecoder/skills/<name>/SKILL.md` work through `/skill` in the REPL and through repeatable `--skill NAME` in one-shot runs.

## Read it: the code map

Start from `agent.py`; the rest is short enough to read in a single sitting.

```
corecoder/
├── agent.py        agent loop + parallel tool exec       266 lines   ← start here
├── llm.py          streaming client + retry + cost + budget 483 lines
├── context.py      context compaction and usage estimate  288 lines
├── session.py      save / resume / fork / export / backup / restore / title / pin / tag / delete / prune  1206 lines
├── permissions.py  consent for mutating tools             173 lines
├── hooks.py        Pre/PostToolUse shell hooks            103 lines
├── shell.py        POSIX shell routing (Git Bash on Windows) 61 lines
├── mcp.py          MCP tools, resources, prompt templates  434 lines
├── mcp_http.py     remote Streamable HTTP transport       229 lines
├── prompt.py       system prompt                           63 lines
├── instructions.py CORECODER.md loading                    50 lines
├── skills.py       workspace SKILL.md loading              81 lines
├── repomap.py      bounded file and symbol map for --repo-map 185 lines
├── cli.py          REPL + slash commands + one-shot       1774 lines
├── config.py       saved provider defaults + env config   193 lines
├── doctor.py       offline setup diagnostics              349 lines
├── pricing.py      inspect and edit price overrides       156 lines
├── checkpoints.py  /undo snapshot and restore              161 lines
├── demo.py         offline end-to-end demo                 101 lines
└── tools/
    ├── bash.py       shell + dangerous-command gate + cd  203 lines
    ├── edit.py       unique-match search/replace + diff   117 lines
    ├── grep.py       content search                        93 lines
    ├── glob_tool.py  filename matching                     52 lines
    ├── read.py       file read                             56 lines
    ├── write.py      file write                            48 lines
    ├── todo.py       agent-maintained task checklist       79 lines
    ├── agent.py      sub-agent teams + isolation          244 lines
    ├── claude_mem.py opt-in Claude-Mem memory client     1136 lines
    └── base.py       tool base class                       32 lines
examples/
├── plan_hooks_demo.py  offline plan mode + hooks demo (no API key)
└── multi_agent_demo.py  offline three-role parallel demo (no API key)
```

The eight tools are `bash`, `read_file`, `write_file`, `edit_file`, `glob`, `grep`, `todo_write` and `agent`. An optional `~/.corecoder/mcp.json` adds `mcp__*` tools, and setting `CORECODER_CLAUDE_MEM=1` enables the opt-in `claude_mem` tool for progressive cross-session recall and sanitized saves against a local Claude-Mem worker.

## A `while` loop is the whole agent

```python
# corecoder/agent.py · the main loop (trimmed skeleton)
def chat(self, user_input):
    self.messages.append(user_input)

    for _ in range(self.max_rounds):                   # bounded, so it can't run away
        reply = self.llm.chat(self.messages, self.tools)   # ask the model what to do next
        if not reply.tool_calls:                       # model wants no more tools
            return reply.text                          #   -> done, hand the answer back
        results = run_parallel(reply.tool_calls)       # tools requested -> run in parallel
        self.messages += results                       # feed results back, loop again

    return "(hit the round limit)"
```

Almost everything else in CoreCoder cleans up what happens when that loop meets reality:

- **`edit_file` uses a unique search match, not line numbers.** No match returns the file start for re-anchoring; several matches ask for more context. A successful edit returns a diff.
- **Context yields in three tiers, cheapest first.** At 50% it trims long tool outputs, at 70% it summarizes older turns while keeping recent ones verbatim, and only at 90% does it hard-collapse. Each pass carries the earlier summary forward instead of summarizing summaries.
- **Sub-agents are constrained by their toolset.** `coder` removes only recursive spawning; `research` keeps only read-only tools. Teams of one to eight workers run up to four at a time, return reports in input order, and can declare `depends_on` for sequential branches without adding an orchestration framework.

## The source-reading series · 8 bilingual essays

One intro plus eight parts, each in Chinese and English, tracing every decision to the actual lines: [start with the index](article/00-index_EN.md).

## Fork it, build something better

- Swap in a model: `llm.py` (483 lines) owns provider adaptation.
- Add a tool against `tools/base.py` (32 lines); essay 02 walks through the first one.
- Rewrite the system prompt in `prompt.py` (63 lines).
- Use it as a library:

```python
from corecoder import Agent, LLM

llm = LLM(model="deepseek-chat", api_key="sk-...", base_url="https://api.deepseek.com")
print(Agent(llm=llm).chat("find every TODO comment in this project and list them"))
```

Extension points and design boundaries are in the [reference](docs/REFERENCE.md#extension-points) and essay 07.

## Command and extension reference

Full documentation for sessions, prune and backup, checkpoints, usage and pricing, permissions, plan mode, project instructions, workspace skills, hooks and MCP lives in [docs/REFERENCE.md](docs/REFERENCE.md).

## Related Projects

- **[RepoWiki](https://github.com/he-yufeng/RepoWiki)** · generate a guided wiki and reading path for an unfamiliar codebase.
- **[FindJobs-Agent](https://github.com/he-yufeng/FindJobs-Agent)** · rank job postings against a resume and run mock interviews.
- **[ContractGuard](https://github.com/he-yufeng/ContractGuard)** · read contracts and flag risky clauses.
- **[GitSense](https://github.com/he-yufeng/GitSense)** · find open-source issues worth contributing to.
- **[CodeABC](https://github.com/he-yufeng/CodeABC)** · explain codebases for non-programmers.

## Contributing / License

Before sending anything, run `pytest tests/ -q`, `ruff check corecoder tests`, and `python -m compileall -q corecoder tests`. MIT licensed: fork it, learn from it, ship something better.

By [Yufeng He](https://github.com/he-yufeng), formerly at Moonshot AI (Kimi). Earlier [Claude Code source analysis](article/claude-code-source-analysis.md) was the hands-on counterpart: that one walks through reading it, this one through rebuilding it.

CoreCoder was formerly NanoCoder; old links redirect here automatically.
