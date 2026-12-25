# 把 burrowl 接入你自己（给 AI 看的安装步骤）

> 读者是正在运行的 AI agent。用户让你安装或接入 burrowl 时照这份做。
> 运行 `burrowl agent-setup --guide` 会输出这份文档，并把 `{{…}}` 换成本机的实际路径；直接在网页或文件里读到 `{{…}}` 时，先装好程序再运行那条命令。

burrowl 不知道你是哪个客户端：你的 MCP 配置写在哪、从哪里读 Skill、每次加载哪个说明文件、有没有钩子，都要你来查清。

**三条规矩**

1. **不要凭记忆猜**：先看你当前版本的官方文档、`--help` 或现有配置文件，确认位置和格式。查不到就问用户。
2. **先给方案再动手**：查完第 1 步，把"要改哪些文件、各加什么"一次列给用户，同意后再写。改已有配置前先备份，只加 burrowl 这一段，不动别的内容。
3. **做不到就跳过并说明**。只有"登记 MCP"是必需的，其余缺了也能用，差别见第 6 步。

## 第 0 步 还没装程序时

已经能运行 `{{burrowl}} version` 就跳过。

1. 请用户从 [Releases](https://github.com/morichthy/burrowl2/releases) 下载程序包 `burrowl-<版本>-win64.zip`；第一次安装另下模型包。要由你下载时，先说明文件名、来源和大小，得到同意，并核对 `.sha256`。
2. 问用户安装根目录。**建议 AppData 以外的目录**：你如果运行在商店版应用里，写进 AppData 的文件会被系统重定向，别的程序看不到。
3. 解压后运行 `setup.cmd -Root <安装根目录>`；模型包解压后运行 `setup.cmd -ModelsOnly -Root <安装根目录>`。安装会改用户 PATH 和 `BURROWL_ROOT`、建开始菜单快捷方式，先告诉用户。
4. 问用户数据放在哪个新目录，运行 `<安装根目录>\bin\burrowl.cmd init <数据目录>`。已经有数据目录时不要新建。
5. 运行 `<安装根目录>\bin\burrowl.cmd agent-setup --guide`，从第 1 步继续。刚改的 PATH 对已经打开的终端和你自己不生效，所以一律用完整路径。

## 第 1 步 查清你自己支持什么

| 要查的 | 用在 |
|---|---|
| MCP 服务登记在哪个文件或界面，格式是 JSON、TOML 还是别的；支不支持 stdio | 第 2 步（必需） |
| 支不支持 Skill（`SKILL.md`），从哪个目录读 | 第 3 步 |
| 哪个说明文件**每次对话都加载、压缩后仍在**：先找用户级的，再找不入库的个人文件，最后才是项目文件 | 第 4 步 |
| 有没有钩子（hook）；有哪些事件；标准输入给什么；输出会不会放进你的上下文；**压缩后能不能唤醒空闲的你；回答结束时能不能让你继续；压缩后能不能拿到摘要全文** | 第 5 步 |

查完把结果和打算做的改动列成一张表给用户，等用户同意。

## 第 2 步 登记 MCP（必需）

标准的 stdio 配置如下，改写成你的客户端的格式，`command`、`args`、`env` 都要保留（`PYTHONSAFEPATH` 防止项目目录里的 `mcp.py` 之类文件被误加载）：

```json
{{mcp_config}}
```

- 客户端用命令行登记的，用它的命令；用 TOML 的，按它的键名改写。Windows 路径里的反斜杠要按格式转义。
- 有单独的工具超时设置时，建议不少于 60 秒。
- 已经登记过 `burrowl` 的，核对路径后更新那一条，不要再加一条。

登记后通常要重启客户端或新开对话，这一步要用户做。

## 第 3 步 装 Skill

- **支持 Skill**：`{{burrowl}} skills install <你读取用户级 Skill 的目录>`。会写入 4 个 Skill 和它们共用的规则文件；登记过的目录升级时自动更新。不要手动复制，手动复制的不会更新。
- **不支持 Skill**：不用装。MCP 自带的说明包含基本要求。用户想更完整时，把 `{{rules}}` 设成你能按需读取的参考文件；它较长，不要整份塞进每次都加载的说明文件。

## 第 4 步 写入常驻的交互规则

压缩后你会忘记自己在用哪个阅读会话。把几条短规则放进每次都会加载的地方，你才知道要先接回。**从上往下，用第一种符合的：**

| 你的情况 | 怎么做 |
|---|---|
| Claude Code 或 Codex | `{{burrowl}} agent-setup` |
| 有用户级说明文件（或可以有，只是还没建） | `{{burrowl}} agent-setup --file <绝对路径> --agent <你的客户端名>`。文件不存在会新建，所在目录要已存在 |
| 用户级是一个规则目录，每条规则一个文件 | 在里面建一个文件（如 `burrowl.md`）；要求文件头的，先写好文件头并设成"始终加载"，再对它运行上一行的命令 |
| 没有用户级，有不入库的个人项目文件 | 同样的命令加 `--project`，每个项目各写一次 |
| 只有会入库的项目说明文件（如仓库里的 `AGENTS.md`） | **单独问用户**：会影响一起用这个仓库的人。同意后用同样的命令加 `--project` |
| 没有说明文件，但能填系统提示词、自定义指令或长期记忆 | 运行 `{{burrowl}} agent-setup --print`，请用户把输出粘贴进去 |
| 什么都没有 | 跳过。能装钩子的一定做第 5 步；不能的，告诉用户：压缩后要提醒你接回，工作台会话页有"复制'接回会话'提示"按钮 |

- 不要自己改写这段文字，也不要去掉 `burrowl:begin…end` 标记：升级靠它替换，你也靠其中的版本号报告规则有没有加载。
- 不要把阅读会话号写进说明文件：它属于单个任务，写进去会让别的任务串进来。

## 第 5 步 装钩子（客户端支持时）

**目标**：上下文压缩后，你不用人提醒就马上核对约定，并写下当前的理解。能做到哪一级取决于客户端，先对照这张表定级，把结果告诉用户：

| 级别 | 客户端要有什么 | 效果 | 配哪些 |
|---|---|---|---|
| A 自动核对 | 压缩后的钩子能**唤醒空闲的 AI**（Claude Code 的 `asyncRewake`） | 压缩一结束你就自己开始核对，不用等用户发消息 | 下表五条全配 |
| B 结束前补做 | 回答结束的钩子能**让 AI 继续**（如 Codex 的 `Stop`） | 等到你下一次回答；跳过了核对，会在回答结束前要求补做一次 | 除 `post-compact` 外都配 |
| C 只放回内容 | 只有会话开始、压缩后或发消息的钩子 | 压缩后约定和核对步骤会回到你的上下文，做不做靠你自觉 | 有哪个配哪个 |
| D 没有钩子 | 都没有，或钩子里拿不到对话号 | **不支持自动核对**：靠第 4 步的规则；你接回后没核对就做别的，burrowl 的返回里会提醒一次 | 跳过这一步 |

级别以你当前版本的官方文档为准，不要按客户端名字猜。**不是 A 级时必须告诉用户**，用第 6 步的说法。

| 时机 | 事件 | 输出 | 没有这个时机时 |
|---|---|---|---|
| 会话开始、恢复、压缩后 | `session-start` | 标准输出：放进你的上下文 | 靠第 4 步的规则让你自己接回 |
| 压缩前 | `pre-compact` | 没有输出 | `session-start` 会补记；两条都没有时，`stop` 不会要求补做 |
| 压缩后，唤醒空闲的 AI（标准输入带摘要时一并存下） | `post-compact` | 标准错误，退出码 2 | 降为 B 级 |
| 压缩后，只存摘要 | `compact-summary` | 没有输出 | 用户在会话页看不到压缩摘要 |
| 用户发消息时 | `prompt` | 标准输出：放进你的上下文 | 用户改了约定时，你下次调用 burrowl 才会知道 |
| 回答结束时 | `stop` | 平时没有输出；该补做时是 `{"decision": "block", "reason": "…"}` | 降为 C 级 |

命令用"程序 + 参数"的写法，不经过 shell：

```
{{python}} -X utf8 -P -m burrowl.interfaces.cli hook <事件>
```

客户端只收一整行命令、由 shell 执行时，先查清用哪个 shell：Git Bash 写 `{{burrowl}} hook <事件>`（路径含空格要加引号）；PowerShell 里路径带引号时，前面要加 `&`，不加会语法报错。两种 shell 都**不要写裸名 `burrowl`**：可能找不到，而且不会报错。

对照你的客户端：

- **标准输入是 JSON，含对话号**：直接配。对话号认 `session_id`、`sessionId`、`thread_id`、`conversation_id`；起因认 `source` 或 `trigger`，取 `startup`、`resume`、`compact`、`fork`、`clear`。
- **字段名不同，或要求别的输出格式**：写一个转换脚本，见下。
- **标准输出不进上下文**：不配 `session-start` 和 `prompt`，没有用。
- **没有对话号**：不要配，也不要编一个固定的号，否则所有对话会串到同一个阅读会话。
- **`post-compact` 只在客户端能唤醒空闲 AI 时配**：否则用户只会看到一条钩子报错。
- 客户端对钩子输出有上限的，设到不低于 1 万字。

**压缩摘要给用户看**：客户端压缩时写的摘要，burrowl 可以存下来，用户在会话页对照约定，看有没有漏掉或走样。摘要全文放在标准输入的 `compact_summary`（也认 `compactSummary`、`summary`）：

| 你的客户端 | 怎么做 |
|---|---|
| 压缩后的钩子带摘要，且配了 `post-compact`（如 Claude Code） | 不用另配，`post-compact` 会一并存下 |
| 压缩后的钩子带摘要，但不能唤醒 AI | 给压缩后的时机配 `compact-summary` |
| 钩子不带摘要，但摘要以明文写在对话记录或某个文件里 | 用转换脚本取出**最近一次**的摘要，填进 `compact_summary`，再调用 `compact-summary`。取不准就不要做：存错比没有更误导人 |
| 摘要加密、只在服务端，或没有钩子 | **不支持**。跳过并告诉用户；不要凭记忆写一份代替，那不是真正的摘要 |

摘要可能含对话里的敏感内容，会存进用户的数据目录，并随它备份和导出。**配之前告诉用户这一点**；不想存的，在工作台"设置 → 阅读会话"里关掉，核对不受影响。

**A 级示例：Claude Code**（用户级 `settings.json`，合并进已有的 `hooks`，不要覆盖别人的；已有 burrowl 的旧条目直接替换）：

```json
{
  "hooks": {
    "SessionStart": [{ "hooks": [{ "type": "command", "command": "{{python_json}}", "args": ["-X", "utf8", "-P", "-m", "burrowl.interfaces.cli", "hook", "session-start"] }] }],
    "PreCompact": [{ "hooks": [{ "type": "command", "command": "{{python_json}}", "args": ["-X", "utf8", "-P", "-m", "burrowl.interfaces.cli", "hook", "pre-compact"] }] }],
    "PostCompact": [{ "hooks": [{ "type": "command", "command": "{{python_json}}", "args": ["-X", "utf8", "-P", "-m", "burrowl.interfaces.cli", "hook", "post-compact"], "asyncRewake": true }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "{{python_json}}", "args": ["-X", "utf8", "-P", "-m", "burrowl.interfaces.cli", "hook", "prompt"] }] }],
    "Stop": [{ "hooks": [{ "type": "command", "command": "{{python_json}}", "args": ["-X", "utf8", "-P", "-m", "burrowl.interfaces.cli", "hook", "stop"] }] }]
  }
}
```

版本较旧、文档里没有 `args`、`PostCompact` 或 `asyncRewake` 的：不配 `post-compact`，按 B 级处理，或请用户先升级客户端。

**B 级：Codex**：按它的官方文档把 `session-start`、`pre-compact`、`prompt`、`stop` 分别配到 `SessionStart`、`PreCompact`、`UserPromptSubmit`、`Stop`；输出格式不用转换。它的 `PostCompact` 按目前的文档不带摘要，这一项告诉用户不支持；以你的版本的文档为准。配好后可能要用户在客户端里信任这些钩子才会运行。

**其他客户端**：把上面五个事件对到它的时机，再看输出：能"放进上下文"的配前两类，能"阻止结束、让 AI 继续"的配 `stop`，能拿到摘要的配 `compact-summary`。要求别的字段时用转换脚本改写。

转换脚本示例（Python；改成你的客户端的字段名；`stop` 的输出本身是 JSON，要另外改写成客户端表示"继续"的格式。存到用户的配置目录，不要放进 burrowl 的安装目录，升级会清掉）：

```python
import json, os, subprocess, sys
event = sys.argv[1]                                  # 第 5 步表里的事件名
data = json.loads(sys.stdin.buffer.read() or b"{}")
payload = {"session_id": data.get("chatId"), "source": data.get("reason", ""),   # ← 换成你的字段名
           "compact_summary": data.get("summaryText", "")}              # 没有摘要就删掉这一行
cmd = [r"{{python}}", "-m", "burrowl.interfaces.cli", "hook", event]
env = {**os.environ, "PYTHONUTF8": "1", "PYTHONSAFEPATH": "1"}
done = subprocess.run(cmd, input=json.dumps(payload).encode(), capture_output=True, env=env)
text = done.stdout.decode("utf-8", "replace").strip()
if text:                                             # ← 换成你的客户端要求的输出格式
    sys.stdout.buffer.write(json.dumps({"context": text}, ensure_ascii=False).encode("utf-8"))
```

## 第 6 步 验证，然后告诉用户

1. **MCP**：重启后调用 `system_status`，能返回数据目录就通了。
2. **钩子命令**：把 `{"session_id": "install-test", "source": "startup"}` 用管道传给第 5 步 `session-start` 那条命令，应输出以"burrowl：本 agent 会话号 install-test"开头的一段话；同样试 `stop`、`post-compact`（配了 `compact-summary` 的也试），应该没有输出、退出码 0。这个检查不写入任何记录。不要用 `< 文件` 传给 `burrowl.cmd`，经启动器会读不到。
3. **钩子有没有进上下文**：新开一个对话，看开头有没有这样一段话。
4. **交互规则**：新开一个对话，看上下文里有没有"burrowl 阅读会话的交互规则（版本 N"。没有就说明写的文件不会被加载，回到第 4 步换一种。

不要为了测试调用 `reading_open` 或写判断：记录只追加，删不掉。

最后告诉用户：改了哪些文件；哪几步没做、为什么；需要用户自己做的（重启客户端、粘贴提示词）；没做的会差在哪里：

| 没做的 | 差别 |
|---|---|
| Skill | 你只按 MCP 自带的基本要求记录，写法没那么完整 |
| 交互规则和钩子都没有 | 压缩后你可能忘记接回，要用户提醒 |
| 有规则、没有钩子（D 级） | 压缩后靠你自己发现并接回 |

**压缩后的核对做到哪一级，照下面的意思告诉用户**：

- **A 级**："压缩后我会自动核对并写下当前的理解，会多跑一轮，多用一些 token。"
- **B 级**："这个客户端不能在压缩后自动开始核对。你发下一条消息后我会核对；漏了的话，回答结束前会补做。"
- **C 级**："这个客户端只能把约定放回给我，不能保证我一定核对。要紧的任务，压缩后请说一句'先核对'。"
- **D 级**："**这个客户端不支持自动核对**（说明原因：没有钩子，或钩子里没有对话号）。发现我忘了前文时，请在工作台的会话页点'复制"接回会话"提示'发给我。"

**压缩摘要也要说明**：能存的，告诉用户"压缩摘要会存进你的数据目录，在会话页的'压缩摘要'里看，可以在设置里关掉"；不能存的，告诉用户"这个客户端拿不到压缩摘要"和原因。

客户端以后加了这类功能，再让你重做第 5 步即可。

## 升级之后

运行新版 `setup.cmd` 会自动更新：程序、登记过的 Skill 目录、用户级说明文件里的那一段。**钩子、MCP 配置和粘贴出去的文字不会自动更新**，用户让你升级或核对接入时，逐项检查：

- 2.8.0 及以前配的钩子：按第 5 步改成"程序 + 参数"的写法，补上 `post-compact` 和 `stop`（只能存摘要的客户端补 `compact-summary`）。旧的三条仍能用，但没有自动核对，也不会存压缩摘要；电脑上没有 Git Bash 时，旧写法可能一直没有运行；
- 重启客户端的 burrowl MCP 服务，并在工作台点"重启服务"；
- 2.7.0 及以前登记的 MCP，`env` 里没有 `PYTHONSAFEPATH`，补上 `"PYTHONSAFEPATH": "1"`；
- 粘贴在系统提示词里的，用 `--print` 重新取出并替换；
- 项目说明文件里的，再运行一次第 4 步的命令；
- 手动复制过的 Skill，改用第 3 步的命令安装。

## 撤掉

- MCP、钩子：从客户端配置里删掉 burrowl 那几段。
- 交互规则：删掉说明文件里 `burrowl:begin` 到 `burrowl:end` 的内容，不会再自动写回。
- Skill：删掉 `burrowl-` 开头的 4 个目录和一起装的 `rules.md`。
- 不要删数据目录。
