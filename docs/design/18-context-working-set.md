# 18 阅读会话改为长对话的上下文管理：一个会话号、工作集、上下文文件清单、压缩后核对

| 项 | 内容 |
|---|---|
| 状态 | 已实现（2.5.0，2026-12-07，用户确认方案后实施）；D-27 至 D-36 在 2.7.0 实现；D-37 已实现，随 2.7.0 之后的版本发布；真实 agent 长对话里按规程运行（AC-09）未做 |
| 关系 | 修订[设计稿 13](13-reading-session-display.md)：D-02（笔记字段）、D-03（handoff 是唯一文件）、D-05（每 5 次检索提醒）、D-06（展示）；会话号的来源修订 `interfaces/runtime.py` 的"每个进程新开一个"。不改变三列模型：全部内容仍是过程事件，不能作为依据（I11） |
| 适用范围 | `services/reading.py`、`interfaces/runtime.py`、`interfaces/ops.py`、`interfaces/mcp.py`、`interfaces/cli.py`（`hook`、`agent-setup`）、`interfaces/agent_setup.py`；前端 `pages/Reading.tsx`、Home；Skill RULES 第 8 节、burrowl-read、burrowl-work |
| 维护方式 | 决定有变化时先改 §2；稳定说明在 CORE / ARCHITECTURE / GLOSSARY，DEVELOPMENT_HISTORY 补记 |

## 1. 背景（2026-12-04 至 12-07 的讨论）

实际使用中阅读会话有三个问题：

| 问题 | 原因 |
|---|---|
| 一次 agent 任务会话被拆成多个阅读会话，或几次任务混在一起 | 会话号取 MCP 进程：MCP 重启就换号；resume、fork 后无从对应 |
| "认知"只是某一次对话里的看法，可能错、可能不全，读起来却像结论；随压缩被遗忘时没人知道 | `findings` 是整份替换的平面列表，没有和上下文的关系 |
| handoff 只是一个文件，人看不到 agent 实际用来管理上下文的那套文件；压缩后 AI 不知道该重新加载什么 | handoff 只有快照和一个路径；没有"重新加载"的入口与时机 |

外部事实（检索，2026-12）：MCP 传输层的会话号跟着连接，不代表一次对话，且有提案要去掉；agent 自己的会话号（Claude Code、Codex）只有钩子拿得到，fork、compact 时字段还不可靠；压缩是有损的，规则类信息最容易丢，通行做法是把关键条目钉在摘要之外、给稳定编号、压缩后对照；长会话里 server instructions 会漂移。

用户的定位：一个 agent 任务会话对应一个 burrowl 阅读会话；burrowl 要能呈现并查看 agent 自己的上下文管理文件（handoff 只是其中一种）；用工作集帮人干预上下文，人只维护会话页，工作集始终只写当前最终状态；不依赖钩子，用说明文件里的固定文字兜底。

## 2. 决定

### A 一个 agent 任务会话 = 一个会话号

