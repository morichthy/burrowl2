# 技术架构

本页只维护**现行**的约束、模块、影响关系、状态归属和已知差距。改代码前先在"模块影响表"里找到要改的模块，再沿"改动时一并检查"一列核对，避免漏掉互相影响的地方。

- 用途与用法：[README](README.md)；功能与流程：[docs/CORE](docs/CORE.md)；术语：[docs/GLOSSARY](docs/GLOSSARY.md)；理由与历史：[docs/DEVELOPMENT_HISTORY](docs/DEVELOPMENT_HISTORY.md)。

## 评价标准

1. **控制依赖，让变化局部化**：按变化原因划分模块，上层只依赖下层。
2. **控制状态，让行为可推理**：每类状态只有一个权威来源和明确的转换；能再生的就不当成权威。
3. **用证据说话**：功能是否正确由测试证明；检索与排序的效果用可重复的评测证明，不凭感觉调。

## 不变式（必须守住）

| # | 不变式 | 由什么保证 | 破坏后的后果 |
|---|---|---|---|
| I1 | 账本只追加：条目各版本（`artifact_versions / event_versions / record_versions / read_versions / judgment_versions`）、`relations / entry_objects / version_states / extractions / reviews / replacements / artifact_policies / judgment_titles` 不 UPDATE；不 DELETE，例外只有两个，都由人确认、在同一事务里经非账本表 `purge_gate` 放行、删完 `purge_gate` 清空：人确认的删除原件（只删已退役的原件及预览中明确列出的关联记录，不留记录，设计稿 07 D-04、D-05）；人确认的撤销到某个时刻（删掉那之后的全部写入，删之前存恢复包、事后记一条 `undo.apply`，设计稿 14 D-11 至 D-15） | 数据库触发器（`store/migrations/ledger/0001_init.sql`，禁止删除的触发器只放行 `purge_gate` 里的行）；`PurgeService.delete` 与 `UndoService.apply` 是仅有的写 `purge_gate` 的地方；`tests/test_store.py`、`tests/test_undo.py` | 历史被改写，判断层失去"当时谁认为了什么"的意义 |
| I2 | 框架永远不能作为依据 | `RelationService.target` 拒绝框架 ID（含正文 `[[ID]]`）；词表里框架推断的谓词与自由谓词一律"不作为依据"（设计稿 10 D-08、D-09） | 框架污染进入判断层（K2） |
| I3 | 坐标（地位、类型、现状、说明）由系统在读取时从事实与关系推出，参数不能指定；本地实证只能由人标记（设计稿 10 D-05、D-12） | `services/coordinates.py`（只读由账本派生的内存图 `services/graph.py`，不落盘，D-30）；判断只存事实（`judgment_versions.data` 没有推论字段）；`judgment.write` 没有坐标参数，`local_observation` 对 AI 报 FORBIDDEN | AI 自评可信（Memory Reward Inflation）；快照与读时推论不一致 |
| I4 | 调用者身份由入口决定（会话号由 AI 在每次调用里指明（MCP 用 `reading_session`，命令行用 `--reading-session`），只能是同一 AI 身份的阅读会话，没指明就拒绝；身份不变，设计稿 18 D-03、D-27、D-31） | `interfaces/runtime.actor_for`：MCP 一律是 AI；命令行在 `BURROWL_ACTOR_ID=ai:…` 时是 AI；本地模型自动写入时是系统（`system:model`），大模型核对识别结果时是系统（`system:llm`，记下发起的人）；准备巡检包时是系统（`system:inspection`，设计稿 08） | AI 冒充人做更正、复核 |
| I5 | 只能由人做的操作：更正、撤回、原件缺陷、原件退役、原件替换与删除（设计稿 07）、复核（`review.submit` 与别名 `framework.review`）、确认抽取、撤销人工复核或抽取确认、术语决定、启动/停止 agent、服务控制。撤回、标缺陷、退役与它们的取消、让历史版重新生效都是人对某一版的处置（`entry.version_state`）；AI 只能把自己会话写的判断改写成新版本（`revises`），以及写人才能写的谓词以外的关系（`supersedes` 只能由人写，设计稿 10 D-02、D-08）。AI 复核（`review.ai_submit`）是另一种操作：记录里方式为 AI，只产生"AI 已复核"或把条目留在 / 排到待决策前面，不产生"人已复核""被驳回"，不写回判断层（设计稿 04 D-12 至 D-14）；"请人复核"（`review.request`）只是加入待决策列表，AI 也可以调用。识别结果的 AI 核对（`extraction.ai_check`）只能由人发起，结果是"AI 已核对"，不等于确认抽取（设计稿 04 D-22 至 D-24）。按需启动 MinerU 只运行人在设置里填写的命令，AI 不能修改（设计稿 05 D-19）。准备、开始、关闭一期巡检，处理巡检发现（`finding.resolve`）、标记原件不外发（`artifact.policy`）、测试 agent 连接只能由人做；复制数据目录、切换数据目录、保存路径映射只能由人做（设计稿 20）；巡检员只提交巡检发现（一项待决策），复核员对发现的 AI 复核不写回判断层（设计稿 08） | `effect="user"/"admin"`（MCP 不注册、`registry.call` 拒绝）；服务内 `actor.require_human`；`ReviewService.ai_submit` 的限制（依据只能是原件层与判断层、先读后复核、不复核本会话写的、只复核 AI 生成未复核的条目） | 判断层被 AI 改写 |
| I6 | 变化只在框架层传播，只降不升；唯一的上升是人在输入变化之后确认页面（`review.submit` confirm 且页面为“输入已变化”）：时效回到有效、关闭“重新综合”事项，复核记录标 `cleared_freshness`，撤销该复核即恢复（D-103）；自动传播与 AI 复核从不上升 | `services/propagation.py`；`DOWNGRADE_ORDER` | 下游悄悄过时，或被错误"升级" |
| I7 | 引用指向**固定版本**：所有关系的两端固定到版本（写入时不带 `@n` 的补成当时的当前版）；派生条目的输入清单指向固定版本（设计稿 10 D-01、D-07） | `relations.subject_version / object_version`；`derivation_inputs` 记 `derived_version`；页面引用写 `pg_…@N` | 引用方被悄悄改写；传播找不到受影响的框架 |
| I8 | 落盘格式只增不改，旧数据永远可读。**2.1.0 是一次例外**：用户决定不兼容 2.0.x 数据，`FORMAT_VERSION` 仍为 2，靠结构检查拒绝旧目录（设计稿 10 D-03）；之后恢复 | 编号迁移（只新增）；`FORMAT_VERSION`；导出导入按列名对齐 | 升级后读不了旧数据 |
| I9 | 索引可以随时删除重建；检索不返回旧版本的索引行 | `Workspace.rebuild_index`；`RetrievalService.search` 核对页面版本 | 旧内容残留在检索结果里 |
| I10 | 新版不打开旧版数据目录 | `Workspace.__init__`：发现 `.burrowl/` 且无 `ledger.sqlite` 时报 OLD_FORMAT；账本有迁移记录却没有 `relations` 表（2.0.x）时只读检查后报 OLD_FORMAT，不做任何写入（设计稿 10 D-03） | 在旧目录里建新库，旧数据读不到；新代码写坏旧库 |
| I11 | 思路（2.4.0 前称"过程"）不能作为结论的依据；只有推断来源、没经人复核的结论也不能（设计稿 15 D-07）；思路可以被佐证、被 `assumes` 指向 | `RelationService._reject_thought`、`_reject_inferred`；探索模式默认不返回思路 | 思路混进证据链（K2），探索被已有思路带偏（1.8） |
| I12 | 工作台只自动调用本地模型（专用模型、地址是本机）；大模型只在人显式调用时才调用 | `ModelService.can_auto`（`llm` 槽位永远为否、非本机地址为否）；`recognize_formulas(engine="llm")` 要求是人；`tests/test_models.py` 断言登记、补抽中不调用大模型；定期巡检到期只在本机做规则检查、准备巡检包，巡检员与复核员由人点按钮启动（`tests/test_inspection.py` 断言准备巡检包时不调用大模型与 agent，设计稿 08 D-01） | 原件在没人决定时被发给通用大模型或别的机器（设计稿 05 §2） |

## 分层与依赖

```
interfaces   操作注册表 ops → CLI（Typer）│ HTTP 工作台（FastAPI）│ MCP（官方 SDK）；安装、后台服务
services     workspace（组合根）、capture、artifacts、judgments、framework、propagation、linking、
             retrieval、overview、agents、inspection、coverage、portability、relations、coordinates
store │ index   store：SQLite 连接与迁移、账本仓库、框架仓库、内容寻址 blobs；
                index：分段、切词、检索单元、FTS5、嵌入与重排模型的加载（设计稿 06）
core         模型取值与规则（纯函数）、ID、引用、错误、身份、时间、哈希、事务辅助
```

