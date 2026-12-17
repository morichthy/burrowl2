// 数据目录迁移（设计稿 20）：复制、瘦副本与补齐、导出导入、路径映射、文件完整性。
// 复制、导出、导入在工作台后台执行，进度来自 data.transfer_status（只在本进程内存里），状态栏也显示。
import { useEffect, useState } from "react";
import { call, switchDb } from "../api";
import { Action, ErrorBox, Panel, Tag, useLoad, usePoll } from "../ui";

/* eslint-disable @typescript-eslint/no-explicit-any */

export function fmtBytes(n: number | null | undefined): string {
  if (n == null) return "…";
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

const KIND: Record<string, string> = { copy: "复制", export: "导出", import: "导入" };

// 一次任务的进度行：状态栏面板与数据目录页共用
export function TransferJob({ job, onCancel }: { job: any; onCancel?: () => void }) {
  if (!job) return null;
  const running = job.state === "running";
  return (
    <div className="transfer-job">
      <div>
        {KIND[job.kind] ?? job.kind}到 <code className="data-path">{job.target}</code>{" "}
        {running ? <Tag tone="accent">{job.phase}</Tag> : job.state === "done" ? <Tag tone="good">完成</Tag> : job.state === "cancelled" ? <Tag>已取消</Tag> : <Tag tone="bad">失败</Tag>}
      </div>
      {running && <progress className="index-progress" max={job.bytes_total || 1} value={job.bytes_done} />}
      <div className="muted small-text">
        {fmtBytes(job.bytes_done)} / {fmtBytes(job.bytes_total)} · {job.files_done} / {job.files_total} 个文件
        {running && job.speed ? ` · ${fmtBytes(job.speed)}/s` : ""}
      </div>
      {job.error && <div className="small-text warn-text">{job.error}</div>}
      {job.state === "cancelled" && <div className="muted small-text">已复制的保留；对同一个目标再执行一次会接着做。</div>}
      {running && onCancel && (
        <button type="button" className="small" onClick={onCancel}>
          取消
        </button>
      )}
    </div>
  );
}

export function useTransfer() {
  const [status, , reload] = useLoad(() => call<any>("data.transfer_status").catch(() => null), []);
  const job = status?.job ?? null;
  usePoll(reload, job?.state === "running" ? 1500 : 5000); // 只读进程内存，开销很小；空闲时也要及时发现别处发起的任务
  return { job, reload };
}

function num(v: string): number | null {
  const n = Number(v);
  return v.trim() && Number.isFinite(n) && n > 0 ? n : null;
}

export function TransferPanels({ currentPath, onChanged }: { currentPath: string | undefined; onChanged?: () => void }) {
  const { job, reload } = useTransfer();
  const [copy, setCopy] = useState({ target: "", skip: "", index: true, verify: "all" });
  const [plan, setPlan] = useState<any>(null);
  const [switched, setSwitched] = useState<any>(null);
  const [exp, setExp] = useState({ target: "", skip: "", source: "" });
  const lastCopy = job?.kind === "copy" && job.state === "done" ? job.result : null;
  const cancel = async () => {
    await call("data.transfer_cancel");
    reload();
  };
  useEffect(() => setPlan(null), [copy.skip, copy.index]);

  return (
    <>
      <Panel title="复制数据目录" id="copy">
        <p className="muted">
          换盘、换机器或留一份能直接打开的备份时用。工作台和 AI 正在写也能复制出一致的副本；中途停下后，对同一个目标再复制一次会接着做。可以跳过大文件做“瘦副本”，副本里读到它们时显示“不在本副本中”，以后不带跳过条件再复制一次就补齐。
        </p>
        <input value={copy.target} onChange={(e) => setCopy({ ...copy, target: e.target.value })} placeholder="目标目录的绝对路径（空目录或不存在的目录）" />
        <div className="inline-fields">
          <label>
            跳过超过{" "}
            <input className="narrow" value={copy.skip} onChange={(e) => setCopy({ ...copy, skip: e.target.value })} placeholder="不跳过" /> MB 的文件
          </label>
          <label className="check">
            <input type="checkbox" checked={copy.index} onChange={(e) => setCopy({ ...copy, index: e.target.checked })} /> 复制索引（不复制时副本第一次打开会重建）
          </label>
          <label>
            复制后核对{" "}
            <select value={copy.verify} onChange={(e) => setCopy({ ...copy, verify: e.target.value })}>
              <option value="all">全部文件</option>
              <option value="sample">抽查</option>
              <option value="none">不核对内容</option>
            </select>
          </label>
        </div>
        <div className="service-buttons">
          <Action label="估算大小" className="small" run={async () => setPlan(await call("data.copy_plan", { skip_over_mb: num(copy.skip), include_index: copy.index }))} />
          <Action
            label="开始复制"
            className="primary"
            disabled={!copy.target.trim() || job?.state === "running"}
            run={async () => {
              setSwitched(null);
              await call("data.copy", { target: copy.target.trim(), skip_over_mb: num(copy.skip), include_index: copy.index, verify: copy.verify });
              reload();
            }}
          />
        </div>
        {plan && (
          <div className="muted small-text">
            数据库 {fmtBytes(plan.db_bytes)} · 文件 {plan.blob_count} 个 {fmtBytes(plan.blob_bytes)} · 恢复包与运行输出 {fmtBytes(plan.other_bytes)}
            {plan.skipped_count > 0 && ` · 将跳过 ${plan.skipped_count} 个文件 ${fmtBytes(plan.skipped_bytes)}`}
          </div>
        )}
        {job?.kind === "copy" && <TransferJob job={job} onCancel={cancel} />}
        {lastCopy && (
          <div className="notice">
            {lastCopy.verify?.ok ? "复制完成，核对通过。" : `复制完成，但核对有问题：${(lastCopy.verify?.problems ?? []).join("；")}`}
            {lastCopy.blobs?.skipped > 0 && ` 跳过了 ${lastCopy.blobs.skipped} 个文件（${fmtBytes(lastCopy.blobs.skipped_bytes)}）。`}
            <div className="muted small-text">可以只留作备份；或者登记它、切换过去（当前目录从登记表移除，数据不删）。两个目录都继续写入会从此分叉。</div>
            {lastCopy.verify?.ok && !switched && (
              <div className="service-buttons">
                <Action label="登记为新的数据目录" className="small" run={async () => { await call("workspace.add", { path: lastCopy.target }); onChanged?.(); }} done="已登记" />
                <Action
                  label="切换过去"
                  className="small primary"
                  run={async () => {
                    if (!window.confirm(`切换到 ${lastCopy.target}？它会成为默认数据目录，当前目录从登记表移除（数据不删）。`)) return;
                    setSwitched(await call("workspace.switch", { path: lastCopy.target }));
                  }}
                />
              </div>
            )}
          </div>
        )}
        {switched && (
          <div className="notice">
            已切换：新目录是默认数据目录，当前目录已从登记表移除（数据还在）。不带 <code>--data</code> 登记的 AI 客户端会自动连到它；用 <code>--data</code> 固定连旧目录登记过的，请按下面的配置在客户端里重新登记，否则 AI 会继续写旧目录。
            <pre className="code">{JSON.stringify(switched.mcp_config, null, 2)}</pre>
            <button type="button" className="small primary" onClick={() => switchDb(null, "#/databases")}>
              打开新目录
            </button>
          </div>
        )}
      </Panel>

      <Panel title="导出与导入" id="export">
        <p className="muted">
          大版本升级或把数据交给别人时用：导出 JSONL、文件、Markdown 页面、设置与撤销恢复包。设置里的密钥（大模型 API 密钥、ONLYOFFICE 密钥）不导出，导入后要重新填写。导入只能导入到空的数据目录。
        </p>
        <input value={exp.target} onChange={(e) => setExp({ ...exp, target: e.target.value })} placeholder="导出到（空目录的绝对路径）" />
        <div className="inline-fields">
          <label>
            跳过超过 <input className="narrow" value={exp.skip} onChange={(e) => setExp({ ...exp, skip: e.target.value })} placeholder="不跳过" /> MB 的文件
          </label>
          <Action
            label="导出"
            className="small"
            disabled={!exp.target.trim() || job?.state === "running"}
            run={async () => {
              await call("data.export", { target: exp.target.trim(), skip_over_mb: num(exp.skip), background: true });
              reload();
            }}
          />
        </div>
        <input value={exp.source} onChange={(e) => setExp({ ...exp, source: e.target.value })} placeholder={`从导出目录导入到当前数据目录${currentPath ? `（${currentPath}，必须为空）` : ""}`} />
        <Action
          label="导入"
          className="small"
          disabled={!exp.source.trim() || job?.state === "running"}
          run={async () => {
            await call("data.import", { source: exp.source.trim(), background: true });
            reload();
          }}
        />
        {(job?.kind === "export" || job?.kind === "import") && <TransferJob job={job} onCancel={cancel} />}
        {job?.kind === "import" && job.state === "done" && job.result?.secrets_to_refill?.length > 0 && (
          <div className="notice">导入完成。导出里没有这些密钥，请到设置里重新填写：{job.result.secrets_to_refill.join("、")}。</div>
        )}
      </Panel>

      <PathMapPanel />
      <BlobAuditPanel />
    </>
  );
}

function PathMapPanel() {
  const [settings, error, reload] = useLoad(() => call<any>("settings.get"), []);
  const [check, , reloadCheck] = useLoad(() => call<any>("artifact.check_status").catch(() => null), []);
  usePoll(reloadCheck, 15000); // 在系统状态面板里刚做完检查时，提示要能跟上
  const [rules, setRules] = useState<{ from: string; to: string }[] | null>(null);
  const [preview, setPreview] = useState<any>(null);
  const saved: { from: string; to: string }[] = settings?.path_map ?? [];
  const current = rules ?? saved;
  const suggest = check?.moved_prefix;
  const setRule = (i: number, k: "from" | "to", v: string) => {
    setPreview(null);
    setRules(current.map((r, j) => (j === i ? { ...r, [k]: v } : r)));
  };
  return (
    <Panel title="路径映射" id="path-map">
      <p className="muted">
        换机器或换盘符后，外部原件（只登记路径和指纹的）和上下文文件的原路径会失效。在这里写“旧前缀 → 新前缀”，读取和检查时按新位置找；账本里记的路径不改，撤掉映射即复原。映射后内容与登记时不一致的，照样报“已变化”。
      </p>
      <ErrorBox error={error} />
      {suggest && !current.some((r) => r.from === suggest) && (
        <div className="notice">
          有 {check?.missing ?? "多"} 份外部原件丢失，都在 <code>{suggest}</code> 下，可能整体搬到了别处。{" "}
          <button type="button" className="link" onClick={() => setRules([...current, { from: suggest, to: "" }])}>
            为它加一条映射
          </button>
        </div>
      )}
      {current.map((r, i) => (
        <div key={i} className="inline-fields">
          <input value={r.from} onChange={(e) => setRule(i, "from", e.target.value)} placeholder="旧前缀，例如 D:\proj" />
          <span>→</span>
          <input value={r.to} onChange={(e) => setRule(i, "to", e.target.value)} placeholder="新前缀，例如 E:\work\proj" />
          <button type="button" className="small danger" onClick={() => { setPreview(null); setRules(current.filter((_, j) => j !== i)); }}>
            删除
          </button>
        </div>
      ))}
      <div className="service-buttons">
        <button type="button" className="small" onClick={() => setRules([...current, { from: "", to: "" }])}>
          加一条
        </button>
        <Action label="预览" className="small" disabled={!current.length} run={async () => setPreview(await call("data.path_map_preview", { rules: current }))} />
        <Action
          label="保存"
          className="small primary"
          disabled={rules == null}
          run={async () => {
            await call("data.path_map_set", { rules: current });
            setRules(null);
            reload();
          }}
          done="已保存"
        />
      </div>
      {preview && (
        <div className="muted small-text">
          影响 {preview.affected} 份外部原件：映射后找得到 {preview.found} 份，内容与登记时一致 {preview.same} 份。
          {preview.items.filter((x: any) => !x.same).slice(0, 5).map((x: any) => (
            <div key={x.artifact_id}>
              {x.exists ? "内容不一致" : "找不到"}：<code className="data-path">{x.mapped_path}</code>
            </div>
          ))}
        </div>
      )}
    </Panel>
  );
}

function BlobAuditPanel() {
  const [audit, setAudit] = useState<any>(null);
  return (
    <Panel title="文件完整性">
      <p className="muted">检查账本引用的文件是否都在 blobs/ 里。瘦副本里跳过的文件单独计数，不算丢失。</p>
      <Action label="检查" className="small" run={async () => setAudit(await call("data.blob_audit"))} />
      {audit && (
        <div className={audit.lost ? "small-text warn-text" : "muted small-text"}>
          账本引用 {audit.referenced} 个文件；丢失 {audit.lost} 个{audit.not_in_copy ? `；不在本副本中 ${audit.not_in_copy} 个` : ""}。
          {audit.lost_items?.slice(0, 5).map((s: string) => <div key={s}><code>{s}</code></div>)}
        </div>
      )}
    </Panel>
  );
}