| 编号 | 决定 |
|---|---|
| D-01 | 不再区分"进程会话"和"阅读会话"：**一个会话号就是阅读会话**，读取记录、检索命中、判断、笔记都记在它下面。区分进程对人没有意义，还会让 MCP 重启后 AI 改写不了重启前自己写的判断 |
| D-02 | 会话号的来源依次是：环境变量 `BURROWL_SESSION`（burrowl 启动的 agent）→ 本进程 attach 过的会话 → 进程启动时新开的号。attach 由 `reading_open`（新任务）与 `reading_resume`（接回已有会话）完成，之后这个 MCP 进程的所有调用都记在该会话号下 |
| D-03 | attach 的限制：目标会话必须存在、有 AI 活动，且**同一 AI 身份**（`actor_id` 相同）；每次 attach 记一条 `reading.attach` 事件（含来源进程号）。attach 之前进程号下已有的少量记录，读取时并入目标会话（不改旧行） |
| D-04 | fork：`reading_open(forked_from=原会话号)` 新开会话，记下来源，并把来源会话当时的工作集复制为新会话的第一版；页面显示"分叉自"。clear 或新任务：`reading_open` 新开会话 |
| D-27 | **修订 D-02（2026-12-24）：归属按每次调用决定，burrowl 不保存"当前会话"**。有的客户端让几个并发任务共用一个 MCP 进程，按进程归属会让任务互相写进对方的会话。除 `reading_open`、`reading_resume` 外，MCP 层给每个工具加参数 `reading_session`（不进操作注册表），在 schema 里就是必填；核对同 D-03，只对这一次生效。没带就返回 `SESSION_REQUIRED`、不执行，只有一个任务时也一样，所以还没打开会话的任务不会记到别人名下。例外：`reading_list`、`system_status` 等不依赖归属的操作，带了 `session_id` 的 `reading_get`、`session_events`；`BURROWL_SESSION` 固定会话号的进程可以不带。进程编号启动后不变，只用来标记哪些会话用过同一个进程。旧版接回前的零散记录读时仍并入；打开过或接回过的会话永远不并进别的会话 |
| D-28 | 工作台会话页显示：对应的 agent 会话号（可多个，`reading_resume` 也接受 `agent_session`）；用过同一 MCP 进程的其他阅读会话，旧版按进程归属的标"旧记录可能混入"（只提示，不能事后分开）。同一 agent 会话号再次 `reading_open` 时返回 `existing_session` 提示，不自动合并 |
| D-29 | AI 改写判断只看会话、不看作者：MCP 的 AI 身份默认都是 `ai:mcp`，按作者放行等于任何任务都能改 |
| D-30 | **AI 没看到的人的改动不能丢**：AI 写工作集时，如果还有没拉取的人的改动，"已看到的版本"不前移，`notice` 一直带到 AI 拉取为止；AI 要改的正是人改过的项（或目的）时返回 `WORKING_SET_CHANGED`、不写入，先 `context_get` 再改。`context_update` 的结果带上目的，会话号填错时能看出来 |
| D-31 | **命令行以 AI 身份调用时和 MCP 一样要指明会话**（修订设计稿 07 D-11）：`burrowl call … --reading-session ses_…`，或用 `BURROWL_SESSION` 固定；没指明返回 `SESSION_REQUIRED`、不执行，例外同 D-27。原来按父进程号与日期推定，同一终端里的几个任务会并成一个会话。人的命令行不变 |
| D-32 | **两个对话用同一个阅读会话时不互相覆盖**：`context_update(base_version=手上的版本)`，之后有人或另一个对话改过同一项就返回 `WORKING_SET_CHANGED`；改的是别的项则写入，并在 `missed` 里带回漏看的改动。`context_get(agent_session=…)` 按对话记下谁已拉取，`prompt` 钩子按对话提示。`base_version` 不强制，不带时只防盖掉人的改动（D-30） |
| D-33 | 先后按写入顺序判断，不只比时间戳：Windows 时钟约 15 毫秒一跳，时间戳会相同。同一时刻的事件按账本行的顺序排；边界事件记下当时最后一条读取（`last_read`），用来分清读取在边界前还是后。旧边界没有这个字段，仍只比时间 |
| D-34 | **agent 里分叉（fork / branch）出的对话要另开阅读会话**：分叉后对话号是新的，上下文却是复制来的，AI 会接着用原对话的会话号。`session-start` 钩子收到 `source=fork`，或从对话记录看出是分叉（Claude Code：文件开头复制来的行带原对话号）时，要求 AI 调用 `reading_open(forked_from=原会话, agent_session=新对话号)`；会话开始时记录还没写出来，就在第一次 `prompt` 补提醒一次（记 `reading.fork_hint`）。AI 带着新对话号去接回原会话时，结果里带 `fork_note`。只提示，不拦也不自动开。原来的分叉分支要求"新对话号已对应阅读会话"，实际不会触发 |
| D-35 | **工作台显示绑定的 AI 对话标题**：列表显示最近接上的一个，会话页显示全部，并列出从它分叉出的会话。标题每次读取时从 agent 本机文件取（Claude Code 的对话记录、Codex 的 `session_index.jsonl`），改名后跟着变，不存进账本；其他 agent 由 AI 用 `agent_title` 报。是 D-13"对话记录不解析"的例外：只取标题与分叉来源。标题只给工作台，不给 AI |
| D-36 | **不绑定某一家 agent**（修订 D-11、D-23）：按 MCP 握手时客户端报的名字判断是谁在调用，`reading_open` 只写调用者自己的说明文件；不认得的不猜、不动别家的文件，结果里告诉 AI 用 `burrowl agent-setup --file <说明文件> --agent <客户端名>`（先征得用户同意）。写过的文件记在安装记录 `agent_files`，升级时刷新，用户删掉标记块就不写回。客户端名记进会话，工作台显示它。各家的专有知识（说明文件位置、标题、分叉来源）只放在 `services/agent_sessions.py`，是锦上添花，没有它们流程也要走得通。原来只看本机有没有 `~/.claude`、`~/.codex`，会替陌生客户端改 Claude 的文件，还对它说"写进你的说明文件" |
| D-37 | **会话标题固定，与目的分开**（2026-12-24）：标题取第一次写的目的，之后 AI 改写目的不影响它；只有人能改（`context.rename`，effect=user，清空恢复默认）。改标题不是改工作集：版本号不动，也不提示 AI。没写自己目的的分叉会话沿用来源会话的标题。目的照常更新，会话页在工作集里显示为"当前目的" |
| D-05 | 钩子能给出 agent 自己的会话号时，`reading_open(agent_session=…)` 记下它，钩子随后可以用它找到对应的会话号（§F）。没有钩子时由 AI 记住会话号（说明文件里的固定文字要求它写进任务列表或进度文件） |