- 上层只能导入下层，store 与 index 互不导入（`pyproject.toml` 的 import-linter 契约）。
- 服务之间不在模块级互相导入，只通过 `Workspace` 的属性互相调用（`ws.judgments`、`ws.propagation`……），装配集中在 `services/workspace.py`。
- 错误统一为 `BurrowlError(code, message, details)`，在接口层转为 HTTP 状态码、命令行退出码和 MCP 的 `{ok:false, error:{code,message,details,errors}}` 结果（MCP 的 isError 保持 false，因为有的 agent 客户端不把 isError 的正文放进上下文，D-112）。

## 模块影响表

路径相对于 `src/burrowl/`。**改一个模块时，"改动时一并检查"列中的每一项都要看一遍**；`tests/test_docs.py` 会检查本表覆盖了全部源文件。

| 模块 | 文件 | 职责 | 改动时一并检查 |
|---|---|---|---|
| MODEL 模型与规则 | `core/model.py` | 两个轴的基础取值（`SOURCE_CLASSES`）、判断类型（`WRITABLE_KINDS`）、页面与边的状态取值、`LAYER_OF_KIND`；`rank_key`（按新坐标逐级排序） | judgments（写入校验）、retrieval（排序）、overview（统计口径）、`skills/RULES.md` 的描述、`docs/GLOSSARY` |
| VOCAB 词表 | `core/vocab.py` | 设计稿 10 D-08、D-14、D-16：坐标取值（综合程度、来源记号、类型、有效性、复核、作者）、谓词（名字、说法、反向说法、类别、来源、谁能写、是否作为依据、是否参与依据来源）、标记（组、中文、严重度、推出规则）；`status_note`（按地位 → 类型 → 现状 → 说明）；`export()` | **改了任何取值、谓词或标记** → `uv run python tools/gen_reference.py`（重新生成 `docs/reference/vocab.md`、`frontend/src/vocab.gen.ts`，`tests/test_docs.py` 检查）；coordinates（推出规则）、relations（校验）、前端 `labels.ts`、Skills（RULES 第 1、4 节）、MCP instructions、`docs/GLOSSARY` |
| CORE 其他基础 | `core/ids.py`、`core/refs.py`、`core/actor.py`、`core/errors.py`、`core/clock.py`、`core/hashing.py`、`core/sql.py`、`core/paths.py`（路径映射，设计稿 20 D-14）、`__init__.py`、`__main__.py` | ID 前缀与格式、`[[ID]]` 引用、调用者身份、错误、版本号与 `FORMAT_VERSION` | ID 或引用格式 → 前端 `ui.tsx` 的 RefText 正则、`router.ts`；新前缀 → `store/ledger.TABLE_OF_PREFIX`、`Workspace.get`、overview 图节点类型；版本号 → `pyproject.toml`、`frontend/package.json` 同步 |
| STORE 存储 | `store/db.py`、`store/ledger.py`、`store/framework.py`、`store/blobs.py`、`store/filecopy.py`、`store/migrations/**` | 连接与迁移、账本仓库（只插入：`insert` 写第 1 版、`new_version` 写新版本、`relate` 写关系、按 `@n` 取版本、两端取关系、处置记录）、框架仓库、内容寻址文件（瘦副本清单 `missing-blobs.json` 里的缺失报 `NOT_IN_COPY`，设计稿 20 D-07）、带进度与取消的复制工具（在线备份、增量复制，`filecopy.py`）。账本的条目按 `(id, version)` 存在 `*_versions` 基表，同名视图只给当前版（设计稿 10 D-01） | **新增表或列** → 新迁移文件（不改旧文件）、`portability.LEDGER_TABLES/FRAMEWORK_TABLES`、`tests/test_store.LEDGER_TABLES`、`services/purge._DELETE_ORDER`；账本新表必须加不可改触发器；含义变化 → `FORMAT_VERSION` 与导入兼容；结构变化 → `Workspace._refuse_old_ledger` 的判断依据 |
| IDX 索引 | `index/segment.py`、`index/fts.py`、`index/tokenize.py`、`index/units.py`、`index/embed.py`、`index/rerank.py` | 按自然边界分段（`seg:N`）；引用段落表 `docs`（trigram：短语路、字面查找）；检索单元表 `units`（相邻段落合并、机械上下文、双字切词、OR + bm25）；向量缓存 `vectors`（按内容指纹，`clear` 不删）；本地 ONNX 嵌入（平均池化）与 Cross-encoder 重排的加载与指纹（设计稿 06） | 分段规则 → 升 `SEGMENTER_VERSION`；切词 → `TOKENIZER_VERSION`；检索单元规则或默认长度 → `UNITS_VERSION`（任一变化启动时整库重建，`Workspace.INDEX_VERSION`）；数据目录的单元长度设置 `index.units_*` 由 `build_units` 的参数接收，非默认值写进 `Workspace.index_version()`，保存设置时重建（设计稿 06 D-22）；`segment.MAX_CHARS` 决定文本原件的 `seg-N`，不能做成设置；单元上限 `units.MAX` 必须小于重排模型的输入上限；定位格式 `seg:N` / `#seg-N` / `#p3-2` / 段落范围 `p3-8:p3-12` → extraction.select / find、retrieval.expand、judgments 的段落引用、前端检索结果与原件页 |
| WS 组合根 | `services/workspace.py` | 打开三个库、迁移、装配各服务、`rebuild_index`（`INDEX_VERSION` 不一致时启动即重建）、默认配置与 `save_config`、`refresh_config`（`config.json` 被别的进程改过就重读）、`unit_options` / `index_version` / `index_stale`（检索单元长度设置与索引版本）、`start_rebuild` / `rebuild_status`（后台逐条取锁重建，状态只在本进程）、数据目录的锁（`lock`、`unlocked`）、`map_path`（按 `config.json` 的 `path_map` 映射外部路径，设计稿 20 D-14）；`close` 先停下后台迁移任务 | 新服务在这里装配；默认配置（agents、传播上限、连接阈值、抽取方式、索引方式与嵌入模型、重排）→ README、DESIGN §0、ops 的 `SETTING_CHOICES`、前端 Settings；在请求线程之外读写账本的代码必须先取 `lock` |
| CAP 过程捕获 | `services/capture.py` | 过程日志（只追加）；长输出存 blob；触发"操作前未检查约束"；运行用到与产出的原件（关系 `consumed`、`produced`，`attach`、`run_files`，设计稿 07 D-08） | retrieval 的约束检查、`core/model.INTERNAL_OPS` 前缀（也是条目列表"系统流水"的口径）；artifacts.register 的 `produced_by`；overview 的运行产物过滤；前端 Entries 的会话归组 |
| ART 原件 | `services/artifacts.py` | 登记（受管 / 外部引用，`produced_by`）、原件文件位置（外部原件先核指纹）、索引、读取记录、事实记录升级（条件不能补写；`cites` 与自动连接写成关系 `documents`，方法无引用提示 `METHOD_UNCITED`，设计稿 07 D-07）、新版本差异传播（含 `cited_segments`） | extraction（段落来源与 `citation`）、linking（导入时机械连接）、propagation、judgments.basis_of（原件的依据来源）、capture（运行的输入与产出）、purge（删除范围包括从原件升级的事实记录） |
| EXT 抽取层 | `services/extraction.py`、`services/extractors.py`、`services/pdf_layout.py`、`services/omml.py` | 原件的单元清单、按单元的文字与版式块、可信度档与人的确认、重建与待复核（含抽取器升级后的补抽重建）、页面快照与页面图像、段落引用检查（设计稿 01）；PDF 按字符位置分段，块带 `box`，页眉页脚标为 `furniture`（设计稿 02 D-03、D-04）；按数学字体识别行间公式块 `formula`、行内公式段落标 `math`（设计稿 03 D-15）；公式块的 LaTeX 补充（复制一条 content、只在块上加 `latex` 与 `latex_source`，文字与锚点不变，重新抽取时按文字保留，D-17）；Excel 按工作表抽取表格块（带单元格范围 `range`，D-11）；Word / PPT 的 Office 公式（OMML）直接转写成 LaTeX（`omml.py`；`omml.docx_math` 另给 Word 原样显示按文档顺序列出正文公式的 LaTeX 与编号，设计稿 03 D-21；`latex_source.method = omml`、档 parsed；行间公式是 `formula` 块，行内公式记在段落的 `inline_math`；PPT 带公式的形状在 `mc:AlternateContent` 里，D-20）；各格式按 `FORMAT_VERSION_SINCE` 判断是否要重建；页面区域裁切图（`clip`）、单块裁切图给 AI（`artifact_view` 的 `anchor`）与快照 PDF 字节；分段缓存（H-28）：跨请求的 `SegmentCache`（每份原件每个版本一项，取用时核对指纹：当前版内容指纹 + 这份原件抽取记录与复核记录的条数与最大 ID；外部文本原件每次重读核对指纹；按估算内存 LRU，段落是只读的 `FrozenSegment`）与操作内的 `op_memo`（一次操作只查一次指纹，键含账本连接的 `total_changes`） | **分段依赖了新的状态**（新表、新的抽取或复核写法）→ 把它加进 `ExtractionService._fingerprint`，否则缓存不会失效；要改段落先 `dict(seg)` 复制； 新格式或抽取结果变化 → 升 `EXTRACTOR_VERSION`（已有原件由 `extraction.backfill` 重建，引用已变段落的判断进入待复核）；块的 `box` 格式 → 前端 `pages/Faithful.tsx` 的叠加层、`reader/marks.ts` 与 `viewers/pdfjs`；`omml.py` 的转写或 `_key` → 前端 `viewers/docx-preview/math.ts`（按 key 核对公式）；块类型（`formula`、`math`）与字段（`latex`、`range`）→ 前端 `pages/Artifact.tsx` 的 BlockView、`reader/marks.ts`、`viewers/sheet`；某个格式的抽取结果变化 → 同时改 `FORMAT_VERSION_SINCE`，否则补抽不会重建它；段落格式 → IDX、judgments、前端 Artifact；单元或块的字段 → 前端 `pages/Artifact.tsx`；可信度档 → `labels.FIDELITY`、Skills；快照转换器 → 设置页与 README |
| JDG 判断 | `services/judgments.py` | 写判断（第 1 版；可带一句话标题 `title`，≤60 字，第 1 版存在 `data.title`，改写沿用；人之后改标题只追加一条 `judgment_titles` 记录（`set_title`，不产生新版本、不传播，D-101），读判断时取最新标题；`clean_title`）与改写（`revise`：新版本，沿用上一版的原作者、对象、关系；AI 只能改写自己会话写的，设计稿 10 D-02）；只存事实（D-05）；依据与关系整批校验后写成关系行，段落引用的指纹与关系说明（`why`、`role`、`marker`）记在限定里，正文 `[^n]` 与 marker 一一对上才写入（设计稿 11），`scope_unclear` 是判断字段；写入时的提示（未读先引、低可信度、已退役原件、待复核判断、转述没写条件）只返回不落盘；原件退役与恢复（转给版本处置）、原件替换（`replace`、`replacement_info`，记 `replacements` 表，设计稿 07 D-03）；`citing`（依据某原件的判断）；全部版本进索引（`index_judgment`） | REL（谓词校验）、VER（新版本与处置）、COORD（读时推出）、propagation、review（写回判断层的关系）、linking.decide；退役状态 → 条目列表（overview）、检索（retrieval）、建页门槛（framework）、定时检查（checks）、建议退役（extraction）、复核历史（review）；替换 → extraction.recheck_entry（按替代原件比对指纹）、purge（依据是否失效）、coordinates（依据有变化） |
| CLM 论断 | `services/claims.py` | 判断与要点共用的论断底子（设计稿 16）：`prepare`（整批校验依据与关系，正文 `[^n]` 与 marker 一一对上）、`notices` / `notice_warnings`（依据提示：未读先引、已撤回、有缺陷、已退役、未确认的识别、待复核）、`lint`（写法检查：框架性措辞、没写条件、符号未引用定义、依赖上下文的说法；只提示） | JDG（写判断与改写）、FW 的 `point_write`、INSP 的要点体检；提示码 → `skills/RULES.md` §3、MCP instructions；`lint` 的规则变了，写入提示与要点体检同时变 |
| VER 条目版本 | `services/versions.py` | 设计稿 10 D-01 至 D-04：一套身份与版本（ID 稳定、`@n`、当前版 = 最新版）；人的处置记在版本上（`version_states`：撤回、取消撤回、标缺陷、取消缺陷、退役、取消退役）；重新生效写成复制那一版的新版本；有效性 `validity`（current / replaced / withdrawn / retired / lapsed）；版本历史（每版的作者、改动理由、关系增减、处置）；人更正任何条目（`correct`：关键字段与关系一次改完、只产生一个新版本，原件字段更正走 `artifacts.amend_fields`，设计稿 11 D-18）与新版本的关系继承（`_copy_relations`，带说明；正文里已没有的标记去掉）；版本历史的 `fields_changed` | STORE、JDG、ART（原件新版本 `register_version`）、PURGE、EXT（按内容指纹取某一版的抽取层）、COORD、检索与条目详情、阅读模式、导入导出、前端 `Entries.tsx` 的版本面板与 `CorrectionPanel.tsx`（更正面板）、`RelationEditor.tsx` |
| REL 关系 | `services/relations.py` | 设计稿 10 D-07 至 D-11、D-21：按词表校验谓词、谁能写、宾语种类、必填限定（`check`）；关系的说明（`why`、`role`、`marker`）随 `qualifiers` 存取，入边同样带说明；写关系（`add`，机械关系 `mechanical`）；从两端取关系（`of`，账本关系加上框架库的边、页面输入清单、页面主题，统一呈现）；关系概况（`summary`，全部给出，超过上限才截断）；分页（`page`，`entry.get` 用）；常用自由标签（`free_labels`） | VOCAB、STORE（`relations` 表）、JDG、REV（写回）、CAP（用到、产出）、ART（事实记录的出处）、COORD、RET（`links`）、OVW（关系图）、前端关系区（`Entries.tsx`、`EntryPreview.tsx`、`Reader.tsx`）与检索页的关系概况 |
| COORD 坐标 | `services/coordinates.py`、`services/graph.py` | 设计稿 10 G 组（2.2.0）：推出规则只读内存图 `LedgerGraph`（`graph.py`：由账本派生的完整图，账本表按 `rowid` 增量合并，发现删除或回滚整图重建，框架层在框架库有变化时整层重读；节点是只暴露声明字段的 `StrictNode`），图有变化时记住的坐标全部作废、按需重算；版本处置、有效性（含依据全部失效）、复核状态、原件替换、待复核、识别状态在 `coordinates.py` 里按图重新表述。设计稿 10 D-12 至 D-15：坐标四组（地位 `layer`×`sources`、类型 `kind`、现状 `state{validity, review, marks}`、说明 `notes{author, quoted, marks}`）读时推出；`sources` 只看这一版自己的 `cites`（加人勾的本地实证、复核补充的依据）；每个标记带出处 `via`；`compact`（给 AI：正常值省略、标记只给处数）；`ref_status`（一个引用现在的状况）；`author_kind`；`recompute_all` | **推出规则读新字段或新的账本表** → 同时改 `coordinates.READS` / `DATA_READS` 与 `graph.NODE_FIELDS` / `DATA_FIELDS`（新表还要进 `graph.LEDGER_TABLES` 与 `_add`），`tests/test_graph.py` 核对两边一致、字段在表里有列；**改了 VER / REV / PURGE / JDG（替换）/ EXT（待复核、识别核对）里与坐标同名的逻辑** → 同时改 `coordinates.py` 里按图的表述与 `tests/reference_coordinates.py`（参照），随机对比测试要求两边一致；VOCAB、VER（有效性）、REL、REV（复核状态、补充依据）、EXT（识别状态、待复核）、PURGE（依据失效）、RET / OVW / INSP / DIG（全部读它）；前端 `ui.tsx` 的 `Coordinates`；MCP instructions 与 RULES 第 1、4 节的说明 |
| PURGE 依赖失效与删除 | `services/purge.py` | 依据失效的计算（`lapse`：全部依据失效的条目隐藏，部分失效的标 `lapsed_basis`；按账本行数缓存，不写账本）、`excluded_ids`（退役原件 + 隐藏条目）、删除预览与执行（`preview`、`delete`：只删已退役的原件，经 `purge_gate` 放行，连同读取、抽取、退役与替换记录、单依赖条目、相关系统流水、复核、索引、框架边、待决策、blob 与缓存；`secure_delete` 与 WAL 检查点）（设计稿 07）；外发标记 `artifact_policies` 一并删除，巡检发现与巡检包里提到被删条目的部分由 `InspectionService.forget` 去掉（设计稿 08） | STORE 的触发器与 `purge_gate`（新账本表要同时加进删除范围）；retrieval 坐标与过滤（`hidden`、`lapsed_basis`）、associate、overview（列表、统计、关系图）、framework 建页门槛；新的依据关系 → `DEP_RELS`；新的自动日志 → `SYSTEM_OPS`；前端 Entries 的退役横幅、删除预览、`LapseNotice` |
| UNDO 撤销到某个时刻 | `services/undo.py` | 设计稿 14 D-10 至 D-17：预览（`preview`：那一刻之后所有人写入的账本行与框架行、回退的框架页、只被它们用到的文件、核对值）、执行（`apply`：存恢复包 `undo/<编号>/`，经 `purge_gate` 删账本行，删那之后新建的框架行，框架页回到那时最后一版并标输入已变化，逐条重建索引，记 `undo.apply`）、恢复包列表与恢复（`packages`、`restore`：同一版本已重新写过时拒绝，只能恢复一次，记 `undo.restore`）；只有人能做 | STORE 的触发器与 `purge_gate`（**新账本表要加进 `undo.LEDGER_TABLES`**，新框架表决定是否进 `_FW_CREATED`）；COORD 的内存图（发现删除整图重建）；PURGE 的缓存；索引（`Workspace._index_one`、`Index.remove`）；OVW 的最近动态（`undo.*` 事件）；`core/model.INTERNAL_OPS`；前端 `shell/Undo.tsx`、`pages/Home.tsx` 的动态行 |
| MDL 本地模型 | `services/models.py`、`services/model_adapters.py`、`services/model_launch.py`、`services/recognition.py` | 模型槽位（版面抽取、公式识别、大模型；向量模型见 RET 的 `vectors`，设计稿 06）与自动运行的条件（只有本机地址的本地模型；大模型永远不自动调用）、进程内任务队列（调用模型时放开数据目录的锁）、MinerU 适配器（V1 任务接口、`docvortex.middle` 2.0 → 统一的版面结果）、引擎结果写进抽取层（公式块补 LaTeX 与分组 `latex_group` / `latex_box` / `latex_parts`、段落的 `inline_math`、整份替换）、单个公式识别、大模型调用（OpenAI 兼容接口或按名称引用的 Agent CLI，设计稿 05） | 设置组 `models`（`SETTING_CHOICES`、`SETTING_TEXT`、设置页）；EXT 的 `_content`、`_after_write`、`_view_block`、`on_register`、`backfill`；块的新字段 → 前端 `pages/Artifact.tsx` 的 FormulaView、MathParagraph、LayoutPage 与 `models.ts`；MinerU 升级改了输出结构 → 只改 `model_adapters.py`，并用真实服务核对；缓存 `cache/models/` |
| REV 复核 | `services/review.py` | 人的复核（页面输入已变化时，人确认同时让时效回到有效并关闭“重新综合”事项，撤销该复核即恢复，D-103；框架页、边、判断的当前版；确认写回判断层的边直接写 opposes / supersedes 关系，限定里记复核 ID）、AI 复核与它的限制（可再次发起，保留记录，人的复核优先）、请人复核、复核历史（含原件的抽取确认与退役）、判断当前版的复核状态与补充的依据（供坐标推出）、按需复核的触发（页面成为两个以上页面的输入）、每周抽查（设计稿 04） | 账本表 `reviews`；框架页与边的 `review` 列（缓存）；retrieval 坐标与 `MODEL.rank_key`；extraction 的待复核（`recheck_entry` 只认人的处理）；framework.page_write / edge_add、linking 何时开待决策；设置 `review.ai`；前端 `review.tsx`、Decisions、Entries、Graph、Home；Skill burrowl-consolidate；导出导入 |
| FW 框架 | `services/framework.py` | 实体、页面版本与输入清单（版本数据记下写入的会话）、建页门槛、AI 推断的边（含要点的细化 `refines`）；要点（设计稿 15、17：轻判断——`point_write` 的来源、标签、`links`、合并 `add_cites`、归档 `point_archive` / `point_restore`、相似 `similar_points`、活跃度 `point_use`；归档记在页面行 `data.archived`，`store/framework.set_page_data`）；AI 页面与关联边不再逐条进待复核，只有会写回判断层的边进（设计稿 04 D-01、D-02）；`review` 转给 REV | store/framework、propagation、retrieval（页面版本过滤）、overview、前端 Pages / Entries / Graph |
| PROP 传播 | `services/propagation.py` | 沿输入清单标"输入已变化"，传递上限，超限标"未核查"并生成待决策 | `derivation_inputs` 的写入者（framework、linking、artifacts）、DESIGN §0 的上限 |
| LINK 术语连接 | `services/linking.py` | 对象归一化、三档连接（影响范围为 0 的"较有把握"不进待复核，设计稿 04 D-03）、人的决定记为对新边的复核记录并加入别名表、导入时机械连接 | judgments（对象）、review、前端 Decisions |
| RET 检索 | `services/retrieval.py`、`services/vectors.py`、`services/associate.py` | 坐标（转给 COORD）与 `status_note`；检索（检索单元上的词法、短语、向量三路 RRF，可选重排，按条目折叠、全部版本进索引，主体是当前版、命中的旧版列在 `old_hits`，设计稿 10 D-19；名次只表示相关度，`order=standing` 按地位排）；结果线索（命中单元、`more_matches`、`basis`、全部关系 `links`、`read_before`、`hints`）；筛选（综合程度 `layers` → 依据来源 `source` → 类型 `kinds` → 说明 `quoted`，检索、字面查找、联想共用，设计稿 10 D-24）；框架页的依据构成 `basis_mix`（设计稿 09 D-12）；字面查找 `search_exact`；向量补建与状态、重排（`vectors`）、查询向量的进程内缓存（按模型指纹与查询文字，H-28）；联想模式（`associate`，设计稿 06 D-17）；检索参数 `params()`（`config.json` 的 `retrieval` 组，默认值 `RETRIEVAL_DEFAULTS`，含 `links_max`）；展开（来源 / 条件、对象标签、解读）、段落统计、对象页、时间线、约束检查与"未检查"标记、`preview` | MODEL.rank_key（`order=standing`）、COORD、REL（`links`）、overview（复用 preview）、IDX、前端 Search / Entries、Skills 中的检索说明（`skills/burrowl-read`）；探索模式不给框架页、框架关系和解读（检索、联想、展开三处一致）；模型目录 → `vectors.models_dir`、README；检索参数 → ops 的 `SETTING_NUMBERS`（范围）、前端 Settings 的"检索参数"、Skill burrowl-read 中 `params` 的说明 |
| OVW 汇总 | `services/overview.py` | 显示名（`entry_label`：判断用 `title`，没有就用正文第一句；条目列表的 `title` 用它，不再用整段正文；`suggested_title` 给没有标题的判断一个推荐标题，人一键采用才写成新版本）、首页最近操作与计数（判断按坐标统计）、条目浏览（按依据来源、类型、现状 `ENTRY_STATUSES`、说明筛选，设计稿 10 D-26）、关系图（节点是条目，边是关系，按条目聚合并带条数 `count`、证据一端 `evidence_from`；按综合程度、依据来源、类型、说明筛选节点，先筛后裁剪，设计稿 10 D-22 至 D-24）、按固定引用取工作台显示名（带 `@n` 的旧版加"第 n 版"）；关系图（`graph`，设计稿 10 D-38 至 D-41）的结构从坐标的内存图取：当前版关系、旧版本关系（`history`）、人的处置（`dispositions`：原件替代、复核补充依据、被撤销的关系，类别 `disposition`）、读取记录 → 原件；边带 `rels`、节点带 `via`；读图的字段声明在 `GRAPH_VIEW_READS` | **改关系图的结构或筛选** → `tests/reference_graph.py`（2.2.0 的 SQL 实现，两个开关都关时对比测试要求一致）同步改；读图的新字段 → `GRAPH_VIEW_READS` 与 `graph.NODE_FIELDS`；新的边种类 → 前端 `pages/Graph.tsx` 的 `EDGE_PHRASE`、样式与图例；现状筛选的取值 → 前端 `labels.ENTRY_STATUS`（来自词表）；显示名 → `entry.labels`、前端 `entryLabels.tsx` 与关系图；谓词或类别变化 → 词表、前端 `labels.CATEGORY`、Graph 图例与常用组合 `PRESETS` |
| CHK 原件检查 | `services/checks.py` | 外部原件是否与登记时一致（读的是路径映射后的位置，设计稿 20 D-14；丢失的有共同目录前缀时给出 `moved_prefix`；先比大小和修改时间，变了才重算指纹）；判断是否到期（`due`），调度在 `interfaces/pool.py` | `config.json` 的 `artifact_check`、`checks.json` 字段、前端底部状态栏的系统状态面板与待你处理 |
| AGT agent 运行 | `services/agents.py` | 按逐项参数的命令模板启动 agent CLI，新工作区提供可编辑的 Claude Code 与 Codex 默认配置，启动时为 MCP 注入身份、会话与数据目录，输出流式读取并保存为运行日志；Windows 下探测和启动均不分配控制台；测试连接（命令、运行、MCP 身份三步）；人可按名称新增、编辑或改名命令模板（`save_command`，改名时巡检、复核及大模型引用随之更新，兼容旧 CLI 类型）、删除配置（`delete`，巡检、复核或大模型在用时拒绝），也可只修改可执行文件（`set_executable`），本机常见位置的候选由 `find_candidates` 提供 | runtime.actor_for（环境变量）、MCP 服务名、`config.json` 的 agents、前端 Agent 页与设置页「Agent」共用命令列表，巡检设置按名称引用。Codex exec 的独立任务参数经 UTF-8 标准输入传递。用作大模型时在临时目录中执行一次问答，按任务取得配置快照，每次问答独立应用配置中的超时，工作台不注入 MCP 身份 |
| INSP 定期巡检 | `services/inspection.py` | 设计稿 08：巡检包的准备（规则检查：疑似冲突、依据变化后仍被引用、相邻段落未读、与规则不符、经验未收录、高依赖的外部论断（设计稿 09 D-20）、页面体检与判断未进综合页（设计稿 12，只看本机数据）；探索样本）、定时到期、领取（记下会话）、巡检员提交（先读后报、依据只能是原件层与判断层；每条发现就是一项 `kind=finding` 的待决策，§9）、复核员的 AI 复核（`review.ai_submit` 对这类 `dec_` 的分支，修改意见带类型）、人的采纳 / 驳回 / 忽略与去重、采纳时按类型写入判断、启动与领取提示、离线包与贴回、不外发标记与巡检会话里的拦截；巡检原则（`guidelines`，设置为空时用默认原则，D-36）与本期任务的只读视图（`tasks`） | 框架库表 `inspections` 与 `decisions`（`kind=finding`），账本表 `artifact_policies`；REV（`ai_submit` 与 `history` 转发）；AGT 的 `start`；ART 的 `read` 与 OPS 里读原件、检索的拦截（`guard_artifact`、`filter_result`）；`interfaces/pool.py` 的定时调度；设置组 `inspection`；前端 `inspection.tsx`（待决策页的巡检栏与发现分组）、Home、Settings、Entries；Skill burrowl-inspect、burrowl-consolidate（处理采纳的页面类发现）；页面体检的规则要与 `basis_mix`、`ref_status` 和传播的"需重新综合"口径一致 |
| DIG 消化外部材料 | `services/digest.py` | 设计稿 09：待消化的外部原件（`source_class=external` 的当前版本，没有 `digest.submit` / `digest.skip` 过程日志，由账本算出、不单独存储）、消化记录的核对（论断须是本会话写的、引用了这份原件）、人跳过（按原件版本记录：新版本重新进入待消化）、原件提取的转述结论（当前版依据它、带 `external_author` 的判断）、交给 AI 的一句提示；设置组 `digest`（`max_claims`） | 过程日志操作 `digest.`（`core/model.INTERNAL_OPS`）；JDG 的 `external_author` 与 `CONDITIONS_UNSTATED`；COORD 的说明（`notes.quoted`、`conditions_unstated` 标记）；INSP 的 `status.digest_pending`；AGT 的 `start`（由人点按钮）；前端 `digest.tsx`（待决策页的待消化面板、原件页的"提取的论断"）、Home 的待办行；Skill burrowl-work 的"消化外部材料"；MCP instructions |
| RDG 阅读会话 | `services/reading.py`、`services/reading_rules.py`（交互规则的唯一文字来源：说明文件、MCP instructions、工具说明、打开与接回的返回都从它生成，RULES 第 8 节与它逐字相同）、`services/reading_materials.py`（材料索引：由读取、引用、检索记录算出）、`services/agent_sessions.py`（各家 agent 的专有知识只放这里：说明文件位置、对话标题、分叉来源；其他模块不写死某一家）、`interfaces/agent_setup.py`（`guide` 输出填好路径的 docs/AGENT_INSTALL，`prompt` 给安装程序显示）、`interfaces/hooks.py` | 设计稿 18（修订设计稿 13）：一个 agent 任务会话对应一个会话号（`open` 开会话、`resume` 接回并记上下文边界，每次 MCP 调用用 `reading_session` 指明归属，见 `runtime.session_for`：不带就 `SESSION_REQUIRED`，进程里不保存"当前会话"；旧版记在进程会话号下的零散记录读时并入；`shared_process` 列出用过同一进程的会话）；约定（字段名仍是 `working_set`；`update`、`get_working_set`、`confirm`、`notice`：目的 + 目标 / 约束 / 决定 / 经验教训，旧的认知照常读写，只写当前最终状态，来源与人的确认读时算出，事件 `context.update` 读时折叠，人从工作台写时在 `input.session` 指明目标）；标题（第一次写的目的，只有人能用 `rename` 改）；上下文文件清单（`files`：AI 登记、确认、指纹，人也可以登记、撤销，handoff / plan / progress 三类存快照；`read_file` 只给工作台，只读登记过的路径）；边界与核对（`resume`、钩子的 `compact`、`check`、`dismiss`、`boundary` 供钩子补记边界、`stale_citations` 给 judgment.write 的 STALE_READ_CITATION 提示）；AI 当前的理解（正文只存 blobs，事件里只有 sha，只有工作台的 `reading.get` 返回，MCP 读不到）；压缩摘要（`keep_summary`、`read_summary`：钩子交来，同样只存 blobs、只给工作台，设置 `reading.compact_summary`）；人的待处理（`pending`）与状态灯；会话列表与详情（读过的原件、检索命中、写下的判断读时算出）；旧版 `note` 读时并入（D-26）；说明文件里的固定文字（`agent_setup`：用户级 CLAUDE.md / AGENTS.md 的标记块）；钩子通用入口（`hooks.run`：session-start / pre-compact / post-compact / compact-summary / prompt / stop，其中 post-compact 与 stop 要求压缩后核对，`check_due` 保证每次压缩每条途径只要求一次） | CAP（`log`、`output_of`）、COV（`search` 事件的格式）、ART（读取记录的 `anchors`）、`core/model.INTERNAL_OPS` 与 `purge.SYSTEM_OPS` 的 `reading.`、`context.` 前缀、`interfaces/runtime.py`（会话号）、MCP 的 `notice` 与 `check_due`、instructions 与工具说明（`describe`）、`core/model` 与 `services/transfer.py` 的 blob 键 `snapshot`、OPS 的 `search` 提醒与 `judgment.write` 提示、CLI 的 `hook`、`agent-setup`；前端 `pages/Reading.tsx`（首页卡片、列表、会话页四个板块）、Home；Skill RULES 第 8 节、burrowl-read、burrowl-work；README 安装指引的钩子配置 |
| COV 覆盖图 | `services/coverage.py` | 检索命中记录（AI 调用 search / search.associate 时记 `search` 事件，只记锚点）；原件段落的五档（被引用、读过未引、命中未读、相关未读、冷区）；探索样本的候选与权重（设计稿 08 D-09 至 D-13） | 读取记录 `reads` 的 `anchors`、`relations` 的 `cites`、过程日志 `search` 事件；RET 的 `INTERNAL_OPS`；IDX 的 `search_units` 与 vectors；前端 `pages/Coverage.tsx` |
| PORT 导出导入 | `services/portability.py` | JSONL + blobs + 设置（去掉 `SECRET_FIELDS` 密钥）+ 撤销恢复包 + Markdown 页面导出，能续传、可跳过大文件；导入到空工作区，带上设置与恢复包（设计稿 20 C 组） | 新表、新列（见 STORE）；新增密钥类设置 → `SECRET_FIELDS`；`services/transfer.py` 的后台任务 |
| XFER 数据目录迁移 | `services/transfer.py` | 复制数据目录（在线备份，框架 → 账本 → 索引，之后 blobs 增量）、续传、瘦副本与补齐、复制后核对与 `copy-report.json`、文件完整性（`blob_audit`、`referenced_blobs` 的口径）、复制 / 导出 / 导入的后台任务与进度（只在本进程）、路径映射的预览与保存（设计稿 20） | 新增写进 blobs 的字段 → `transfer.BLOB_KEYS`（否则完整性检查看不到）；数据目录新增文件或目录 → `SIDE_FILES` 或复制范围、README "数据目录"；前端 `pages/DataTransfer.tsx`、状态栏的迁移进度；`interfaces/cli.py` 的 `data copy` |
| OPS 操作 | `interfaces/registry.py`、`interfaces/ops.py` | 一处定义全部操作；参数校验；effect 分类；每次操作在数据目录的锁内执行，并开启 EXT 的操作内分段缓存（`op_memo`） | **改名或改参数** → 运行 `tools/gen_reference.py`、检查 `skills/` 中的工具名（`tests/test_docs.py`）、前端 `call("…")` 调用、`tests/test_interfaces.py` |
| CLI / HTTP / MCP | `interfaces/cli.py`、`interfaces/http.py`、`interfaces/mcp.py`、`interfaces/runtime.py`、`interfaces/pool.py`、`interfaces/engines.py` | 三个入口；外部阅读引擎（ONLYOFFICE）的签名配置与一次性取文件令牌（设计稿 03 D-13）；数据目录与身份的确定（HTTP 按请求选目录，MCP 不带 `--data` 时每次取默认目录，D-18）；token 与静态文件；MCP 只暴露 read/write；pool 按需打开各数据目录（每次取都核对 `config.json` 是否被别的进程改过，设计稿 06 D-21）并调度所有目录的定时检查与后台补建向量（设计稿 06 D-07） | I4、I5；旧版客户端登记参数兼容（`--data-dir`、`--mode`、`python -m burrowl.interfaces.cli`） |
| INST 安装与服务 | `interfaces/install.py`、`interfaces/server.py`、`packaging/**` | 安装根目录、数据目录登记（名称、默认目录）、Skill 安装与升级、后台启动停止、进程内重启 | `setup.ps1` 布局与 `Sync-Models`、`build.py`（程序更新包 / 完整包 / 模型包三种产物）、`models.json`、`server.json` 字段、开始菜单快捷方式（`burrowl open`）；试装必须带 `-NoPath -NoShortcut` |
| WEB 工作台 | `frontend/src/**`（构建到 `web/`） | 页面、筛选、关系图（可全屏）；骨架与全局便利（`shell/`：图标导航、顶栏、状态栏、快速跳转、记一笔、快捷键、主题、轻提示，2.0.14）；列表页的筛选写在网址里（`router.useUrlState`）；原件页的原样显示与段落标记（`pages/Faithful.tsx`：PDF.js、docx-preview、PPT 快照，设计稿 02）；Word 原样显示的渲染、修正与缩放在 `viewers/docx-preview/`（`render.ts`，阅读模式与原件页共用，设计稿 03 D-21）；阅读模式外壳（`reader/`：全屏、侧栏、对照与文字视图、阅读器契约与注册表、个人偏好）与可更换的阅读器（`viewers/<名称>/`，设计稿 03）；只调用操作，不含业务规则 | 操作名与返回字段、`labels.ts` 与后端取值一致；PDF.js 的 CMap、字体、解码器由 `vite.config.ts` 复制到 `web/pdfjs/`，升级 `pdfjs-dist` 时核对这几个目录（阅读器组件 `pdf_viewer.mjs` 与核心库版本必须一致）；**阅读器只依赖 `reader/contract.ts`、本目录与第三方包**（`reader/isolation.test.ts` 检查），每个阅读器目录有 README（来源、版本、许可证）；新增阅读器 → `reader/registry.ts` 与后端 `SETTING_CHOICES` 的 `viewer.<格式>`；新增页面 → `shell/Shell.tsx` 的 `NAV` 或 `PAGE_NAME`（不在导航里的还要 `NAV_OWNER`，如阅读会话）、`shell/Palette.tsx` 的 `PAGE_COMMANDS`；新增设置分节 → `Settings.tsx` 的 `SECTIONS` 与 `Palette.tsx` 的 `SETTING_SECTIONS`；记一笔调用的写入操作参数变了 → `shell/QuickNote.tsx` 与 `pages/Record.tsx` 一起改 |
| AGT 浏览器终端 | `services/agent_terminal.py` | 在 Windows 为显式交互运行创建 ConPTY，转发键盘输入、尺寸与原始终端输出；结束会话时停止对应进程树 | AgentService 持有会话句柄，工作台按当前数据目录和运行编号接入；交互参数归 `config.json` 的 agents，输出仍写 `runs/<id>/output.log`；操作由人发起，SSE 按输出片段续传（`?from=` 或 Last-Event-ID 指定起点；重新打开运行中的终端时前端先一次取齐历史作"重放"，重放期间丢弃 xterm 对历史查询的自动应答，不当键盘输入送给 CLI），前端 `AgentTerminal.tsx` 用 xterm.js 渲染 |
| AI 任务启动方式 | `interfaces/install.py`、`interfaces/ops.py`、`services/recognition.py` | 安装级 `agent-dispatch` 保存人的统一偏好。终端方式下，识别复核和公式识别把同一轮的截图与文字打包到一次 Agent 运行目录，按编号读取逐块结果并校验抽取版本 | Agent 页与巡检入口、原件与待决策；终端任务包和结果文件归运行目录，服务按启动时的快照将有效结果追加到原件账本；后台方式继续走模型队列，I12 |
| SKILL 工作流说明 | `skills/**` | 给使用 burrowl 的 agent 的规则与流程 | 工具名、参数语义、身份规则；安装记录中的文件名 |

