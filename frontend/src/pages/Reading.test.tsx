import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { call } from "../api";
import { keepPrompt, openPrompt, Reading, ReadingCard } from "./Reading";

vi.mock("../api", () => ({ call: vi.fn() }));

beforeEach(() => { vi.mocked(call).mockReset(); localStorage.clear(); });

const status = { files_confirmed: true, files_confirmed_at: "t", drift: 0, checked: true, last_boundary: null, pending: 1 };
const session = {
  session_id: "ses_A", actor: "ai:claude", title: "核对泵压", purpose: "正在写报告", searches: 2, artifacts_read: 1, items: 3, findings: 1, files: 2,
  boundaries: 1, last_at: "2026-11-13T01:00:00.000Z", status,
};

function detail(extra: any = {}) {
  return {
    session_id: "ses_A", actor: "ai:claude", started_at: "2026-11-13T00:00:00.000Z", last_at: "2026-11-13T01:00:00.000Z",
    title: "核对泵压", purpose: "正在写报告", forked_from: null, agent: null, attaches: [], status,
    working_set: {
      version: 4, purpose: "正在写报告", tokens: 40, budget: 2000,
      items: [
        { key: "C-1", kind: "constraint", text: "不要停泵", said: "别停泵", refs: [], source: "said", version: 2, at: "t" },
        { key: "L-1", kind: "lesson", text: "压力表要等 5 分钟稳定", refs: [], source: "ai", version: 4, at: "t", kept: false },
      ],
    },
    pending: [{ type: "conflict", check: "evt_c", index: 0, key: "C-1", text: "摘要里说可以停泵", at: "t" }],
    files: [{ path: "D:/w/PLAN.md", kind: "plan", note: null, active: true, snapshots: [{ sha256: "abc", at: "2026-11-13T00:00:00.000Z" }], drift: "changed" }],
    reports: [{ id: "evt_b", at: "2026-11-13T00:30:00.000Z", kind: "resume", reason: "compact", version: 3, checks: [] }],
    history: [{ version: 4, at: "t", source: "human", changed: ["C-1"], removed: [] }], legacy_handoff: null,
    materials: [
      { id: "art_r", title: "巡检记录", tier: "agreement", supports: ["C-1"], cited: ["p1"], read: ["p1"], stale: ["p1"], times: 1, last_read_at: "t", uses: [{ ref: "art_r#p1", use: "出口压力" }] },
      { id: "art_s", title: "手册", tier: "read", supports: [], cited: [], read: [], stale: [], times: 0, last_read_at: null },
    ],
    understandings: [], returned: [{ id: "art_x", at: "t", read: false }],
    searches: [], written: [],
    ...extra,
  };
}

it("首页卡片列出会话的目的、约定、用量与待处理，并链到详情", async () => {
  vi.mocked(call).mockResolvedValue([session]);
  render(<ReadingCard />);
  const link = (await screen.findByText("核对泵压")).closest("a");
  expect(link?.getAttribute("href")).toBe("#/reading/ses_A");
  expect(screen.getByText(/约定 3 项 · 读原件 1 · 检索 2/)).toBeTruthy();
  expect(screen.getByText("待处理 1")).toBeTruthy();
});

it("会话页：第一层状态灯、待处理一行一条，约定按类型分组并标出来源，材料由系统列出", async () => {
  vi.mocked(call).mockResolvedValue(detail());
  render(<Reading sessionId="ses_A" />);
  expect(await screen.findByText("文件清单已确认")).toBeTruthy();
  expect(screen.getByText("压缩后已核对")).toBeTruthy();
  expect(screen.getByText("待你处理（1）")).toBeTruthy();
  expect(screen.getByText("摘要里说可以停泵")).toBeTruthy();
  expect(screen.getByText("约束（1）")).toBeTruthy();
  expect(screen.getByText("经验教训（1）")).toBeTruthy();
  expect(screen.getByText("你说的")).toBeTruthy();
  expect(screen.getByText(/原话："别停泵"/)).toBeTruthy();
  expect(screen.getByText("支撑约定的（1）")).toBeTruthy();
  expect(screen.getByText("用来说明：出口压力")).toBeTruthy();
  expect(screen.getByText("没有读取记录")).toBeTruthy();
  expect(screen.getByText(/还没有说明它现在怎么理解/)).toBeTruthy();
  expect(screen.getByText(/压缩报告（1）/)).toBeTruthy();
  expect(screen.getByText("AI 未核对")).toBeTruthy();
  expect(screen.getByText("边界前读过")).toBeTruthy();
  expect(screen.getByText("参考过")).toBeTruthy();
});