### B 工作集：只写当前最终状态

| 编号 | 决定 |
|---|---|
| D-06 | 工作集是一个会话的"现在是什么"：**目的**一句，加若干项，每项 `{key, kind, text, refs}`。`kind`：`goal` 目标、`constraint` 约束、`decision` 决定、`lesson` 经验教训、`finding` 认知。`key` 是稳定编号（如 `C-3`），由系统按类型分配，摘要和对话里用编号指代 |
| D-07 | **只显示和加载最新状态**：修正就改写那一项，完成或不再适用就删除；不设"已作废"标记、不留作废清单。错误有复用价值时提炼成 `lesson`，教训也只保留最新说法。历史仍在账本里（只追加，I1），会话页的第三层可以翻看，但从不加载进上下文 |
| D-08 | 写入：AI 用 `context_update(set, remove, purpose)`；人在会话页直接编辑（`context.edit`，effect=user）。人在对话里口述的约束或修改，由 AI 记入并带 `said`（原话），显示"依口述"。工作集是过程笔记，不是账本里的判断，所以不受"更正、撤回只能由人做"约束（I5）的限制 |
| D-09 | 预算：默认约 2000 token（按字符估算：中日韩文字 1 字约 1 token，其余 4 字符约 1 token），数据目录配置 `config.json` 的 `reading.working_set_budget`（暂未放进设置页）。超出时写入仍成功，返回 `OVER_BUDGET` 提示并进入人的待处理队列。单项正文 ≤ 300 字，`refs` ≤ 10 且必须存在 |
| D-10 | 每次改动工作集版本号加一。`context_get(since_version)` 只返回改动的项（新增或改写的、删除的 key） |

### C 上下文文件清单

| 编号 | 决定 |
|---|---|
| D-11 | agent 用来管理上下文的文件**全部由 AI 登记**：`context_files(add, remove, confirm)`，每项 `{path, kind, note}`，`kind`：`rules` 规则、`memory` 记忆、`plan` 计划、`progress` 进度、`handoff` 交接、`transcript` 对话记录、`other`。不按 agent 类型自动登记；`reading_open` 只返回一份"常见位置"提示清单让 AI 对照 |
| D-12 | 一致性：清单有版本，撤销只标"已不用"；开始、压缩或恢复后、交接前，AI 必须确认一次清单完整（`confirm=true`，没变化也确认）。系统在读取时标出漂移：文件不存在、自上次确认后内容有变 |
| D-13 | 登记与确认时记下每个文件的指纹（sha256、大小、修改时间）；`handoff`、`plan`、`progress` 三类同时把内容存成快照（≤ 512 KB，按 sha256 去重存进 blobs），会话页可以对比前后。对话记录只跟踪路径，不解析、不存快照 |
| D-14 | 工作台可以点开清单里任何登记过的文件（含已不用的）实时阅读：只读这个会话登记过的绝对路径、文本类后缀（`.md .markdown .txt .jsonl .json .yaml .yml .toml .log`），超过 512 KB 时只显示末尾 512 KB；只给工作台，MCP 不能调用（沿用设计稿 13 D-03 的边界） |