## 状态由谁负责

| 状态 | 权威来源 | 边界 |
|---|---|---|
| 原件、过程日志、事实记录、读取记录、判断（各版本）、关系、条目对象、人的处置、原件的抽取记录 | `ledger.sqlite` + `blobs/` | 唯一不可替代、必须备份的部分；只追加 |
| 原件的当前抽取层 | 无独立状态：每个单元最新的一条 `extractions.content`（文本原件由原文直接算出） | 重建只追加新记录；人工和 AI 提交过的单元，整份重建时保留 |
| 页面图像 | 数据目录 `cache/pages/` | 派生缓存，随时可删除；快照 PDF 本身在 blobs 并有抽取记录 |
| 抽取方式、快照转换器、索引方式、嵌入模型、重排 | 数据目录 `config.json` 的 `extraction`、`index` | 抽取设置只影响以后的抽取；换嵌入模型后由后台补建新模型的向量；工作台"设置"页修改（只有人） |
| 检索单元长度 | 数据目录 `config.json` 的 `index.units_*` | 人在设置页修改；保存的进程在后台重建索引（进度在首页），别的进程在重建完成前检索时提示可能不全（设计稿 06 D-22） |
| 检索参数 | 数据目录 `config.json` 的 `retrieval` 组 | 人在设置页修改，每次修改记过程日志 `settings.set`；工作台、MCP、命令行读同一份，别的进程下一次调用就重读（设计稿 06 D-21） |
| 外部引用原件的内容 | 原文件本身（只登记路径与 sha256） | 文件被改动时读取报 CONFLICT、工作台打开报 STALE_ARTIFACT，不静默读到新内容 |
| 外部原件的检查结果 | 数据目录 `checks.json` | 可随时重算，不写账本；只查每份原件的当前版 |
| 撤销的恢复包 | 数据目录 `undo/<编号>/`（被删的账本行与框架行的 JSONL、回退前的框架页头、只被它们用到的文件、`manifest.json`；恢复过的带 `restored.json`）（设计稿 14 D-14） | 撤销时由 `UndoService.apply` 写，`restore` 读；不能再生，跟着数据目录备份；不自动清理 |
| 路径映射 | 数据目录 `config.json` 的 `path_map` | 人在数据目录页保存（`data.path_map_set`）；只在读取外部原件、上下文文件时套用，不改账本里的路径（设计稿 20 D-14） |
| 瘦副本清单、复制报告 | 数据目录 `missing-blobs.json`、`copy-report.json` | 复制或导出时写入；清单里的文件"不在本副本中"，不算丢失；补齐后清单清空即删除（设计稿 20 D-07、D-05） |
| 复制、导出、导入的进度 | 工作台进程内存（`TransferService`） | 不落盘；重启后丢失，再执行一次即从已完成处续传（设计稿 20 D-04） |
| 条目的坐标（地位、类型、现状、说明） | 无独立状态：读取时由条目字段、关系、处置与复核推出（`services/coordinates.py`，设计稿 10 D-12） | 不写回条目。推出结果按图的代数记在进程内存里，图有变化即全部作废（D-17、D-32） |
| 坐标的内存图 | 进程内存（`CoordinateService.graph`，设计稿 10 D-30） | 由账本与框架库派生、不落盘、不能修改；第一次读坐标时扫账本建好，之后按新增行合并；别的进程写入由 `PRAGMA data_version` 发现；重启清空 |
| 原件分段缓存 | 进程内存（`ExtractionService.cache`，按估算内存最多 256 MB；`op_memo` 线程内、操作结束即清） | 可随时丢弃；取用时核对指纹（查数据库），别的进程写入、外部文件被改、彻底删除都自动失效；重启清空（H-28） |
| 实体、别名、页面与版本、边、输入清单、待决策、agent 运行 | `framework.sqlite` | 可修改；页面版本只增；重建要花 AI 成本，所以默认保留 |
| 时效与复核状态 | `pages.freshness/review`、`edges.freshness/review` | 时效只降不升，重写页面后回到 valid；复核状态是复核历史（`reviews`）的缓存，AI 改写页面后回到"AI 生成未复核" |
| 本地模型与大模型的设置 | 数据目录 `config.json` 的 `models` 组 | 人在设置页修改；大模型密钥读取时不返回原文 |
| 版面引擎的原始结果 | 数据目录 `cache/models/<适配器>/<原件 sha256>.json`（记下档位） | 可随时删除，删掉后下次重新调用引擎；档位与设置不同时重新调用并覆盖；写进抽取层的结果在账本里 |
| MinerU 的启动记录 | 数据目录 `cache/models/mineru-launch.json`、`mineru-launch.log`、`mineru-work/`（MinerU 的工作目录：上传文件与锁文件） | 进程号、端口、最后使用时间；由 `model_launch.py` 维护，可随时删除；启动它的进程空闲 10 分钟后关闭服务 |
| 查询向量缓存 | 进程内存（`VectorService._queries`，最多 512 条） | 只由模型指纹与查询文字决定，换模型自然不命中；重启清空 |
| 模型任务队列 | 进程内存（`ModelService`） | 每个进程各有一个；工作台 Agent 页合并显示普通运行与模型任务。模型任务及最近输出重启后清空，识别复核结果逐块写入账本 |
| 复核历史 | 账本 `reviews`（设计稿 04 D-18） | 人和 AI 的复核、请人复核；不是条目，不进检索、不能被引用；撤销写在 `reviews.data.revokes`，写回关系由视图 `effective_relations` 过滤；不能再生 |
| 判断的复核状态 | 无独立状态：由 `reviews` 里当前版的记录实时算出（`ReviewService.state`）；复核补充的依据参与依据来源的推出 | 不写回判断 |
| 检索索引（引用段落、检索单元、向量缓存） | `index.sqlite` | 可删除重建；`meta.index_version` 不一致时启动即重建；向量按内容指纹与模型指纹缓存，重建索引不删 |
| 嵌入与重排模型 | 模型目录：`BURROWL_MODELS_DIR`，否则 `<BURROWL_ROOT 或安装根目录>/models/` | 随**模型包**提供（程序包不含；2.7.0 及以前另有完整包，D-120；安装时按 `models-pack.json` 逐文件核对 SHA256、相同的不复制；MinerU 不提供）；有 `model-manifest.json` 时加载前逐个核对指纹，否则以 onnx 文件的 sha256 为指纹；进程内加载的本地模型，可以自动调用（I12） |
| 配置 | 数据目录 `config.json` | agent 命令模板、传播上限、连接阈值、人的显示名 |
| 巡检包 | `framework.sqlite` 的 `inspections` | 框架内容，可修改状态；记下范围、任务、探索样本、各次运行与领取的会话（不外发靠它认出巡检会话）；巡检设置在 `config.json` 的 `inspection` 组（设计稿 08） |
| 巡检原则 | 数据目录 `config.json` 的 `inspection.guidelines`（空表示默认原则 `DEFAULT_GUIDELINES`） | 人在设置页修改；工作台与 MCP 读同一份，领取与运行记下所用版本 `guidelines_sha`；系统强制的规则在代码里，不随它改（设计稿 08 D-36） |
| 巡检发现 | `framework.sqlite` 的 `decisions`（`kind=finding`） | 一条发现就是一项待决策：说明、依据、针对的条目、建议、指纹、最近的复核员意见及以往意见都在它的 `data` 里，人的处理是关闭它（`resolution`）；不能被引用；过程日志另记 `inspection.submit / ai_review / resolve`（设计稿 08 §9） |
| 判断的标题记录 | 账本 `judgment_titles`（只追加，按时间取最后一条，空串表示清掉；`Ledger.get` 读判断时覆盖 `data.title`，不随版本固定） | 人的决定（`judgment.title`，采用推荐标题也走这里，`entry.correct` 只改标题时转到它）；标题是标签不是内容，所以不产生版本、不让框架页过期（D-101）；删除原件时随被删判断一起清除 |
| 原件外发标记 | 账本 `artifact_policies`（只追加，按时间取最后一条） | 人的决定；只在巡检会话（巡检运行与领取过巡检包的会话）里拦截读原件和检索结果（设计稿 08 D-30、D-31） |
| 阅读会话（目的、约定、材料用途、AI 当前的理解、上下文文件清单、边界与核对） | 账本 `events` 中 `op` 以 `reading.`、`context.` 开头的过程事件；handoff / plan / progress 文件的快照、AI 当前的理解的正文在 blobs | AI 写（人编辑、确认约定、登记文件、改标题、忽略冲突写在人的会话下、`input.session` 指向目标会话；钩子的压缩边界执行者是 `system:hook`），只追加，读时折叠出当前状态；工作台点击时实时读登记过的本机文件（不存储）；过程内容，不能作为依据，不进条目列表；删除原件时提到它的事件一并清理；不能再生（设计稿 18） |
| 检索命中记录 | 账本 `events` 中 `op = 'search'` 的过程事件 | 只记 AI 的检索：查询、模式、返回的条目与段落锚点，不记全文；覆盖图从它算出“命中未读” |
| 工作台端口、token、进程号、启动时间 | `<Root>/server.json` | 整个安装一个工作台进程（D-18）；首次沿用默认数据目录旧 `server.json` 的端口和 token，否则从 8766 起找空闲端口；启动时被占用就换端口；token 是访问口令 |
| 工作台当前数据目录 | 浏览器网址 `?db=名称`（每个标签页各自） | 打开时没有 `db` 就写入当时的默认目录，之后别处改默认也不会让这个标签页换目录；服务端不保存"当前目录" |
| agent 运行的 MCP 配置与输出 | 数据目录 `runs/<run_id>/` | 保留运行输出，供查看与排查 |
| 安装位置、当前版本 | `<Root>/versions/`、`current` 联接、`current.txt` | 用户环境变量 `BURROWL_ROOT` 指向 Root |
| 数据目录登记、名称、默认目录 | `<Root>/workspaces-v2.json` | 不读旧版的 `workspaces.json`；移除登记不删数据；默认目录不能移除 |
| Skill 安装记录 | `<Root>/burrowl-install.json`（与旧版格式相同；2.7.0 加 `agent_files`：写过交互规则的用户级说明文件，项目说明文件不登记） | 只替换或删除记录中且未被用户改过的文件；说明文件只替换标记块，用户删掉的不写回 |
| 关系图视图、原件页的视图（原样 / 对照 / 文字） | 浏览器 `localStorage` | 每个浏览器自己的偏好，不是研究记录 |
| 条目某一版的处置（撤回、缺陷、退役） | 账本 `version_states`（按时间回放，取消写一条相反的动作；`VersionService.state`） | 不写回条目，也不写判断；原件的替代原件写在退役处置的 `replaced_by` |
| 原件的替代原件 | 账本 `replacements`（最近一条），否则当前版退役处置的 `replaced_by`（`JudgmentService.replacement_info`） | `old_id` 可以是已删除的原件；人写入（设计稿 07 D-03） |
| 条目的依据是否失效（有效性 `lapsed`、标记 `basis_lapsed`） | 无独立状态：由退役、替换记录与依据关系实时算出（`PurgeService.lapse`，进程内按账本行数缓存） | 恢复或替换后自动复原（设计稿 07 D-02） |
| 删除的放行 | 账本库里的非账本表 `purge_gate` | 只在删除事务内有行，事务结束时为空；删除不留记录（设计稿 07 D-05） |

