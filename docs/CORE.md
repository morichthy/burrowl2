# 核心功能与代码导读

本页给人和开发 AI 看：用几页纸讲清楚每个功能块做什么、核心流程怎样走、代码从哪里读起。

- 不展开参数，参数见 [ops 参考](reference/ops.md)，由代码生成。
- 模块影响与状态归属只维护在 [ARCHITECTURE](../ARCHITECTURE.md)。
- 术语见 [GLOSSARY](GLOSSARY.md)。

核对日期：2026-11-08，对应版本 2.0.0a13。

## 一句话模型

内容分三列：

| 列      | 是什么                       | 能否作为依据         |
| ------ | ------------------------- | -------------- |
| **原件** | 原文如实：文件、对话、过程日志、事实记录 | 能              |
| **判断** | 当时谁、依据什么、认为了什么            | 能，坐标由系统读取时推出 |
| **框架** | 实体页、综合页、关系图               | 永远不能，可以再生      |

依据来源是另一个轴：**本地实证**（本项目内执行、测量或直接观察）、**外部报告**、**推断**，彼此没有固定高低。

设计稿 10 把内容分成三个部分：**条目**（节点，只存推不出的事实；ID 稳定、版本写 `@n`）、**关系**（主语—谓词—宾语，一条一行，两端固定到版本，从两端都查得到）、**坐标**（读取时推出：地位 = 综合程度 × 依据来源 → 类型 → 现状 → 说明，标记带出处）。取值、谓词、标记只在词表 `core/vocab.py` 定义一次。

判断只有三种类型：**结论**（可以作为依据）、**过程**（提问、尝试、停下的路线；是重新综合框架的依据，但不能作为结论的依据）、**规定**（约束、决定、指令）。更正写成新版本；撤回、缺陷、退役是人对某一版的处置（`version_states`）。复核不是判断：复核记为被复核条目那一版的变更历史（`reviews`，设计稿 04）。

原件和判断只追加。"现在该信什么"由框架回答。依据变了，下游的框架被标为"输入已变化"。

## 功能块

