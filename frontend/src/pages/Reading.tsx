// 阅读会话（设计稿 18，修订设计稿 13）：一个 agent 任务会话一条。
// 会话页三层：① 一行概要与三个状态灯（文件清单已确认、上次边界后已核对、待处理 N 条）；
// ② 工作集（目的 + 目标 / 约束 / 决定 / 经验教训 / 认知，只写当前最终状态，人可直接编辑）——压缩后被重新加载进 AI 上下文的只有这一层；
// ③ 展开查看：压缩报告、上下文文件（实时读与快照）、读了什么、工作集历史。全部是过程内容，不能作为依据。
import { useEffect, useState } from "react";
import { call } from "../api";
import { href } from "../router";
import { copyText, toast } from "../shell/toast";
import { Empty, ErrorBox, IdLink, Loading, Panel, RefText, Tag, Time, useLoad, usePoll } from "../ui";

/* eslint-disable @typescript-eslint/no-explicit-any */

const shortId = (id: string) => (id.length > 16 ? `${id.slice(0, 16)}…` : id);

export const KIND_LABEL: Record<string, string> = {
  goal: "目标", constraint: "约束", decision: "决定", lesson: "经验教训", finding: "认知",
};
const KIND_ORDER = ["goal", "constraint", "decision", "lesson", "finding"];
const FILE_KIND: Record<string, string> = {
  rules: "规则", memory: "记忆", plan: "计划", progress: "进度", handoff: "交接", transcript: "对话记录", other: "其他",
};
const REASON: Record<string, string> = { compact: "压缩", resume: "恢复", restart: "MCP 重启", unknown: "接回", auto: "压缩", manual: "手动压缩" };

export function openPrompt(sessionId: string): string {
  return `请接回 burrowl 的阅读会话 ${sessionId}：调用 reading_resume(session_id="${sessionId}")，按返回的规程核对工作集与文件清单，再用 context_check 提交；之后每次调用 burrowl 都带 reading_session="${sessionId}"。`;
}

// 三个状态灯：都正常就不用往下看
export function StatusLights({ status }: { status: any }) {
  if (!status) return null;
  const files = status.files_confirmed;
  const checked = status.checked;
  return (
    <span className="status-lights">
      <Tag tone={files ? "good" : "warn"} title={status.files_confirmed_at ? `上次确认：${status.files_confirmed_at}` : "AI 还没确认过文件清单"}>
        {files ? "文件清单已确认" : status.drift ? `文件清单有 ${status.drift} 处变化` : "文件清单未确认"}
      </Tag>
      {checked === null ? (
        <Tag title="没有收到压缩或恢复的记录。没装钩子的 agent 要靠 AI 自己报告，所以不代表没有压缩过">无压缩记录</Tag>
      ) : (
        <Tag tone={checked ? "good" : "warn"} title="最近一次压缩、恢复之后 AI 是否提交了核对">{checked ? "压缩后已核对" : "压缩后未核对"}</Tag>
      )}
      <Tag tone={status.pending ? "bad" : "good"}>{status.pending ? `待处理 ${status.pending}` : "无待处理"}</Tag>
    </span>
  );
}

// 绑定的 AI 对话标题（设计稿 18 D-35）：列表里显示最近接上的一个，悬停看全部
function ChatTitle({ chats }: { chats?: { id: string | null; title: string | null }[] }) {
  const named = (chats ?? []).filter((c) => c.title);
  if (named.length === 0) return null;
  const last = named[named.length - 1];
  return (
    <span className="reading-meta small-text muted" title={named.map((c) => c.title).join("\n")}>
      AI 对话：{last.title}{named.length > 1 ? ` 等 ${named.length} 个` : ""}
    </span>
  );
}

