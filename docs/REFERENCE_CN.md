# CoreCoder 参考文档

## Provider、预算与一次性选项

如果服务用 400 错误指出 `temperature` 不受支持，CoreCoder 会移除这个参数重试，采用服务端支持的默认值。Kimi 不带引号的报错也能识别，无需额外设置 `CORECODER_TEMPERATURE`。

需要扛 provider 侧故障时，可以配置有序 fallback 链，例如 `CORECODER_FALLBACK_MODELS=gpt-5.4-mini,deepseek-chat`。第一个之后的模型必须也属于当前配置的 provider；LiteLLM 则沿用它自己的跨 provider 模型串。只有建连阶段的瞬时故障重试耗尽后才切换，400 不会被换模型掩盖，已经开始返回内容的流也不会换模型重放。CLI 会在 stderr 标出实际启用的备用模型，每次响应的 token 成本也按真正提供服务的模型计算。

不想每次开新 shell 都重设 provider，可以运行 `corecoder --save-provider --model deepseek-chat --base-url https://api.deepseek.com --provider openai`。它只把模型、base URL 和后端写进 `~/.corecoder/config.json`。生效顺序仍是命令行参数优先，其次环境变量，最后才是保存的默认值。`--clear-provider` 删除这份配置，`--doctor` 可核对最终生效值。API key 永远不会写入；带账号密码、查询串或 fragment 的 URL 会被拒绝，不会落盘。

要给本地估算费用设上限，可以设 `CORECODER_MAX_COST_USD=0.25`。启用预算后，CoreCoder 会在每次请求前检查已报告的用量，并串行化共享同一个 LLM 的调用，避免子 agent 并发绕过检查。已经在途的响应可能越过上限，但下一次调用会抛出 `BudgetExceededError`。如果已有用量找不到价格，后续调用也会停下，直到在 `~/.corecoder/pricing.json` 里补齐价格。这是本地估算，不是 provider 账单或请求前的费用预留；设为 0 会挡住第一次调用。

要限制单轮最多进行多少次模型/工具往返，可以传 `--max-rounds N` 或设 `CORECODER_MAX_ROUNDS=N`（默认 50）。命令行参数优先于环境变量，两者都必须是正整数。达到上限后 CoreCoder 停止继续调用模型，返回 `(reached maximum tool-call rounds)`，并记录这次未完成，而不是把它当作正常答复：一次性模式以 exit 1 退出（JSON 的 `error` 会写明 `max_rounds` 上限），REPL 会打印警告。该设置适用于 REPL 与一次性模式，包括续聊的会话。

Kimi、Qwen 这些同样是改这两个变量；连 OpenAI 兼容接口都不给的 provider，装上可选的 LiteLLM 后端（`pip install "corecoder[litellm]"`）能路由一百多家。第三篇文章把这块讲得更细。思考模型也是一等公民：deepseek-reasoner、kimi-k3 这类模型的思考过程会实时流出来，CoreCoder 把它用暗色显示出来。普通回答不把思考过程放进对话历史；Kimi 和 DeepSeek 的工具调用轮则按 thinking 协议要求，把 `reasoning_content` 带进下一次请求。key 可以直接 `export`，也可以在项目根目录扔个 `.env`，启动时自动加载。然后：

端到端真机冒烟过三家（读文件、改代码、跑一次确认、自己报告）：DeepSeek、Qwen3、Kimi K2，走同一个 OpenRouter 兼容端点，各自完整跑完全循环。写脚本用 one-shot 的留意：`-p` 默认拒绝一切改动类工具，要加 `--yes`，这是设计如此。

```bash
corecoder                                  # 交互式 REPL
corecoder -p "给 parse_config() 加错误处理"   # 一次性模式，干完就退
corecoder -p "总结这个仓库" --yes --json       # 一次性模式，输出 JSON 结果对象
corecoder -p "找到重试路径" --repo-map         # 给提示词加一份有界文件与符号地图
```

写脚本时给一次性运行加上 `--json`。stdout 只输出一个 JSON 对象，包含 `ok`、`prompt`、`text`、`model`、`finish_reason`、`error`、`usage`（token 总数、估算费用与按模型计数）和 `tool_calls`（按调用顺序的 name 与 arguments）。运行错误、缺 key 和因 `length` 截断的回复同样返回该对象（`ok: false`）并以非零退出，`--yes` 与 `--allow-tool` 照常配合使用。

工作区技能也支持一次性模式：给 `-p` 或 `--prompt-file` 重复传 `--skill NAME`，会按参数顺序把对应的 `.corecoder/skills/<名字>/SKILL.md` 垫在任务前面。`--skill` 必须配合一次性提示词；技能缺失、不安全、超过大小限制或不是 UTF-8 文本时，会在联系任何 provider 之前以 exit 1 失败；配合 `--json` 时同样返回错误对象，其中 `prompt` 字段仍是用户原始提示。