## 主要数据流

```
写判断    judgment.write → 整批校验依据与关系（词表：谓词、谁能写、宾语种类；拒绝框架）→ 写 judgment_versions 第 1 版 + relations
          已识别的巡检会话拒绝写判断；复核修改意见留在待决策，人明确采纳后才经同一服务追加
          → 写索引 → propagation（依据、关系目标、同对象的框架条目 → 输入已变化）→ 记过程日志
改写      judgment.write(revises)（AI 自己会话写的）/ entry.correct（人，任何条目）→ 写新版本，复制上一版的关系 → 同上传播
处置      entry.version_state（人）→ 写 version_states 一行（撤回 / 缺陷 / 退役及取消）；reactivate 写成复制那一版的新版本
退役原件  artifact.retire（人）→ 写 version_states 一行（retire / restore）→ 以它为输入的框架页标为输入已变化
          （原件不再出现在条目列表、默认检索、建页门槛和定时检查中；内容、抽取、旧引用都不变；
           依据全部来自它的条目有效性为依据失效、默认隐藏，部分来自它的带 basis_lapsed 标记，都是读时推出的）
替换原件  artifact.replace（人）→ 写 replacements 一行 → 引用旧原件的判断按段落指纹在替代原件里比对（对不上的进待复核）
          → 旧原件与这些判断为输入的框架页标为输入已变化（由人交给 agent 重新综合）
删除原件  artifact.delete_preview → artifact.delete（人，带 confirm）→ 传播 → 关外键、开 secure_delete → 一个事务：
          写 purge_gate → 删账本各表的行与条目对象 → 清空 purge_gate → 删索引、框架边、待决策、blob、缓存 → WAL 检查点
登记原件  artifact.register → 内容寻址或登记指纹 → 分段、合并成检索单元、建索引 → 机械连接实体 → version_of 给出时写成同一原件的新版本：比较片段哈希并传播
          （向量不等：工作台后台线程补建，检索结果报告"已建 m / n"）
          → PDF 且本机版面引擎开着自动运行（或抽取方式为 MinerU）：排进模型任务队列
版面引擎  任务队列 →（设置为自动启动时：MinerU 没在运行就启动）→ 放锁调用 MinerU（结果缓存，记档位）
          → 取锁：抽取方式为 MinerU 且原件没被引用 → 采用引擎分段，逐块与文字层核对定档（parsed / ocr）；
            否则公式块补 LaTeX、段落记行内公式（锚点、指纹不变）→ 写 content（来源 tool:mineru@版本）→ 重建索引
识别核对  人点"交给 AI 复核" → 任务队列 → 逐块裁切原件图像 → 调用大模型并发布进度与 CLI 标准输出 → 每块结束即写 reviews（方式 AI，"AI 已核对"）
检索      search → 词法 / 短语 / 向量三路在检索单元上 RRF → 可选重排 → 按条目折叠（当前版 + old_hits）→ 坐标与筛选 → 名次 = 相关度
          → 被替代、已退役的放后 → 补上命中单元、依据、一跳关系、提示；相关对象的有效约束单列
写框架页  page.write → 检查输入存在、建页门槛 → 新版本 + 输入清单 → 索引 → 用到的 AI 页面若已是两个以上页面的输入 → 开待复核
复核      review.submit（人）→ 写 reviews 一行（边：可能写回 supersedes/opposes 关系）→ 改复核状态 → 关闭待复核 → 传播
AI 复核   review.ai_submit（AI）→ 检查设置、对象、会话、依据（层、相关、已读、识别文字）→ 写 reviews 一行
          → confirm：AI 已复核、关闭待复核（请人复核开出的只附结论）；reject / unsure：待复核保留并排到前面
阅读会话  AI 第一次用 burrowl → reading.open（返回会话号；补写说明文件里的固定文字）→ 之后每次调用带 reading_session→ context.files 登记并确认
          → 工作中 context.update 改约定、补材料用途；search / artifact.read 记命中与读取
          → 压缩、恢复、MCP 重启（钩子 pre-compact 记边界）→ reading.resume（边界 + 交互规则 + 约定 + 材料索引 + 核对步骤；有钩子时 session-start 直接放回同样内容）→ context.check（附 AI 当前的理解，只给人看；没做时由钩子 post-compact 唤醒、stop 要求补做一次）
          → 工作台 reading.list / reading.get 读时折叠 → 首页卡片与 #/reading 会话页；人编辑、确认约定（context.edit / context.confirm）
          → AI 下次调用时结果带 notice → context.get(since_version) 拉取改动
agent     agent.start（人）→ 生成本次运行的 MCP 配置（身份、会话）→ 子进程 → 输出流 → 运行日志
巡检      到期（pool 定时）或人点“准备”→ 本机规则检查 + 覆盖图抽样 → 巡检包（不调用大模型）
          → 人点“开始巡检”（agent.start）或复制领取提示 → 巡检员 inspection.get / artifact_read / inspection.submit
          → 每条巡检发现是一项待决策（kind=finding），不另开请人复核或可能矛盾边
          → 人点“交给复核员”→ 复核员读原件后 review.ai_submit(dec_…) → 人采纳 / 驳回 / 忽略（处理过的下一期不再提出）
重启服务  server.restart（工作台）→ 用 current 下的无窗口解释器 pythonw 拉起新进程（不经 burrowl.cmd，--wait 等端口）→ 旧进程退出 → 页面检测到新启动时间后刷新
```

