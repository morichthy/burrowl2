import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { call } from "../api";
import { Reading, ReadingCard } from "./Reading";

vi.mock("../api", () => ({ call: vi.fn() }));

beforeEach(() => vi.mocked(call).mockReset());

const status = { files_confirmed: true, files_confirmed_at: "t", drift: 0, checked: true, last_boundary: null, pending: 1 };
const session = {
  session_id: "ses_A", actor: "ai:claude", purpose: "核对泵压", searches: 2, artifacts_read: 1, items: 3, findings: 1, files: 2,
  boundaries: 1, last_at: "2026-11-13T01:00:00.000Z", status,
};

function detail(extra: any = {}) {
  return {
    session_id: "ses_A", actor: "ai:claude", started_at: "2026-11-13T00:00:00.000Z", last_at: "2026-11-13T01:00:00.000Z",
    purpose: "核对泵压", forked_from: null, agent: null, attaches: [], status,
    working_set: {
      version: 4, purpose: "核对泵压", tokens: 40, budget: 2000,
      items: [
        { key: "C-1", kind: "constraint", text: "不要停泵", said: "别停泵", refs: [] },
        { key: "L-1", kind: "lesson", text: "压力表要等 5 分钟稳定", refs: [] },
      ],
    },
    pending: [{ type: "conflict", check: "evt_c", index: 0, key: "C-1", text: "摘要里说可以停泵", at: "t" }],
    files: [{ path: "D:/w/PLAN.md", kind: "plan", note: null, active: true, snapshots: [{ sha256: "abc", at: "2026-11-13T00:00:00.000Z" }], drift: "changed" }],
    reports: [{ id: "evt_b", at: "2026-11-13T00:30:00.000Z", kind: "resume", reason: "compact", version: 3, checks: [] }],
    stale_reads: [], history: [{ version: 4, at: "t", source: "human", changed: ["C-1"], removed: [] }], legacy_handoff: null,
    read: [{ id: "art_r", anchors: ["p1"], times: 1, before_boundary: true }], returned: [{ id: "art_x", at: "t", read: false }],
    searches: [], written: [],
    ...extra,
  };
}

it("首页卡片列出会话的目的、工作集、用量与待处理，并链到详情", async () => {
  vi.mocked(call).mockResolvedValue([session]);
  render(<ReadingCard />);
  const link = (await screen.findByText("核对泵压")).closest("a");
  expect(link?.getAttribute("href")).toBe("#/reading/ses_A");
  expect(screen.getByText(/工作集 3 项 · 读原件 1 · 检索 2/)).toBeTruthy();
  expect(screen.getByText("待处理 1")).toBeTruthy();
});

it("会话页：第一层状态灯、待处理一行一条，工作集按类型分组，第三层折叠", async () => {
  vi.mocked(call).mockResolvedValue(detail());
  render(<Reading sessionId="ses_A" />);
  expect(await screen.findByText("文件清单已确认")).toBeTruthy();
  expect(screen.getByText("压缩后已核对")).toBeTruthy();
  expect(screen.getByText("待你处理（1）")).toBeTruthy();
  expect(screen.getByText("摘要里说可以停泵")).toBeTruthy();
  expect(screen.getByText("约束（1）")).toBeTruthy();
  expect(screen.getByText("经验教训（1）")).toBeTruthy();
  expect(screen.getByText("依口述").getAttribute("title")).toBe("原话：别停泵");
  expect(screen.getByText(/压缩报告（1）/)).toBeTruthy();
  expect(screen.getByText("AI 未核对")).toBeTruthy();
  expect(screen.getByText("边界前读过")).toBeTruthy();
  expect(screen.getByText("参考过")).toBeTruthy();
});

it("人在会话页编辑、删除、新增工作集项，忽略冲突", async () => {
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