提示词较长或多行时，可以改用 `--prompt-file PATH`；`--prompt-file -` 从标准输入读取 UTF-8 文本。它不能和 `--prompt` 同时使用，会把 CRLF 换行归一为 LF 并去掉首尾空白，拒绝空输入和超过 1 MiB 的输入；读取失败时在加载 provider 配置或联系模型之前以 exit 1 退出。它可与 `--yes`、`--allow-tool`、`--skill`、`--repo-map`、`--resume` 和 `--json` 组合，`--json` 的 `prompt` 字段就是读入后的提示词。

仓库较大时，`--repo-map` 会在首次模型调用前为启动目录生成一份有界静态地图并放进系统提示词：相对路径与行数，Python 文件额外列出顶层类和函数及其行号。它不读取文件正文，跳过常见构建与依赖目录、锁文件、二进制文件、超大文件以及 `.env`、密钥等敏感文件名；环境里有 git 时遵循 `.gitignore`，地图最多 120 个文件、6000 个字符。这是给模型认路的概览，不是检索索引：改文件前仍然要读原文件。`--repo-map` 可用于 REPL、一次性模式和 `--resume`。

## 扩展方向

往深里做，方向也都摆在明处。下面这些 CoreCoder 都没做，是设计取舍，不是没做完；换个角度，每一条都是你能接着往下做、把它推向更强的入口：

- **bash 的危险命令拦截只是正则黑名单。** 防手滑，不是安全沙箱。要面对不可信输入，就得上 seccomp 或容器隔离。这条最硬，要一路走到系统调用和隔离那一层。
- **预算检查仍留在 provider 层。** `CORECODER_MAX_COST_USD` 按已报告用量阻止后续调用。真实 provider 账单和请求前的费用预留不在这份本地估算内，agent 主循环仍不碰价格策略。
- **子 agent 团队会在返回前汇合。** 命名 worker 已经能带着隔离上下文并发执行，也有只读 research 预设；异步后台任务、流式进度和更多工具预设仍是扩展点，不为了多 agent 就默认再加一层编排框架。
- **不做 RAG 或资源订阅。** MCP 文本资料和提示模板只按需获取，不建检索索引，也不跑后台同步。`--repo-map` 给出一份有界的静态文件与符号地图用于认路，但给大仓加检索式代码定位仍然是留给你扩展的方向。

README 只给方向，每条的代码细节第七篇接着讲。挑一个动手，就是把它做得更好的开始。

## 命令

进了 REPL，`/help` 列全部，常用的这几个：

```
/model <名称>    切换模型
/compact         手动强制压缩上下文（低于自动阈值也执行）
/tokens          查看 token 用量和费用估算
/context         查看当前上下文占用和压缩阈值
/diff            查看本次会话改过的文件
/export [FILE]   把当前对话导出为 Markdown（省略 FILE 输出到终端）
/undo            撤销最近一次文件改动
/undo 3          撤销最近三次文件改动
/checkpoints     按从新到旧列出待撤销检查点
/checkpoints discard [N] 不恢复文件，仅丢弃待撤销检查点
/permissions     列出已保存的「一直允许」工具
/revoke TOOL     从已保存的「一直允许」列表移除一个工具
/plan            开关计划模式（只读摸底，再交出待批准的计划）
/save  /sessions 更新当前存档（首次创建）/ 列出会话
/rename TITLE    给当前已保存会话设置可搜索的标题
/tag TAG         给当前已保存会话加标签；/untag TAG 移除标签
/pin  /unpin     置顶 / 取消置顶当前已保存会话
/skills          列出工作区技能（.corecoder/skills/<名字>/SKILL.md）
/skill <名字>    预览技能；名字后面接任务则带着技能执行
/mcp             MCP 服务器状态；/mcp reconnect <名字> 拉起挂掉的一台
quit / exit      退出（Ctrl+C 取消当前回合）
```

在 REPL 里，`/export` 把当前保留的对话打印成 Markdown，`/export FILE.md` 把同一份文本写入文件。它是 `corecoder --export-session ID` 的内存版：只包含保留的用户和助手文本，不含工具载荷，也不会调用模型。

用 `corecoder --list-sessions` 找到以前的对话。清单和 `/sessions` 一样显示模型、保存时间和简短预览，单份存档坏了不会挡住其他记录。拿到 ID 后，用 `corecoder --inspect-session ID` 看模型、时间、消息数和仍保留的用户回合数，不显示正文。这两个命令都不用 API key。用 `corecoder -r ID` 继续时，CoreCoder 会先检查存档，再连接模型或 MCP 服务。新档写完整才会替换旧档，途中写入失败仍能从上次完整的存档继续。

不想先列清单时，用 `corecoder --continue`（`-c`）直接续上最新的可读存档，更新但损坏的文件会像清单里一样跳过。加 `--here` 改为只选当前目录记录的最新会话，而不是全局最新。没有匹配时会在读取配置或连接服务前退出 1。和 `-r` 一样，也能配 `--model` 或一次性 `-p` 提示词。