it("会话页显示对应的 agent 会话、共用 MCP 进程的会话；接回提示要求带会话号", async () => {
  const shared = [{ session_id: "ses_B", title: "核对入口阀", may_mix: true }];
  vi.mocked(call).mockResolvedValue(detail({
    agent_chats: [{ id: "cc-1", title: "核对泵压" }, { id: "cc-2", title: null }],
    forks: [{ session_id: "ses_fork", title: "换个思路" }], shared_process: shared,
  }));
  const { unmount } = render(<Reading sessionId="ses_A" />);
  expect(await screen.findByText("cc-1")).toBeTruthy();
  expect(screen.getByText("cc-2")).toBeTruthy();
  expect(screen.getByText(/AI 对话：/).textContent).toContain("核对泵压 cc-1");
  expect(screen.getByText("换个思路").getAttribute("href")).toBe("#/reading/ses_fork");
  expect(screen.getByText("核对入口阀").getAttribute("href")).toBe("#/reading/ses_B");
  expect(screen.getByText("旧记录可能混入")).toBeTruthy();
  expect(openPrompt("ses_A")).toContain('reading_session="ses_A"');
  unmount();
  vi.mocked(call).mockResolvedValue(detail({ agent_chats: [], shared_process: [{ ...shared[0], may_mix: false }] }));
  render(<Reading sessionId="ses_A" />);
  expect(await screen.findByText(/同一个 MCP 进程里还有 1 个阅读会话/)).toBeTruthy();
  expect(screen.queryByText("旧记录可能混入")).toBeNull();
});

it("列表显示最近接上的 AI 对话标题；读不到标题时不显示", async () => {
  const row = { title: "核对", actor: "ai:mcp", items: 0, files: 0, artifacts_read: 0, searches: 0, last_at: "2026-12-24T00:00:00.000Z" };
  vi.mocked(call).mockResolvedValue([
    { ...row, session_id: "ses_A", agent_chats: [{ id: "cc-1", title: "旧对话" }, { id: "cc-2", title: "新对话" }] },
    { ...row, session_id: "ses_B", agent_chats: [{ id: "cc-3", title: null }] },
  ]);
  render(<Reading />);
  expect((await screen.findByText(/AI 对话：新对话/)).textContent).toContain("等 2 个");
  expect(screen.getAllByText(/AI 对话：/)).toHaveLength(1);
});

it("人在会话页编辑、删除、新增约定，忽略冲突", async () => {
  vi.mocked(call).mockImplementation(async (name: string) => (name === "reading.get" ? detail() : {}));
  render(<Reading sessionId="ses_A" />);
  await screen.findByText("不要停泵");
  fireEvent.click(screen.getAllByRole("button", { name: "编辑" })[1]);
  fireEvent.change(screen.getByLabelText("编辑内容"), { target: { value: "可以短暂停泵" } });
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  expect(call).toHaveBeenCalledWith("context.edit", { session_id: "ses_A", set: [{ key: "C-1", text: "可以短暂停泵" }] });
  await waitFor(() => expect(screen.getAllByRole("button", { name: "删除" })).toHaveLength(2));
  fireEvent.click(screen.getAllByRole("button", { name: "删除" })[1]);
  expect(call).toHaveBeenCalledWith("context.edit", { session_id: "ses_A", remove: ["L-1"] });
  fireEvent.change(screen.getByLabelText("类型"), { target: { value: "goal" } });
  fireEvent.change(screen.getByLabelText("新的一项"), { target: { value: "核对入口阀" } });
  fireEvent.click(screen.getByRole("button", { name: "添加" }));
  expect(call).toHaveBeenCalledWith("context.edit", { session_id: "ses_A", set: [{ kind: "goal", text: "核对入口阀" }] });
  fireEvent.click(screen.getByRole("button", { name: "忽略" }));
  expect(call).toHaveBeenCalledWith("context.dismiss", { session_id: "ses_A", check_id: "evt_c", index: 0 });
});

it("标题固定、当前目的另行显示；人可以改标题", async () => {
  vi.mocked(call).mockImplementation(async (name: string) => (name === "reading.get" ? detail() : {}));
  render(<Reading sessionId="ses_A" />);
  expect((await screen.findByRole("heading", { name: /核对泵压/ })).textContent).not.toContain("正在写报告");
  expect(screen.getByText("正在写报告")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "改标题" }));
  fireEvent.change(screen.getByLabelText("会话标题"), { target: { value: "三号泵核对" } });
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  expect(call).toHaveBeenCalledWith("context.rename", { session_id: "ses_A", title: "三号泵核对" });
  await waitFor(() => expect(screen.queryByLabelText("会话标题")).toBeNull());
});

