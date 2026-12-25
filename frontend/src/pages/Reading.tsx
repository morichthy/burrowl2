// 阅读会话（设计稿 18 §H，修订设计稿 13）：一个 agent 任务会话一条。会话页四个板块：
// ① 约定（目的 + 目标 / 约束 / 决定 / 经验教训）：打开、接回、压缩后全部回到 AI 的上下文，人可以确认、修改；
// ② 材料：读过、引用过、搜过什么，各自支撑什么；AI 只拿到索引；
// ③ AI 当前的理解：AI 自述，只给人看，人可以纠正（纠正成为一条约定）；
// ④ agent 自己的文件（实时读与快照）。其余（压缩报告、检索、历史）折叠。全部是过程内容，不能作为依据。
import { useEffect, useRef, useState } from "react";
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
const SOURCE: Record<string, { label: string; title: string }> = {
  said: { label: "你说的", title: "AI 记下的你在对话里的原话，请看有没有记错" },
  human: { label: "你写的", title: "你在这个页面写的" },
  ai: { label: "AI 推断", title: "AI 自己写的，没有你的原话" },
};
const UNDERSTANDING: [string, string][] = [["doing", "在做什么"], ["progress", "做到哪"], ["assumptions", "依据的假设"], ["unsure", "没把握的"]];
const guessKind = (path: string) => {
  const name = path.split(/[\\/]/).pop() ?? "";
  return /hand-?off|交接/i.test(name) ? "handoff" : /progress|进度/i.test(name) ? "progress" : "plan";
};
const REASON: Record<string, string> = { compact: "压缩", resume: "恢复", restart: "MCP 重启", unknown: "接回", auto: "压缩", manual: "手动压缩" };

export function rereadPrompt(sessionId: string, m: any): string {
  const refs = (m.cited.length ? m.cited : m.read).slice(0, 8).map((a: string) => `${m.id}#${a}`);
  return `请用 artifact_read 重读这份材料再继续：${m.title ?? ""} ${refs.length ? refs.join("、") : m.id}（reading_session="${sessionId}"），并告诉我原文和你现在的理解有没有出入。`;
}

export function keepPrompt(sessionId: string, items: any[]): string {
  return `请看 burrowl 阅读会话 ${sessionId} 里这几条：${items.map((i) => `${i.key} ${i.text}`).join("；")}。值得以后的任务复用的，按 Skill burrowl-work 写成判断或要点（先 search，说的是同一件事就并进已有的），写好后用 context_update 把新条目的 ID 加进那一项的 refs；不值得留的告诉我原因。`;
}

export function openPrompt(sessionId: string): string {
  return `请接回 burrowl 的阅读会话 ${sessionId}：调用 reading_resume(session_id="${sessionId}")，按返回的核对步骤核对约定与文件清单，再用 context_check 提交（附上你当前的理解 understanding）；之后每次调用 burrowl 都带 reading_session="${sessionId}"。`;
}