如果旧对话已经不在最近列表里，可以试试 `corecoder --list-sessions "发布检查"`。默认按 ID、模型名、自定义标题或列表里的简短预览查找，不区分大小写，最多列出 20 条匹配结果。

给旧会话起一个容易找回的标题，不改动对话正文：

```bash
corecoder --rename-session ID --title "发布检查"
corecoder --list-sessions "发布检查"
corecoder --rename-session ID --title ""
```

标题只是本地元数据，不会变成一条消息。标题最长 120 个可打印字符，只能占一行，传空标题就清除。改名沿用其他会话命令的原子保存，正文、目录和置顶标记都保留。再次保存同一份存档会保留标题，新建会话分支默认不带标题。有标题的清单和检查 JSON 会多出 `title` 字段，没标题的记录仍保持原来的字段形状。`--search-content` 仍然只查保留的正文，不查标题。

给旧会话加本地标签用 `corecoder --tag-session ID TAG`，移除用 `corecoder --untag-session ID TAG`。标签按大小写不敏感去重，每个会话最多 20 个，每个标签最多 32 个可打印字符且不能含逗号；改标签会保留消息正文、标题、置顶和已记录用量。`--tag TAG` 可按单个标签筛选 `--list-sessions`、`--prune-sessions`、`--usage-report`、`--export-all-sessions` 和 `--backup-sessions`，默认文本查询也会匹配标签，`--json` 只在本会话有标签时增加 `tags` 数组；检查和 JSON 对话导出同样带上该数组。标签不存在时退出 1，非法标签保持存档原样。交互界面里先 `/save`，再用 `/rename TITLE`、`/tag TAG`、`/untag TAG` 改当前已保存会话；`/sessions` 支持查询词以及 `--here`、`--pinned`、`--tag TAG`、`--search-content` 筛选，全程不调用模型。

只记得对话后面的一句话时，用 `corecoder --list-sessions "发布检查" --search-content`。它查存档里仍保留的用户和助手正文，不查工具输出、隐藏字段或自动摘要。最多列出 20 条，预览取第一条仍保留的用户消息，不输出命中正文。这条命令可离线运行，也可以和 `--here`、`--json` 一起用。

想找曾请求过某个文件的会话，加 `--file PATH`。它读取存档里的 `read_file`、`write_file` 和 `edit_file` 请求，不打开目标路径，也不查看工具回复。反斜杠和开头的 `./` 会归一化；相对路径可以匹配完整记录，或匹配另一个路径中目录边界后的同一段路径，绝对路径则必须完全一致。匹配区分大小写，不展开 glob 或 `~`。它可以和查询词、`--search-content`、`--here`、`--tag TAG`、`--pinned`、`--json` 组合，先筛选再取 20 条，JSON 字段保持原样。它匹配的是请求而不是已确认的修改：被拒绝或没有回复的请求也会命中，Bash、MCP 和子 agent 的副作用不在其中。交互界面的 `/sessions` 暂不支持这个筛选。

想按工具找会话，加 `--tool NAME`。它按记录里的工具名精确匹配，包括 Bash、MCP 和子 agent 工具，不打印参数或工具输出；被拒绝或没有回复的请求同样会命中。它可以和其他会话筛选以及 `--json` 组合，先筛选再取 20 条，JSON 字段保持原样，同样只在命令行提供。

想按保存日期筛选会话，可以加 `--since YYYY-MM-DD`、`--until YYYY-MM-DD` 或同时加两个。两端都包含当天，取 `saved_at` 的日期部分；启用日期窗口后，保存日期缺失或无效的会话会被排除。日期和先后顺序会在读取存档前校验，非法日期或 `--since` 晚于 `--until` 会退出 2。它可以和其他会话筛选以及 `--json` 组合，先筛选再取 20 条，JSON 字段和存档保持原样；同一组参数在 `--usage-report` 中的既有行为不变。

脚本里用 `corecoder --list-sessions "发布检查" --json`。标准输出是包含 `id`、`model`、`saved_at` 和 `preview` 的数组，只有设了标题才增加 `title`；没有匹配就输出 `[]`。搜索范围、预览和最多 20 条的限制不变。

`--list-sessions` 默认把置顶存档排在最前，其余按会话 ID 从新到旧排列，最多显示 20 条。加 `--sort saved` 可让置顶组和未置顶组各自按保存时间从新到旧排列，加 `--sort oldest` 则从旧到新排列；保存日期未知的存档排在已知日期之后。加 `--limit N` 可修改 20 条上限，`--limit 0` 表示列出全部匹配。两个选项都在其余筛选之后生效，对文本输出和 `--json` 一致，不改变 JSON 字段结构，也不修改存档，而且只在命令行提供，`/sessions` 保留原有筛选。

