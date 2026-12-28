<div align="center">

# CoreCoder

**编程 agent 里的 nanoGPT。3.7k 行引擎、整包 8,458 行纯 Python 全部一口气可读，读懂一个 coding agent 到底怎么运作，再 fork 出你自己的。**

*learn from it · fork it · ship something better*

中文 | [English](README.md) | [配套源码导读 · 八篇双语](article/)

[![PyPI](https://img.shields.io/pypi/v/corecoder)](https://pypi.org/project/corecoder/)
[![Python](https://img.shields.io/badge/python-3.10+-blue)](https://python.org)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Tests](https://github.com/he-yufeng/CoreCoder/actions/workflows/ci.yml/badge.svg)](https://github.com/he-yufeng/CoreCoder/actions)
[![engine](https://img.shields.io/badge/engine-3726_LoC-blue)](article/)
[![源码导读](https://img.shields.io/badge/源码导读-8篇双语-orange)](article/)

</div>

- **读得完。** 一个下午读完整个引擎，没有一处藏着你看不懂的魔法。
- **改得动。** 每一行都能在你自己机器上下断点、改了再跑。它真能干活，所以这份参考是活的，不是示意图。
- **留白即起点。** 刻意只留最小核心，没做的那些不是半成品，是留给你 fork 出更好东西的地方。

## 和谁比

| | CoreCoder | Claude Code | aider | nanoGPT |
|---|---|---|---|---|
| 代码量 | 引擎约 3,726 行 / 整包 8,458 行 | 几十万行（闭源） | 数万行 Python | 约 600 行（两个文件） |
| 读完要多久 | 一个下午 | 读不了（闭源） | 得啃几天 | 一个下午 |
| 能不能下断点改了再跑 | 能，每一行 | 不能 | 能，但量大 | 能 |
| 定位 | 读懂并 fork 出你自己的 agent | 生产级编程助手 | 终端结对编程 | 教学用最小 GPT |

CoreCoder 是借生产级 agent 来学、来起步的那块地基，不在同一个赛道抢用户。

## 这是什么

把 coding agent 扒到底，核心就是一个套着大模型的 `while` 循环，外加几件让它真正动手的工具；难的从来是循环跑进真实世界以后要兜的底。CoreCoder 就是把这个核心老老实实写出来的最小版本。

引擎部分（循环、模型接口、上下文、工具、会话）去掉空行和注释是 3,726 行。连最外层的 CLI、配置、MCP 和打包一起算，整个包 32 个文件、物理 8,458 行、净 7,393 行。它真能跑：读写文件、执行 shell、派子 agent、分三层压上下文，还能报出 token 和估算费用。改动类调用会先等你同意，离线测试在 Linux、macOS 和 Windows 上都能跑。

<p align="center">
  <img src="assets/demo-plan-hooks.gif" width="760"
       alt="plan mode 实战：agent 先读 fib.py，写入被 plan mode 拦下，先给计划；批准之后才动手改文件、跑测试，Pre/PostToolUse hooks 在每次调用前后触发">
</p>

## 先跑一次（读之前的五分钟）

```bash
git clone https://github.com/he-yufeng/CoreCoder
cd CoreCoder
pip install -e .
```

只想先跑起来，`pip install corecoder` 也行。给它模型和 key 就能动；换 provider 通常只改两个环境变量：

| Provider | 环境变量示例 |
|---|---|
| OpenAI（默认 `gpt-5.5`） | `OPENAI_API_KEY=sk-...` |
| DeepSeek | `OPENAI_API_KEY=sk-... OPENAI_BASE_URL=https://api.deepseek.com CORECODER_MODEL=deepseek-chat` |
| OmniRoute | `OPENAI_API_KEY=your-key OPENAI_BASE_URL=http://localhost:20128/v1 CORECODER_MODEL=auto` |
| 本地 Ollama | `OPENAI_API_KEY=ollama OPENAI_BASE_URL=http://localhost:11434/v1 CORECODER_MODEL=qwen2.5-coder` |

fallback 链、不保存密钥的 provider 默认值、本地费用上限、LiteLLM 与思考流细节在[参考文档](docs/REFERENCE_CN.md)。项目根目录的 `.env` 会自动加载。

```bash
corecoder                                  # 交互式 REPL
corecoder -p "给 parse_config() 加错误处理"   # 一次性模式，干完就退
corecoder -p "总结这个仓库" --yes --json       # 一次性模式，输出 JSON 结果对象
corecoder -p "找到重试路径" --repo-map         # 给提示词加有界文件与符号地图
corecoder -p "审查这次改动" --skill review    # 前置一个工作区技能
```

一次性模式默认拒绝改动类工具，除非加 `--yes` 或 `--allow-tool`。`--json` 只输出一个对象，字段为 `ok`、`prompt`、`text`、`model`、`finish_reason`、`error`、`usage` 和 `tool_calls`；失败时也返回该对象（`ok: false`）并以非零退出。`--repo-map` 在不读正文的前提下给系统提示词加上有界的静态目录地图。工作区技能放在 `.corecoder/skills/<name>/SKILL.md`，可在 REPL 用 `/skill`，也可在一次性模式下用可重复的 `--skill NAME` 前置。

## 读懂它：代码地图

从 `agent.py` 读起，其余文件都短到能一口气读完。

```
corecoder/
├── agent.py        agent 主循环 + 并行工具执行       266 行   ← 从这里开始读
├── llm.py          流式客户端 + 重试 + 成本统计 + 预算闸   483 行
├── context.py      三层上下文压缩与占用估算            288 行
├── session.py      会话存盘 / 续聊 / 分支 / 导出 / 备份 / 恢复 / 标题 / 置顶 / 标签 / 删除 / 清理  1206 行
├── permissions.py  改动类工具的用户授权               173 行
├── hooks.py        工具调用前后的用户 shell 钩子       103 行
├── shell.py        POSIX shell 路由（Windows 走 Git Bash） 61 行
├── mcp.py          MCP 工具、文本资源和提示模板         434 行
├── mcp_http.py     远程 Streamable HTTP 连接           229 行
├── prompt.py       系统提示词                          63 行
├── instructions.py 工作区 CORECODER.md 读取            50 行
├── skills.py       工作区 SKILL.md 读取                81 行
├── repomap.py      有界文件与符号地图（--repo-map）      185 行
├── cli.py          REPL + 斜杠命令 + 一次性模式        1774 行
├── config.py       保存的 provider 默认值 + 环境配置      193 行
├── doctor.py       离线环境诊断                        349 行
├── pricing.py      查看和编辑价格覆盖                156 行
├── checkpoints.py  /undo 快照与回滚                     161 行
├── demo.py         离线端到端演示                       101 行
└── tools/
    ├── bash.py       shell + 危险命令闸 + cd 追踪      203 行
    ├── edit.py       唯一匹配搜索替换 + diff           117 行
    ├── grep.py       内容搜索                           93 行
    ├── glob_tool.py  文件名匹配                         52 行
    ├── read.py       文件读取                           56 行
    ├── write.py      文件写入                           48 行
    ├── todo.py       agent 自维护的任务清单             79 行
    ├── agent.py      子 agent 团队与隔离                244 行
    ├── claude_mem.py 可选 Claude-Mem 持久化记忆工具    1136 行
    └── base.py       工具基类                           32 行
examples/
├── plan_hooks_demo.py  离线 plan mode + hooks 演示（免 API key）
└── multi_agent_demo.py  离线三角色并行演示（免 API key）
```

八个工具是 `bash`、`read_file`、`write_file`、`edit_file`、`glob`、`grep`、`todo_write` 和 `agent`；存在 `~/.corecoder/mcp.json` 时会额外接入 `mcp__*` 工具，设置 `CORECODER_CLAUDE_MEM=1` 时还会按需启用 `claude_mem` 工具，连接本地 Claude-Mem worker 进行渐进式跨会话召回与脱敏保存。

## 一个 while 循环就是 agent 的本体

```python
# corecoder/agent.py · 主循环（精简骨架）
def chat(self, user_input):
    self.messages.append(user_input)

    for _ in range(self.max_rounds):                   # 循环有上限，跑不飞
        reply = self.llm.chat(self.messages, self.tools)   # 交给模型规划下一步
        if not reply.tool_calls:                       # 模型不再要工具
            return reply.text                          #   → 收工，把回答给用户
        results = run_parallel(reply.tool_calls)       # 要工具就并发执行
        self.messages += results                       # 结果回灌，进入下一轮

    return "(已达轮次上限)"
```

CoreCoder 其余部分几乎都在收拾这个循环跑进真实世界后冒出来的问题：

- **`edit_file` 用唯一匹配的搜索替换，不靠行号。** 匹配不到就把文件开头甩回去重新锚定，匹配多处就要求多带上下文；成功时返回 diff。
- **上下文按代价从轻到重分三档退让。** 50% 截短超长工具输出，70% 摘要较早轮次并原样保留最近几轮，90% 才硬收拢；每档只总结上次之后的新内容，早期摘要原样带过去。
- **子 agent 靠工具集合约束。** `coder` 只去掉递归派生，`research` 只留只读工具；1 到 8 个 worker 最多 4 个并发，按输入顺序返回，可用 `depends_on` 组成串行分支，不另加编排框架。

## 配套源码导读 · 八篇双语

一篇导言加八篇正文，每篇中英双语，把每个取舍拆到真实代码行：[从导言开始读](article/00-index.md)。

## Fork 它，造个更好的

- 换模型：`llm.py`（483 行）是所有 provider 适配的入口。
- 照 `tools/base.py`（32 行）加自定义工具，第二篇手把手演示。
- 改 `prompt.py`（63 行）里的系统提示词。
- 当库来用：

```python
from corecoder import Agent, LLM

llm = LLM(model="deepseek-chat", api_key="sk-...", base_url="https://api.deepseek.com")
print(Agent(llm=llm).chat("找出项目里所有 TODO 注释并列出来"))
```

扩展方向与设计边界见[参考文档](docs/REFERENCE_CN.md#扩展方向)和第七篇文章。

## 命令与扩展参考

会话、清理与备份、checkpoint、用量与定价、权限、计划模式、项目指令、工作区技能、钩子与 MCP 的完整说明在 [docs/REFERENCE_CN.md](docs/REFERENCE_CN.md)。

## 相关项目

- **[RepoWiki](https://github.com/he-yufeng/RepoWiki)** · 把陌生代码库整理成可顺着读的 wiki 与阅读路径。
- **[FindJobs-Agent](https://github.com/he-yufeng/FindJobs-Agent)** · 简历匹配岗位并模拟面试。
- **[ContractGuard](https://github.com/he-yufeng/ContractGuard)** · 读取合同并标出风险条款。
- **[GitSense](https://github.com/he-yufeng/GitSense)** · 寻找值得参与的开源 issue。
- **[CodeABC](https://github.com/he-yufeng/CodeABC)** · 写给非程序员的代码阅读工具。

## 贡献 / License

提交前请运行 `pytest tests/ -q`、`ruff check corecoder tests` 和 `python -m compileall -q corecoder tests`。MIT licensed：fork 它、读它、做更好的东西。

作者 [Yufeng He](https://github.com/he-yufeng)，前 Moonshot AI（Kimi）工程师。更早的 [Claude Code 源码分析](article/claude-code-source-analysis.md) 侧重读，这个项目侧重动手重写。

CoreCoder 曾用名 NanoCoder，旧链接会自动跳转。