// 三个状态灯：都正常就不用往下看
export function StatusLights({ status }: { status: any }) {
  if (!status) return null;
  const files = status.files_confirmed;
  const checked = status.checked;
  return (
    <span className="status-lights">
      <Tag tone={files ? "good" : "warn"} title={status.files_confirmed_at ? `上次确认：${status.files_confirmed_at}` : "AI 还没确认过文件清单"}>
        {files ? "文件清单已确认" : status.drift ? `${status.drift} 个文件待 AI 确认` : "文件清单未确认"}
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
      {items && items.length === 0 && <Empty compact icon="search">AI 用 burrowl 时，它的约定、材料和上下文文件会出现在这里。</Empty>}
      {items && items.length > 0 && (
        <ul className={large ? "reading-list big" : "reading-list"}>
          {items.map((s) => (
            <li key={s.session_id}>
              <a href={href("reading", s.session_id)}>
                <span className="reading-purpose">{s.title || <span className="muted">（AI 还没写目的）</span>}</span>
                <ChatTitle chats={s.agent_chats} />
                <span className="reading-meta small-text muted">
                  {large && s.actor ? `${s.agent || s.actor} · ` : ""}约定 {s.items} 项 · 读原件 {s.artifacts_read} · 检索 {s.searches}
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
                  {s.agent || s.actor} · 约定 {s.items} 项 · 文件 {s.files} · 读原件 {s.artifacts_read} · 检索 {s.searches}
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
            约定 v{ws.version} · 约 {ws.tokens} / {ws.budget} token · <Time value={view.started_at} /> 开始，<Time value={view.last_at} /> 最后活动
            {view.forked_from ? <> · 分叉自 <a href={href("reading", view.forked_from)}>{shortId(view.forked_from)}</a></> : null}
            {view.agent ? ` · ${view.agent}` : ""}
          </span>
          <button type="button" className="small" onClick={() => void copyText(openPrompt(sid), "已复制给 AI 的提示")}>复制"接回会话"提示</button>
        </p>
        {!view.agent_session && !view.reports.some((r: any) => r.kind === "compact") && (
          <p className="muted small-text">
            没有收到这个 AI 客户端的钩子：上下文压缩后不会自动核对。发现它只剩摘要、忘了约定时，把上面的"接回会话"提示复制给它；客户端支持钩子的，让 AI 按 <code>burrowl agent-setup --guide</code> 第 5 步配置。
          </p>
        )}
        <SessionLinks view={view} />
      </Panel>

      {view.pending.length > 0 && <PendingPanel sessionId={sid} items={view.pending} onChange={reload} />}

      <AgreementsPanel sessionId={sid} view={view} onChange={reload} />
      <UnderstandingPanel sessionId={sid} view={view} onChange={reload} />
      <SummaryPanel sessionId={sid} view={view} />
      <MaterialsPanel sessionId={sid} view={view} />
      <FilesPanel sessionId={sid} files={view.files} maybe={view.maybe_files ?? []} legacy={view.legacy_handoff} onChange={reload} />

      {/* 其余展开查看 */}
      <ReportsPanel reports={view.reports} understandings={view.understandings ?? []} />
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
            {shared.some((s) => s.may_mix) && <> <Tag tone="warn" title="旧版按进程决定记录归属：这些会话如果同时进行过，读取记录和约定可能互相混入，系统无法事后分开">旧记录可能混入</Tag></>}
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
                <span className="muted small-text">改约定即视为处理</span>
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

// 上次看过时的约定版本（设计稿 18 D-47）：只记在这台浏览器；这次打开期间基准不变，之后的刷新只更新记录
function useSeenVersion(sessionId: string, version: number): number | null {
  const key = `burrowl.reading.seen.${sessionId}`;
  const base = useRef<{ key: string; value: number | null } | null>(null);
  if (base.current?.key !== key) {
    let value: number | null = null;
    try { value = Number(localStorage.getItem(key) ?? NaN); } catch { /* 浏览器不让用本地存储：不突出 */ }
    base.current = { key, value: Number.isFinite(value) ? value : null };
  }
  useEffect(() => {
    try { localStorage.setItem(key, String(version)); } catch { /* 同上 */ }
  }, [key, version]);
  return base.current.value;
}

function AgreementsPanel({ sessionId, view, onChange }: { sessionId: string; view: any; onChange: () => void }) {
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
  const confirm = async (it: any) => {
    try {
      await call("context.confirm", { session_id: sessionId, key: it.key, text: it.text });
    } catch (e: any) {
      toast(e.message, "bad");
    }
    onChange();
  };
  const seen = useSeenVersion(sessionId, ws.version);
  const isNew = (it: any) => seen !== null && it.version > seen && it.source !== "human";
  const dropped: any[] = (ws.dropped ?? []).filter((d: any) => (seen === null || d.version > seen) && !ws.items.some((i: any) => i.kind === d.kind && i.text === d.text));
  const news = seen === null ? 0 : ws.items.filter(isNew).length + dropped.length; // 第一次打开没有"上次"
  const keep: any[] = ws.items.filter((i: any) => i.kept === false);
  const start = (key: string, text: string) => { setEditing(key); setDraft(text); };
  return (
    <Panel
      title={<>约定{news > 0 && <> <Tag tone="warn" title="AI 在你上次打开这一页之后新增、改写或删除的">上次看过后有 {news} 处变化</Tag></>}</>}
      actions={<span className="muted small-text">AI 打开、接回会话和压缩后会重新加载全部约定；你改了，AI 下次调用时会收到通知</span>}
    >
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
      {ws.items.length === 0 && <Empty compact icon="bolt">还没有约定。AI 会把你提的约束、作出的决定和经验教训记在这里；你也可以在下面直接添加。</Empty>}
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
                      {it.confirmed ? (
                        <Tag tone="good" title={it.source === "human" ? SOURCE.human.title : "你确认过现在的文字"}>{it.source === "human" ? SOURCE.human.label : "已确认"}</Tag>
                      ) : (
                        <Tag title={(SOURCE[it.source] ?? SOURCE.ai).title}>{(SOURCE[it.source] ?? SOURCE.ai).label}</Tag>
                      )}
                      {isNew(it) && <Tag tone="warn">新变化</Tag>}
                      {it.corrects && <Tag title="你对 AI 某次理解的纠正">纠正</Tag>}
                      {it.said && <span className="small-text muted">原话："{it.said}"</span>}
                      {it.changed_from && <span className="small-text bad-text">AI 改了你确认过的内容，原来是：{it.changed_from.text}</span>}
                      {it.refs?.length > 0 && <span className="small-text muted"> 依据：{it.refs.map((r: string) => <span key={r}> <IdLink id={r} /></span>)}</span>}
                    </div>
                  )}
                  {editing !== it.key && (
                    <span className="ws-actions">
                      {!it.confirmed && <button type="button" className="link small" title="确认这段文字没错；不确认也不影响 AI" onClick={() => void confirm(it)}>确认</button>}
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
      {dropped.length > 0 && (
        <div className="ws-group">
          <h4>AI 删掉了你确认过的（{dropped.length}）</h4>
          <ul className="reading-items">
            {dropped.map((d) => (
              <li key={`${d.key}@${d.version}`}>
                <code>{d.key}</code><Tag>{KIND_LABEL[d.kind] ?? d.kind}</Tag><span>{d.text}</span>
                <button type="button" className="link small" onClick={() => void edit({ set: [{ kind: d.kind, text: d.text }] }, "已加回")}>加回来</button>
              </li>
            ))}
          </ul>
        </div>
      )}
      {keep.length > 0 && (
        <p className="muted small-text">
          约定随这次任务结束而失效。经验教训和认知里有 {keep.length} 条还没写成判断或要点：{keep.map((i) => i.key).join("、")}。{" "}
          <button type="button" className="link small" onClick={() => void copyText(keepPrompt(sessionId, keep), "已复制给 AI 的提示")}>复制"长期留存"提示</button>
        </p>
      )}
      <form
        className="ws-add"
        onSubmit={(e) => {
          e.preventDefault();
          if (!newText.trim()) return;
          void edit({ set: [{ kind: newKind, text: newText.trim() }] }, "已添加").then(() => setNewText(""));
        }}
      >
        <select aria-label="类型" value={newKind} onChange={(e) => setNewKind(e.target.value)}>
          {KIND_ORDER.filter((k) => k !== "finding").map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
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

// AI 当前的理解（设计稿 18 §H4）：AI 自述，只给人看；人的纠正成为一条约定，由约定带回给 AI
function UnderstandingPanel({ sessionId, view, onChange }: { sessionId: string; view: any; onChange: () => void }) {
  const all: any[] = view.understandings ?? [];
  const latest = all[0];
  const beforeCompact = all.find((u) => u.after_boundary !== latest?.after_boundary); // 默认和压缩前的最后一份对照
  const [other, setOther] = useState<string | null>(null);
  const [fix, setFix] = useState("");
  const [kind, setKind] = useState("constraint");
  const old = other === "" ? undefined : all.find((u) => u.id === (other ?? beforeCompact?.id));
  const rows = UNDERSTANDING.filter(([k]) => latest?.body[k] || old?.body[k]);
  const submit = async () => {
    try {
      await call("context.edit", { session_id: sessionId, set: [{ kind, text: fix.trim(), corrects: latest.id }] });
      toast("已记进约定，AI 下次调用时会收到通知");
      setFix("");
      onChange();
    } catch (e: any) {
      toast(e.message, "bad");
    }
  };
  return (
    <Panel title="AI 当前的理解" actions={<span className="muted small-text">AI 自述，只给你看，不会回到它的上下文</span>}>
      {!latest ? (
        <Empty compact icon="search">AI 还没有说明它现在怎么理解这个任务。它会在接回会话后核对时、重要决定变化时写。</Empty>
      ) : (
        <>
          <p className="muted small-text">
            <Time value={latest.at} /> {latest.via === "check" ? "核对时写的" : "随约定写的"}
            {all.length > 1 && (
              <> · 对照{" "}
                <select aria-label="对照哪一份" value={old?.id ?? ""} onChange={(e) => setOther(e.target.value)}>
                  <option value="">不对照</option>
                  {all.slice(1).map((u) => <option key={u.id} value={u.id}>{new Date(u.at).toLocaleString()}{u.id === beforeCompact?.id ? "（压缩、恢复之前）" : ""}</option>)}
                </select>
              </>
            )}
          </p>
          <table className="kv understanding">
            {old && <thead><tr><th /><th>现在</th><th>之前</th></tr></thead>}
            <tbody>
              {rows.map(([k, label]) => (
                <tr key={k}>
                  <th>{label}{old && latest.body[k] !== old.body[k] && <> <Tag tone="warn">不同</Tag></>}</th>
                  <td>{latest.body[k] || <span className="muted">（没写）</span>}</td>
                  {old && <td className="muted">{old.body[k] || "（没写）"}</td>}
                </tr>
              ))}
            </tbody>
          </table>
          {latest.corrections.length > 0 && <p className="small-text">你已纠正：{latest.corrections.join("、")}（见上面的约定）</p>}
          <form className="ws-add" onSubmit={(e) => { e.preventDefault(); if (fix.trim()) void submit(); }}>
            <select aria-label="纠正记成" value={kind} onChange={(e) => setKind(e.target.value)}>
              <option value="constraint">{KIND_LABEL.constraint}</option>
              <option value="decision">{KIND_LABEL.decision}</option>
            </select>
            <input aria-label="纠正" placeholder="哪里理解错了？写正确的说法，会成为一条约定" value={fix} maxLength={300} onChange={(e) => setFix(e.target.value)} />
            <button type="submit">纠正</button>
          </form>
        </>
      )}
    </Panel>
  );
}

// 压缩摘要（设计稿 18 D-70）：客户端压缩后交给钩子的那份，AI 实际带着它继续；只给人看，默认和约定并排对照
function SummaryPanel({ sessionId, view }: { sessionId: string; view: any }) {
  const all: any[] = view.summaries ?? [];
  const [open, setOpen] = useState(false);
  const [chosen, setChosen] = useState("");
  const [against, setAgainst] = useState("agreements");
  const current = all.find((s) => s.id === chosen) ?? all[0];
  const last = [...view.reports].reverse().find((r: any) => r.kind === "compact" && r.reason !== "resume");
  // 摘要和边界由两条钩子先后记下，差两分钟以内算同一次压缩
  const missing = last && (!all[0] || Date.parse(last.at) - Date.parse(all[0].at) > 120_000);
  const label = (s: any) => `${new Date(s.at).toLocaleString()}（${s.chars} 字）`;
  return (
    <details className="panel reading-more" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>压缩摘要（{all.length}）{missing ? " · 最近一次压缩没有收到" : ""}</summary>
      <p className="muted small-text">客户端压缩时写的摘要，AI 带着它继续工作。只给你看，burrowl 不会再放回它的上下文；对照约定，看有没有漏掉或走样的。</p>
      {missing && (
        <p className="small-text">
          <Tag tone="warn">没有摘要</Tag> <Time value={last.at} /> 的压缩没有收到摘要：客户端没有提供，或钩子还是旧的（没有 <code>post-compact</code>），也可能在设置里关掉了。让 AI 运行 <code>burrowl agent-setup --guide</code>，按第 5 步核对。
        </p>
      )}
      {!last && all.length === 0 && <p className="muted small-text">还没有收到过压缩摘要。</p>}
      {current && (
        <>
          <p className="small-text">
            <select aria-label="看哪一份摘要" value={current.id} onChange={(e) => setChosen(e.target.value)}>
              {all.map((s) => <option key={s.id} value={s.id}>{label(s)}</option>)}
            </select>{" "}
            对照{" "}
            <select aria-label="摘要对照" value={against} onChange={(e) => setAgainst(e.target.value)}>
              <option value="agreements">现在的约定</option>
              {all.filter((s) => s.id !== current.id).map((s) => <option key={s.id} value={s.id}>摘要 {label(s)}</option>)}
              <option value="">不对照</option>
            </select>
          </p>
          {open && (
            <div style={{ display: "flex", flexWrap: "wrap", gap: 12 }}>
              <SummaryText sessionId={sessionId} id={current.id} />
              {against === "agreements" && (
                <div className="file-viewer" style={{ flex: "1 1 320px" }}>
                  <h4>现在的约定（v{view.working_set.version}）</h4>
                  {view.working_set.items.length === 0 && <p className="muted small-text">还没有约定。</p>}
                  <ul className="reading-items">
                    {view.working_set.items.map((i: any) => (
                      <li key={i.key}><Tag>{KIND_LABEL[i.kind] ?? i.kind}</Tag> <code>{i.key}</code> {i.text}</li>
                    ))}
                  </ul>
                </div>
              )}
              {against && against !== "agreements" && against !== current.id && <SummaryText sessionId={sessionId} id={against} />}
            </div>
          )}
        </>
      )}
    </details>
  );
}

function SummaryText({ sessionId, id }: { sessionId: string; id: string }) {
  const [out, error] = useLoad(() => call<any>("reading.summary", { session_id: sessionId, summary_id: id }), [sessionId, id]);
  return (
    <div className="file-viewer" style={{ flex: "1 1 320px" }}>
      {error ? <ErrorBox error={error} /> : !out ? <Loading rows={2} /> : (
        <>
          <p className="muted small-text"><Time value={out.at} /> 收到{out.truncated ? " · 太长，只存了前 512 KB" : ""}</p>
          <pre className="file-text">{out.text}</pre>
        </>
      )}
    </div>
  );
}

// 材料（设计稿 18 §H3）：由系统从记录算出；支撑约定的在前，其次判断引用过的，再是只读过的
const TIERS: [string, string][] = [["agreement", "支撑约定的"], ["cited", "判断引用过的"], ["read", "只读过的"]];
function MaterialsPanel({ sessionId, view }: { sessionId: string; view: any }) {
  const all: any[] = view.materials ?? [];
  const stale = all.filter((m) => m.stale.length > 0).length;
  return (
    <details className="panel reading-more" open={all.length > 0}>
      <summary>材料（{all.length}）{stale > 0 ? ` · ${stale} 份在压缩、恢复之后没重读` : ""}</summary>
      <p className="muted small-text">系统按读取和引用记录算出。AI 接回会话时只拿到索引，用到时再重读原文；它不经过 burrowl 读的东西这里看不到。</p>
      {all.length === 0 && <p className="muted small-text">还没有读过或引用过 burrowl 里的内容。</p>}
      {TIERS.map(([tier, label]) => {
        const items = all.filter((m) => m.tier === tier);
        if (items.length === 0) return null;
        return (
          <div key={tier}>
            <h4>{label}（{items.length}）</h4>
            <ul className="reading-items">
              {items.map((m) => (
                <li key={m.id}>
                  <IdLink id={m.id} name={m.title ?? undefined} />
                  {m.supports.length > 0 && (
                    <span className="small-text">支撑 {m.supports.map((b: string) => <span key={b}>{b.includes("_") ? <IdLink id={b} /> : <code>{b}</code>} </span>)}</span>
                  )}
                  {(m.uses ?? []).map((u: any) => <span key={u.ref} className="small-text" title="AI 自述的用途">用来说明：{u.use}</span>)}
                  {m.times > 0 ? (
                    <span className="muted small-text" title="有读取记录">读了 {m.read.length} 段{m.times > 1 ? `（${m.times} 次）` : ""} · <Time value={m.last_read_at} /></span>
                  ) : (
                    <Tag title="引用了它，但这个会话里没有读原文的记录">没有读取记录</Tag>
                  )}
                  {m.stale.length > 0 && (
                    <>
                      <Tag tone="warn" title="推断：最近一次压缩或恢复之前读的，之后没再读，AI 很可能已不记得原文">边界前读过</Tag>
                      <button type="button" className="link small" onClick={() => void copyText(rereadPrompt(sessionId, m), "已复制给 AI 的提示")}>复制"重读"提示</button>
                    </>
                  )}
                  {m.id.startsWith("art_") && <a className="small-text" href={href("read", m.id)}>阅读</a>}
                </li>
              ))}
            </ul>
          </div>
        );
      })}
    </details>
  );
}

// 压缩报告：每次边界（压缩、恢复、MCP 重启）+ 之后 AI 的核对
function ReportsPanel({ reports, understandings }: { reports: any[]; understandings: any[] }) {
  return (
    <details className="panel reading-more">
      <summary>压缩报告（{reports.length}）</summary>
      {reports.length === 0 && <p className="muted small-text">没有压缩、恢复或 MCP 重启的记录（没装钩子时要靠 AI 自己报告）。</p>}
      <ol className="reading-items reports">
        {[...reports].reverse().map((r) => (
          <li key={r.id}>
            <Time value={r.at} /> <Tag>{REASON[r.reason] ?? r.reason}</Tag>
            <span className="muted small-text">当时约定 v{r.version}{r.kind === "compact" ? " · 由钩子记录" : ""}</span>
            {r.checks.length === 0 ? (
              <Tag tone="warn">AI 未核对</Tag>
            ) : (
              r.checks.map((c: any) => (
                <span key={c.id}>
                  {c.conflicts.length === 0 ? <Tag tone="good">已核对，无问题</Tag> : <Tag tone="bad">报出 {c.conflicts.length} 处冲突</Tag>}
                  {c.note && <span className="small-text"> {c.note}</span>}
                  <span className="muted small-text">（AI 自己的比对）</span>
                  {!understandings.some((u) => u.id === c.id) && <span className="muted small-text"> 这次核对没有说明当前理解</span>}
                </span>
              ))
            )}
          </li>
        ))}
      </ol>
    </details>
  );
}

// agent 自己的文件：AI 或人登记的清单；点"查看"实时读（展开期间每 3 秒刷新），有快照时可切换到快照
function FilesPanel({ sessionId, files, maybe, legacy, onChange }: { sessionId: string; files: any[]; maybe: string[]; legacy: any; onChange: () => void }) {
  const [open, setOpen] = useState<string | null>(null);
  const [path, setPath] = useState("");
  const [kind, setKind] = useState("plan");
  const edit = async (args: any, done: string) => {
    try {
      await call("context.files_edit", { session_id: sessionId, ...args });
      toast(done);
      onChange();
      return true;
    } catch (e: any) {
      toast(e.message, "bad");
      return false;
    }
  };
  const active = files.filter((f) => f.active);
  return (
    <details className="panel reading-more" open={maybe.length > 0 || active.some((f) => f.drift || f.unread)}>
      <summary>agent 自己的文件（{active.length}）{active.some((f) => f.drift) ? " · 有变化" : ""}{maybe.length > 0 ? ` · 可能漏登记 ${maybe.length}` : ""}</summary>
      {files.length === 0 && <p className="muted small-text">AI 还没有登记它用来管理上下文的文件（规则、记忆、计划、进度、交接、对话记录）；你也可以在下面登记。</p>}
      <ul className="reading-items files">
        {files.map((f) => (
          <li key={f.path} className={f.active ? "" : "muted"}>
            <Tag>{FILE_KIND[f.kind] ?? f.kind}</Tag>
            <code className="file-path" title={f.path}>{f.path}</code>
            {f.note && <span className="small-text muted">{f.note}</span>}
            {!f.active && <Tag>已不用</Tag>}
            {f.unread && <Tag tone="warn" title="AI 下次打开或接回会话时会看到，读过后确认；着急就直接在对话里告诉它">你登记的，AI 还没确认</Tag>}
            {f.drift === "missing" && <Tag tone="bad">文件不存在</Tag>}
            {f.drift === "changed" && <Tag tone="warn">确认后有变化</Tag>}
            {f.snapshots.length > 0 && <span className="small-text muted">快照 {f.snapshots.length}</span>}
            <button type="button" className="link small" onClick={() => setOpen(open === f.path ? null : f.path)} aria-expanded={open === f.path}>
              {open === f.path ? "收起" : "查看"}
            </button>
            {f.active && <button type="button" className="link small" title="不再使用；历史保留" onClick={() => void edit({ remove: [f.path] }, "已撤销登记")}>撤销登记</button>}
            {open === f.path && <FileViewer sessionId={sessionId} file={f} />}
          </li>
        ))}
      </ul>
      {maybe.length > 0 && (
        <>
          <h4>可能漏登记（和已登记的文件在同一目录，会话开始后改过）</h4>
          <ul className="reading-items">
            {maybe.map((p) => (
              <li key={p}>
                <code className="file-path">{p}</code>
                <button type="button" className="small" onClick={() => void edit({ add: [{ path: p, kind: guessKind(p) }] }, "已登记")}>登记为{FILE_KIND[guessKind(p)]}</button>
                <button type="button" className="link small" onClick={() => void edit({ remove: [p] }, "不再提示")}>不是，忽略</button>
              </li>
            ))}
          </ul>
        </>
      )}
      <form
        className="ws-add"
        onSubmit={(e) => {
          e.preventDefault();
          const p = path.trim().replace(/^"(.*)"$/, "$1"); // 资源管理器"复制文件地址"带引号
          if (p) void edit({ add: [{ path: p, kind }] }, "已登记，AI 下次接回会话时会看到").then((ok) => { if (ok) setPath(""); });
        }}
      >
        <select aria-label="文件类型" value={kind} onChange={(e) => setKind(e.target.value)}>
          {Object.entries(FILE_KIND).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
        </select>
        <input aria-label="文件路径" placeholder="文件的完整路径，如 D:\项目\PLAN.md" value={path} onChange={(e) => setPath(e.target.value)} />
        <button type="submit">登记文件</button>
      </form>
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
      <summary>检索与写下的判断：参考过 {unread.length} · 写判断 {view.written.length} · 检索 {view.searches.length}</summary>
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
      <summary>约定的历史（{history.length} 次改动，不会加载进 AI 的上下文）</summary>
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