| 块 | 输入 → 输出 | 关键规则 | 代码 |
|---|---|---|---|
| F1 过程捕获 | 操作、输出、当下条件 → 过程事件 | 只追加；不进默认检索；对有约束的对象操作前没检查约束，会生成待决策 | `services/capture.py` |
| F2 原件 | 文件或文本 → 原件 + 抽取层 + 分段索引 | 同内容幂等；大文件只登记路径和指纹；`version_of` 给出时写成同一原件的下一版（`art_…@n`），并把变化传播下去 | `services/artifacts.py`、`index/segment.py` |
| 抽取层 | 原件字节 → 按单元的文字、版式块（PDF、PPT 的块带位置 `box`）、可信度档；PPT / Word → 页面快照 | 原件不变，抽取单独留痕、随时可重建；PDF、PPT、Word 登记时自动抽取，图片、音视频按需（AI 或人提交）；PDF 按字符位置分段，页眉页脚不进索引；Word / PPT 的 Office 公式直接转写成 LaTeX（不经识别）；识别文本未确认时引用会被提示；重建后文字变了的，引用它的判断进入待复核；抽取器升级后由补抽按新版重建 | `services/extraction.py`、`services/extractors.py`、`services/pdf_layout.py`、`services/omml.py`（设计稿 01、02、03 D-20） |
| F3 读取与事实记录 | 原件段落 / 过程事件 → 读取日志 / 事实记录 | 读取日志写明读的是哪份、哪个版本、哪几段，不作为条目显示；事实记录的条件不能补写，结果必须逐字取自原文；方法里的定义用 `cites` 指向原件段落（关系 `cites`，设计稿 10 D-08），日志的输入与产出自动连上（设计稿 07 D-07、D-08） | `services/artifacts.py`（`read`、`promote`）、`services/capture.py`（`inputs`、`outputs`） |
| F4 判断 | 正文 + 依据 + 关系 → 判断 | 拒绝把框架当依据；原件段落必须存在并记下指纹（在 `cites` 关系的限定里）；只存事实，坐标读时推出；关系按词表校验（核心谓词，或 `relates` + 自由标签），每条关系可带说明 `why`、`role`，正文里的 `[^n]` 必须与带 `marker` 的关系一一对上，被引的一方从关系表自动查出反向的“被引”；AI 只能把自己会话写的判断改写成新版本，人可以更正任何条目、撤回、标缺陷、退役原件（处置记在 `version_states`；退役的原件不再出现在列表与默认检索中，仍可读可引用，撤销退役即恢复；退役后可以替换、可以彻底删除） | `services/judgments.py`、`services/relations.py`、`services/versions.py`、`services/coordinates.py` |
| 依赖失效与删除 | 退役 / 替换 / 删除 → 条目是否隐藏、哪些依据失效；删除预览 → 彻底删除 | 依据全部落在已退役（无替代）或已删除（无替代）原件上的判断与事实记录隐藏，部分失效的标注，都是算出来的；替换后按段落指纹比对，对不上的进待复核；只有已退役的原件可以删除，人看过预览并带 confirm 执行，删除不留记录（设计稿 07） | `services/purge.py`、`services/judgments.py`（`replace`） |
| 撤销到某个时刻 | 首页动态里的一个时刻 → 预览 → 删掉那之后的全部写入 → 恢复包 | 那一刻之后所有人的账本写入经 `purge_gate` 删除，那之后新建的框架行删除，框架页回到那时最后一版并标输入已变化，受影响条目重建索引；删前存恢复包 `undo/<编号>/`，可以恢复一次；系统流水记 `undo.apply` / `undo.restore`；只有人能做（设计稿 14） | `services/undo.py` |
| F5 框架 | 正文 + 输入清单 → 页面新版本、AI 推断的边 | 实体页和概念页有建页门槛（用户标记过，或出现在两条以上的条目中）；AI 写的标"AI 生成未复核"，按需才进待复核（成为两个以上页面的输入、有人请人复核、AI 复核认为有问题）；会写回判断层的边照旧进 | `services/framework.py` |
| 本地模型 | PDF → 版面引擎（MinerU）→ 公式块的 LaTeX、段落的行内公式；公式截图 → LaTeX | 本机地址的本地模型在登记、补抽后自动运行（检索用的向量模型同样是进程内的本地模型，见 F8），大模型可使用 OpenAI 兼容接口或已配置的 Agent CLI，只在人点击时调用；默认不改段落与锚点，只补公式（可选整份替换）；抽取方式选 MinerU 时，没被引用的原件采用引擎分段，逐块与文字层核对，对得上的仍是解析文字层档；公式与对不上的按 OCR 档对待，需要人确认（也可以交给大模型看图核对，结果为"AI 已核对"）；可以设成需要时自动启动 MinerU、空闲后关闭；对照视图可以"按版面"摆放 | `services/models.py`、`services/model_adapters.py`、`services/model_launch.py`、`services/recognition.py`（设计稿 05、设计稿 04 §9） |
| 复核 | 条目 + 结论 + 理由 + 补充依据 → 复核记录 | 人复核框架页、边、判断（判断只核对与依据是否对得上）；撤销人工复核或抽取确认时只追加记录，按剩余有效记录恢复状态；AI 复核另记一档，符合范围的条目可以再次复核并保留历史，依据只能来自原件层与判断层、先读后复核、不复核本会话写的；复核补充的依据参与判断依据来源的推出（读时推出，判断本身不变）；待复核的判断只有人的处理才离开列表 | `services/review.py`（设计稿 04） |
| F6 传播 | 新判断、更正、新版本 → 框架条目时效下降 | 只降不升；最多 8 跳、1000 个，超出的标为"未核查" | `services/propagation.py` |