### D 压缩、恢复之后的规程

| 编号 | 决定 |
|---|---|
| D-15 | **上下文规程**（Skill RULES 第 8 节）：开始时 `reading_open`（写目的、登记文件）；压缩、恢复或 MCP 重启后 `reading_resume` → 按返回内容与当前上下文逐项比对 → `context_check` 提交；阶段结束或交接前更新工作集、确认文件清单 |
| D-16 | `reading_resume(session_id, reason)` 记一条**上下文边界**事件 `reading.resume`（`reason`：compact / resume / restart / unknown），返回：完整工作集（附"与你的记忆或摘要冲突时以工作集为准"）、文件清单及自上次确认后的变化、**压缩前读过、之后没再读的原件段落**、规程的下一步 |
| D-17 | `context_check(conflicts, files_confirmed, note)`：`conflicts` 是 AI 发现的工作集与当前上下文的冲突（`{key?, text}`）。一次边界 + 一次核对就是这次的**压缩报告**；没有冲突时会话页只显示"已核对，无问题" |
| D-18 | 三层可靠性（写进 RULES）：**实证**（依据是原件或判断，且本次边界之后读过）可用于动手与决策；**记载**（在工作集或账本里有记录、边界后没重读）用于动手前先重读；**记忆**（只在 AI 的摘要或印象里）不能作依据，值得留就补进工作集。"主动读关键实证"不做成流程（用户判断效果不一定好）；只在使用时提醒：判断引用了边界前读过、边界后没重读的段落时返回 `STALE_READ_CITATION` 提示（只提示，不改写入结果，不进坐标） |

### E 人的维护：只处理例外

| 编号 | 决定 |
|---|---|
| D-19 | 会话页三层：**第一层**一行概要（标题、工作集版本）与三个状态灯（文件清单已确认、上次边界后已核对、待处理 N 条）；**第二层**工作集，可直接编辑、删除、新增；**第三层**展开查看：压缩报告、文件清单与内容、读取记录（标"边界前读过"）、检索记录、写下的判断、工作集历史 |
| D-20 | **待处理队列**只收例外，每条一行：核对报出的冲突（处理方式：改工作集，或忽略）、工作集超出预算。其余（AI 自己维护的项、无冲突的核对）都不进队列。首页卡片显示待处理条数 |
| D-21 | 只有第二层工作集会被加载进上下文：会话开始、恢复、fork（完整）；**每次压缩之后**（完整）；人在会话页改了工作集之后（只加载改动）。人的改动经 MCP 结果里的一行 `notice` 告知 AI（只在 AI 已拿到的版本落后于人改后的版本时出现，事件触发，不是每次都带）；AI 一直不调用 burrowl 时它不会知道，有钩子的 agent 可在用户每次发消息时检查（§F） |
| D-22 | 去掉设计稿 13 D-05 的"每 5 次检索提醒一次"：常规提醒会持续占用上下文。只在 AI 还没打开阅读会话时，检索结果里提醒一次 `reading_open` |

### F 兜底与钩子