// 首页卡片：最近几个阅读会话，点进去看详情
export function ReadingCard({ limit = 5, large = false }: { limit?: number; large?: boolean }) {
  const [items, error, reload] = useLoad(() => call<any[]>("reading.list", { limit }), [limit]);
  usePoll(reload, 10000);
  return (
    <Panel className={large ? "reading-card large" : "reading-card"} title="阅读会话" actions={<a href={href("reading")}>全部</a>}>
      <ErrorBox error={error} />
      {items && items.length === 0 && <Empty compact icon="search">AI 用 burrowl 时，它的工作集、上下文文件和读了什么会出现在这里。</Empty>}
      {items && items.length > 0 && (
        <ul className={large ? "reading-list big" : "reading-list"}>
          {items.map((s) => (
            <li key={s.session_id}>
              <a href={href("reading", s.session_id)}>
                <span className="reading-purpose">{s.title || <span className="muted">（AI 还没写目的）</span>}</span>
                <ChatTitle chats={s.agent_chats} />
                <span className="reading-meta small-text muted">
                  {large && s.actor ? `${s.agent || s.actor} · ` : ""}工作集 {s.items} 项 · 读原件 {s.artifacts_read} · 检索 {s.searches}
                  {s.boundaries ? ` · 压缩 / 恢复 ${s.boundaries} 次` : ""}
                  {s.status?.pending ? <> · <span className="bad-text">待处理 {s.status.pending}</span></> : null}
                </span>
                <Time value={s.last_at} />
              </a>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

export function Reading({ sessionId }: { sessionId?: string }) {
  return sessionId ? <ReadingDetail sessionId={sessionId} /> : <ReadingList />;
}

function ReadingList() {
  const [items, error, reload] = useLoad(() => call<any[]>("reading.list", { limit: 100 }), []);
  usePoll(reload, 10000);
  return (
    <Panel title="阅读会话" actions={<span className="muted">一个 agent 任务会话一条；过程内容，不能作为依据</span>}>
      <ErrorBox error={error} />
      {!items && !error && <Loading rows={4} />}
      {items && items.length === 0 && <Empty icon="search">还没有 AI 用过 burrowl。</Empty>}
      {items && items.length > 0 && (
        <ul className="reading-list wide">
          {items.map((s) => (
            <li key={s.session_id}>
              <a href={href("reading", s.session_id)}>
                <span className="reading-purpose">{s.title || <span className="muted">（AI 还没写目的）</span>}</span>
                <ChatTitle chats={s.agent_chats} />
                <span className="reading-meta small-text muted">
                  {s.agent || s.actor} · 工作集 {s.items} 项 · 文件 {s.files} · 读原件 {s.artifacts_read} · 检索 {s.searches}
                </span>
                <StatusLights status={s.status} />
                <Time value={s.last_at} />
              </a>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

function ReadingDetail({ sessionId }: { sessionId: string }) {
  const [view, error, reload] = useLoad(() => call<any>("reading.get", { session_id: sessionId }), [sessionId]);
  usePoll(reload, 5000);
  if (error) return <ErrorBox error={error} />;
  if (!view) return <Loading rows={4} />;
  const sid = view.session_id;
  const ws = view.working_set;
  return (
    <div className="reading">
      {/* ① 概要与状态灯 */}
      <Panel
        title={<SessionTitle sessionId={sid} title={view.title} onChange={reload} />}
        actions={<span className="muted small-text" title={sid}>{view.actor} · {shortId(sid)}</span>}
      >
        <p className="reading-summary">
          <StatusLights status={view.status} />
          <span className="muted small-text">
            工作集 v{ws.version} · 约 {ws.tokens} / {ws.budget} token · <Time value={view.started_at} /> 开始，<Time value={view.last_at} /> 最后活动
            {view.forked_from ? <> · 分叉自 <a href={href("reading", view.forked_from)}>{shortId(view.forked_from)}</a></> : null}
            {view.agent ? ` · ${view.agent}` : ""}
          </span>
          <button type="button" className="small" onClick={() => void copyText(openPrompt(sid), "已复制给 AI 的提示")}>复制"接回会话"提示</button>
        </p>
        <SessionLinks view={view} />
      </Panel>

      {view.pending.length > 0 && <PendingPanel sessionId={sid} items={view.pending} onChange={reload} />}

      {/* ② 工作集 */}
      <WorkingSetPanel sessionId={sid} view={view} onChange={reload} />

      {/* ③ 展开查看 */}
      <ReportsPanel reports={view.reports} stale={view.stale_reads} />
      <FilesPanel sessionId={sid} files={view.files} legacy={view.legacy_handoff} />
      <UsagePanel view={view} />
      <HistoryPanel history={view.history} />
    </div>
  );
}

// 会话标题（设计稿 18 D-37）：第一次写的目的，AI 之后改目的不影响它，只有人能改
function SessionTitle({ sessionId, title, onChange }: { sessionId: string; title: string | null; onChange: () => void }) {
  const [draft, setDraft] = useState<string | null>(null);
  const save = async () => {
    try {
      await call("context.rename", { session_id: sessionId, title: draft });
      setDraft(null);
      onChange();
    } catch (e: any) {
      toast(e.message, "bad");
    }
  };
  if (draft === null) {
    return (
      <>
        {title || "（AI 还没写这次任务的目的）"}{" "}
        <button type="button" className="link small" onClick={() => setDraft(title ?? "")}>改标题</button>
      </>
    );
  }
  return (
    <form className="ws-editor" onSubmit={(e) => { e.preventDefault(); void save(); }}>
      <input aria-label="会话标题" autoFocus size={40} value={draft} maxLength={200} placeholder="留空恢复成第一次写的目的" onChange={(e) => setDraft(e.target.value)} />
      <button type="submit" className="small">保存</button>
      <button type="button" className="link small" onClick={() => setDraft(null)}>取消</button>
    </form>
  );
}

// 这个阅读会话对应哪些 agent 会话、和哪些阅读会话用过同一个 MCP 进程（设计稿 18 D-28）
function SessionLinks({ view }: { view: any }) {
  const chats: any[] = view.agent_chats ?? [];
  const forks: any[] = view.forks ?? [];
  const shared: any[] = view.shared_process ?? [];
  if (chats.length === 0 && forks.length === 0 && shared.length === 0) return null;
  return (
    <div className="muted small-text">
      {chats.length > 0 && (
        <div title="AI 打开或接回这个阅读会话时报告的 agent 会话号；多个表示恢复后换了号，或有几个 agent 会话接到了同一个阅读会话">
          AI 对话：{chats.map((c, i) => (
            <span key={c.id ?? "untitled"}>{i > 0 && "、"}{c.title && <strong>{c.title}</strong>} {c.id && <code title={c.id}>{shortId(c.id)}</code>}</span>
          ))}
        </div>
      )}
      {forks.length > 0 && (
        <div>分叉出：{forks.map((f, i) => <span key={f.session_id}>{i > 0 && "、"}<a href={href("reading", f.session_id)}>{f.title || shortId(f.session_id)}</a></span>)}</div>
      )}
      {shared.length > 0 && (
        <details>
          <summary>
            同一个 MCP 进程里还有 {shared.length} 个阅读会话
            {shared.some((s) => s.may_mix) && <> <Tag tone="warn" title="旧版按进程决定记录归属：这些会话如果同时进行过，读取记录和工作集可能互相混入，系统无法事后分开">旧记录可能混入</Tag></>}
          </summary>
          <ul className="reading-items">
            {shared.map((s) => (
              <li key={s.session_id}><a href={href("reading", s.session_id)}>{s.title || shortId(s.session_id)}</a></li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

// 待处理：只收例外，每条一行
function PendingPanel({ sessionId, items, onChange }: { sessionId: string; items: any[]; onChange: () => void }) {
  const dismiss = async (p: any) => {
    await call("context.dismiss", { session_id: sessionId, check_id: p.check, index: p.index });
    onChange();
  };
  return (
    <Panel title={`待你处理（${items.length}）`} className="pending-panel">
      <ul className="reading-items pending">
        {items.map((p, i) => (
          <li key={i}>
            {p.type === "conflict" ? (
              <>
                <Tag tone="bad">冲突</Tag>
                {p.key && <code>{p.key}</code>}
                <span>{p.text}</span>
                <span className="muted small-text">改工作集即视为处理</span>
                <button type="button" className="small" onClick={() => void dismiss(p)}>忽略</button>
              </>
            ) : (
              <><Tag tone="warn">超出预算</Tag><span>{p.text}</span></>
            )}
          </li>
        ))}
      </ul>
    </Panel>
  );
}

function WorkingSetPanel({ sessionId, view, onChange }: { sessionId: string; view: any; onChange: () => void }) {
  const ws = view.working_set;
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [newKind, setNewKind] = useState("constraint");
  const [newText, setNewText] = useState("");
  const edit = async (args: any, done = "已保存") => {
    try {
      await call("context.edit", { session_id: sessionId, ...args });
      toast(done);
      setEditing(null);
      onChange();
    } catch (e: any) {
      toast(e.message, "bad");
    }
  };
  const start = (key: string, text: string) => { setEditing(key); setDraft(text); };
  return (
    <Panel title="工作集" actions={<span className="muted small-text">只写当前最终状态；压缩后 AI 会重新加载这一层，你改了它会在 AI 下次调用时收到提示</span>}>
      <div className="ws-purpose">
        <span className="ws-label" title="AI 会随进展更新；改它不影响会话标题">当前目的</span>
        {editing === "purpose" ? (
          <ItemEditor value={draft} onChange={setDraft} onSave={() => void edit({ purpose: draft })} onCancel={() => setEditing(null)} />
        ) : (
          <>
            <span>{ws.purpose || <span className="muted">（未写）</span>}</span>
            <button type="button" className="link small" onClick={() => start("purpose", ws.purpose ?? "")}>编辑</button>
          </>
        )}
      </div>
      {ws.items.length === 0 && <Empty compact icon="bolt">工作集是空的。AI 会用 context_update 写目标、约束、决定、经验教训和认知；你也可以在下面直接添加。</Empty>}
      {KIND_ORDER.map((kind) => {
        const items = ws.items.filter((i: any) => i.kind === kind);
        if (items.length === 0) return null;
        return (
          <div key={kind} className="ws-group">
            <h4>{KIND_LABEL[kind]}（{items.length}）</h4>
            <ul className="ws-items">
              {items.map((it: any) => (
                <li key={it.key}>
                  <code className="ws-key">{it.key}</code>
                  {editing === it.key ? (
                    <ItemEditor value={draft} onChange={setDraft} onSave={() => void edit({ set: [{ key: it.key, text: draft }] })} onCancel={() => setEditing(null)} />
                  ) : (
                    <div className="ws-body">
                      <span>{it.text}</span>
                      {it.said && <Tag title={`原话：${it.said}`}>依口述</Tag>}
                      {it.refs?.length > 0 && <span className="small-text muted"> 依据：{it.refs.map((r: string) => <span key={r}> <IdLink id={r} /></span>)}</span>}
                    </div>
                  )}
                  {editing !== it.key && (
                    <span className="ws-actions">
                      <button type="button" className="link small" onClick={() => start(it.key, it.text)}>编辑</button>
                      <button type="button" className="link small" onClick={() => void edit({ remove: [it.key] }, `已删除 ${it.key}`)}>删除</button>
                    </span>
                  )}
                </li>
              ))}
            </ul>
          </div>
        );
      })}
      <form
        className="ws-add"
        onSubmit={(e) => {
          e.preventDefault();
          if (!newText.trim()) return;
          void edit({ set: [{ kind: newKind, text: newText.trim() }] }, "已添加").then(() => setNewText(""));
        }}
      >
        <select aria-label="类型" value={newKind} onChange={(e) => setNewKind(e.target.value)}>
          {KIND_ORDER.map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
        </select>
        <input aria-label="新的一项" placeholder="新增一项（写当前最终状态）" value={newText} onChange={(e) => setNewText(e.target.value)} maxLength={300} />
        <button type="submit">添加</button>
      </form>
    </Panel>
  );
}

function ItemEditor({ value, onChange, onSave, onCancel }: { value: string; onChange: (v: string) => void; onSave: () => void; onCancel: () => void }) {
  return (
    <span className="ws-editor">
      <textarea aria-label="编辑内容" value={value} maxLength={300} rows={2} onChange={(e) => onChange(e.target.value)} />
      <button type="button" className="small" onClick={onSave}>保存</button>
      <button type="button" className="link small" onClick={onCancel}>取消</button>
    </span>
  );
}

// 压缩报告：每次边界（压缩、恢复、MCP 重启）+ 之后 AI 的核对
function ReportsPanel({ reports, stale }: { reports: any[]; stale: any[] }) {
  return (
    <details className="panel reading-more">
      <summary>压缩报告（{reports.length}）{stale.length > 0 ? ` · 边界前读过、之后没重读的原件 ${stale.length} 份` : ""}</summary>
      {reports.length === 0 && <p className="muted small-text">没有压缩、恢复或 MCP 重启的记录（没装钩子时要靠 AI 自己报告）。</p>}
      <ol className="reading-items reports">
        {[...reports].reverse().map((r) => (
          <li key={r.id}>
            <Time value={r.at} /> <Tag>{REASON[r.reason] ?? r.reason}</Tag>
            <span className="muted small-text">当时工作集 v{r.version}{r.kind === "compact" ? " · 由钩子记录" : ""}</span>
            {r.checks.length === 0 ? (
              <Tag tone="warn">AI 未核对</Tag>
            ) : (
              r.checks.map((c: any) => (
                <span key={c.id}>
                  {c.conflicts.length === 0 ? <Tag tone="good">已核对，无问题</Tag> : <Tag tone="bad">报出 {c.conflicts.length} 处冲突</Tag>}
                  {c.note && <span className="small-text"> {c.note}</span>}
                  <span className="muted small-text">（AI 自己的比对）</span>
                </span>
              ))
            )}
          </li>
        ))}
      </ol>
      {stale.length > 0 && (
        <>
          <h4>边界前读过、之后没重读（AI 用于动手或决策前应重读）</h4>
          <ul className="reading-items">
            {stale.map((s) => (
              <li key={s.artifact_id}><IdLink id={s.artifact_id} name={s.title} /><span className="muted small-text">{s.anchors.length} 段 · 最后读于 <Time value={s.last_at} /></span></li>
            ))}
          </ul>
        </>
      )}
    </details>
  );
}

// 上下文文件：AI 登记的清单；点"查看"实时读（展开期间每 3 秒刷新），有快照时可切换到快照
function FilesPanel({ sessionId, files, legacy }: { sessionId: string; files: any[]; legacy: any }) {
  const [open, setOpen] = useState<string | null>(null);
  const active = files.filter((f) => f.active);
  return (
    <details className="panel reading-more" open={active.length > 0 && active.some((f) => f.drift)}>
      <summary>上下文文件（{active.length}）{active.some((f) => f.drift) ? " · 有变化" : ""}</summary>
      {files.length === 0 && <p className="muted small-text">AI 还没有登记它用来管理上下文的文件（规则、记忆、计划、进度、交接、对话记录）。</p>}
      <ul className="reading-items files">
        {files.map((f) => (
          <li key={f.path} className={f.active ? "" : "muted"}>
            <Tag>{FILE_KIND[f.kind] ?? f.kind}</Tag>
            <code className="file-path" title={f.path}>{f.path}</code>
            {f.note && <span className="small-text muted">{f.note}</span>}
            {!f.active && <Tag>已不用</Tag>}
            {f.drift === "missing" && <Tag tone="bad">文件不存在</Tag>}
            {f.drift === "changed" && <Tag tone="warn">确认后有变化</Tag>}
            {f.snapshots.length > 0 && <span className="small-text muted">快照 {f.snapshots.length}</span>}
            <button type="button" className="link small" onClick={() => setOpen(open === f.path ? null : f.path)} aria-expanded={open === f.path}>
              {open === f.path ? "收起" : "查看"}
            </button>
            {open === f.path && <FileViewer sessionId={sessionId} file={f} />}
          </li>
        ))}
      </ul>
      {legacy && (
        <details>
          <summary>旧版 handoff 快照（<Time value={legacy.at} />）</summary>
          <RefText text={legacy.text} />
        </details>
      )}
    </details>
  );
}

function FileViewer({ sessionId, file }: { sessionId: string; file: any }) {
  const [snapshot, setSnapshot] = useState<string>("");
  const [out, setOut] = useState<any>(null);
  useEffect(() => {
    let stop = false;
    const load = () => call<any>("reading.file", { session_id: sessionId, path: file.path, ...(snapshot ? { snapshot } : {}) })
      .then((r) => { if (!stop) setOut(r); })
      .catch((e) => { if (!stop) setOut({ available: false, reason: e.message }); });
    void load();
    const timer = snapshot ? undefined : window.setInterval(load, 3000);
    return () => { stop = true; if (timer) window.clearInterval(timer); };
  }, [sessionId, file.path, snapshot]);
  const markdown = /\.(md|markdown)$/i.test(file.path);
  return (
    <div className="file-viewer">
      {file.snapshots.length > 0 && (
        <select aria-label="版本" value={snapshot} onChange={(e) => setSnapshot(e.target.value)}>
          <option value="">实时</option>
          {[...file.snapshots].reverse().map((s: any) => <option key={s.sha256} value={s.sha256}>快照 {new Date(s.at).toLocaleString()}</option>)}
        </select>
      )}
      {!out && <Loading rows={2} />}
      {out && !out.available && <p className="muted small-text">读不到：{out.reason}</p>}
      {out?.available && (
        <>
          <p className="muted small-text">
            {out.snapshot ? <>快照，留于 <Time value={out.snapshot_at} /></> : <>实时读取，文件修改于 <Time value={out.modified_at} />，展开期间每 3 秒刷新</>}
            {out.truncated ? ` · ${out.truncated}` : ""}
          </p>
          {markdown ? <RefText text={out.text} /> : <pre className="file-text">{out.text}</pre>}
        </>
      )}
    </div>
  );
}

function UsagePanel({ view }: { view: any }) {
  const unread = (view.returned as any[]).filter((h) => !h.read);
  return (
    <details className="panel reading-more">
      <summary>这次用了 burrowl 的什么：读原件 {view.read.length} · 参考过 {unread.length} · 写判断 {view.written.length} · 检索 {view.searches.length}</summary>
      <h4>读过的原件（{view.read.length}）</h4>
      {view.read.length === 0 ? (
        <p className="muted small-text">没有读过原件原文。</p>
      ) : (
        <ul className="reading-items">
          {view.read.map((r: any) => (
            <li key={r.id}>
              <IdLink id={r.id} />
              <span className="muted small-text">读了 {r.anchors.length} 段{r.times > 1 ? `（${r.times} 次）` : ""}</span>
              {r.before_boundary && <Tag tone="warn" title="最近一次压缩或恢复之前读的，之后没再读：AI 很可能已不记得原文">边界前读过</Tag>}
              <a className="small-text" href={href("read", r.id)}>阅读</a>
            </li>
          ))}
        </ul>
      )}
      <h4>检索命中但没读原文（{unread.length}）</h4>
      {unread.length === 0 ? (
        <p className="muted small-text">命中的条目都读过，或没有检索。</p>
      ) : (
        <ul className="reading-items">
          {unread.map((h: any) => (
            <li key={h.id}><IdLink id={h.id} /><Tag title="只在检索结果里见到，没有读取记录">参考过</Tag></li>
          ))}
        </ul>
      )}
      <h4>写下的判断（{view.written.length}）</h4>
      {view.written.length === 0 ? (
        <p className="muted small-text">这次没有写判断。</p>
      ) : (
        <ul className="reading-items">
          {view.written.map((w: any) => (
            <li key={`${w.id}@${w.version}`}><IdLink id={w.id} /><span className="muted small-text">第 {w.version} 版</span></li>
          ))}
        </ul>
      )}
      <h4>检索记录（{view.searches.length}）</h4>
      <ul className="reading-items">
        {view.searches.map((s: any, i: number) => (
          <li key={i}><Time value={s.at} /> <span>{s.query}</span><span className="muted small-text">{s.mode} · 返回 {s.hits.length} 条</span></li>
        ))}
      </ul>
    </details>
  );
}

function HistoryPanel({ history }: { history: any[] }) {
  return (
    <details className="panel reading-more">
      <summary>工作集历史（{history.length} 次改动，不会加载进 AI 的上下文）</summary>
      <ul className="reading-items">
        {history.map((h) => (
          <li key={h.version}>
            <span>v{h.version}</span> <Time value={h.at} />
            <Tag tone={h.source === "human" ? "accent" : "muted"}>{h.source === "human" ? "人" : h.source === "fork" ? "分叉复制" : h.source === "note" ? "旧版笔记" : "AI"}</Tag>
            {h.changed.length > 0 && <span className="small-text">改：{h.changed.join("、")}</span>}
            {h.removed.length > 0 && <span className="small-text muted"> 删：{h.removed.join("、")}</span>}
          </li>
        ))}
      </ul>
    </details>
  );
}