读取框架页时，按所打开版本的输入清单核对每条引用的当前状态。原引用与当前版跳转分别返回。仅有传播标记且无法定位具体输入时，当前版显示已有的传播原因。条目详情对依据和出处复用同一套引用状态。

工作台按页批量调用 `entry.labels`，从引用实际指向的条目读取标题、原文短句或操作与对象。显示名不入库；框架页新版本保留当版标题，旧版缺标题时用该页现有标题并显示所引版号。正文引用别名由界面优先显示。
| F7 术语连接 | 叫法 → 实体 | 分三档：确定、较有把握、拿不准；按结构条件判断，不看 AI 自报的把握；人的决定加入别名表 | `services/linking.py` |
| F8 检索 | 查询 → 带坐标的结果 | 召回落在检索单元上（相邻段落合并），词法、短语、向量三路 RRF，可选重排；**名次只表示相关度**，每条带坐标与一行说明；约束单列在最前；不是当前有效的排在后面；命中按条目折叠，旧版命中列在 `old_hits`；结果带命中段落、依据、全部关系 `links` 和提示；另有字面查找与联想模式；探索模式不返回框架、框架关系和解读（设计稿 06） | `services/retrieval.py`、`services/vectors.py`、`services/associate.py`、`index/` |
| F9 工作台与 agent | 人的操作 → 同一套操作；agent CLI → 运行日志 | 工作台只调用操作；原件页默认按原样显示（PDF.js、docx-preview、PPT 快照），段落标记按抽取层的位置画在原样画面上，另有对照、文字两种视图；"阅读"进入全屏的阅读模式：外壳（工具栏、段落 / 引用 / 目录侧栏、对照与文字视图）加可更换的阅读器（PDF.js 阅读器组件、docx-preview、表格、文本 / Markdown、图片、音视频，以及可选的外部引擎 ONLYOFFICE），每种格式的默认阅读器在设置页选；agent 用本次运行的身份通过 MCP 回来读写 | `interfaces/http.py`、`services/agents.py`、`frontend/`（原件页 `pages/Artifact.tsx`、`pages/Faithful.tsx`；阅读模式 `reader/`、阅读器 `viewers/`） |
| 定期巡检 | 近期判断 + 页面输入清单 + 读取记录 + 检索命中记录 → 巡检包（含页面体检、判断未进综合页，设计稿 12）→ 巡检发现 → 复核员意见 → 人的处理；采纳后的页面类发现由 burrowl-consolidate 重综合 | 定时只在本机做规则检查与抽样，不调用大模型；巡检员、复核员都由人点按钮启动（或复制领取提示）；每条发现就是一项待决策、不能被引用，原判断不改，要改的由人从这一项打开针对的条目处理；提交与确认前都要读过原件；处理过的不再提出；不外发的原件原文不进巡检包；覆盖图把段落分五档，帮人看盲区，不是指标 | `services/inspection.py`、`services/coverage.py`（设计稿 08） |
| 消化外部材料 | 外部原件 → 先查后写：并进已有要点（`point.write` 的 `revises` + `add_cites`）或写新要点（会有人回来找的论断，一篇通常 3–7 条）→ 能归纳时写经验要点、用 `links` 连上 → 一致或冲突时另写判断（结论、使用约束）→ 消化记录 | 外部原件登记后要消化；AI 会话当场做，或由人点按钮交给 agent，待消化清单在本机算出、不调用大模型；要点在框架层，不能作为依据，判断引用它会被拒绝；检索一次最多返回几条要点；原件出新版时要点标为输入已变化；覆盖图里只被要点用到的段落是"要点已收" | `services/digest.py`、`services/framework.py`、`services/retrieval.py`（设计稿 09、15、17） |
| 使用约束随附 | 使用约束（`constraint` + `subkind=usage` + `targets`）→ 检索、读原件命中被针对的条目时附在 `cautions` | 被反驳或撤回后不再随附；不进 `constraints_check`；判断的说明里显示"有使用前须知" | `services/retrieval.py`、`services/coordinates.py`（设计稿 15 D-38） |
| 阅读会话（长对话的上下文管理） | AI 的 `reading.open` / `reading.resume`、`context.update` / `context.files` / `context.check`、检索与读取；钩子 `burrowl hook` → 首页"阅读会话"卡片与会话页 | 一个 agent 任务会话一个会话号（MCP 重启后 AI 用 `reading_resume` 接回），分叉出的对话另开一个，AI 每次调用用 `reading_session` 指明，多个任务共用一个 MCP 进程也不会混；约定（约束、决定、经验教训、任务级目标）只写当前最终状态，打开、接回和压缩后重新加载，人可编辑、确认，改动以 `notice` 告知 AI；会话标题取第一次写的目的，只有人能改；交互规则在打开、接回和压缩后各给一次完整的，中途不提醒；压缩后的核对由钩子唤醒或在回答结束前要求一次，没有钩子的在返回里提醒一次；材料索引由记录算出，AI 按需重读；AI 当前的理解只给人看，人的纠正成为约定；客户端把压缩摘要交给钩子时存下来，供人对照约定；上下文文件由 AI 或人登记、AI 确认，工作台点开实时读或看快照；边界（压缩、恢复）后 AI 核对，冲突进人的待处理；"读了什么"读时算出，标出边界前读过的；说明文件里的固定文字兜底（`burrowl agent-setup`） | `services/reading.py`、`services/reading_rules.py`、`services/reading_materials.py`、`interfaces/agent_setup.py`、`interfaces/hooks.py`（设计稿 18，修订设计稿 13） |
| 汇总 | 账本 + 框架 → 首页计数、近两周每日新增、索引覆盖、条目浏览、关系图 | 只读，不改变排序和地位规则 | `services/overview.py` |
| 原件检查 | 外部原件 → 一致 / 已变化 / 已丢失 | 只读文件，结果存 `checks.json`，不写账本；变化由人登记为新版本；定时检查覆盖所有登记的数据目录 | `services/checks.py`、`interfaces/pool.py` |
| 迁移 | 导出目录 → 新工作区；数据目录 → 副本 | 只导入到空工作区，导出带设置（不含密钥）与撤销恢复包；复制数据目录用在线备份（框架 → 账本 → 索引，之后 blobs 增量），能续传、可做瘦副本，完成后核对；路径映射在读取时把旧前缀换成新前缀，不改账本（设计稿 20）。2.1 不打开 2.0 的数据目录，也不再提供旧版导入（设计稿 10 D-03） | `services/portability.py`、`services/transfer.py`、`store/filecopy.py` |

