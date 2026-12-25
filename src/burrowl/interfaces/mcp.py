"""MCP 服务（stdio）：把 effect 为 read / write 的操作暴露为工具；user 与 admin 操作不出现在工具列表中。

工具名把点换成下划线（judgment.write → judgment_write）。调用者身份一律是 AI。
连接哪个数据目录（D-18）：登记时带 --data 就固定连它；不带时每次调用都取登记表里当前的默认数据目录，
在工作台改了默认，下一次调用就跟着变，不用重启客户端。

错误一律作为"成功交付的结果"返回（MCP 的 isError 为 false）：{"ok": false, "error": {code, message, details, errors?}}。
原因：有的 agent 客户端遇到 isError 只告诉模型"工具出错"，不把错误正文放进上下文，模型看不到错误码和提示，
无法自我纠正。成功时返回操作原结果，不加外壳；业务结果自带的 ok 字段（如连接测试）不带 error，不会混淆。
参数不合要求也由 registry.call 校验并返回同样的结构（带路径与中文说明），不走 SDK 自带的英文校验。
"""
import base64
import inspect
import json
from typing import Annotated, Any

import anyio
from anyio import to_thread
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.utilities.func_metadata import FuncMetadata
from mcp.server.mcpserver.utilities.types import Image
from pydantic import Field

from ..core.errors import BurrowlError
from ..services import reading_rules
from ..services.workspace import Workspace
from . import runtime
from .pool import WorkspacePool
from .registry import Ctx, OpSpec, call, load
from .runtime import OWN_SESSION, SESSION_ARG, SESSION_FREE, SESSION_TARGET, actor_for, session_for