| 编号 | 决定 |
|---|---|
| D-23 | **L1 兜底：说明文件里的固定文字**，默认写入、写后提示，不另行确认（用户决定；是 AGENTS.md"动用户系统之前先确认"的例外）。写在用户级说明文件（`~/.claude/CLAUDE.md`；`~/.codex/` 存在时 `~/.codex/AGENTS.md`），不写进项目仓库；用 `<!-- burrowl:begin -->…<!-- burrowl:end -->` 标记，重复写入只替换这一块。写入时机：`burrowl agent-setup`（安装指引里要求运行）；`reading_open` 时检查，缺了就补写并在结果的 `notice` 里说明写到了哪里、怎样移除 |
| D-24 | 不做每次调用都带的状态行（L0）：会持续污染上下文，也不如 L1 可靠 |
| D-25 | **钩子不逐个适配代码**：提供通用命令 `burrowl hook <session-start|pre-compact|prompt>`，从标准输入读 JSON，兼容 `session_id`、`source`/`trigger` 等字段名；按 agent 会话号找 `reading_open` 记下的阅读会话。`session-start` 输出会话号与规程（找到时附工作集）；`pre-compact` 记一条上下文边界（`reading.compact`，执行者 `system:hook`）；`prompt` 只在人改过工作集、AI 尚未拉取时输出一行提示。各 agent 的配置写法放进安装指引，由用户让 agent 自己装；装不上的走 L1 |
| D-26 | 旧数据照常可读：`reading.note` 的 `purpose` 并入目的，`findings` 显示为 `finding` 项（编号 `F-n`），`handoff_source` 显示为 `handoff` 类文件，`handoff` 快照保留在第三层。`reading_note` 操作保留给旧客户端，说明改为"已由 reading_open / context_update 代替" |

### 被放弃的做法

| 做法 | 放弃原因 |
|---|---|
| 只有一个会话时可以省略 `reading_session` | 第一个任务打开会话后，另一个还没打开会话的任务省略会话号，会记到第一个任务名下；进程分不出这两种情况 |
| 用 MCP 传输层会话号或请求的 `_meta` 区分任务 | stdio 一个连接只有一个会话；`_meta` 里有没有任务标识由客户端决定，不通用 |
| 进程会话 `ses_` 与阅读会话 `rs_` 两级 | 对人无意义；MCP 重启后 AI 改写不了自己写的判断 |
| 按 agent 类型自动登记上下文文件（适配档案） | 同一 agent 的不同会话也可能用不同的文件；以 AI 登记 + 定期确认保证一致 |
| 作废清单、"依口述作废"标记 | 用户要求工作集只写当前最终状态 |
| 每次工具结果带状态行（L0） | 持续污染上下文 |
| 解析 agent 的对话记录、按摘要匹配编号自动出压缩报告 | 用户要求按 agent 自己的管理系统来，只跟踪路径 |
| 压缩后强制 AI 重读关键实证 | 效果不确定、成本高；改为引用时提示 |

## 3. 对不变式与影响表的影响

- I1：不加账本表，全部写成 `events` 里的过程事件（`reading.open / attach / resume / compact`、`context.update / files / check`），只追加；快照存进 blobs（内容寻址）。
- I4：会话号不再只由进程决定，但**身份**仍由入口决定（MCP 一律是 AI）；attach 只能接到同一 AI 身份的会话，不能借此冒充别的 AI 或人。
- I5：人在工作台编辑工作集是 effect=user；工作集是过程笔记，不是判断，AI 可以改写自己会话的工作集。
- I11：工作集、文件清单、核对都是过程内容，不能作为依据；`refs` 只是指向。
- `reading.` 与 `context.` 前缀进 `INTERNAL_OPS`、`purge.SYSTEM_OPS`。

## 4. 实现与验收