## 核心流程（伪代码）

**写一条判断**（`JudgmentService.write`）：

```
如果 kind 只能由人写，而调用者不是人      → 拒绝
依据 = cites ∪ 正文里的 [[ID]]；关系 = relations（核心谓词，或 relates + label）
整批校验（services/relations.py，按词表 core/vocab.py）：
  宾语是框架条目                          → 拒绝（FRAMEWORK_NOT_EVIDENCE）
  谓词不在词表 / AI 写人才能写的（supersedes）→ 拒绝；relates 没写 label、coexists_under 没写 condition → 拒绝
  结论 cites 思路、思路 supports 别人、supports 的宾语是提问等思路 → 拒绝（THOUGHT_NOT_EVIDENCE）
  （假设、联想类思路可以被 supports；assumes 前提只能指向判断）
  结论 cites 只有推断来源、没经人复核的结论 → 拒绝（INFERRED_NOT_EVIDENCE，设计稿 15 D-07）
  思路、约束没给 subkind；停下的路线没写重开条件；使用约束没有 targets；联想连不到两个条目 → 拒绝
  是原件段落 art_…#p3-2：段落不存在 → 拒绝（INVALID_REFERENCE）；记下段落指纹（cites 关系的限定）
写入 judgment_versions 第 1 版（只存事实：正文、类型、条件、对象、原作者……）+ relations（两端补成当时的版本号）
（校验依据、依据提示、写法检查都在 services/claims.py，要点 point_write 与判断共用，设计稿 16）
提示只返回不落盘：UNREAD_CITATION、LOW_FIDELITY_CITATION、RETIRED_CITATION、RECHECK_CITATION、CONDITIONS_UNSTATED、
  DEFINITION_UNCITED（符号或专有量没有引用定义）、CONTEXT_DEPENDENT（依赖上下文的说法）、
  EXTERNAL_ONLY（只转述外部材料、没和别的来源建立关系：建议改写成要点，设计稿 15 D-17）
改写（revises，只限自己会话写的）：写新版本，复制上一版的关系，cites 给出时替换依据
写索引（全部版本）；传播：依据、关系目标、旧版本，以及同对象的框架条目 → 标为"输入已变化"

读取时推出坐标（services/coordinates.py，只读内存图 services/graph.py；图有变化时全部作废、按需重算，设计稿 10 G 组）：
  地位：layer × sources（这一版自己的 cites 所指版本的来源合并；人勾的本地实证加 local；没有依据的结论为 inferred）
  类型：kind；现状：validity（版本、处置、替代、依据失效）、review、标记（被佐证、被反驳、依据有变化……）
  说明：作者、原作者、标记（依据含未确认的识别、转述但没写条件、结论没有依据……）；每个标记带出处 via
如果出现"显然""关键在于"这类框架性措辞，给警告（不拒绝）
```