重要对话可以用 `corecoder --pin-session ID` 置顶，不再埋在不断增加的新存档后面。置顶项排在普通最近记录之前，`corecoder --list-sessions --pinned` 只列这些会话，JSON 字段保持原样。交互界面先 `/save` 再 `/pin`，`/sessions --pinned` 看置顶清单，`/unpin` 取消标记。再次保存同一份存档会保留置顶，新建会话分支则默认不置顶。离线取消也可以用 `corecoder --unpin-session ID`。

不再需要的存档可以用 `corecoder --delete-session ID` 删除。命令先确认存档能正常读取，再只移除 `~/.corecoder/sessions` 里那一个文件；存档不存在或无法读取时会退出 1 且不删除任何东西，其他存档和 undo 快照都不受影响。整个过程离线完成，不需要 API key。

要清理越来越多的历史存档，可以运行 `corecoder --prune-sessions KEEP`：删除最旧的未置顶存档，只保留最新的 KEEP 个未置顶匹配项；已置顶的存档永不删除，也不计入 KEEP。`--dry-run` 只列出将删除的 ID 而不删除，`--here`、`--tag TAG` 和包含两端的 `--since`/`--until` 保存日期窗口用来限定匹配范围，`--json` 返回 matched、kept、removed、failed 等字段。启用日期窗口时，保存日期未知的存档不参与匹配。无法读取的存档会统计并原样保留，命令不会打印消息预览或正文。

来回切换仓库时，用 `corecoder --list-sessions --here`，或者在交互界面输入 `/sessions --here`，只找从这个目录启动后保存的会话。`/save` 记的是启动交互界面时的目录，不是 Bash 工具最后一次 `cd` 的位置。筛选按目录精确匹配，先筛再取 20 条，可以和搜索词及 `--json` 一起用。没有目录记录的旧档仍能从全量清单找到；会话分支沿用源存档的目录，续聊不会替你切目录。

用 `corecoder --inspect-session ID --json` 单独核对一份存档，不输出正文或预览。结果是一个包含 `id`、`model`、`saved_at`、`stored_messages` 和 `retained_turns` 的对象。存档消息数包含已有的压缩摘要和确认消息，保留回合数只统计仍能拿来分支的用户请求。找不到存档或格式不对时退出码为 1，标准输出留空。

长对话快装不下了，输入 `/context` 看看空间花在哪儿：正文、压缩摘要、工具调用、工具返回和其他消息各占多少。它还列出当前预算和三层压缩的触发阈值。这个数字按消息缓冲区估算，不算另外注入的系统提示、任务清单、工具定义和协议开销，不等于请求大小或账单。要看模型累计用量，还是用 `/tokens`。

对旧存档用 `corecoder --inspect-session ID --context --json` 离线盘点。新增的 `context` 对象包含估算值和未计入的结构化正文条数，不回显消息，不猜旧会话的预算。不加 `--context` 时，原来的 JSON 字段不变。

想看旧会话请求过哪些文件，用 `corecoder --inspect-session ID --file-activity --json`。每条记录包含 `file_path`、`tool`、`requests` 和 `recorded_replies`；只有紧跟在发起请求的助手消息后面的工具回复才计入。存档里的回复可能是拒绝或报错，所以回复数不代表文件真的被改过。路径按模型写下的原样展示，Bash 和子 agent 的副作用不计入，也不会打开或执行磁盘上的任何文件。

想看旧会话整体用过哪些工具，用 `corecoder --inspect-session ID --tool-activity --json`，它把 `--file-activity` 省略的 Bash、MCP 和 agent 工具也统计进来。每条记录包含 `tool`、`requests` 和 `recorded_replies`，配对规则相同；存档里的回复可能是拒绝或报错，所以不代表工具真的成功。参数、工具输出和损坏记录都被忽略，不会打开或执行任何东西。两个统计可以同时请求。

想直接找出哪些工具回复真的失败，用 `corecoder --inspect-session ID --tool-failures --json`。每条记录包含 `tool`、`failed_replies` 和非零 shell `exit_codes`；只有明确的报错/拒绝前缀、被拦截调用和非零退出码才计入，正常输出里碰巧出现 error 一词不会误报。只统计能对上工具调用的回复，不打印工具输出，也可以和其他检查视图一起用，原有 JSON 字段不变。

每次 `/save` 会把该会话累计的 provider 用量写进存档，首次保存后再次 `/save` 更新同一份存档并保留标题、置顶与目录；`/reset` 会清空消息和累计用量，`corecoder -r ID` 恢复这些计数，让 `/tokens` 重启后接着累计，fallback 模型的用量也分别保留。离线查看用 `corecoder --inspect-session ID --usage --json`：`usage` 对象包含 `prompt_tokens`、`completion_tokens`、`total_tokens`、`estimated_cost_usd`（任一已记录模型缺少价格时为 null）和按模型的计数。旧存档没有用量记录时返回 `usage: null`，文本视图显示 `Usage: not recorded`；不加 `--usage` 时原有 JSON 字段不变。