it("上下文文件：点查看实时读，可切换到快照", async () => {
  vi.mocked(call).mockImplementation(async (name: string, args: any) => {
    if (name === "reading.get") return detail();
    if (args?.snapshot) return { available: true, path: "D:/w/PLAN.md", text: "旧计划内容", snapshot: "abc", snapshot_at: "2026-11-13T00:00:00.000Z" };
    return { available: true, path: "D:/w/PLAN.md", text: "最新计划内容", modified_at: "2026-11-13T02:00:00.000Z" };
  });
  render(<Reading sessionId="ses_A" />);
  expect(await screen.findByText("确认后有变化")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "查看" }));
  expect(await screen.findByText("最新计划内容")).toBeTruthy();
  expect(call).toHaveBeenCalledWith("reading.file", { session_id: "ses_A", path: "D:/w/PLAN.md" });
  fireEvent.change(screen.getByLabelText("版本"), { target: { value: "abc" } });
  expect(await screen.findByText("旧计划内容")).toBeTruthy();
});

it("人登记文件、处理可能漏登记的文件、撤销登记", async () => {
  const files = [{ path: "D:/w/PLAN.md", kind: "plan", note: null, active: true, by: "human", unread: true, snapshots: [], drift: null }];
  vi.mocked(call).mockImplementation(async (name: string) => (name === "reading.get" ? detail({ files, maybe_files: ["D:\\w\\进度.md"] }) : {}));
  render(<Reading sessionId="ses_A" />);
  expect(await screen.findByText("你登记的，AI 还没确认")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "登记为进度" }));
  expect(call).toHaveBeenCalledWith("context.files_edit", { session_id: "ses_A", add: [{ path: "D:\\w\\进度.md", kind: "progress" }] });
  fireEvent.click(screen.getByRole("button", { name: "不是，忽略" }));
  expect(call).toHaveBeenCalledWith("context.files_edit", { session_id: "ses_A", remove: ["D:\\w\\进度.md"] });
  fireEvent.click(screen.getByRole("button", { name: "撤销登记" }));
  expect(call).toHaveBeenCalledWith("context.files_edit", { session_id: "ses_A", remove: ["D:/w/PLAN.md"] });
  fireEvent.change(screen.getByLabelText("文件类型"), { target: { value: "rules" } });
  fireEvent.change(screen.getByLabelText("文件路径"), { target: { value: '"D:\\w\\规则.md"' } });
  fireEvent.click(screen.getByRole("button", { name: "登记文件" }));
  expect(call).toHaveBeenCalledWith("context.files_edit", { session_id: "ses_A", add: [{ path: "D:\\w\\规则.md", kind: "rules" }] });
});

it("确认约定；突出 AI 改掉、删掉的已确认内容，以及上次看过后的变化", async () => {
  localStorage.setItem("burrowl.reading.seen.ses_A", "4");
  const base = detail();
  const items = [
    { key: "C-1", kind: "constraint", text: "可以停泵", refs: [], source: "ai", version: 5, at: "t", changed_from: { kind: "constraint", text: "不要停泵" } },
    { key: "D-1", kind: "decision", text: "先查入口阀", refs: [], source: "ai", version: 3, at: "t", confirmed: true },
  ];
  const working_set = { ...base.working_set, version: 6, items, dropped: [{ key: "L-1", kind: "lesson", text: "表要等 5 分钟", version: 6, at: "t" }] };
  vi.mocked(call).mockImplementation(async (name: string) => (name === "reading.get" ? { ...base, working_set } : {}));
  const { unmount } = render(<Reading sessionId="ses_A" />);
  expect(await screen.findByText("上次看过后有 2 处变化")).toBeTruthy();
  expect(screen.getByText(/原来是：不要停泵/)).toBeTruthy();
  expect(screen.getAllByText("新变化")).toHaveLength(1);
  expect(screen.getByText("已确认")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "确认" }));
  expect(call).toHaveBeenCalledWith("context.confirm", { session_id: "ses_A", key: "C-1", text: "可以停泵" });
  fireEvent.click(screen.getByRole("button", { name: "加回来" }));
  expect(call).toHaveBeenCalledWith("context.edit", { session_id: "ses_A", set: [{ kind: "lesson", text: "表要等 5 分钟" }] });
  unmount();
  localStorage.clear();
  const first = render(<Reading sessionId="ses_A" />); // 第一次打开：没有"上次"，但删掉的仍列出
  await screen.findByText(/AI 删掉了你确认过的/);
  expect(screen.queryByText(/处变化/)).toBeNull();
  first.unmount();
  render(<Reading sessionId="ses_A" />); // 看过了：不再突出
  await screen.findByText("先查入口阀");
  expect(screen.queryByText(/处变化/)).toBeNull();
});

