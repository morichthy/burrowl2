---
name: burrowl-work
description: 在研究、实验或工业排查中需要留痕时使用：登记原件、记录操作与测量、读原件、写判断（结论、思路、约束）、写要点。简单问答、读源码或配置不要使用。
---

# 记录工作

先读同目录上一级的 RULES.md（公共规则）。

## 流程

0. **打开阅读会话**：长任务第一次用 burrowl 时 `reading_open`，登记上下文文件，之后每次调用都带 `reading_session=会话号`；前文只剩摘要时先 `reading_resume`，再重新读本 Skill（RULES 第 8 节的交互规则）。
1. **开工前**：用 `search` 查已有的原件、判断和约束。要动的对象先 `constraints_check`。
2. **选取有核对或复用价值的材料**：
   - 用 `artifact_register` 登记，`source_class` 按实情填写：
     - 在本项目内执行、测量或直接观察得到的是 `local`（本地实证）；
     - 文献、厂商资料、网页是 `external`，并填 `external_tier`；
     - 对话、讨论、AI 生成的是 `inferred`（推断）。
   - 大文件用 `storage="referenced"`，只登记路径和指纹。
   - 只记原文和可核对的元数据，不写总结。
   - PDF、PPT、Word 登记时自动抽取文字；不要再把抽取的文字另外登记成一份原件。
   - 图片、扫描页、视频默认不抽取。需要其中的内容时：`artifact_view(artifact_id, unit)` 看图像，照原样转写后用 `artifact_extract(method="ai", model=<你的模型>, content=[{unit, text}])` 提交。只转写看到的内容，不总结、不补充；视频写成 `[00:01:23] 文字` 一行一段。
   - Word / PPT 的公式在抽取时已从原件结构转成 LaTeX（`latex_source.method = omml`），不需要再识别。PDF 的行间公式（块类型 `formula`）抽出的字符只是字形序列。需要公式本身时：`artifact_view(artifact_id, anchor=<公式的段落锚点>)` 看公式的裁切图，识别后用 `artifact_extract(method="ai", model=<你的模型>, blocks=[{anchor, latex}])` 提交 LaTeX（不加 `$`，编号写 `\tag{n}`）。这只给公式块加 LaTeX，不改段落文字与锚点，已有引用不受影响。
3. **留存有价值的操作或测量**：用 `capture_log` 记下操作名、输入、输出和当下能确定的条件，`objects` 填设备编号等对象。用到的已登记文件（脚本、输入数据）写进 `inputs`；产出的文件登记时用 `produced_by=<这条日志>`，或在日志的 `outputs` 里写上。
4. **要引用原件内容**：先用 `artifact_read` 读那一段（`locator` 写段落 `p3-2`、整页 `p3` 或旧写法 `seg:N`），然后在 `cites` 里写返回的 `cite_as`。返回 `notice` 时说明这些段落来自识别，引用前对照原件。
5. **要把一条日志或一段原件作为事实使用**：用 `record_promote` 升级为事实记录，填写对象、方法和边界。方法要写全数据怎么产生、各组怎么设置、每个指标怎么定义，并用 `cites` 引用原件里定义它们的段落（先 `artifact_read` 读过）；返回 `METHOD_UNCITED` 时补上引用。日志输入里的原件和日志的产出由系统自动连上。条件缺失的写进 `gaps`，`gaps` 里不写目的或与别的来源的比较。
6. **形成值得长期留存的判断**：按公共规则取舍，再用 `judgment_write`。**结论一出来就写**：对话里得出、没写成判断的结论，系统和巡检都看不到，下次会话就找不回来。写完后如果它属于某个已有的综合页，提醒人或按 burrowl-consolidate 并进去；巡检的"判断未进综合页"只是兜底。
   - 写法按 RULES 第 3 节：**有价值、原子化即可复现、不带框架性措辞**；术语和专有量在正文里展开并引用定义它的原文段落；正文里的引用写成 `[^1]`。
   - `kind` 只有三种：
     - `conclusion` 结论：关于对象的陈述，引用依据，写清对象和条件；
     - `thought` 思路，必须给 `subkind`：`question` 要回答的问题（问法中的预设不当作事实）、`attempt` 做过的尝试、`stopped` 这条路线为什么停下（必须写 `reopen_condition`）、`hypothesis` 还没有证据的猜测、`association` 相似或可借鉴（至少连两个条目，`why` 写明哪一点相似）、`aim` 执行的目的；
     - `constraint` 约束，必须给 `subkind`：`action` 规定、决定、指令；`usage` 冲突说明、原文缺口、适用范围的限制（必须用 `targets` 指向被限制的条目或原件段落）。
   - 写之前按 RULES 第 1 节的对照表判断该写什么：判断层只收稀缺内容。用脚本、工具验证了某件事时，执行记过程日志，验证出的东西写结论，方法写在结论的做法里，不单独写方法条目。
   - 结论的依据不能是思路；回答某个提问时，用 `relations: [{rel: "answers", target: <提问的 ID>}]`；结论建立在一条假设上时，用 `{rel: "assumes", target: <假设的 ID>}`；实验结果检验了假设时，用 `supports` 或 `opposes` 指向它。
   - 依据写在 `cites`（原 `depends_on`"依赖"也写在这里）。与已有条目的其他关系写在 `relations` 里，先从核心谓词选：`supports` 佐证、`opposes` 反驳、`answers` 回答、`targets` 针对、`coexists_under` 条件并存（必须写 `condition`）、`assumes` 前提。都不合适时用 `{rel: "relates", label: "导致", target: …}` 写自由标签；它不算依据，只帮人和 AI 顺着找。
   - **正文和条件里能抽出的关系都要建立**：用到的原件段落、事实记录、过程日志、别的判断写成 `cites`；涉及的设备、对象填 `objects`；条件来自某份材料时也引用那一段。
   - **关系可以说明**：`cites` 的每项写成 `{ref, role, why, marker}`，`relations` 的每项也可以带 `why`（这一条对应判断里的哪一点）和 `role`（作用，如定义、方法、数据、条件、直接依据、背景），都是写法提示。
   - **正文里引用用 `[^1]`**：在要引用的句子后面写 `[^1]`，对应的 `cites` 项写 `{ref: "art_…#p3-2", marker: "1"}`；每个 `[^n]` 必须有 marker 相同的关系，带 marker 的关系也必须出现在正文里，对不上会被拒绝（`INVALID_ARGUMENT`，改正后再写）。被引的条目会在它的"被引"里自动看到这条，不改变它的版本。
   - **适用范围还不清楚但有价值**：`conditions` 里分别写哪些条件清楚、哪些不清楚，并设 `scope_unclear=true`；范围清楚的不要设。