想把多个存档里记下的用量汇总起来，用 `corecoder --usage-report [--json] [--here]`。它离线读取本地存档，按会话和模型列出 token 汇总，并用与 `--usage` 相同的价格表估算费用；缺少价格时 JSON 为 null，文本显示 `cost unavailable`。没有用量记录的旧存档单独计数，加 `--here` 只统计当前目录的会话，不打印也不修改任何消息正文。加 `--since YYYY-MM-DD` 或 `--until YYYY-MM-DD` 可按保存日期筛选闭区间内的会话；此时 JSON 报告带上 `since` 和 `until`，保存日期未知的旧存档不纳入统计。再加 `--daily` 可以按保存日期细分同一份报表，日期新的在前，每天给出会话数、按模型的 token 和估算费用。只有显式加这个选项时 JSON 才多出 `days` 数组；保存日期未知的会话仍计入总表，但不进入每日明细，文本视图会明确说明这一点。再加 `--by-project` 可以按每个会话记录的工目录分组同一份报表，按总 token 从多到少排列，给出会话数、按模型的 token 与估算费用；没有记录目录的会话仍计入总表但不进入项目明细，JSON 只在显式加这个选项时多出 `projects` 数组。再加 `--by-model` 可以按模型分组同一份报表，按总 token 从多到少排列，给出每个模型的会话数、输入与输出 token 和估算费用；JSON 只在显式加这个选项时多出 `models` 数组。加 `--tag TAG` 可只统计带该标签的会话，匹配规则与 `--list-sessions` 相同且不区分大小写，并与其他报表选项及分组选项组合。加 `--by-tag` 可以按会话标签分组同一份报表，按总 token 从多到少排列，给出每组会话数、按模型 token 和估算费用。没有标签的会话归入 `null` 组排在带标签分组之后；一个会话带多个标签时会在每个标签下各计一次，因此各分组之和可能大于总表，JSON 只在显式加这个选项时多出 `tags` 数组。

想不改 JSON 就查看或修改这些估算背后的价格，用 `corecoder --pricing`。它按模型列出当前生效的输入与输出价格（美元/百万 token），给来自你覆盖文件的条目加标记，不需要 API key。加 `--json` 会输出 `{path, models}`，每个模型带有 `model`、`input`、`output` 和 `source`（`builtin` 或 `override`）。`corecoder --set-price MODEL INPUT OUTPUT` 会把非负有限价格原子写入 `~/.corecoder/pricing.json` 并保留其他条目，`corecoder --remove-price MODEL` 删除一条覆盖（没有该覆盖时退出 1）。非法的模型名或价格按用法错误退出，已有的坏 pricing.json 会报错并保持原样，不会被覆盖。费用估算沿用 `--pricing` 的同一套条目校验：坏文件整体忽略，内置价格继续生效。`--pricing`、`--set-price` 与 `--remove-price` 是独立的离线模式，不能彼此组合，也不能与 `--doctor` 或 `--usage-report` 等其他离线命令组合。

想复盘对话但不想继续运行时，用 `corecoder --export-session ID > dialogue.md` 导出 UTF-8 Markdown。它按原序保留存档里仍有的用户和助手正文，不包括内部摘要和结构化工具数据，不修改存档，也不用 API key。已经被压缩掉的回合不会恢复，正文也不会自动脱敏。加 `--format json` 可导出同一份保留对话的机器可读对象：`session_id`、`model`、`saved_at`、可选 `cwd` 和 `title`，以及按原序排列的 `role`/`content` 消息列表。JSON 与 Markdown 的省略范围一致，`--format` 只能和 `--export-session` 一起使用。

需要可读的 Markdown 归档时，用 `corecoder --export-all-sessions ./session-backup`。每份能读取的存档各生成一个 Markdown 文件，另写 `index.json`，记录 ID、模型、保存时间、文件名、存档消息数和保留回合数。加 `--here` 只导出当前目录记录的会话，加 `--tag TAG` 只导出带该标签的会话（规则与 `--list-sessions` 相同，不区分大小写），`--since`/`--until` 限定包含两端的保存日期窗口；启用窗口时保存日期未知的存档不导出。目标目录必须尚不存在：所有文件先在同级暂存目录写完整，再原子改名发布，已有路径绝不替换，导出失败也不会留下发布到一半的备份。原存档不变，正文同样不会自动脱敏。

