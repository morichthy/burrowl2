import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { call } from "../api";
import { TransferPanels } from "./DataTransfer";

vi.mock("../api", () => ({ call: vi.fn(), switchDb: vi.fn() }));

it("后台复制显示进度；完成后可以登记或切换", async () => {
  let job: Record<string, unknown> = {
    kind: "copy", target: "E:\\copy", state: "running", phase: "blobs", bytes_done: 50 * 1024 * 1024, bytes_total: 100 * 1024 * 1024,
    files_done: 3, files_total: 10, speed: 10 * 1024 * 1024,
  };
  vi.mocked(call).mockImplementation(async (op) => {
    if (op === "data.transfer_status") return { job };
    if (op === "settings.get") return { path_map: [] };
    if (op === "artifact.check_status") return { missing: 0, moved_prefix: null };
    return {};
  });
  const page = render(<TransferPanels currentPath="D:\\data" />);
  await waitFor(() => expect(screen.getByText(/50\.0 MB \/ 100\.0 MB · 3 \/ 10 个文件/)).toBeTruthy());
  expect(screen.getByRole("button", { name: "取消" })).toBeTruthy();

  page.unmount();

  job = { ...job, state: "done", phase: "完成", result: { target: "E:\\copy", verify: { ok: true, problems: [] }, blobs: { skipped: 2, skipped_bytes: 3 * 1024 * 1024 } } };
  render(<TransferPanels currentPath="D:\\data" />);
  await screen.findByText(/复制完成，核对通过。/);
  expect(screen.getByText(/跳过了 2 个文件（3\.0 MB）/)).toBeTruthy();
  expect(screen.getByRole("button", { name: "切换过去" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "登记为新的数据目录" })).toBeTruthy();
});

it("丢失的外部原件在同一前缀下时提示加映射，预览后保存", async () => {
  const calls: Array<[string, unknown]> = [];
  vi.mocked(call).mockImplementation(async (op, args) => {
    calls.push([op, args]);
    if (op === "data.transfer_status") return { job: null };
    if (op === "settings.get") return { path_map: [] };
    if (op === "artifact.check_status") return { missing: 2, moved_prefix: "D:\\old\\proj" };
    if (op === "data.path_map_preview") return { affected: 2, found: 2, same: 1, items: [{ artifact_id: "art_1", exists: true, same: false, mapped_path: "E:\\proj\\b.txt" }] };
    return {};
  });
  render(<TransferPanels currentPath="D:\\data" />);
  fireEvent.click(await screen.findByRole("button", { name: "为它加一条映射" }));
  fireEvent.change(screen.getByPlaceholderText(/新前缀/), { target: { value: "E:\\proj" } });
  fireEvent.click(screen.getByRole("button", { name: "预览" }));
  await screen.findByText(/找得到 2 份，内容与登记时一致 1 份/);
  expect(screen.getByText(/内容不一致/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() => expect(calls.some(([op]) => op === "data.path_map_set")).toBe(true));
  const saved = calls.find(([op]) => op === "data.path_map_set")?.[1] as { rules: unknown };
  expect(saved.rules).toEqual([{ from: "D:\\old\\proj", to: "E:\\proj" }]);
});