**传播**（`Propagation.propagate`）：

```
受影响 = 以这些条目为输入、且用的是当前版本的框架条目 ∪ 主题对象相同的页面
逐层：标为"输入已变化"（已被替代的不动），再找以它们为输入的框架条目
超过 8 层或 1000 个 → 剩下的标为"未核查"，并生成一条待决策
重写页面 → 时效回到"有效"，关闭对应的"需重新综合"；人仍可交给 Agent 再次综合
```

**检索**（`RetrievalService.search`，设计稿 06）：

```
建索引：引用段落 → 相邻合并成检索单元（默认约 300、至多 400 token，可在设置里改，改了重建索引；遇标题断开，带"标题 › 小节"上下文）
        → 双字 + 标识符切词进 FTS5；向量由后台补建，按内容指纹缓存
查询：词法路（OR + bm25）、短语路（整句作为短语出现的段落）、向量路（有模型且已建时）
      → 在检索单元上 RRF 合并 → 框架页只保留当前版本、去掉被驳回的 → 可选重排前 20 个单元
      → 按条目折叠（最多展示 3 个命中单元，其余记 more_matches）
      （这些数量是默认值：config.json 的 retrieval 组，设置页可改，工作台与 AI 共用，结果带 params，设计稿 06 D-21）
精确标识（例如设备编号）→ 带有该对象的条目排在最前（不含过程日志）
按条目折叠全部版本（主体是当前版，旧版命中列在 old_hits）→ 每条加上坐标 → 按对象、来源、类型、说明、思路、有效性筛选
名次 = 相关度（order=standing 时按：依据来源 → 列 → 复核与反驳）；不是当前有效的在后；相关对象的有效约束单列在最前
补线索：命中单元的 cite_as / read_as、依据 basis、全部关系 links（出边 out、入边 in）、read_before、status_note、hints
```

**联想**（`AssociateService.run`）：从检索前 5 条（默认，`retrieval.associate_seeds`）或给定条目出发，沿判断关系、引用、输入清单、实体提及、共享对象、向量近邻走 1–2 跳；每条带路径 `via`，标为"联想，非检索命中"；探索模式只走判断层关系、引用、共享对象和向量近邻。

**抽取**（`ExtractionService`，设计稿 01）：

