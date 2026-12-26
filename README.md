<div align="center">

# CoreCoder

**The nanoGPT of coding agents. A 3.5k-line engine inside 8,122 readable lines of pure Python: understand how a coding agent actually works, then fork your own.**

*learn from it · fork it · ship something better*

[中文](README_CN.md) | English | [Source-reading series · 8 bilingual essays](article/00-index_EN.md)

[![PyPI](https://img.shields.io/pypi/v/corecoder)](https://pypi.org/project/corecoder/)
[![Python](https://img.shields.io/badge/python-3.10+-blue)](https://python.org)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Tests](https://github.com/he-yufeng/CoreCoder/actions/workflows/ci.yml/badge.svg)](https://github.com/he-yufeng/CoreCoder/actions)
[![engine](https://img.shields.io/badge/engine-3474_LoC-blue)](article/00-index_EN.md)
[![essays](https://img.shields.io/badge/source--reading-8_bilingual-orange)](article/00-index_EN.md)

</div>

- **Readable end to end.** Read the whole engine in an afternoon, with no magic hidden anywhere you can't follow it.
- **Hackable.** Set a breakpoint on any line, change it, rerun, all on your own machine. It genuinely works, which makes this a living reference rather than a diagram.
- **The gaps are the point.** It deliberately keeps only the minimal core; what's missing isn't half-finished, it's where you branch off and make it your own.

## How it compares

| | CoreCoder | Claude Code | aider | nanoGPT |
|---|---|---|---|---|
| Lines of code | ~3,474 engine / 8,122 total | hundreds of thousands (closed) | tens of thousands of Python | ~600 (two files) |
| Time to read it all | one afternoon | can't (closed) | a few days of slogging | one afternoon |
| Breakpoint, change, rerun? | yes, every line | no | yes, but there's a lot | yes |
| What it's for | understand one, then fork your own | production coding assistant | terminal pair-programming | minimal GPT for teaching |

The nanoGPT column is there as a reference point: minimal, readable, but it teaches you to train a GPT. CoreCoder is after the same thing, only the subject is an agent that actually edits code. Sitting it next to Claude Code and aider isn't about competing for their users. CoreCoder is the foundation you stand on while you learn from them and get going; it isn't in the same race.

## What this is

I've always felt coding agents get talked about as if they were arcane. Strip a tool like Claude Code or Cursor all the way down and the core is a `while` loop wrapped around a large model, plus seven or eight tools that let it actually do things. The hard part was never the loop; it's everything the loop has to cope with once it meets the real world. CoreCoder is the minimal version that writes that core out honestly.

The engine (loop, model interface, context, tools, sessions) is 3,474 lines once you drop blank lines and comments. Counting the outer CLI, config and packaging too, the whole package is 32 files: 8,122 physical lines, 7,090 net, every one short enough to read in a single sitting. The growth since the original 1,161-line snapshot went into visible features: plan mode, hooks and checkpoints, each documented below.

And it really runs: reads and writes files, executes shell, spawns sub-agents, compacts context in three tiers, and tells you the tokens and dollars a run burned whenever you ask. Anything that would mutate your disk or run a command stops for your consent first. The offline suite runs on Linux, macOS and Windows, with a separate opt-in live smoke test. But the point of it running isn't to become your daily driver. It runs so the walkthrough can't lie: a reference that shows how an agent works has to actually work.

The code came out of a public teardown: open analyses have already exposed a lot of the load-bearing architecture inside production agents like Claude Code. I took the most essential layer and rewrote it honestly, in as little code as I could. So reading CoreCoder is roughly like reading a runnable, annotated take on how that kind of agent works, except it's only a minimal reimplementation, sitting right there on your machine for you to take apart and change.

<p align="center">
  <img src="https://raw.githubusercontent.com/he-yufeng/CoreCoder/main/assets/demo-plan-hooks.gif" width="760"
       alt="Plan mode in action: the agent reads fib.py, gets its edit refused while plan mode is on, presents a plan, and only after approval edits, tests, and reports — with Pre/PostToolUse hooks firing around every call.">
</p>

<p align="center"><sub><i>These thousand lines really do run a full loop end to end: ask it to fix buggy.py and it reads the file, edits the code, runs it once to confirm, then reports back on its own. Watch it, then come back and read the code.</i></sub></p>

This README follows the same arc: the first half helps you **read it** (the code map, the main loop, eight essays), the second half helps you **fork it** and points at a few directions worth pushing further.

## Run it once first (five minutes before you read)

Before you read the source, get it running on your machine once to build some intuition. It's a foundation meant for forking, so the recommended path is to clone it and install editable, reading and changing as you go:

```bash
git clone https://github.com/he-yufeng/CoreCoder
cd CoreCoder
pip install -e .
```

If you just want to get it running first, `pip install corecoder` works too.

Give it a model and a key and it goes. It speaks the OpenAI-compatible API by default, and switching providers is usually just two environment variables:

| Provider | Example env vars |
|---|---|
| OpenAI (default `gpt-5.5`) | `OPENAI_API_KEY=sk-...` |
| DeepSeek | `OPENAI_API_KEY=sk-... OPENAI_BASE_URL=https://api.deepseek.com CORECODER_MODEL=deepseek-chat` |
| OmniRoute | `OPENAI_API_KEY=your-key OPENAI_BASE_URL=http://localhost:20128/v1 CORECODER_MODEL=auto` |
| Local Ollama | `OPENAI_API_KEY=ollama OPENAI_BASE_URL=http://localhost:11434/v1 CORECODER_MODEL=qwen2.5-coder` |

On a 400 that names `temperature`, CoreCoder retries without it so the provider can apply its supported default. This includes Kimi's unquoted rejection; no `CORECODER_TEMPERATURE` override is needed.

For a provider-side outage, set an ordered fallback chain such as `CORECODER_FALLBACK_MODELS=gpt-5.4-mini,deepseek-chat`. Models after the first must use the same configured provider; LiteLLM accepts its usual cross-provider model strings. CoreCoder switches only after create-time transient retries are exhausted. It never hides a 400 by switching models, and never replays a stream that already started through another model. The CLI names the selected fallback on stderr. Token cost is charged against the model that actually served each response.

To keep those provider choices across launches without putting them in every shell profile, run `corecoder --save-provider --model deepseek-chat --base-url https://api.deepseek.com --provider openai`. This writes only the model, base URL and backend to `~/.corecoder/config.json`. Explicit CLI flags still win, then environment variables, then the saved defaults. Use `--clear-provider` to remove the file, and `--doctor` to inspect the effective values. API keys are never written; URLs containing credentials, a query or a fragment are rejected instead of being persisted.

To stop new model calls at a local estimated-spend ceiling, set `CORECODER_MAX_COST_USD=0.25`. CoreCoder checks reported usage before every request and serializes calls sharing one LLM while the budget is enabled. A response already in flight may cross the ceiling, but the next call raises `BudgetExceededError`. If recorded usage has no price, later calls stop until `~/.corecoder/pricing.json` supplies it. This is a local estimate, not a provider invoice or a pre-request cost reservation; zero blocks the first call.

Kimi, Qwen and the like are the same two variables; for providers that don't even offer an OpenAI-compatible endpoint, the optional LiteLLM backend (`pip install "corecoder[litellm]"`) routes to a hundred-plus of them. The third essay goes into this in detail. Thinking models are first-class too: deepseek-reasoner, kimi-k3 and friends stream their chain-of-thought, and CoreCoder shows it dimmed as it works. Plain answers keep reasoning out of the conversation history, while Kimi and DeepSeek tool-call turns carry `reasoning_content` into the next request as their thinking protocols require. The key can be `export`ed directly or dropped into a `.env` at the project root, which is loaded on startup. Then:

Smoke-tested end to end (read the file, edit it, run it, report back) against DeepSeek, Qwen3 and Kimi K2 via a single OpenRouter-compatible endpoint; each completed the full loop. One note for one-shot scripts: `-p` refuses mutating tools unless you pass `--yes`, by design.

```bash
corecoder                                             # interactive REPL
corecoder -p "add error handling to parse_config()"   # one-shot mode, exits when done
corecoder -p "summarize this repo" --yes --json       # one-shot with a JSON result object
corecoder -p "find the retry path" --repo-map         # add a bounded file and symbol map to the prompt
```

For scripts, add `--json` to a one-shot run. stdout carries exactly one JSON object with `ok`, `prompt`, `text`, `model`, `finish_reason`, `error`, `usage` (token totals, estimated cost and per-model counts) and `tool_calls` (name and arguments in call order). Run errors, missing keys and truncated replies still return the object with `ok: false` and exit nonzero, and `--yes` or `--allow-tool` work with it unchanged.

For larger repositories, `--repo-map` builds a bounded static map of the launch directory before the first model call and adds it to the system prompt: relative paths with line counts, plus top-level classes and functions with line numbers for Python files. It reads no file bodies, skips common build and vendor directories, lockfiles, binary files, oversized files and sensitive names such as `.env` or keys, respects `.gitignore` when git is available, and caps the map at 120 files and 6,000 characters. The list is orientation, not a retrieval index: the agent still reads files before editing. `--repo-map` works in the REPL, in one-shot mode and with `--resume`.

## Read it: the code map

Laid out flat, the whole project is this big. Skim it before you clone and you'll know where everything is. This is the most concrete difference from Claude Code's hundreds of thousands of lines: you can read it like the table of contents of a book. Start from the main loop in `agent.py`; that's the heart of the whole agent.

```
corecoder/
├── agent.py        agent loop + parallel tool exec       266 lines   ← start here
├── llm.py          streaming client + retry + cost + budget 483 lines
├── context.py      context compaction and usage estimate  288 lines
├── session.py      save / resume / fork / export / backup / restore / title / pin / tag / delete / prune  1180 lines
├── permissions.py  consent for mutating tools             173 lines
├── hooks.py        Pre/PostToolUse shell hooks             87 lines
├── shell.py        POSIX shell routing (Git Bash on Windows) 61 lines
├── mcp.py          MCP tools, resources, prompt templates  434 lines
├── mcp_http.py     remote Streamable HTTP transport       229 lines
├── prompt.py       system prompt                           63 lines
├── instructions.py CORECODER.md loading                    50 lines
├── skills.py       workspace SKILL.md loading              70 lines
├── repomap.py      bounded file and symbol map for --repo-map 185 lines
├── cli.py          REPL + slash commands + one-shot       1731 lines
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
    ├── agent.py      sub-agent teams + isolation         224 lines
    ├── claude_mem.py opt-in Claude-Mem memory client       880 lines
    └── base.py       tool base class                       32 lines
examples/
├── plan_hooks_demo.py  offline plan mode + hooks demo (no API key)
└── multi_agent_demo.py  offline three-role parallel demo (no API key)
```

Eight tools: `bash`, `read_file`, `write_file`, `edit_file`, `glob`, `grep`, `todo_write` (a task checklist the agent maintains for itself), and `agent` (which spawns a sub-agent). Everything else is the CLI shell, config, and packaging wrapped around that engine core. If `~/.corecoder/mcp.json` exists, its MCP servers join the eight as extra `mcp__*` tools; the MCP section below covers it. Setting `CORECODER_CLAUDE_MEM=1` also enables the opt-in `claude_mem` tool for progressive cross-session recall and sanitized saves against a local Claude-Mem worker.

## A `while` loop is the whole agent

The whole of an agent fits in one sentence: hand the user's words to the model, run whatever tools it asks for, stuff the results back into the context, ask again, and keep going until it stops asking for tools and gives an answer. In code, that's about a dozen lines:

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

That's the whole thing. The core skeleton is about twenty lines; counting parallel execution and the bookkeeping after a Ctrl+C interrupt, maybe forty. Almost everything else in CoreCoder's thousand-odd lines is there to clean up the mess the loop runs into once it meets the real world. `llm.py` ends up the biggest file in the engine, not because calling a model is hard, but because a streamed response splinters each tool call's arguments into fragments you have to restitch in order, a provider will hand you half a JSON object or a null `usage` field, and 429s, timeouts, dropped connections and 5xx all need backoff-and-retry while the other 4xx should just raise. A stream can also die after it has already started, so the retry wraps the whole request, not just the connect. That unglamorous grunt work, not the loop, is where the real engineering of taking an agent from demo to delivery actually lives; the third essay follows it down to the line.

Three decisions are worth a closer look, because they're the kind of call you can only make after you've understood how others did it, and they're judgments you can lift straight into your own fork.

**`edit_file` does search-and-replace on a unique match, not line numbers.** Line numbers are a trap: the model only has to miscount by one and it quietly edits the wrong place. Anchor on a unique snippet of the original instead. If there's no match, it hands the start of the file back so the model can re-anchor; if there are several matches, it makes the model bring more surrounding context rather than gamble on one. On a successful edit it returns a diff. Recoverable on failure, verifiable on success: the whole loop stays inside the tool.

**Context isn't cut all at once when it's full; it gives ground in three tiers, cheapest first.** At half full (50%) it trims over-long tool outputs in place, a tier that's purely mechanical and costs no model call. If 70% still isn't enough, it has the model summarize the older turns into a single paragraph while keeping the most recent ones verbatim. Only at 90% does it hit the emergency tier and pull everything, summary and recent turns alike, down to its tightest form. Blunt truncation tends to throw away exactly the early decision a long task leans on most; tiering lets it surrender the least important things first instead of lopping off the oldest decisions wholesale from the start. Each pass also summarizes only the turns that arrived since the last one and carries the earlier summary forward untouched, so a long session does not slowly grind an early fact into nothing through repeated summaries of summaries.

**You constrain a sub-agent by withholding the tool, not by writing rules and hoping it obeys.** A spawned sub-agent gets an isolated context and its own separate history. The default `coder` mode removes only the `agent` tool itself, so it can't recursively spawn more sub-agents. An explicit `research` mode goes further and keeps only the read-only tools, dropping writes, edits, shell and MCP calls as well as recursive agents. The restriction lives in the actual toolset, not in a prompt. Both modes reuse the parent's model connection (spend folded into the same running total), truncate output past 5,000 characters, and use a shorter round limit than the parent.

### Multi-agent, without an orchestration framework

The same `agent` tool now fans out a small team. Give each worker a name and an independent task; it gets a fresh message history and an empty checklist, while permission and hooks stay on the parent's contract:

```python
report = agent_tool.execute(tasks=[
    {"name": "researcher", "task": "Map the parser and its failure modes", "mode": "research"},
    {"name": "implementer", "task": "Propose the smallest fix"},
    {"name": "reviewer", "task": "Attack the proposed fix with edge cases"},
])
```

One to eight workers run up to four at a time, each through the normal agent loop. Reports come back in input order, not completion order, and one worker's exception does not cancel its siblings. Shared token accounting and interactive permission prompts are serialized, so concurrency doesn't lose cost or interleave consent. There is no scheduler, shared message bus, recursive spawning, or second agent loop. `examples/multi_agent_demo.py` runs the researcher / implementer / reviewer pattern offline with scripted findings; no API key and no model-quality claim.

Dependencies are just as small: set `depends_on` on a worker, and it starts only after every named dependency has finished successfully. Each dependent worker receives those upstream reports in its own prompt, while a failed dependency skips only the affected branch. Independent work in the same call still runs concurrently, and the returned report keeps the original input order:

```python
{"name": "implementer", "task": "Fix using the research", "depends_on": ["researcher"]},
{"name": "reviewer", "task": "Review the fix", "depends_on": ["implementer"]},
```

Names must be unique, references must exist, and cycles are rejected before any worker starts. It is still one blocking tool call, not a background orchestration service.

Every one of these *whys* is traced down to the actual lines of code in the series below.

## The source-reading series · 8 bilingual essays

I also wrote a bilingual source-reading series, one intro plus eight parts, each in Chinese with an English mirror. Against CoreCoder's actual code, it walks through how agents like Claude Code work under the hood. One hard rule I set myself: every line count and every snippet is re-read and re-checked from the repo, never written from memory. The first six get you reading, the seventh gets you forking, and the eighth is about extending it without touching the loop; read them in any order.

- **[Intro · Read Claude Code through CoreCoder, then build your own](article/00-index_EN.md)**
- **[01 · An agent, at its core, is a `while` loop](article/01-the-loop_EN.md)** — the main loop in `agent.py`, interrupts, and the round limit
- **[02 · The tool system: letting the model act, safely](article/02-tools_EN.md)** — the eight tools in `tools/` and the bash safety gate
- **[03 · Plug in any LLM, and keep the bill honest](article/03-llm-and-cost_EN.md)** — `llm.py`'s provider wrapper, retries, and cost accounting
- **[04 · Surviving a long task on a finite window](article/04-context_EN.md)** — `context.py`'s three-tier compaction and orphaned tool messages
- **[05 · Parallel execution and sub-agents](article/05-parallel-and-subagents_EN.md)** — thread-pool concurrency and sub-agent isolation
- **[06 · Turning it into a real command-line tool](article/06-session-and-cli_EN.md)** — `session.py` and path-traversal defense
- **[07 · Fork CoreCoder into your own coding agent](article/07-build-your-own_EN.md)** — from fork to custom tools to swapping models
- **[08 · Three ways to extend without touching the loop: MCP, hooks, and plan mode](article/08-extensibility_EN.md)** — the v0.6.0 extensibility trio and the contract that makes them safe

## Fork it, build something better

Once you understand it, the natural next step is to fork. Getting started doesn't take much:

- **Swap in a model you actually use.** It's the two env vars from above; `llm.py` (483 lines) is the entry point for all provider adaptation.
- **Add a tool of your own.** Write a new file against the tool base class in `tools/base.py` (32 lines): run tests, fetch a page, call an LSP, whatever. The end of the second essay walks you through your first one by hand.
- **Rewrite the system prompt.** `prompt.py` is all of 63 lines; change one line and you'll watch the agent's temperament shift. It's the cheapest "change one thing, see a result" in the whole project.
- **Import it as a library.** The top level exports `Agent`, `LLM`, and `Config`, ready to embed in your own program:

```python
from corecoder import Agent, LLM

llm = LLM(model="deepseek-chat", api_key="sk-...", base_url="https://api.deepseek.com")
print(Agent(llm=llm).chat("find every TODO comment in this project and list them"))
```

Going deeper, the directions are out in the open too. None of the following is in CoreCoder, by design, not because it's unfinished. Flip it around and each one is an entry point you can carry into a real tool of your own:

- **The dangerous-command blocking in bash is just a regex blacklist.** It guards against slips, not a security sandbox. Facing untrusted input means reaching for seccomp or container isolation. This is the hardest of the four; it goes all the way down to the syscall and isolation layer.
- **Budget checks stay in the provider layer.** `CORECODER_MAX_COST_USD` stops later calls using reported usage. Exact provider invoices and pre-request cost reservations remain outside this local estimate; the agent loop still carries no pricing policy.
- **Agent teams join before returning.** Named workers already run concurrently with isolated contexts and optional read-only research presets; asynchronous background jobs, streaming progress and additional tool presets remain open extension points rather than another orchestration layer to add by default.
- **No RAG or resource subscriptions.** MCP text references and prompt templates are fetched on demand; CoreCoder does not build a retrieval index or run a background synchronization loop. `--repo-map` adds a bounded static file and symbol map for orientation, but retrieval-based code location for big repos is still open.

The README only points; the seventh essay picks up the code details for each. Pick one and start; that's the whole reason the core is kept this small.

## Commands

Inside the REPL, `/help` lists everything; these are the ones you'll reach for:

```
/model <name>    switch model
/compact         force a compaction pass by hand (even below automatic thresholds)
/tokens          token usage and cost estimate
/context         current context estimate and compaction thresholds
/diff            files changed this session
/export [FILE]   write this dialogue as Markdown to FILE (stdout without FILE)
/undo            revert the most recent file change
/undo 3          revert the last three file changes
/checkpoints     list pending undo checkpoints newest first
/checkpoints discard [N] drop pending checkpoints without reverting files
/permissions     list tools saved with always-allow consent
/revoke TOOL     remove a tool from the saved always-allow list
/plan            toggle plan mode (read-only, then a plan to approve)
/save  /sessions update or create the current save / list sessions
/rename TITLE    set a searchable title on the saved session
/tag TAG         add a tag to the saved session; /untag TAG removes it
/pin  /unpin     pin or unpin the saved session
/skills          list workspace skills (.corecoder/skills/<name>/SKILL.md)
/skill <name>    preview a skill; add a task after the name to run it
/mcp             MCP server status; /mcp reconnect <name> revives a dead one
quit / exit      exit (Ctrl+C cancels the current round)
```

Inside the REPL, `/export` prints the retained dialogue as Markdown, and `/export FILE.md` writes the same text to a file. It is the in-memory twin of `corecoder --export-session ID`: only retained user and assistant text, no tool payloads, and it does not call the model.

Run `corecoder --list-sessions` to find a saved conversation. It shows the same model, save time and short prompt preview as `/sessions`, and skips files it cannot read. For one ID, `corecoder --inspect-session ID` checks the archive and prints its model, time, message count and retained user turn count without showing the conversation. Neither command needs an API key. Use `corecoder -r ID` to continue; it checks the archive before contacting any provider or MCP server. A save only replaces the archive after the new file is complete. If the write fails, the last complete save is still there.

To skip the list, run `corecoder --continue` (`-c`) to resume the newest valid saved archive; unreadable newer files are skipped just as they are in the list. Add `--here` to pick the newest save recorded in the current directory instead of the newest overall. No match exits 1 before reading configuration or contacting a provider. Like `-r`, it accepts `--model` and a one-shot `-p` prompt.

If the session is no longer in the recent list, try `corecoder --list-sessions "release checklist"`. By default it looks in the ID, model name, custom title or the same short preview, ignoring case, and shows up to 20 matches.

Give a saved conversation a memorable title without changing its messages:

```bash
corecoder --rename-session ID --title "Release checklist"
corecoder --list-sessions "release checklist"
corecoder --rename-session ID --title ""
```

A title is local metadata, not another message. It can contain up to 120 printable characters on one line, and an empty title clears it. Renaming uses the same atomic save as the other session commands and preserves the messages, directory and pin. Saving the same archive again keeps its title, while a fork starts untitled. Titled records in the list and inspection JSON include a `title` field; untitled records keep their original shape. `--search-content` still searches only retained dialogue, not titles.

Tag saved conversations locally with `corecoder --tag-session ID TAG` and remove one with `corecoder --untag-session ID TAG`. Tags are case-insensitively deduplicated, up to 20 per session, at most 32 printable characters with no commas, and changing them keeps the messages, title, pin and recorded usage. `--list-sessions --tag TAG` filters by one tag, the default text query also matches tags, and `--json` records gain a `tags` array only when tags exist; inspection and JSON dialogue export include the same array. Unknown tags exit 1 and malformed tags leave the archive untouched. Inside the REPL, use `/save` first and then `/rename TITLE`, `/tag TAG` or `/untag TAG` on the saved session; `/sessions` accepts a query and the same `--here`, `--pinned`, `--tag TAG` and `--search-content` filters, without calling the model.

If you remember a line from later in the conversation, use `corecoder --list-sessions "release checklist" --search-content`. This searches the user and assistant text still in each save, not tool output, hidden fields or generated summaries. It lists up to 20 matching saves with the first retained user prompt as a short preview, not the matching message. It works offline and combines with `--here` and `--json`.

For scripts, add `--json` to `--list-sessions`. The command writes an array of `id`, `model`, `saved_at` and `preview` records to stdout, with `title` added only when one is set, or `[]` when nothing matches. The search, preview and 20-result limit are the same as the text view.

Keep an important conversation ahead of the recent files with `corecoder --pin-session ID`. Pinned sessions sort first, and `corecoder --list-sessions --pinned` shows only those saves without changing the JSON record shape. Inside the REPL, save first and then use `/pin`; `/sessions --pinned` filters the same list and `/unpin` removes the marker. Saving the same archive again preserves its pin, while a fork starts unpinned. Use `corecoder --unpin-session ID` for the offline CLI equivalent.

To remove a saved conversation you no longer need, run `corecoder --delete-session ID`. The command checks the archive first and removes only that session's file under `~/.corecoder/sessions`; a missing or unreadable archive exits 1 without deleting anything, and other saves and undo checkpoints are untouched. It works offline and needs no API key.

To trim a growing history, run `corecoder --prune-sessions KEEP`. It deletes the oldest unpinned saves and keeps the newest KEEP unpinned matches; pinned archives are never deleted and do not count toward KEEP. `--dry-run` prints what would be removed without deleting, `--here` and `--tag TAG` limit the match, and `--json` returns the matched, kept, removed and failed IDs. Unreadable archives are reported and left untouched, and the command prints no message previews or text.

When you switch between checkouts, run `corecoder --list-sessions --here` or type `/sessions --here` inside CoreCoder. `/save` records the directory where you started the REPL, not the last directory a shell tool visited. `--here` matches that exact directory before taking the first 20 results, and works with a search query and `--json`. Older saves without a directory still appear in the unfiltered list. Forks keep the original directory, and resuming a session never changes your working directory.

Use `corecoder --inspect-session ID --json` for one archive with no message text or preview. It returns one object with `id`, `model`, `saved_at`, `stored_messages` and `retained_turns`. Stored messages include any compaction summary and its acknowledgement; retained turns count only the user prompts you can still fork from. Missing or invalid archives exit with status 1 and leave stdout empty.

When a long session is close to compaction, `/context` shows what is taking room: dialogue, the saved summary, tool calls, tool results, and other message text. It shows the current local budget and the thresholds at which CoreCoder considers each compaction step. These are estimates for the message buffer, not billed tokens or the size of the full provider request. They exclude the injected system prompt, current task list, tool definitions, and protocol overhead. `/tokens` still shows accumulated provider usage.

Run `corecoder --inspect-session ID --context --json` to check a saved buffer offline. It adds a `context` object with the estimates and a count of non-text message bodies that were left out. It does not show the message bodies or infer a budget for an old save. Without `--context`, the JSON fields are unchanged.

Run `corecoder --inspect-session ID --file-activity --json` to see which files the stored history asked to read, write or edit. Each entry has `file_path`, `tool`, `requests` and `recorded_replies`; replies are counted only when they directly follow the requesting assistant message in the archive. A saved reply can be a refusal or an error, so the count never proves a file changed. Paths are shown exactly as the model wrote them, Bash and sub-agent side effects are excluded, and nothing on disk is opened or executed.

Run `corecoder --inspect-session ID --tool-activity --json` to see which tools the stored history asked for, including Bash, MCP and agent tools that `--file-activity` leaves out. Each entry has `tool`, `requests` and `recorded_replies`, counted with the same pairing rule; a saved reply can be a refusal or an error, so it never proves the tool succeeded. Arguments, tool output and mangled records are ignored, nothing is opened or executed, and the two summaries can be requested together.

Run `corecoder --inspect-session ID --tool-failures --json` to count saved replies that actually report failure. Each entry has `tool`, `failed_replies` and any nonzero shell `exit_codes`; explicit error/refusal prefixes, blocked calls and nonzero exits are counted, while successful output that merely contains the word "error" is not. Only replies to known tool calls are included, tool output is never printed, and it combines with the other inspection views without changing their JSON fields.

Every `/save` records the session's cumulative provider usage and updates the current archive after the first save, keeping its title, pin and directory; `/reset` clears the messages and the accumulated usage for a fresh session, and `corecoder -r ID` restores usage so `/tokens` continues across restarts, including fallback-model totals. Read it offline with `corecoder --inspect-session ID --usage --json`: the `usage` object has `prompt_tokens`, `completion_tokens`, `total_tokens`, `estimated_cost_usd` (null if any recorded model has no price) and per-model counts. Sessions saved before usage was recorded return `usage: null`, or `Usage: not recorded` in the text view; without `--usage` the existing JSON fields are unchanged.

To add up usage across saved sessions, run `corecoder --usage-report [--json] [--here]`. It reads local archives offline, prints per-session and per-model token totals, and estimates cost with the same pricing table as `--usage`; a missing price gives `null` in JSON or `cost unavailable` in text. Sessions without recorded usage are counted separately, `--here` limits the report to the current directory, and no message text is printed or changed. Add `--since YYYY-MM-DD` or `--until YYYY-MM-DD` to include only sessions saved in that inclusive date window; the JSON report then carries `since` and `until`, and sessions with an unknown saved date are left out while a window is active. Add `--daily` to break the same report down by saved date, newest date first, with session counts, per-model tokens and estimated cost for each day. JSON gains a `days` array only when this option is present; sessions with an unknown saved date stay in the overall totals but are omitted from the daily rows, and the text view says so explicitly. Add `--by-project` to group the same report by each session's recorded working directory, largest total first, with per-model tokens and estimated cost; sessions without a recorded directory stay in the totals but are omitted, and JSON gains a `projects` array only when this option is present. Add `--by-model` to group the same report by model, largest total first, with the number of sessions, prompt and completion tokens and estimated cost for each model; JSON gains a `models` array only when this option is present.

To inspect or change the prices behind those estimates without editing JSON by hand, run `corecoder --pricing`. It lists every effective model with its input and output rate in USD per million tokens, marks entries that come from your overrides, and needs no API key. Add `--json` for `{path, models}` where each model has `model`, `input`, `output` and `source` (`builtin` or `override`). `corecoder --set-price MODEL INPUT OUTPUT` stores a finite non-negative override in `~/.corecoder/pricing.json` atomically while preserving the other entries, and `corecoder --remove-price MODEL` removes one override (missing overrides exit 1). Invalid model names or rates are usage errors, and a malformed existing pricing file is reported and left untouched instead of being overwritten. Cost estimation applies the same entry validation as `--pricing`: a malformed file is ignored as a whole and the built-in prices stay in effect. `--pricing`, `--set-price` and `--remove-price` are standalone offline modes and cannot be combined with each other or with another offline command such as `--doctor` or `--usage-report`.

To review a conversation without resuming it, run `corecoder --export-session ID > dialogue.md`. The UTF-8 Markdown includes retained user and assistant text in order. It leaves out internal summaries and structured tool data, does not change the archive, and needs no API key. Compacted turns are not recovered, and the text is not redacted. Add `--format json` to get the same retained dialogue as one machine-readable object: `session_id`, `model`, `saved_at`, optional `cwd` and `title`, plus `messages` as ordered `role`/`content` pairs. The JSON export has the same omissions as Markdown, and `--format` is only valid with `--export-session`.

For a readable Markdown archive, run `corecoder --export-all-sessions ./session-backup`. It writes one Markdown file per readable archive plus an `index.json` containing each ID, model, save time, filename, stored message count and retained turn count. `--here` limits the export to sessions recorded in the current directory. The destination must be new: all files are completed in a sibling staging directory before it is renamed into place, so an existing path is never replaced and a failed export does not publish a partial backup. Original archives are unchanged and the text is not redacted.

To back up the archives themselves, with pins, titles, directories, usage counters and any fields this version does not know about, run `corecoder --backup-sessions ./session-backup`. It writes each readable `ID.json` byte-for-byte plus an `index.json` with each ID, model, save time, filename, SHA-256, byte size, stored message count and retained turn count. `--here` limits the backup to sessions recorded in the current directory. The destination must be new: all files are completed in a sibling staging directory before it is renamed into place. Restore missing archives into the local sessions directory with `corecoder --restore-sessions ./session-backup`. Every archive and checksum is validated before anything is written; missing IDs are copied in byte-for-byte, and existing saves are skipped instead of overwritten. Both commands work offline, change no messages and print no dialogue.

To try the last prompt again without showing the model the first attempt, check the turn count and fork just before that prompt. If the original has three retained turns:

```bash
corecoder --inspect-session ORIGINAL_ID
corecoder --fork-session ORIGINAL_ID --before-turn 3
corecoder --resume NEW_ID
```

Use the ID printed by the second command. The fork itself is offline and leaves the original untouched. Turn numbers start at 1 in the saved history and exclude the compaction summary. The fork keeps that summary and the messages before the chosen prompt. It cannot recover turns that were compacted away, undo file changes or rerun earlier tools. Creating the new archive requires a filesystem that supports hard links.

Can't remember which saved branch you want to resume? Run `corecoder --compare-sessions ORIGINAL_ID NEW_ID`. It prints how many stored messages the two histories share at the start, how many remain on each side, and where the messages first differ if neither history has ended. It does not print message text or tool results, change either archive, or call a provider. It compares what was actually saved, including any summary; a common prefix is not proof that one branch came from the other.

Session IDs are sanitized to safe characters before they become filenames, every archive lands under `~/.corecoder/sessions`, and a malicious session name can't traverse out. Undo history persists the same way: checkpoints land in `~/.corecoder/checkpoints.json`, so `/undo` still reaches back after a restart. Run `/checkpoints` to see pending undo entries newest first, whether each will restore prior contents or remove a created file, and whether the file was modified since the edit or is now missing. Use `/undo` for the top entry or `/undo N` for the last N; a conflict stops that batch and keeps the remaining checkpoints. Each checkpoint also records the bytes the edit produced; if the file changed again by hand or through bash, `/undo` keeps the newer work and the checkpoint instead of overwriting it. The cost estimate behind `/tokens` reads a built-in price table, and `~/.corecoder/pricing.json` overrides any entry in it, so a new model or a moved price lands without waiting for a release.

To check or recover pending undo checkpoints without entering the REPL, run `corecoder --list-checkpoints` and `corecoder --undo-checkpoints N`. The list shows the same entries as `/checkpoints` without printing file contents; add `--json` to get an array of `index`, `path`, `action` and `state` records. `--undo-checkpoints N` restores up to N checkpoints with the same conflict protection as `/undo N`: if the newest checkpoint cannot be reverted because the file changed after the edit, it stops, keeps the checkpoint, and exits 1. Both commands work offline, need no API key, and leave saved sessions untouched.

To drop pending checkpoints without reverting files, run `corecoder --discard-checkpoints N`. It removes up to N newest entries from the stored stack and never touches the files those checkpoints describe, so a conflicted entry that blocks `/undo` can be cleared once you decide to keep the newer bytes. The count must be between 1 and 100; an empty stack prints `Nothing to discard.` and exits 0. Inside the REPL, `/checkpoints discard [N]` does the same without calling the model.

To diagnose a local setup before spending a request, run `corecoder --doctor` or `corecoder --doctor --json`. It reports the effective model and provider, whether an API key is present, the base URL with credentials, query and fragment removed, the `.env` location, `CORECODER.md`, workspace skills, hook counts, statically parsed MCP server entries, session count and pending checkpoints. It never prints key values, header values, env values or file contents, never runs hooks or starts MCP servers, and never contacts a provider. Malformed local configuration makes it exit 1; a missing API key is only a warning.


A reply that stops at the output limit is not a finished answer. CoreCoder reads the provider's `finish_reason`: when a stream returns `length`, one-shot mode still prints the partial text but exits 1, and the REPL adds a warning line. Any tool call in that reply is not executed because its arguments may be cut off mid-JSON; the model gets an error saying the reply hit the limit and can retry with smaller arguments. A stream that ends without any `finish_reason` is treated as a dropped connection and goes through the same mid-stream retry as a 5xx.

## Permissions

Read-only tools (`read_file`, `glob`, `grep`, `todo_write`) run the moment the model asks. The mutating ones (`edit_file`, `write_file`, `bash`, and spawning a sub-agent) stop for consent first, and the REPL banner shows which mode you're in:

- In the REPL you get one prompt per call: allow once, always allow this tool, or deny. "Always" is remembered per tool and persists in `~/.corecoder/permissions.json` across restarts; a sub-agent inherits the same layer, so consent follows the work wherever it happens.
- In one-shot mode (`-p`) there is nobody to ask, so a mutating call is refused on the spot and the refusal goes back to the model as an ordinary tool result: the loop never hangs on input that can't arrive. Pass `--allow-tool TOOL` one or more times to approve only the named tools for that invocation, without writing them to `permissions.json`; `--allow-tool` needs `-p` and cannot be combined with `--yes`, which remains the blanket approval for scripts and CI.
- The decision itself is pure logic in `permissions.py`, with the terminal only supplying the prompt callback. You can unit-test consent without a TTY, or reuse the layer in your own embedding.
- Inspect or revoke saved "always allow" grants without hand-editing JSON: `corecoder --permissions` lists every saved tool and `corecoder --permissions --json` returns `{path, always}`. `corecoder --revoke-tool TOOL` removes one grant and preserves the rest; a missing grant exits 1, and a malformed store is reported and left untouched. Inside the REPL, `/permissions` shows the active saved grants and `/revoke TOOL` removes one from the current session and store. These commands work offline and need no API key.

## Plan mode

`/plan` toggles plan mode in the REPL. While it's on, the prompt shows `(plan)` and every mutating call (writes, edits, bash, MCP tools, sub-agents) is refused on the spot: the refusal goes back to the model as an ordinary tool result, telling it to keep investigating read-only and present a numbered plan instead. When the plan looks right, `approve` (or `/plan` again) hands control back and the agent executes. Mechanically it is one flag on the `Agent` plus one refusal branch ahead of the consent gate, which itself stays untouched; there is no plan file and nothing is remembered between sessions.

## Workspace skills

Keep the instructions you repeat (a review checklist, a release procedure, a house style) as plain Markdown in your project: one file per skill at `.corecoder/skills/<name>/SKILL.md`, found relative to the directory where you started CoreCoder. `/skills` lists what the workspace offers. `/skill review` prints the file so you can check what would be sent, without touching the conversation. `/skill review check src/parser.py` prepends that Markdown to your task and sends both through the ordinary chat entry, so plan mode, permissions and streaming behave exactly as for any typed message, and the exchange lands in the saved session like any other turn.

Only the one file you name is read, and only ever read: nothing in a skill directory is executed or auto-loaded, there is no global skill discovery, and the loader refuses names that are not a single path segment, symlinked skills, files over 64 KB, and anything that is not UTF-8 text. A skill grants no new tools and no extra permissions; it is text in front of your prompt, nothing more.

## Project instructions

For conventions that should hold across a whole project, put them in `CORECODER.md` at the root of the working directory. CoreCoder reads that one file when an Agent starts, from the directory where you launched it, and adds it to the system prompt under `# Project instructions`. Sub-agents receive the same text, while plan mode, permissions, hooks and saved sessions keep working as before: the file is prompt text, not conversation history, so it never appears in a saved session.

The file is read from that directory only. CoreCoder does not search parent directories, `~/.corecoder`, or subdirectories for it. A missing file leaves the prompt unchanged, and an empty or whitespace-only file adds nothing. The loader refuses a symlink, anything that is not a regular file, unreadable files, files over 64 KB and non-UTF-8 content; CoreCoder exits with a clear error at startup instead of silently running without the instructions. Project instructions grant no new tools or permissions and are never executed. Use workspace skills for task-specific checklists you want to load on purpose.

## Hooks

Drop a `hooks.json` under `~/.corecoder` and your own shell commands run around every tool call, the same idea as Claude Code's hooks:

```json
{
  "PreToolUse":  [{"matcher": "bash", "command": "cat >> ~/.corecoder/audit.jsonl"}],
  "PostToolUse": [{"matcher": "*",    "command": "cat >> ~/.corecoder/trace.jsonl"}]
}
```

Each hook gets the call as JSON on stdin (`tool_name`, `tool_input`; post hooks also get `tool_response`). The matcher is an exact tool name; empty or `*` fires on every tool. A pre hook can veto the call with exit code 2, and its stderr travels back to the model as the reason so it can route around the block. Post hooks only observe and can never block. A hook that errors or runs past ten seconds is skipped with a warning: hooks assist the loop, they never get to kill it. The whole mechanism is `hooks.py`, and the REPL banner shows how many hooks loaded.

Two worth stealing (the commands lean on `jq`, the usual suspect):

```bash
# 1. lint gate: after every edit/write, run the project's fast linter on the
#    touched file. The model sees the output and fixes its own mistakes in
#    the same turn instead of waiting for CI.
{
  "PostToolUse": [{
    "matcher": "edit_file",
    "command": "f=$(jq -r .tool_input.file_path); ruff check \"$f\" 2>&1 | head -20"
  }]
}

# 2. write protect: refuse edits under paths you never want an agent to
#    touch. Exit code 2 vetoes the call and the message reaches the model.
{
  "PreToolUse": [{
    "matcher": "edit_file",
    "command": "case \"$(jq -r .tool_input.file_path)\" in .env*|*/secrets/*|*.pem) echo 'that path is off-limits' >&2; exit 2;; esac"
  }]
}
```

Both are plain shell; nothing here is CoreCoder-specific syntax beyond the JSON shape and the exit-code-2 veto.

## MCP servers

Drop a `mcp.json` under `~/.corecoder`. Local servers use `command`; remote Streamable HTTP servers use `url` and optional headers:

```json
{
  "mcpServers": {
    "filesystem": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]},
    "remote": {"url": "https://your-mcp-server.example/mcp", "headers": {"Authorization": "Bearer YOUR_MCP_TOKEN"}}
  }
}
```

Both transports handshake and discover server capabilities at startup, following `nextCursor` through every `tools/list` page; a malformed or repeating cursor fails that server's startup instead of looping. Remote tools become `mcp__<server>__<tool>` and go through the same consent gate and hooks; remote calls are never assumed read-only. `/mcp` shows server health, and `/mcp reconnect <name>` creates a fresh process or HTTP session without replacing the tool objects held by the agent. A failed call is not replayed automatically: the server may already have acted on it.

A server advertising `resources` also adds one `mcp__<server>__resources` tool. It lists resources, discovers URI templates and reads text context without expanding the catalog into the prompt. Resource-only servers work without a `tools/list` implementation. If that tool name is already taken, the bridge appends underscores until it finds a free name, leaving remote tools unchanged.

A server advertising `prompts` adds `mcp__<server>__prompts`. Prompt-only servers also work without `tools/list`. Use `{"action": "list"}` to discover prompt names, or `{"action": "get", "name": "code_review", "arguments": {"code": "print('hello')"}} to render one with the server's arguments. Text messages come back as external data; non-text content and results over 32,768 characters fail explicitly.

For a server named `remote`, the bridge accepts these argument objects. Use a URI returned by that server in place of the example `project://guide`:

```json
{"action": "list"}
{"action": "templates"}
{"action": "read", "uri": "project://guide"}
```

Pass a returned `nextCursor` unchanged as `cursor` to fetch another list or template page. The URI goes to the configured server, never to a local file reader or a separate HTTP fetch. Multiple text contents retain their URI and MIME metadata; binary resources and results over 32,768 characters fail explicitly instead of being silently omitted or truncated. Resource calls keep the existing permission, plan-mode and hook checks, so fetching a reference does not add an automatic read-only grant.

Startup requests use fifteen-second timeouts and tool calls use sixty. On any other request timeout, both transports send best-effort `notifications/cancelled` with the request ID and reason, then ignore its late reply; `initialize` is never cancelled. Each cancellation stays on the connection that issued the request, even if the client reconnects while an older call is still timing out. Servers may ignore cancellation, and the original call is still never replayed. HTTP accepts JSON or SSE replies, carries the negotiated protocol and session headers, caps each response at 4 MiB, and checks the remaining call budget between body reads. DNS and status/header parsing still use the standard library's blocking network behavior, not a hard end-to-end deadline. There is no legacy SSE endpoint discovery, OAuth flow or resource subscription. Use HTTPS for remote credentials; redirects are not followed. Configured header values are literal strings, not environment-variable templates.

The tool wrappers and handshake remain in `mcp.py`; `mcp_http.py` owns only the HTTP transport. With no config, nothing changes. See the [local filesystem example](examples/mcp_filesystem.md) or the [remote HTTP setup](examples/mcp_http.md).

## Related Projects

If working through CoreCoder was useful, here are a few other tools I've built around agents and LLM systems:

- **[RepoWiki](https://github.com/he-yufeng/RepoWiki)** — dropped into an unfamiliar codebase? It gives you a guided wiki and a where-to-start reading path, a self-hostable DeepWiki alternative.
- **[FindJobs-Agent](https://github.com/he-yufeng/FindJobs-Agent)** — stop sifting job boards by hand: it ranks postings against your resume and runs mock interviews.
- **[ContractGuard](https://github.com/he-yufeng/ContractGuard)** — catch the risky clauses before you sign: it reads contracts and flags the dangerous bits.
- **[GitSense](https://github.com/he-yufeng/GitSense)** — want to contribute to open source? It finds issues worth your time and gauges whether your PR will get merged.
- **[CodeABC](https://github.com/he-yufeng/CodeABC)** — understand any codebase even if you don't code, built for non-programmers.

## Contributing / License

Before you send anything, run `pytest tests/ -q`, `ruff check corecoder tests`, and `python -m compileall -q corecoder tests`, and make sure they're green. MIT licensed: fork it, learn from it, ship something better. A mention of this project is appreciated.

---

By [Yufeng He](https://github.com/he-yufeng), formerly at Moonshot AI (Kimi). I earlier wrote a fairly complete [Claude Code source analysis](article/claude-code-source-analysis.md) (written in Chinese); this project is its hands-on counterpart: that one walks you through reading it, this one through rebuilding it.

> CoreCoder was formerly named NanoCoder; it was renamed to avoid confusion with [Nano-Collective/nanocoder](https://github.com/Nano-Collective/nanocoder), and old links redirect here automatically.