| 编号 | 内容 | 状态 |
|---|---|---|
| AC-01 | `reading_open` / `reading_resume` 的 attach：同一进程后续调用记到目标会话；不同 AI 身份拒绝；attach 前的记录并入；fork 复制工作集 | `tests/test_context.py` |
| AC-02 | 工作集：按类型分配编号、改写与删除、只给最新状态、`since_version` 差异、预算提示、`refs` 校验、人编辑后 AI 拿到 `notice` | `tests/test_context.py` |
| AC-03 | 文件清单：登记、撤销、确认、指纹、三类快照、漂移标记；工作台实时读只读登记过的路径，MCP 不可用 | `tests/test_context.py` |
| AC-04 | 边界与核对：`reading_resume` 返回边界前读过、边界后没重读的段落；`context_check` 的冲突进待处理队列，人编辑或忽略后消失；`STALE_READ_CITATION` | `tests/test_context.py` |
| AC-05 | 旧 `reading.note` 数据按 D-26 显示 | `tests/test_reading.py` |
| AC-06 | `burrowl hook` 三个事件、`burrowl agent-setup` 的标记块写入与替换（测试用临时家目录） | `tests/test_context.py` |
| AC-07 | 会话页三层、状态灯、待处理队列、工作集编辑、文件查看 | `frontend/src/pages/Reading.test.tsx` |
| AC-08 | 文档与 Skill：RULES 第 8 节上下文规程、MCP instructions、安装指引里的钩子写法 | `tests/test_docs.py` |
| AC-10 | 一个 MCP 进程里几个任务交替、并行调用互不混入；没指明会话时拒绝且什么都不写；AI 没拉取时不能盖掉人的改动；工作台显示共用进程的会话 | `tests/test_context.py`、`Reading.test.tsx`；真实多任务客户端未验证 |
| AC-11 | 命令行 AI 必须指明会话；两个对话不互相覆盖、按对话提示；时间戳全相同时先后仍正确 | `tests/test_context.py`、`tests/test_interfaces.py` |
| AC-12 | 分叉的对话被提示另开会话、复制工作集、互不影响；工作台显示绑定对话的标题与分叉出的会话 | `tests/test_context.py`、`Reading.test.tsx`；用本机真实对话记录试读过标题与分叉来源，真实分叉对话里 AI 是否照做未验证 |
| AC-13 | 没有钩子、没有说明文件的陌生客户端，只凭工具返回的提示走通打开、写入、忘了会话号、接回、分叉；只写调用者自己的说明文件 | `tests/test_context.py`；用协议测试客户端跑过，没有在真实的第三方 agent 上验证 |
| AC-14 | AI 多次改写目的后标题不变；人改标题、清空恢复；AI 不能改标题 | `tests/test_context.py`、`Reading.test.tsx` |
| AC-09 | 真实 agent 在一次带压缩的长对话里按规程运行 | 未做 |

## 5. 已知差距

- AI 填了别的任务的会话号时系统看不出（身份相同），只能靠返回的目的自己发现。
- 两个对话同时用同一个阅读会话、又都没有钩子时，MCP 结果里的 `notice` 仍按阅读会话记：一个拉取后另一个收不到提示，要靠 `base_version` 在写入时发现（D-32）；AI 不带它就发现不了另一个对话的改动。
- 不带 `--data` 的 MCP 跟随默认数据目录：任务进行中切换默认，之后的调用会得到 `NOT_FOUND`，不会写错地方；要让任务不受影响就用 `--data` 固定。
- 会话号靠 AI 记在进度文件里时，两个任务共用一份进度文件可能取错会话号；有钩子的 agent 按对话号对应，不受影响。
- 2.6.0 及以前已经混在一起的记录不能自动分开，只标出可能混入的会话。
- 没有钩子的 agent 分叉后，AI 可能不知道自己是分叉出来的，会接着用原会话号，系统也认不出；只能靠说明文件里的要求，或由用户告诉它。分叉时复制的是 AI 开新会话那一刻原会话的工作集，不是分叉那一刻的。
- 标题与分叉来源依赖 Claude Code、Codex 的本机文件格式（不是公开接口），格式变了就读不到，页面退回只显示对话号；工作台和 agent 不在同一台机器、同一用户下时也读不到。
- 没有钩子时，压缩是否发生只能靠 AI 按说明文件调用 `reading_resume`；AI 不调用就没有边界记录。
- 人改了工作集而 AI 一直不调用 burrowl 时，没有钩子的 agent 不会知道。
- 未归属的零散会话（AI 没有 attach 就开始工作的进程）不自动合并，只在列表里显示。
- 自动写说明文件只覆盖 Claude Code 与 Codex；其他 agent 要运行一次 `agent-setup --file`（D-36）。客户端不报名字或报得不准时按不认得处理。
- 压缩报告里的冲突来自 AI 自己的比对，属于自评；工作台标明来源。