```
登记原件 → 按格式：文本原样复制（不写抽取记录）；PDF / PPTX / DOCX 按设置自动抽取；图片、音视频只登记单元
PDF（设计稿 02 D-04）：字符 → 片段 → 行（上下标并入所在行）→ 分栏排阅读顺序 → 按行距、缩进、字号、粗细成块；
         块带 box（页面比例坐标）；多页同一位置重复的行、页边竖排文字标为 furniture，不进索引
每个单元写一条 content：文本、版式块、方法、可信度档；与当前那条完全相同时不写
提交（AI 识别 / OCR / 人工转写）、重建 → 同样写 content；整份重建时保留人工和 AI 提交过的单元
写入后：重建这份原件的索引；引用了已不存在的段落指纹的判断 → 传播"输入已变化"，并进入待复核
页面快照：PPTX / DOCX 用本机 Office（其次 LibreOffice）转 PDF，转换期间放开数据目录的锁
补抽：没有抽取层的补上；抽取器版本低于当前的按新版重建（人工、OCR、AI 提交过的单元保留）
```

**一期巡检**（`InspectionService`，设计稿 08）：

巡检会话由服务端限制写判断，输出留在运行日志。有依据的复核修改意见由人确认后新增判断（结论、过程或规定，复核员提出类型、人可改）或追加更正。收录取舍见[公共记录原则](../skills/RULES.md)。

```
到期（定时）或人点“准备”：范围 = 上一期结束以来的判断（第一期取最近 30 天）
  规则检查：共享对象、条件相容、字面相反的结论对 → 疑似冲突；依据已变 / 退役 / 未确认识别 → 依据变化；
            引用段落所在小节里没人读过的段落 → 相邻段落未读；评价性措辞、缺对象或条件 → 与规则不符；
            本期的本地实证操作日志及其产出没有任何判断提到 → 经验未收录（按会话分组）；
            只有外部依据、被多处依赖、没有本地实证支持的结论 → 高依赖的外部论断（设计稿 09 D-20）
            页面没有依据 / 只有外部依据 / 依据已变化 / 久未重新综合 / 孤立 / 没摘要 / 与另一页输入重合 → 页面体检（设计稿 12 D-07）
            本期的结论和规定不在任何页面当前版的输入里 → 判断未进综合页（按对象分组，列候选页面，设计稿 12 D-10）
  去掉已有发现的指纹；按阅读预算截断；再从覆盖图的命中未读、相关未读里抽探索样本
  不外发的原件：段落不进任务，任务标“只能由人看” → 巡检包（不调用大模型）
人点“开始巡检”→ agent.start(巡检员) ；或复制一句领取提示给任何连了 MCP 的客户端
  巡检员与复核员从通用 Agent 列表分别选择，可选择同一项或仅复制提示；识别和抽取的模型 API 在「模型与引擎」单独配置
巡检员：inspection.get（记下会话）→ artifact_read → inspection.submit(issue | clear)
  issue：依据须本会话读过 → 一项待决策（kind=finding），数据里有说明、依据、针对的条目、建议、指纹
人点“交给复核员”→ 复核员读原件 → review.ai_submit(dec_…) → 复核员意见写进这一项、调整它的影响范围；尚未由人处理的发现可指定编号再领，保留以往意见
人：采纳 / 驳回 / 忽略（关闭这一项；有过发现的指纹下一期不再生成任务）；
  采纳时可写入复核员的修改意见：新增判断（按复核员提出的类型，可改）或更正针对的判断
```

**一次 agent 运行**（`AgentService.start`）：

```
人在工作台提交任务 → 生成 runs/<id>/mcp.json（身份 ai:<agent>:<run_id>、本次会话）
→ 按命令模板启动后台进程，或在 Windows 按交互参数启动浏览器终端
→ 工作台用 SSE 显示输出；交互终端同时把人的键盘输入送到该会话
→ 输出留在运行日志。确有独立价值的内容可另行登记为原件
```