想连同置顶、标题、目录、用量计数以及当前版本还不认识的字段一起备份原始存档，用 `corecoder --backup-sessions ./session-backup`。命令把每份能读取的 `ID.json` 逐字节复制过去，并写一份 `index.json`，记录每个 ID、模型、保存时间、文件名、SHA-256、字节数、存档消息数和保留回合数。加 `--here` 只备份当前目录记录的会话，加 `--tag TAG` 只备份带该标签的会话（规则与 `--list-sessions` 相同，不区分大小写），`--since`/`--until` 限定包含两端的保存日期窗口；启用窗口时保存日期未知的存档不备份。目标目录必须尚不存在：所有文件先在同级暂存目录写完整，再原子改名发布。恢复时用 `corecoder --restore-sessions ./session-backup`，把缺少的存档写回本地会话目录。命令先验证全部存档和校验和，再开始写入；缺少的 ID 逐字节补回，已有存档直接跳过，不覆盖。只想检查备份是否完整、不恢复任何内容时，用 `corecoder --verify-backup ./session-backup`。它按与恢复相同的规则校验索引、存档校验和、字节数和会话格式，文本输出 `Backup OK: N sessions, B bytes in PATH`；加 `--json` 返回 `{backup, valid, sessions, bytes}`，失败时返回 `{backup, valid: false, sessions: 0, bytes: 0, error}` 并退出 1。它不会创建或修改本地会话。三个命令都离线工作，不改消息正文，也不打印对话。

如果最后一次的方案走偏了，可以在那条请求之前另存一份，再换个问法，不把第一次的回答带给模型。比如原档显示 `Retained turns: 3`：

```bash
corecoder --inspect-session ORIGINAL_ID
corecoder --fork-session ORIGINAL_ID --before-turn 3
corecoder --resume NEW_ID
```

`NEW_ID` 用第二条命令打印的值。分支离线完成，原档一字不动。回合按存档里仍保留的用户消息从 1 开始编号，压缩摘要不占编号，但会和所选请求之前的消息一起留下。它不会找回已压缩掉的原文，也不会撤销文件改动或重跑旧工具。创建新档需要存档所在文件系统支持硬链接。

手头有两份存档，不确定该接着用哪一份？跑 `corecoder --compare-sessions ORIGINAL_ID NEW_ID`。它只告诉你两份记录从开头共有多少条消息、各剩多少条，以及两边都还有内容时第一处不同在哪一条。不显示正文或工具结果，不改存档，也不连接模型。压缩摘要照存档里的样子参与比较；共同开头不代表两份存档一定有同一个来源。

会话 ID 会先清洗成安全字符再拿去当文件名，存档统统落在 `~/.corecoder/sessions` 里，恶意会话名穿越不出去。undo 历史也一样落盘：快照写在 `~/.corecoder/checkpoints.json`，重启之后 `/undo` 照样能往回撤。`/checkpoints` 按从新到旧列出待撤销项、每项会恢复旧内容还是删除新建文件，以及文件是否在编辑后被修改或已经不存在。用 `/undo` 撤销栈顶，或用 `/undo N` 连续撤销最近 N 项；遇到冲突会停下并保留剩余快照。每份快照还会记下这次编辑实际写出的字节；如果文件后来又被手工或 bash 改过，`/undo` 会保留后来的改动和快照，不会直接覆盖。`/tokens` 的费用估算读的是内置价目表，在 `~/.corecoder/pricing.json` 里写自己的价格就会盖掉对应条目，新模型、调价都不用等发版。

不想进 REPL 也可以查看或恢复待撤销检查点：`corecoder --list-checkpoints` 列出与 `/checkpoints` 相同的条目，不打印文件内容；加 `--json` 会返回由 `index`、`path`、`action`、`state` 组成的数组。`corecoder --undo-checkpoints N` 最多恢复 N 份检查点，冲突保护与 `/undo N` 相同：如果最新的检查点因为文件在编辑后被修改而无法恢复，就停下、保留该检查点并以退出码 1 结束。两个命令都离线运行，不需要 API key，也不会改动已保存会话。

如果不想恢复文件，只想丢掉待撤销检查点，可以运行 `corecoder --discard-checkpoints N`。它会从已保存的栈中移除最多 N 条最新记录，不会改动这些检查点对应的文件，因此挡住 `/undo` 的冲突项可以在决定保留较新内容后这样清掉。数量必须在 1 到 100 之间；栈为空时打印 `Nothing to discard.` 并以 0 退出。在 REPL 里，`/checkpoints discard [N]` 有同样的效果，并且不会调用模型。

在花请求额度之前想先核对本机配置，用 `corecoder --doctor` 或 `corecoder --doctor --json`。它报告实际生效的模型和 provider、是否配置了 API key、去掉账号密码、查询串和 fragment 的 base URL、`.env` 位置、`CORECODER.md`、工作区技能、钩子数量、静态检查的 MCP 服务器配置、会话数量和待撤销检查点。它不打印任何 key、header、env 的值或文件正文，不执行钩子、不启动 MCP 服务器，也不连接 provider。本地配置格式损坏时退出 1；只缺 API key 时仅记为警告。


回答在输出上限处被截断时，不能算一个完整的答案。CoreCoder 会读 provider 返回的 `finish_reason`：流以 `length` 结束时，一次性模式仍会打印已生成的部分，但以退出码 1 结束；REPL 会多打一行提示。该回复里的工具调用不会被执行，因为参数可能在 JSON 中途被截断；模型会收到一条说明撞到上限、可以拆小重试的错误。流在没有任何 `finish_reason` 的情况下结束，按断连处理，和 5xx 一样走流中重试。

## 权限

