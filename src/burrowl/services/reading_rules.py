"""阅读会话的交互规则文字（设计稿 18 D-59 至 D-61、D-65）：只在这里写一份，各处从这里取。

- SHORT：约 5 条短规则，放在客户端会常驻的位置（说明文件的标记块、MCP instructions）；
- TOOL_NOTE：几个关键工具的说明里加的一句，没有说明文件时靠它；
- FULL：完整交互规则，打开、接回、压缩后各给一次；与 skills/RULES.md 第 8 节的正文相同（tests/test_docs.py 核对）；
- RECHECK：接回后的核对步骤。
改了 SHORT 就把 VERSION 加一：AI 打开会话时报告它看到的版本，旧了会被提醒更新说明文件（D-62）。
"""
# ruff: noqa: E501 - 规则正文一条一行，要与 RULES.md 逐字相同
VERSION = 1

PRIORITY = "用户最新说的话 > 约定 > 已登记的文件 > 你的摘要和记忆；事实和数据以原件为准，进度以你自己的摘要和文件为准"

SHORT = (
    "每次调用 burrowl 都带 reading_session=自己任务的会话号（ses_…，reading_open 返回）；没有就先 reading_open，"
    "从别的对话分叉出来的用 reading_open(forked_from=原会话号) 另开。",
    "**前文只剩摘要，或会话刚恢复时，先调用 reading_resume(session_id=会话号)**，再做别的。",
    "**新建计划、进度、交接、规则类文件后，立即用 context_files 登记**。",
    "用户新说的约束、作出的决定，立即用 context_update 记进约定。",
    f"冲突时以谁为准：{PRIORITY}。",
)
POINTER = "查资料用 Skill burrowl-read，做记录用 burrowl-work。"

NOTED_TOOLS = ("reading.open", "reading.resume", "search", "artifact.read", "context.update")
TOOL_NOTE = "前文只剩摘要时先调用 reading_resume。"

RECHECK = (
    "1. 对照约定：你现在的理解与每一项是否一致，有没有遗漏或冲突。",
    "2. 对照文件清单：drift 标出有变化的文件按需重读；在用而没登记的用 context_files 补上。",
    "3. 看材料索引：要动手、作决定、引用原文或数字时，先用 artifact_read 重读对应段落；不要现在全部重读。",
    "4. 用 context_check 提交：冲突（没有也提交）、files_confirmed、understanding（你当前的理解）。",
)

CHECK_NOW = ("burrowl：上下文压缩过，这个任务的阅读会话 {sid} 还没有核对。现在先核对，再继续：按接回后的核对步骤对照约定和文件清单，"
             "调用 context_check(reading_session=\"{sid}\", conflicts=[…], files_confirmed=…, understanding={{doing, progress, "
             "assumptions, unsure}})。上下文里没有约定和核对步骤时，先调用 reading_resume(session_id=\"{sid}\", reason=\"compact\")。"
             "核对完用一两句告诉用户结果；用户没有新要求时不要另开新工作。")
MISSING_UNDERSTANDING = ("这次核对没有说明你当前的理解。请再调用一次 context_check，带 understanding={doing, progress, assumptions, "
                         "unsure}：如实写，没把握的写进 unsure；它只给用户看。")

FULL = f"""**会话号**
- 每次调用都带 `reading_session=你的会话号`：几个任务可能共用一个 MCP 连接，burrowl 只认这个号。把它连同目的记进你的任务列表或进度文件。命令行调用用 `--reading-session`。
- 返回 `SESSION_REQUIRED` 表示**没有执行**：带上自己的会话号重试；忘了用 `reading_list` 按目的找，不要猜。返回的 `purpose` 不是你的任务，说明填错了号，停下来核对。
- 替同一任务干活的子 agent 用同一个号；独立的任务自己 `reading_open`。
- 这个对话是从别的对话分叉（fork / branch）出来的，上下文里的会话号就属于原对话：先 `reading_open(forked_from=那个会话号)` 开自己的。返回里有 `fork_note` 时照做。
- 只能改写自己会话写的判断；以前会话写的，先接回那个会话。

**以谁为准**
- {PRIORITY}。
- 用户的新说法与约定不同：照新说法做，并立即更新约定。拿不准用户是不是改了主意，就问用户。

**约定**（返回里的 `working_set`，用 `context_update` 维护）
- 只记压缩后不能丢、也不能走样的：约束（用户说的，`said` 填原话）、决定（带理由）、经验教训，以及任务级目标（做到什么算完成）。当时就记，不要攒着。
- 进展、下一步、详细计划写在你自己的文件里，不写进约定；有依据的认知写成判断或要点。
- 每项一句，写现在是什么：变了用 `key` 改写，不再适用就 `remove`，不写"原来……后来……"。有预算，保持简洁。
- `confirmed` 的项是用户确认过的，改写前先想清楚是不是用户的意思；改写后会重新请用户看。
- 改写、删除时带 `base_version=你手上的版本`。返回 `WORKING_SET_CHANGED` 表示没有写入：先 `context_get` 拉取再决定；有 `missed` 时已写入，把漏看的改动一并纳入。
- 返回里有 `notice`：用户改了约定，立即用 `context_get(since_version=…)` 拉取。

**上下文文件**
- 登记你实际在用的规则、记忆、计划、进度、交接、对话记录（`context_files`，绝对路径）；新建这类文件后立即登记，阶段结束或交接前 `confirm=true`。

**材料**
- burrowl 自动记下你读过、引用过、搜过什么，接回时给你索引。某份材料很关键时，用 `context_update(materials=[{{ref, use}}])` 补一句用来说明什么。
- 要动手、作决定、引用原文或数字之前才重读，不要一次全读。`stale` 表示压缩或恢复之前读的，引用前必须重读。
- "没搜到"只说明当时没搜到，不等于没有。

**你当前的理解**（`understanding`，只给用户看，不会回到你的上下文）
- 接回后随 `context_check` 交；重要决定变化时随 `context_update` 交；不用每轮写。如实写在做什么、做到哪、依据哪些假设、哪里没把握，合计 600 字以内。

**压缩、恢复之后**
- 没有钩子时不会有人告诉你压缩过：发现前文只剩摘要、记不清会话号，或用户说"接着上次"，就先 `reading_resume`，按返回的核对步骤做。
- 收到"还没有核对"的要求，或返回里有 `check_due`、`missing` 时，立即补做，再继续原来的事。
- 继续查资料或做记录前，重新读对应的 Skill（burrowl-read / burrowl-work）。
"""


def bullets(rules: tuple[str, ...] = SHORT) -> str:
    return "\n".join(f"- {r}" for r in rules)


def is_current(version: object) -> bool:
    """AI 报告的短规则版本是不是现在这一版。"""
    return str(version or "").strip().lower().lstrip("v") == str(VERSION)