工作台统一读取安装级 AI 启动方式。识别复核用终端时，一轮共用一个会话，Agent 按清单读取截图并逐块提交文件，工作台校验版本后保存；选后台时使用模型任务队列。

## 怎样读这份代码

建议按这个顺序读，大约一个小时能看懂主干：

1. **`core/vocab.py` 与 `core/model.py`**：词表（坐标取值、谓词、标记）与排序规则 `rank_key`。读懂这里，就知道系统用哪些名字描述"可靠"和"先后"。
2. **`store/migrations/*/0001_init.sql`**：三份存储的表结构。账本表都带有拒绝修改的触发器。
3. **`services/workspace.py`**：组合根。看清数据目录里有什么、各服务怎样装配。
4. **`services/judgments.py`**：最核心的写入路径。依据与关系的校验、只存事实、改写成新版本都在这里；关系在 `services/relations.py`，版本与人的处置在 `services/versions.py`。
5. **`services/propagation.py`**：60 行，看变化怎样只在框架层传播。
6. **`services/graph.py` → `services/coordinates.py` → `services/retrieval.py`**：内存图怎样从账本派生、增量合并，坐标怎样从图上的事实与关系推出，又怎样用在检索上（按条目折叠、旧版命中、关系概况）。
7. **`interfaces/registry.py` → `interfaces/ops.py`**：一个操作写一次，三个入口都能用；`effect` 决定谁能调用。
8. **`interfaces/runtime.py`**：身份怎样由入口决定。
9. 其余的按需读：
   - 原件、抽取和分段：`services/artifacts.py`、`services/extraction.py`、`services/extractors.py`、`services/pdf_layout.py`、`index/`；
   - 框架：`services/framework.py`；复核：`services/review.py`；
   - 工作台：`frontend/src/App.tsx` 和 `pages/`（原件页的原样显示在 `pages/Faithful.tsx`）；阅读模式从 `reader/Reader.tsx` 读起，阅读器之间的约定在 `reader/contract.ts`；
   - 安装：`interfaces/install.py`、`packaging/`。

**跟一个请求走一遍**：工作台里点"撤回"

```
frontend/src/pages/Entries.tsx  VersionPanel → call("entry.version_state", {id, action: "withdraw", reason})
interfaces/http.py              POST /api/ops/entry.version_state，身份 = 人
interfaces/registry.py          call()：校验参数，effect=user（MCP 入口会被拒绝）
interfaces/ops.py               entry_version_state → ws.versions.change_state
services/versions.py            require_human → 写 version_states 一行（条目、版本、withdraw、理由）
store/ledger.py                 insert（判断本身不变）
services/propagation.py         以它为输入的综合页 → 输入已变化，并生成"需重新综合"待决策
（读取时）services/coordinates  这一版的有效性 = withdrawn；依据它的判断带"依据有变化"标记
```

**测试也是说明书**：`tests/` 中每个文件对应一块功能，测试名就是规则，例如 `test_ai_cannot_correct_or_withdraw_others`。想知道某条规则的确切含义，先找对应的测试。

条目 ID 稳定，版本写 `@n`；更正写成新版本，沿用上一版的原作者、对象、关系（设计稿 10 D-01、D-02）。撤回、缺陷、退役及其取消记在那一版的处置里。当前版 = 最新版；让历史版重新生效写成复制它的新版本。人改关系（含依据、"替代"）也写成判断的新版本（`entry.relate`，设计稿 10 D-29）；工作台里人的处置都收在条目页的"操作"菜单，一个动作一张表单；人更正条目时关键字段与关系一次改完、只产生一个新版本（`entry.correct`：判断的正文、类型、条件、适用范围、对象、原作者、重开条件、依据与关系；原件的标题、来源档次、说明字段、对象，设计稿 11 D-18）；用条目选择器查找条目与原件段落，不用手抄 ID。引用仍指向当时的那一版。