只读工具（`read_file`、`glob`、`grep`、`todo_write`）模型一调就跑。会动手的那些（`edit_file`、`write_file`、`bash`，以及派生子 agent）先停下来等你点头，REPL 启动横幅里能看到当前是哪种模式：

- REPL 里每次调用问一次：允许这一次、本工具一直允许、或者拒绝。「一直允许」按工具记下，写进 `~/.corecoder/permissions.json`，重启也有效；子 agent 继承同一层授权，活走到哪，许可跟到哪。
- 一次性模式（`-p`）没人可问，改动类调用当场被拒，拒绝理由作为普通工具结果回给模型：循环绝不会卡在等一个永远不会来的输入上。可以重复传 `--allow-tool TOOL`，只给本次调用里的指定工具授权，也不写进 `permissions.json`；`--allow-tool` 只能配合 `-p`，不能和 `--yes` 同用，后者仍是脚本和 CI 的一次性全放行。
- 判断本身是 `permissions.py` 里的纯逻辑，终端只是塞进来一个提问回调。不用 TTY 也能单测授权逻辑，或者直接搬进你自己的嵌入场景。
- 不用手改 JSON 也能查看或撤销已经保存的「一直允许」：`corecoder --permissions` 列出所有已保存工具，`corecoder --permissions --json` 返回 `{path, always}`；`corecoder --revoke-tool TOOL` 删除一项并保留其余配置，找不到时退出 1，授权文件格式损坏时报告错误且不改动文件。REPL 里 `/permissions` 显示当前会话的已保存授权，`/revoke TOOL` 从会话和存储中移除一项。这些命令完全离线，不需要 API key。

## 计划模式

REPL 里 `/plan` 开关计划模式。开着的时候，提示符变成 `(plan)`，一切改动类调用（写文件、编辑、bash、MCP 工具、子 agent）当场被拒：拒绝理由作为普通工具结果回给模型，让它用只读工具继续摸底，给出一份编号计划。计划看着没问题，敲 `approve`（或再敲一次 `/plan`）就把执行权交回去，agent 接着干活。机制上就是 `Agent` 身上的一个开关，加授权闸前面多出来的一支拒绝分支，授权闸本身一行没动；不落盘计划文件，会话之间也不记任何东西。

## 工作区技能

反复要交代的指令（评审清单、发版流程、团队的代码风格），以纯 Markdown 存进项目里：一个技能一个文件，放在 `.corecoder/skills/<名字>/SKILL.md`，按你启动 CoreCoder 的目录找。`/skills` 列出工作区里有什么；`/skill review` 把文件原样打印出来，让你先确认会发出去的内容，对话一个字不动；`/skill review 检查 src/parser.py` 则把这份 Markdown 垫在任务前面，一起走普通的聊天入口，计划模式、授权和流式输出都和手敲消息完全一致，这一来一回也照常进会话存档。写脚本时可以运行 `corecoder -p "..." --skill review`（重复 `--skill` 按顺序前置多个），用同一批文件和安全校验，无需进入 REPL。

只读你点名的那一个文件，而且只是读：技能目录里的东西不会被执行、不会自动加载，没有全局技能发现；名字不是单一路径段、技能是符号链接、文件超过 64 KB、内容不是 UTF-8 文本，统统拒绝。技能不带来任何新工具或新权限，它只是垫在你提示词前面的一段文字。

## 项目指令

整个项目都要遵守的约定，放进工作目录根部的 `CORECODER.md`。CoreCoder 在 Agent 启动时读取这一个文件，位置是你启动它的目录，并把它加到系统提示词的 `# Project instructions` 一节里。子 agent 也会拿到同一份；计划模式、授权、钩子和会话存档照旧工作：它只是提示词文本，不进对话历史，也不会写进保存的会话。

只从当前工作目录根读这个文件，不向父目录、`~/.corecoder` 或子目录查找。文件不存在时提示词保持不变，空文件或只有空白也不注入内容。符号链接、不是普通文件、无法读取、超过 64 KB 或不是 UTF-8 文本的都会被拒绝；遇到这些情况，CoreCoder 启动时报明确错误并退出，不会悄悄跳过指令继续跑。项目指令不会带来新工具或新权限，也不会被执行；只对某类任务生效的清单，用工作区技能按需加载。

## 钩子

在 `~/.corecoder` 下放一个 `hooks.json`，就能让你自己的 shell 命令在每次工具调用前后跑起来，思路和 Claude Code 的 hooks 一致：

```json
{
  "PreToolUse":  [{"matcher": "bash", "command": "cat >> ~/.corecoder/audit.jsonl"}],
  "PostToolUse": [{"matcher": "*",    "command": "cat >> ~/.corecoder/trace.jsonl"}]
}
```