it("AI 当前的理解：默认和压缩前对照，纠正成为一条约定", async () => {
  const understandings = [
    { id: "evt_2", at: "2026-11-13T02:00:00.000Z", via: "check", after_boundary: "evt_b", corrections: [], body: { doing: "写报告", assumptions: "表是准的" } },
    { id: "evt_1", at: "2026-11-13T00:10:00.000Z", via: "update", after_boundary: null, corrections: [], body: { doing: "写报告", unsure: "表准不准" } },
  ];
  vi.mocked(call).mockImplementation(async (name: string) => (name === "reading.get" ? detail({ understandings }) : {}));
  render(<Reading sessionId="ses_A" />);
  expect(await screen.findByText("表是准的")).toBeTruthy();
  expect(screen.getByText("表准不准")).toBeTruthy();
  expect(screen.getAllByText("不同")).toHaveLength(2);
  fireEvent.change(screen.getByLabelText("对照哪一份"), { target: { value: "" } });
  expect(screen.queryByText("表准不准")).toBeNull();
  fireEvent.change(screen.getByLabelText("纠正"), { target: { value: "表没校准过" } });
  fireEvent.click(screen.getByRole("button", { name: "纠正" }));
  expect(call).toHaveBeenCalledWith("context.edit", { session_id: "ses_A", set: [{ kind: "constraint", text: "表没校准过", corrects: "evt_2" }] });
});

it("没写成判断或要点的教训可以复制长期留存的提示", async () => {
  vi.mocked(call).mockResolvedValue(detail());
  render(<Reading sessionId="ses_A" />);
  expect(await screen.findByText(/还没写成判断或要点：L-1/)).toBeTruthy();
  expect(keepPrompt("ses_A", detail().working_set.items.slice(1))).toContain("L-1 压力表要等 5 分钟稳定");
});

it("没收到过钩子的客户端：提示压缩后不会自动核对；收到过的不提示", async () => {
  vi.mocked(call).mockResolvedValue(detail({ agent_session: null, reports: [] }));
  const { unmount } = render(<Reading sessionId="ses_A" />);
  expect(await screen.findByText(/压缩后不会自动核对/)).toBeTruthy();
  unmount();
  vi.mocked(call).mockResolvedValue(detail({ agent_session: "cc-1", reports: [] }));
  render(<Reading sessionId="ses_A" />);
  await screen.findByText(/最后活动/);
  expect(screen.queryByText(/压缩后不会自动核对/)).toBeNull();
});

it("压缩摘要：默认和约定对照，可换成上一份；压缩过却没收到时说明原因", async () => {
  const boundary = { id: "evt_b", at: "2026-11-13T02:00:00.000Z", kind: "compact", reason: "manual", version: 3, checks: [] };
  const summaries = [{ id: "evt_2", at: "2026-11-13T02:00:01.000Z", chars: 9, truncated: false }, { id: "evt_1", at: "2026-11-13T01:00:00.000Z", chars: 8, truncated: false }];
  const mock = (over: any) => vi.mocked(call).mockImplementation(async (name: string, args: any) =>
    name === "reading.get" ? detail(over) : name === "reading.summary" ? { id: args.summary_id, at: "t", truncated: false, text: `正文 ${args.summary_id}` } : {});
  mock({ reports: [boundary], summaries });
  const { unmount } = render(<Reading sessionId="ses_A" />);
  const box = (await screen.findByText("压缩摘要（2）")).closest("details") as HTMLDetailsElement;
  expect(call).not.toHaveBeenCalledWith("reading.summary", expect.anything()); // 展开才读正文
  box.open = true;
  fireEvent(box, new Event("toggle"));
  expect(await screen.findByText("正文 evt_2")).toBeTruthy();
  expect(screen.getByText(/现在的约定（v/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("摘要对照"), { target: { value: "evt_1" } });
  expect(await screen.findByText("正文 evt_1")).toBeTruthy();
  unmount();
  mock({ reports: [boundary], summaries: [] });
  render(<Reading sessionId="ses_A" />);
  expect(await screen.findByText(/最近一次压缩没有收到/)).toBeTruthy();
});