INSTRUCTIONS = """burrowl 是 AI 原生的研发记录与记忆工作区，内容分三列：
原件（原文如实，可作依据）、判断（当时谁依据什么认为了什么，可作依据）、框架（实体页、综合页、关系图，可再生，永远不能作依据）。
- 日常工程、科研及其他重要或经常性工作，只收录有核对、决策或复用价值的材料、实际过程和判断。
  例行操作和临时对话留在运行记录。
- 阅读会话（一个 agent 任务会话对应一个）的交互规则，全程有效：
@@SHORT@@
  reading_open / reading_resume 会返回完整的交互规则、约定、材料索引。不带会话号返回 SESSION_REQUIRED（没有执行）；
  子 agent 做同一任务时用同一个号。结果里出现 notice 说明用户改了约定，用 context_get 拉取。
  @@POINTER@@
  这些都是过程内容，不能作为依据；人在工作台的"阅读会话"里看、确认和维护。
- 巡检会话不能写判断。巡检员交发现，复核员可附依据提出修改意见，由人确认写入。
- 对设备或对象动手前先调用 constraints_check；值得留存的操作与测量用 capture_log 记录，条件只记当下能确定的；
  用到的文件写 inputs，产出的文件登记时用 produced_by 指向这条日志。
- 写判断时给 title（一句话标题，40 字内，不要照抄正文）：工作台各处用它做名字。
- 读原件用 artifact_read，它会留下读取记录；判断用 judgment_write，cites 优先填原件段落（artifact_read 返回的 cite_as，
  如 art_…#p3-2），也可以填原件、事实记录或判断的 ID。未读先引会得到 UNREAD_CITATION 提示；
  引用已由人退役的原件（含经读取记录、事实记录间接引用）会得到 RETIRED_CITATION 提示，请改引替代它的原件；
  引用依据已变化、尚未复核的判断会得到 RECHECK_CITATION 提示，请回到原件核对。
  引用人未确认的 OCR / AI 识别段落会得到 LOW_FIDELITY_CITATION 提示，写入成功，说明里标"依据含未确认的识别"；
  关键公式请对照原图二次检查。
- 判断的其他关系写在 relations：先从核心谓词选（supports 佐证、opposes 反驳、answers 回答、targets 针对、
  coexists_under 条件并存）；都不合适时用 relates 并写 label（如「导致」），系统不赋予它含义、不算依据。
- 判断的写法见 Skill 的 RULES：有价值、原子化即可复现（只凭这一条就能知道做了什么、得到什么结论）、不带框架性措辞；
  术语和指标在正文里展开并引用定义它的原文段落；正文和条件里能抽出的依据、佐证、反驳都建立成关系。
  正文里引用写 [^1]，对应 cites 项 {ref, marker: "1"}（可再加 why 说明这一条对应判断里的哪一点、role 作用）：每个 [^n]
  必须有 marker 相同的关系，带 marker 的关系也必须出现在正文里，对不上会被拒绝。被引条目会自动在它的"被引"里看到
  这条关系，不改变它的版本。适用范围还不清楚但有价值时，conditions 写明哪些清楚、哪些不清楚，并设 scope_unclear=true。
- PDF、PPTX、DOCX、Excel 登记时自动抽取文字；图片、扫描页、视频默认不抽取：用 artifact_view 看图，识别后用
  artifact_extract（method=ai，写明 model）提交。OCR / AI 识别的段落未经人确认，引用前对照原件复核。
- PDF 的行间公式是 formula 块，抽出的字符不是公式结构：用 artifact_view（anchor=段落锚点）看公式裁切图，
  识别后用 artifact_extract 的 blocks=[{anchor, latex}] 补充 LaTeX（不改段落文字与锚点）。
- 判断类型只有三种：conclusion 结论、thought 思路（提问、尝试、停下的路线；不能作为结论的依据）、constraint 约束。
- 外部材料（文献、厂商资料、网页，source_class=external）登记后要消化：按 Skill burrowl-work 的「消化外部材料」，
  把会有人回来找的论断写成要点（point_write，框架层的轻判断，为复用与导航而写，不能作为依据）：先 search，
  说的是同一件事就并进已有要点（revises + add_cites），不同的用 links 连上；一篇通常 3–7 条，单独读得懂、
  出处可回溯即可。几处来源能归纳出经验时写 subkind=lesson 的要点。每份写完调用 digest_submit；
  digest_list 列出待消化的材料。
- 坐标按"地位 → 类型 → 现状 → 说明"读（status_note 同序）：地位是综合程度 × 依据来源（本地实证 / 外部报告 / 推断），
  只由条目自己的依据决定；现状是有效性、复核与标记（被佐证、被反驳、依据有变化……）；说明是作者、原作者与提示。
  依据只有外部报告或推断（含"转述 · 原作者"）而结论要用于动手、决策或作新结论的依据时，先用 artifact_read 回原文
  核对条件；文献条件常不全。要只看本地实证时 search 用 source=local。
- 坐标由系统读取时推出，你不能声明。你写的判断可以用 revises 改写成新版本（只限自己会话写的）；别人的判断你不能
  更正或撤回，有值得留存的异议时写 opposes 关系的新判断。
- 工具失败时返回 {"ok": false, "error": {"code", "message", "details", "errors"}}（不是协议级错误）：
  ok=false 表示这次操作没有执行或没有保存，不能当成成功；按 error.code 与 message 处理，errors 里是参数的路径与说明。
  成功时直接返回操作结果。
- 当前连接的数据目录见 system_status 的 data / data_name。
- 检索用 search；结果带坐标与全部关系 links（出边 out、入边 in），被替代的排在最后，已撤回、已退役的默认不返回
  （include_retired=true 时排在最后）。命中旧版文字时结果带 old_hits，需要时用 entry_get 读那一版（jdg_…@2）。
  探索新路线时用 mode=explore，默认不返回框架页和思路。
- 框架页用 page_write 写，并给出 inputs；输入变化后页面会标为 inputs_changed，需要重新综合。
- 定期巡检：收到“用 inspection_get 领取巡检包 insp_…”时，按 Skill burrowl-inspect 逐个任务读原件、
  用 inspection_submit 提交；
  复核员对巡检发现用 review_ai_submit（item_id 写发现的待决策编号 dec_…），确认前必须自己读过发现引用的段落。
  巡检发现不能作为依据。
- 配置了本地版面引擎（MinerU）时，PDF 的公式块会带 LaTeX（来源 tool:mineru@版本，OCR 档、未经人确认）；
  需要时可以用 artifact_layout_engine 让它处理一份 PDF，用 artifact_recognize_formula（engine=model）识别单个公式。
- AI 复核用 review_ai_submit：只对照原件层、判断层（本会话读过的原件段落、事实记录、判断，不能是框架页或边），
  不复核本会话自己写的条目，拿不准就交 unsure。结果记为"AI 已复核"，不等于人已复核；需要人看的用 review_request。
"""


INSTRUCTIONS = INSTRUCTIONS.replace("@@SHORT@@", "\n".join(f"  {n}) {r}" for n, r in enumerate(reading_rules.SHORT, 1))
                                    ).replace("@@POINTER@@", reading_rules.POINTER)
NOTICE_SKIP = ("reading.open", "reading.resume", "context.get")
SESSION_DESC = "你的阅读会话号（reading_open / reading_resume 返回的 ses_…）"


def session_param(name: str) -> inspect.Parameter | None:
    """MCP 层给工具统一加的参数；在 schema 里就标成必填，AI 不会漏。会话号由环境变量固定的进程不必填。"""
    if name in OWN_SESSION:
        return None
    optional = name in SESSION_FREE or name in SESSION_TARGET or runtime.session_fixed()
    return inspect.Parameter(SESSION_ARG, inspect.Parameter.KEYWORD_ONLY,
                             default=None if optional else inspect.Parameter.empty,
                             annotation=Annotated[str | None if optional else str, Field(description=SESSION_DESC)])


def visible_ops() -> list[OpSpec]:
    return [s for s in load().values() if s.effect in ("read", "write")]