每个钩子从 stdin 拿到这次调用的 JSON（`tool_name`、`tool_input`，post 钩子还带 `tool_response`）。matcher 是精确的工具名，留空或写 `*` 表示对所有工具生效。pre 钩子可以否决这次调用：退出码 2，它的 stderr 会作为理由回给模型，让它换条路走。post 钩子只观察，永远拦不住。钩子报错或超过十秒会被跳过并记一条警告：钩子是来帮忙的，没权力弄死循环。整个机制就是 `hooks.py` 一个文件，REPL 启动横幅会显示加载了几条。

两个能直接抄走的（命令里用了 `jq`，装一下就有）：

```bash
# 1. lint 门：每次 edit/write 之后立刻对改动的文件跑快速 lint。
#    模型同一回合就能看到输出，自己把低级错误修了，不用等 CI 回来。
{
  "PostToolUse": [{
    "matcher": "edit_file",
    "command": "f=$(jq -r .tool_input.file_path); ruff check \"$f\" 2>&1 | head -20"
  }]
}

# 2. 写保护：指定路径一律不让 agent 碰。退出码 2 当场否决，
#    拒绝原因会送到模型那边。
{
  "PreToolUse": [{
    "matcher": "edit_file",
    "command": "case \"$(jq -r .tool_input.file_path)\" in .env*|*/secrets/*|*.pem) echo 'that path is off-limits' >&2; exit 2;; esac"
  }]
}
```

两个例子都是纯 shell；除了 JSON 形状和退出码 2 否决这两个约定，没有任何 CoreCoder 特有的语法。

## MCP 服务器

在 `~/.corecoder` 下放一个 `mcp.json`。本地服务器填 `command`，远程 Streamable HTTP 服务器填 `url`，需要认证时再配请求头：

```json
{
  "mcpServers": {
    "filesystem": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]},
    "remote": {"url": "https://your-mcp-server.example/mcp", "headers": {"Authorization": "Bearer YOUR_MCP_TOKEN"}}
  }
}
```

两种连接都会在启动时握手、确认服务器能力，并沿着 `nextCursor` 读完 `tools/list` 的每一页；服务器返回畸形或重复游标时，这次启动直接失败而不是死循环。远程工具注册成 `mcp__<服务器>__<工具>`，走原有授权闸和钩子，不会自动被当成只读操作。`/mcp` 看服务器状态，`/mcp reconnect <名字>` 新建进程或 HTTP 会话，agent 手里已有的工具仍然可用。失败的调用不会自动重放，因为服务器可能已经执行过它。

声明了 `resources` 的服务器还会多一个 `mcp__<服务器>__resources` 工具，用来列资料、查 URI 模板、按需读取文本，不把整份资源目录塞进提示词。只有资源、没有 `tools/list` 的服务器也能接入。若名字与远程工具冲突，资源桥会在末尾加下划线找空位，不覆盖原有工具。

声明了 `prompts` 的服务器则多一个 `mcp__<服务器>__prompts` 工具，只有提示模板、没有 `tools/list` 的服务器也能接入。用 `{"action": "list"}` 查看模板名，或用 `{"action": "get", "name": "code_review", "arguments": {"code": "print('hello')"}} 传入服务器定义的参数并渲染模板。返回的文本消息只是外部数据；非文本内容和超过 32,768 字符的结果会明确报错。

例如名为 `remote` 的服务器，资源桥接受以下参数。示例里的 `project://guide` 要换成该服务器实际返回的 URI：

```json
{"action": "list"}
{"action": "templates"}
{"action": "read", "uri": "project://guide"}
```

翻页时，把返回的 `nextCursor` 原样放进 `cursor`，目录和模板都按页读取。URI 只传给已配置的服务器，不会被客户端拿来打开本地文件或另发 HTTP 请求。一次读取可以带回多个文本条目，保留各自 URI 和 MIME 信息；二进制资源和超过 32,768 字符的结果会明确报错，不悄悄省略或截断。资源调用仍受原有授权、plan mode 和 hooks 控制，不因为叫“读取”就自动放行。

初始化请求的超时是十五秒，工具调用是六十秒。其他请求超时后，两种连接都会发送带请求 ID 和原因的 best-effort `notifications/cancelled`，随后忽略迟到回复；`initialize` 永不取消。即使旧调用等待超时的同时客户端已经重连，取消通知也只发往发起该请求的原连接。服务器可以不理会取消，原调用仍绝不自动重放。HTTP 支持 JSON 和 SSE 响应，携带协商后的协议版本与会话头，每个响应最多 4 MiB，读取正文时会检查剩余调用预算。DNS 和状态行、响应头解析仍遵循标准库的阻塞网络行为，不承诺严格的端到端截止时间。不实现旧式 SSE 地址发现、OAuth 登录或资源订阅。远程认证请用 HTTPS；客户端不跟随重定向。请求头按字面值使用，不会展开环境变量。

握手和工具包装仍共用 `mcp.py`，`mcp_http.py` 只管 HTTP 传输。没有配置文件时一切照旧。可直接照着[本地文件系统示例](examples/mcp_filesystem.md)或[远程 HTTP 配置](examples/mcp_http.md)试。
