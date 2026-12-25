# 按影响选择验证

本页规定测试强度，不规定开发流程。根据改动的重要性、范围和失败后果选择检查，并把选择理由写进本次摘要。

## 测试在哪里

| 层 | 位置 | 内容 | 命令 |
|---|---|---|---|
| 存储 | `tests/test_store.py` | 只追加触发器、迁移幂等、格式版本 | `uv run pytest tests/test_store.py` |
| 服务 | `tests/test_artifacts.py`、`test_extraction.py`、`test_retirement.py`、`test_purge.py`、`test_undo.py`、`test_review.py`、`test_models.py`（假的 MinerU 服务）、`test_judgments.py`、`test_framework.py`、`test_retrieval.py`、`test_search_units.py`、`test_vectors.py`、`test_associate.py`、`test_overview.py`、`test_checks.py`、`test_inspection.py`（定期巡检，假的 agent 命令）、`test_page_lint.py`（页面体检与判断未进综合页）、`test_import_v1.py` | 在临时数据目录上测行为与拒绝边界；PDF 分段用测试里现做的定位 PDF | `uv run pytest` |
| 接口与安装 | `tests/test_interfaces.py`、`test_install.py` | 三个入口一致、身份规则、MCP 可见性、agent 运行器、导出导入、Skill 升级、旧版参数兼容 | 同上 |
| 文档一致性 | `tests/test_docs.py` | 链接、影响表覆盖、Skill 工具名、参数参考是否过期 | 同上 |
| 前端 | `frontend/src/**/*.test.ts(x)` | 坐标（地位 → 类型 → 现状 → 说明）、引用链接、筛选条、路由；网址里的筛选、快速跳转、快捷键与列表光标、主题、记一笔（`shell/shell.test.tsx`）；阅读器隔离与 README（`reader/isolation.test.ts`）、标注与选阅读器（`reader/marks.test.ts`） | `npm --prefix frontend test` |
| 静态检查 | — | 代码风格、分层依赖、前端类型 | `uv run ruff check src tests tools packaging`、`uv run lint-imports`、`npm --prefix frontend run build` |
| 打包 | `packaging/build.py`、`tests/test_packaging.py` | 离线包构建与包内自检；模型包清单只含声明文件、缺文件报错、更新包不含模型、安装按文件核对模型（Windows） | `uv run python packaging/build.py [--models <目录> --models-pack]`；试装加 `--install --root <临时目录>` |

## 按改动选择

| 改动 | 至少要做 |
|---|---|
| 纯文档 | `uv run pytest tests/test_docs.py` |
| 局部、低风险 | 受影响模块的测试 + ruff |
| 跨模块、改了取值、状态或操作 | 全部 pytest + lint-imports + 前端构建与测试；改了操作还要重新生成参数参考 |
| 改了存储（表、列、迁移） | 全部 pytest；用一份旧数据目录（或导出目录）实测能打开、能导入 |
| 改了安装、启动器、服务控制 | 打包 + 试装到临时根目录 + `start / restart / stop / status` + 用旧版登记参数拉起 MCP |
| 改了 Skill 或 agent 调用方式 | 软件检查之外，用真实 agent 跑一次对应场景，结果单独报告 |
| 改了本地模型的适配器或调用边界 | `tests/test_models.py`；用真实的 `mineru-api`（临时目录里安装）跑一份 trial 里的 PDF，报告对上的公式块数与段落锚点是否不变；真实结果单独报告 |
| 改了阅读模式或某个阅读器 | 前端构建与测试；在浏览器里用 trial 数据副本打开每种受影响格式的阅读模式（原样、对照、文字），看段落框位置、锚点跳转、侧栏；浏览器全屏和下载管理器拦截只能在用户常用浏览器里看（H-16） |
| 发布 | 以上全部，加上浏览器里逐页检查（含手机宽度）；离线包还要：解压程序包到临时根目录安装，再用已发布的模型包（`setup.cmd -ModelsOnly`）装到同一根目录，在禁止非本机连接的进程里建向量、检索、重排；再装一次程序更新包，确认模型文件未被重写；在装好的程序上照 `agent-setup --guide` 走一遍（MCP 配置能启动、Skill、说明文件、钩子命令），发布说明按 `packaging/RELEASE_TEMPLATE.md` 写 |

## 不能省略的检查

改到相关代码时，下列行为必须有测试覆盖，而且测试仍然通过：