def error_result(exc: BaseException) -> dict:
    """失败结果（isError 为 false 的正常返回）：错误码、说明、细节与逐项参数错误，长度有界、不含堆栈。"""
    if not isinstance(exc, BurrowlError):
        exc = BurrowlError("INTERNAL_ERROR", f"{type(exc).__name__}: {exc}")
    problem = exc.problem()
    details = {k: (v if isinstance(v, (int, float, bool)) or v is None else str(v)[:500])
               for k, v in problem["details"].items() if k != "errors"}
    error = {"code": problem["code"], "message": problem["message"][:800], "details": details}
    issues = problem["details"].get("errors") or []
    if issues:
        error["errors"] = [{k: str(v)[:260] for k, v in issue.items()} for issue in issues[:10]]
        if len(issues) > 10:
            error["errors_truncated"] = len(issues) - 10
    return {"ok": False, "error": error}


class _PassThrough(FuncMetadata):
    """不用 SDK 的参数校验（它的报错是 pydantic 英文原文且作为协议错误返回），原样交给 registry.call，
    那里一次列全所有错误并给出路径；字符串形式的列表/对象仍先解析回来。"""

    def validate_arguments(self, arguments_to_validate: dict[str, Any]) -> dict[str, Any]:
        return dict(self.pre_parse_json(arguments_to_validate))


CONTEXT_ARG = "_mcp_context"  # SDK 把请求上下文放进这个参数；不在 schema 里，AI 看不到


def _client_name(context: Any) -> str | None:
    """MCP 客户端在握手时报的名字（任何客户端都有）；拿不到时为 None。"""
    try:
        return context.session.client_params.client_info.name or None
    except (AttributeError, ValueError):  # 没报名字，或不在请求里（SDK 抛 ValueError）
        return None


def _tool(pool: WorkspacePool, spec: OpSpec):
    params = list(inspect.signature(spec.fn).parameters.values())[1:]
    if extra := session_param(spec.name):
        params.append(extra)

    def invoke(kwargs: dict, client: str | None) -> Any:
        ws, kwargs = pool.resolve(), dict(kwargs)
        value = kwargs.pop(SESSION_ARG, None) if spec.name not in OWN_SESSION else None
        sid = session_for(ws, "mcp", spec.name, value, kwargs.get("session_id"))
        ctx = Ctx(ws=ws, actor=actor_for("mcp", session_id=sid), channel="mcp", client=client)
        result = call(ctx, spec.name, kwargs)
        if isinstance(result, dict) and spec.name not in NOTICE_SKIP:
            # 设计稿 18 D-21：人改了约定、AI 还没拉取时带一行提示（事件触发，不是每次都带）
            with ctx.ws.lock:
                notice = ctx.ws.reading.notice(ctx.actor)
                # 接回后没核对就做别的：提醒一次（D-68），没有钩子的客户端也有
                due = not spec.name.startswith(("reading.", "context.")) and ctx.ws.reading.check_due(sid, "call")
            if notice:
                result["notice"] = notice
            if due:
                result["check_due"] = reading_rules.CHECK_NOW.format(sid=ctx.ws.reading.resolve(sid))
        return result

    async def tool(**kwargs: Any) -> Any:
        client = _client_name(kwargs.pop(CONTEXT_ARG, None))
        try:
            result = await to_thread.run_sync(lambda: invoke(kwargs, client))
        except Exception as exc:  # noqa: BLE001 - 任何失败都以 ok=false 的结果交给模型，见模块说明
            return json.dumps(error_result(exc), ensure_ascii=False)
        image = result.pop("_image", None) if isinstance(result, dict) else None
        if image:  # artifact_view：把图像作为图片内容交给模型，而不是一长串 base64 文本
            return [json.dumps(result, ensure_ascii=False),
                    Image(data=base64.b64decode(image["base64"]), format=image["mime"].split("/")[1])]
        return json.dumps(result, ensure_ascii=False)

    tool.__signature__ = inspect.Signature(params, return_annotation=str)
    tool.__annotations__ = {p.name: p.annotation for p in params} | {"return": str}
    tool.__name__ = spec.tool_name
    tool.__doc__ = describe(spec)
    return tool


def describe(spec: OpSpec) -> str:
    """工具说明；几个关键工具加一句"先接回"：多数客户端一直把工具说明提供给 AI，压缩后也在（设计稿 18 D-60）。"""
    return spec.summary + (" " + reading_rules.TOOL_NOTE if spec.name in reading_rules.NOTED_TOOLS else "")


def build_server(target: Workspace | WorkspacePool) -> MCPServer:
    pool = WorkspacePool.of(target)
    server = MCPServer(name="burrowl", instructions=INSTRUCTIONS)
    for spec in visible_ops():
        server.add_tool(_tool(pool, spec), name=spec.tool_name, description=describe(spec), structured_output=False)
        registered = server._tool_manager.get_tool(spec.tool_name)  # noqa: SLF001 - SDK 没有替换校验的公开入口
        registered.context_kwarg = CONTEXT_ARG
        meta = registered.fn_metadata
        registered.fn_metadata = _PassThrough(arg_model=meta.arg_model, output_schema=meta.output_schema,
                                              output_model=meta.output_model, wrap_output=meta.wrap_output)
    return server


def run_stdio(target: Workspace | WorkspacePool) -> None:
    anyio.run(build_server(target).run_stdio_async)