7. **改写自己的判断**：用 `revises` 指向旧判断，并在 `revise_reason` 中说明原因，写成它的新版本（`jdg_…@2`）；没给的字段与关系（连同它们的 `why`、`role`、`marker`）沿用上一版；给了 `cites` 就整体替换依据。只能改写自己会话写的判断，别人的判断写 `opposes`。

## 消化外部材料

外部材料（`source_class="external"`：文献、厂商资料、网页）登记后要**消化**：把材料里**会有人回来找**的东西写成**要点**（框架层，轻判断，见 RULES §1）。要点用于复用、导航和联想，不能作为依据，所以**不要把文献论断写成判断**。工作台和首页会列出还没消化的（`digest_list`）。

1. 用 `artifact_read` 读原件（长文先看目录和结论部分，再读要引用的段落），记下读过的范围。
2. 挑出值得留的：这份材料自己的结论、可复用的做法、适用范围与局限。背景、铺垫、转述别人的内容不写。一篇论文通常 3–7 条，不是每个实验、每节一条。
3. 每条先 `search` 有没有已有的要点说同一件事：
   - 有 → 把这份材料的段落并进那一条：`point_write(revises=<那条>, add_cites=[…], reason="并入另一处来源")`；
   - 没有 → `point_write` 写新的一条（`subkind="digest"`）：`title` 写出对象和论断；`text` 一两句，单独读得懂（不写「该方法」「本文」），忠实转述、不加评价；`external_author` 写原作者；`conditions` 写原文给出的条件（没说明的写"原文未说明：…"，并写读过的范围）；`cites` 写段落，正文里的 `[^n]` 对应 `marker`；
   - 和已有要点相关、一致、矛盾或是它的具体化 → 用 `links` 连上（`related`、`may_support`、`may_contradict`、`refines`）。
4. 看返回的 `warnings`：`SIMILAR_POINT` 说明可能写重了——同一件事就并进去，再把这条 `point_archive(merged_into=…)`；其余写法提示（`CONTEXT_DEPENDENT`、`DEFINITION_UNCITED`、`CONDITIONS_UNSTATED`）按需改写。
5. 这份材料和已有的要点、判断合起来能归纳出可复用的经验时，写一条**经验**（`subkind="lesson"`），引用各处来源（要点、判断或原件段落），`links` 连到相关的要点。
6. **写判断只在这几种时候**（直接引用原件段落，不引用要点）：
   - 和本地实证或别的材料**一致**、且要拿来作依据 → 结论，引用双方段落，并用 `supports` 连到已有的结论；
   - **冲突** → 约束（`subkind="usage"`），写清双方各说了什么、条件差在哪、本地经验倾向哪边，`targets` 指向双方；
   - **原文缺口、对我们的条件是否适用** → 约束（`subkind="usage"`），`targets` 指向那一段，写明读过的范围。
   写之前先 `search` 去重。
7. 有两份以上材料涉及同一主题时，按 burrowl-consolidate 用要点整理综合页（要点作为综合页的输入）；只有一份材料时不建综合页，要点本身就是它的导航。
8. 最后 `digest_submit(artifact_id, points=[这次写的、并进去的要点], claims=[另写的判断，通常为空])`。没有可收的发现（例如综述）时在 `note` 写明原因。

## 结束时

只把有长期价值的内容写成独立条目。未决问题或停下的路线，确实能帮助后续工作时才作为思路，并说明继续或重开的条件。例行对话和流水留在运行记录。