- **只追加**：账本各表执行 UPDATE / DELETE 必须失败（注意：空表上的 DELETE 不会触发触发器，测试前每张表都要有行）。
- **框架不能作为依据**：`cites` 和正文 `[[ID]]` 都要拒绝。
- **可信度由系统推出**：混合来源列出全部来源；只有全部依据为本地实证才算 `all_local`；规定不参与真假排序；AI 不能勾选本地实证。
- **判断类型**：只接受结论、思路、约束，思路与约束必须带标签；系统记录只能由人工操作生成；思路不能作为结论的依据；只有推断来源的结论不能被引用；探索模式默认不返回思路和要点；要点不能作为依据（`tests/test_points.py`）；要点与判断的写法提示相同、抽取变化传到要点、使用前须知随联想与展开返回、跨来源可能矛盾（`tests/test_claims.py`）；要点的跨来源、标签、关联、合并与归档、活跃度、检索上限、巡检的闲置与重复（`tests/test_points_light.py`）。
- **迁移**：改取值的迁移要有"旧库升级后取值正确、触发器仍在"的测试（参考 `test_migration_0002_renames_source_classes`）。
- **身份**：MCP 入口是 AI；AI 不能更正、撤回、退役原件、复核、决定术语；user / admin 操作不在 MCP 工具列表中。
- **退役**：已退役的原件不进条目列表、默认检索、建页门槛；仍可读可引用，引用不改变可信度；撤回退役记录即恢复。
- **替换与删除**（`tests/test_purge.py`）：依据全部来自退役原件的条目隐藏（含经读取记录、事实记录、依赖关系）、部分的标注、恢复后复原；替换按段落指纹比对；只能删已退役的原件、只有人能删、confirm 不对被拒；删除后相关的行、系统流水、索引、blob 都不在，`purge_gate` 为空，别处在用的 blob 保留，多依赖条目保留；没有放行的删除仍被触发器拒绝。
- **撤销与恢复**（`tests/test_undo.py`）：只删那一刻之后的写入、之前的保留；只有人能做、confirm 不对被拒；撤销后检索不返回被删条目、照常写入与推坐标；框架页回到那时最后一版并标输入已变化；恢复放回全部内容、只能一次、同一版本重写过时拒绝。改了账本表或框架表时必须重跑。
- **抽取器升级**：升 `EXTRACTOR_VERSION` 的改动要有"补抽按新版重建、引用已变段落的判断进入待复核、未变的不受影响"的测试（`test_backfill_rebuilds_outdated_extraction`）；PDF 分段规则的改动要用真实 PDF 目测段落框（测试里的定位 PDF 只覆盖规则本身）。
- **传播**：新判断、更正、撤回、新版本都会让下游标为"输入已变化"；有传递上限；只降不升。
- **检索**：默认名次按相关度，`order=status` 时逐级比较；约束在最前；被替代、已退役的排在最后；旧版本的索引行不返回；过程日志不进默认检索；没有模型时检索照常可用并写明；探索模式不出现框架页、框架关系和解读（检索、联想、展开）；重建索引后已有判断的 `cited_segments` 全部对上。检索参数（`retrieval` 组）改了以后结果跟着变、超出范围被拒绝、另一个进程不重启就读到新值；改检索单元长度后在后台重建索引（期间检索照常、重建中再改设置会再来一遍）、段落编号与引用不变（`test_retrieval_params.py`）。
- **检索效果**：改检索策略时跑评测工作区 `D:/共享桌面/A_work/Burrowl-eval` 的回归题（`tools/run_regression.py`），结果写进报告；大评测（换模型、改排序规则、改检索单元）**先由用户确认**再运行。测试默认看不到本机模型目录（`tests/conftest.py`），用真实模型的测试要设 `BURROWL_TEST_MODELS=<模型目录>`。
- **导入**：旧目录在导入前后的指纹一致；只能导入到空工作区。
- **MCP 失败返回**（`tests/test_interfaces.py`）：业务错误、缺参数、参数类型错都是 isError=false 的 `ok:false` 结果，带错误码与逐项路径；成功结果不含 `error`。
- **阅读会话归属**（`tests/test_context.py`、`test_interfaces.py`）：一个 MCP 进程里几个任务交替、并行调用互不混入；没指明会话时拒绝且什么都不写；AI 没看到的改动不能被它盖掉；先后不依赖时间戳。
- **不绑定某一家 agent**（`tests/test_context.py`）：没有钩子、不认得的 MCP 客户端只凭工具返回的提示能走通；只写调用者自己的说明文件。测试不能只用 Claude Code、Codex 的名字。
- **压缩后的核对**（`tests/test_context.py`、`tests/test_docs.py`）：同一次压缩最多要求一次，没绑定阅读会话的对话不输出。改钩子的输出、退出码或接入示例时，要在真实客户端程序里跑一次（可以用本机假模型服务），不能只在终端里跑命令。
- **阅读会话的内容边界**（`tests/test_context.py`、`test_docs.py`）：完整内容只在打开、接回、压缩后给，且有长度上限；AI 当前的理解经任何 MCP 工具都读不回来；AI 不能替人确认；项目说明文件不自动写、不自动刷新；交互规则与 RULES 第 8 节逐字相同。
- **安装**：试装不能改用户 PATH、`BURROWL_ROOT` 和开始菜单快捷方式（2026-11-05 事故，见 DEVELOPMENT_HISTORY H-07）。
- **模型分离**（`tests/test_packaging.py`）：更新包不含任何模型；完整包含 `models-pack.json` 声明的全部文件；安装时已相同的文件不重写、不同的被修复、包外的模型目录不动。

## 写测试的原则

- 从用户可观察的行为、状态转换、拒绝与失败、兼容边界出发，不只匹配实现文本。
- 真实发生过的故障要固化成测试。
- 不为了通过而放宽断言；预期行为变了，在测试里写明理由。
- 软件测试、真实 AI 场景、人工验收、科学结论分开报告。