## 已知差距

- 身份靠入口和环境变量区分；本机进程可以伪造 `BURROWL_ACTOR_ID`，第一版不防范。会话号由 AI 自己填写，填成同一 AI 身份的别的会话时系统认不出（设计稿 18 §5）。
- 删除原件后，经已删除读取记录的引用不知道读的是哪份原件，之后指定替代原件也无法按段落指纹比对，这些引用仍显示为"已删除"（设计稿 07 D-03）。删除只清理数据目录内的数据，不管备份与导出。
- 依据失效每次按账本行数整体重算（`PurgeService.lapse`），条目很多时首次计算较慢。
- 术语连接只按名称包含关系找候选，没有用条件冲突和向量相似度。
- 检索效果只有小范围回归题（评测工作区 `Burrowl-eval` 的 regression-v1，12 题）；大评测（LongMemEval、MINT-Eval、GraphRAG-Bench、SciFact、合成中文）尚未运行，须由用户确认（设计稿 06 AC-07）。跨语言题在 4 题中只有 1 题落到正确段落（其余落到正确条目）。
- 重排默认关闭：本机的重排模型（mmarco-mMiniLMv2）在回归题上降低了段落命中，还要约 1 秒（设计稿 06 D-08 修订）。
- 向量是暴力检索（numpy 全量矩阵乘），约 10 万个检索单元以上需要换近似最近邻索引。
- 图片、扫描页、音视频没有内置的识别或转写：只能由 AI（`artifact.extract method=ai`）、外部 OCR 工具或人工提交文字；没有多模态索引，检索只按抽取出的文字（设计稿 01 D-11、D-18）。识别提交的文字没有位置，原样视图里只能整页标记（设计稿 02 §5）。
- PDF 按位置分段是规则方法：行间公式按数学字体识别，大公式偶尔仍拆成几块（显示上用原件裁切图，不影响阅读），行内公式只标出所在段落；公式的 LaTeX 要由 AI、OCR 工具或人补充（设计稿 03 D-17），没有补充时显示原件截图；复杂表格不识别为表格；Excel 抽取不含单元格格式、图表、图片，公式取文件里保存的计算结果（用 openpyxl 等不计算公式的程序生成的文件没有计算结果）；外部引擎 ONLYOFFICE 只做了只读显示，社区版不能在文档上画段落标注，也还没有在真实引擎上实测（设计稿 03 §8）；Word 原样视图按文字顺序对应版式块，对上的少于一半时退回近似版式（设计稿 02 D-04、D-08）。
- 导入时由服务端自动建实体页（草图 §12.2）未实现，交给 agent。
- 阅读会话（设计稿 18）只记读取记录、检索命中、写下的判断与 AI 维护的约定、文件清单、核对，不记 `entry_get`、`entry_expand` 等不留读取记录的调用。没有钩子时压缩是否发生只能靠 AI 按说明文件调用 `reading_resume`；人改了约定而 AI 一直不调用 burrowl 时它不会知道；除压缩后的核对外，对话中途不提醒，AI 忘了登记文件或记约定要靠人在工作台发现；没有 attach 就开始工作的零散进程会话不自动合并；压缩报告里的冲突是 AI 自评（设计稿 18 §5）。维护计划只做了定期巡检（设计稿 08），批量维护计划的其他形态仍待讨论（DESIGN §9）。
- 定期巡检：疑似冲突只按共享对象与字面规则（反义词、数值、否定）找候选，误报率未在评测工作区实测；检索命中记录每次 AI 检索一条事件，长期使用后过程日志会变大；不外发标记只在巡检会话里拦截读原件、看页面、段落列表和检索，平时的 AI 会话不受影响，复制领取提示交给的客户端要先调用 `inspection.get` 才被认作巡检会话（设计稿 08 §6）；经验未收录只看结构：判断提到某次操作的任一产出就算已收录，提到了却没写全的情况查不出，按会话分组时一个长会话只算一组（设计稿 08 §14）；真实 AI 客户端跑一期巡检（AC-07）未做。
- 关系图在服务端一次算出全部边再裁剪（2.2.1 起从内存图取，不再查 SQL），条目很多时仍需要改成按中心增量取；打开"人的处置"时被大量引用的已退役原件会把两跳内的条目都连进来，常常超过显示上限。
- 条目列表按依据来源、现状、说明筛选（`entries.list` 的 `source_class`、`status`、`quoted`）时，坐标逐条推出：先取全部候选、算完再分页，条目很多时较慢。坐标与关系概况没有缓存（设计稿 10 D-17，待重建测试数据后看检索耗时再定）。
- 本地模型：MinerU 只接了 4.x 的 V1 任务接口（按 4.1.7 实测）；内置抽取把一条公式切成几块时按位置分组，算法框、正文中被切出的公式片段对不上（Adam 论文 73 块里 7 块）；行内公式只在引擎的一段与内置抽取的一段位置和长度都相近时才记上；任务队列不跨进程，MCP 进程登记的 PDF 由 MCP 进程自己调用 MinerU（设计稿 05 §6）；自动启动的 MinerU 由两个进程共用，靠数据目录里的启动记录协调，启动它的进程退出后留下的服务要等下一个需要它的进程接管后才会空闲关闭。MinerU 分段时段落里的行内公式按段落的档计（只核对了文字片段）。
- 判断的复核状态每次从复核历史算出，没有缓存（设计稿 04 D-18 原定缓存到框架库）；检索结果多时会多查几次 `reviews`。AI 复核的"同一会话"判断对 2.0.0a14 以前写的框架页从过程日志里查，边没有记会话的不检查。

- 框架库的边、页面输入清单、页面主题仍存在框架库各自的表里，由 `services/relations.py` 统一呈现成关系（`derived_from`、`subject_of`、框架推断的谓词）；设计稿 10 D-07 原定改为关系表，框架可再生，第一版先统一读取口径。
- 多元关系（设计稿 10 D-11）只留了结构（`relations.args`），第一版不启用；自由谓词的归并（D-09）只能列出常用标签，归并、登记同义、升格的界面尚未开发。