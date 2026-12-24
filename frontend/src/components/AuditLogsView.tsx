import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { Check, Copy, RefreshCw, Search, X } from "lucide-react";
import { apiClient, isAbortError } from "../api/client";
import type { AuditLogItem, AuditLogListResponse, AuditLogStatus, UserRole } from "../types/api";

const PAGE_SIZE = 50;
const TABS: { id: AuditLogStatus | "all"; label: string }[] = [
  { id: "all", label: "全部" }, { id: "success", label: "成功" },
  { id: "blocked", label: "拦截" }, { id: "error", label: "异常" },
];

export function AuditLogsView({ userRole }: { userRole: UserRole }) {
  const reduced = useReducedMotion();
  const [data, setData] = useState<AuditLogListResponse | null>(null);
  const [status, setStatus] = useState<AuditLogStatus | "all">("all");
  const [server, setServer] = useState("");
  const [agent, setAgent] = useState("");
  const [keyword, setKeyword] = useState("");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<AuditLogItem | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const controller = useRef<AbortController | null>(null);
  const debounce = useRef<number | null>(null);

  const load = useCallback(async () => {
    if (userRole !== "admin") return;
    controller.current?.abort();
    const next = new AbortController();
    controller.current = next;
    setLoading(true); setError("");
    try {
      const response = await apiClient.getAuditLogs({ limit: PAGE_SIZE, offset, server_name: server, caller_agent: agent, keyword: query, ...(status === "all" ? {} : { status }) }, next.signal);
      setData(response);
    } catch (err) {
      if (!isAbortError(err)) setError(err instanceof Error ? err.message : "审计日志加载失败，请重试。");
    } finally {
      if (!next.signal.aborted) setLoading(false);
    }
  }, [userRole, offset, server, agent, query, status]);

  useEffect(() => { void load(); return () => controller.current?.abort(); }, [load]);
  useEffect(() => () => { if (debounce.current !== null) window.clearTimeout(debounce.current); }, []);
  const pageCount = Math.max(1, Math.ceil((data?.total ?? 0) / PAGE_SIZE));
  const currentPage = Math.floor(offset / PAGE_SIZE) + 1;
  const counts = data?.status_counts ?? {};
  const reset = () => { setServer(""); setAgent(""); setKeyword(""); setQuery(""); setStatus("all"); setOffset(0); };
  const setFilter = (fn: () => void) => { fn(); setOffset(0); };
  const options = useMemo(() => ({ servers: data?.available_servers ?? [], agents: data?.available_agents ?? [] }), [data]);

  if (userRole !== "admin") return <section className="rounded-2xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)] p-8 text-center text-sm text-[var(--text-secondary)]">仅管理员可查看审计日志</section>;
  return <div className="space-y-4">
    <header className="flex flex-wrap items-start justify-between gap-3">
      <div><h1 className="text-xl font-semibold tracking-tight text-[var(--text-primary)]">安全审计日志</h1><p className="mt-1 text-xs text-[var(--text-muted)]">防篡改 Append-Only 记录 · 工具调用、阈值变更、工单与审批全链路可追溯</p></div>
      <button type="button" onClick={() => void load()} className="inline-flex h-9 items-center gap-2 rounded-xl border border-[var(--glass-border)] px-3 text-xs font-medium text-[var(--text-secondary)] hover:bg-[var(--surface-hover)]"><RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />刷新</button>
    </header>
    <div role="tablist" aria-label="审计状态筛选" className="inline-flex rounded-full bg-[var(--glass-pill-bg)] p-0.5">
      {TABS.map(tab => { const active = status === tab.id; const n = tab.id === "all" ? data?.total ?? 0 : Object.prototype.hasOwnProperty.call(counts, tab.id) ? counts[tab.id] : 0; return <button key={tab.id} type="button" role="tab" aria-selected={active} onClick={() => { setStatus(tab.id); setOffset(0); }} className={`relative rounded-full px-3 py-1.5 text-xs ${active ? "text-[var(--text-primary)]" : "text-[var(--text-muted)]"}`}>{active && <motion.span layoutId="audit-status-pill" transition={reduced ? { duration: 0 } : { type: "spring", stiffness: 420, damping: 34 }} className="absolute inset-0 rounded-full bg-[var(--surface-hover)]" />}<span className="relative">{tab.label} <span className="font-mono tabular-nums">{n}</span></span></button>; })}
    </div>
    <div className="flex flex-wrap items-center gap-2">
      <select aria-label="来源服务" value={server} onChange={e => setFilter(() => setServer(e.target.value))} className="h-9 max-w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 text-xs text-[var(--text-secondary)]"><option value="">全部服务</option>{options.servers.map(v => <option key={v} value={v}>{v}</option>)}</select>
      <select aria-label="调用主体" value={agent} onChange={e => setFilter(() => setAgent(e.target.value))} className="h-9 max-w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 text-xs text-[var(--text-secondary)]"><option value="">全部主体</option>{options.agents.map(v => <option key={v} value={v}>{v}</option>)}</select>
      <div className="relative min-w-[180px] flex-1"><Search className="absolute left-3 top-2.5 h-3.5 w-3.5 text-[var(--text-muted)]" /><input value={keyword} onChange={e => { const val = e.target.value; setKeyword(val); if (debounce.current !== null) window.clearTimeout(debounce.current); debounce.current = window.setTimeout(() => { setQuery(val); setOffset(0); }, 320); }} onKeyDown={e => { if (e.key === "Enter") { if (debounce.current !== null) window.clearTimeout(debounce.current); setQuery(keyword); setOffset(0); } }} placeholder="搜索审计记录" className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] pl-9 pr-8 text-xs text-[var(--text-primary)] outline-none" />{keyword && <button type="button" aria-label="清空关键词" onClick={() => setFilter(() => { setKeyword(""); setQuery(""); })} className="absolute right-2.5 top-2.5 text-[var(--text-muted)]"><X className="h-3.5 w-3.5" /></button>}</div>
      <button type="button" onClick={reset} className="h-9 rounded-xl px-3 text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)]">重置筛选</button>
    </div>
    {error && <div className="flex items-center justify-between rounded-xl border border-rose-500/20 bg-rose-500/5 px-4 py-3 text-xs text-rose-700 dark:text-rose-200"><span>{error}</span><button type="button" onClick={() => void load()} className="font-medium">重试</button></div>}
    <section className="overflow-hidden rounded-2xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)]">
      {loading && !data ? <div className="p-8 text-center text-xs text-[var(--text-muted)]">正在读取审计记录…</div> : !data?.items.length ? <div className="p-10 text-center text-xs text-[var(--text-muted)]">暂无符合条件的审计记录</div> : <div className="divide-y divide-[var(--glass-hairline)]">{data.items.map(item => <button type="button" key={item.id} onClick={() => setSelected(item)} className="grid w-full min-w-0 grid-cols-1 gap-1.5 px-4 py-3 text-left transition-colors hover:bg-[var(--surface-hover)] sm:grid-cols-[145px_minmax(0,1fr)_130px_100px] sm:items-center sm:gap-3 sm:px-5"><span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">{new Date(item.created_at).toLocaleString()}</span><span className="min-w-0"><span className="flex items-center gap-2"><i className={`h-1.5 w-1.5 shrink-0 rounded-full ${item.status === "success" ? "bg-emerald-500" : item.status === "blocked" ? "bg-amber-500" : "bg-rose-500"}`} /><span className="truncate text-xs font-medium text-[var(--text-primary)]">{item.tool_name}</span><span className="truncate text-[10px] text-[var(--text-muted)]">{item.server_name} · {item.caller_agent}</span></span><span className="mt-1 block truncate pl-3.5 text-[11px] text-[var(--text-muted)]">{item.error_message || item.result_summary || item.args_summary}</span></span><span className="text-[11px] text-[var(--text-secondary)]">{item.status === "success" ? "成功" : item.status === "blocked" ? "拦截" : "异常"}</span><span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">{item.latency_ms} ms</span></button>)}</div>}
      <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--glass-hairline)] px-4 py-3 text-[11px] text-[var(--text-muted)]"><span>第 {currentPage} / {pageCount} 页（共 {data?.total ?? 0} 条）</span><div className="flex gap-2"><button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))} className="rounded-lg px-2.5 py-1 disabled:opacity-35">上一页</button><button type="button" disabled={offset + PAGE_SIZE >= (data?.total ?? 0)} onClick={() => setOffset(offset + PAGE_SIZE)} className="rounded-lg px-2.5 py-1 disabled:opacity-35">下一页</button></div></footer>
    </section>
    <AnimatePresence>{selected && <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className="fixed inset-0 z-[80] flex items-end justify-center bg-black/45 p-0 backdrop-blur-sm sm:items-center sm:p-5" onMouseDown={e => { if (e.target === e.currentTarget) setSelected(null); }}><motion.section initial={reduced ? false : { y: 20, opacity: 0 }} animate={{ y: 0, opacity: 1 }} exit={{ y: 12, opacity: 0 }} className="flex max-h-[88vh] w-full max-w-2xl min-h-0 flex-col overflow-hidden rounded-t-3xl border border-[var(--glass-border)] bg-[var(--surface-primary)] shadow-2xl sm:rounded-3xl"><header className="flex shrink-0 items-center justify-between border-b border-[var(--glass-hairline)] px-5 py-4"><div><h2 className="text-sm font-semibold text-[var(--text-primary)]">审计记录详情</h2><p className="mt-1 font-mono text-[10px] text-[var(--text-muted)]">记录 #{selected.id}</p></div><button type="button" aria-label="关闭详情" onClick={() => setSelected(null)} className="rounded-full p-2 text-[var(--text-muted)]"><X className="h-4 w-4" /></button></header><div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-5 py-4">{([["Trace ID", selected.trace_id], ["调用主体", selected.caller_agent], ["来源服务", selected.server_name], ["工具 / 操作", selected.tool_name], ["状态", selected.status], ["耗时", `${selected.latency_ms} ms`], ["时间", selected.created_at], ["参数摘要", selected.args_summary], ["结果摘要", selected.result_summary], ["错误信息", selected.error_message || "无"]] as const).map(([label, value]) => <div key={label}><div className="mb-1 text-[10px] font-medium text-[var(--text-muted)]">{label}</div><pre className="whitespace-pre-wrap break-all font-mono text-xs text-[var(--text-primary)]">{value}</pre></div>)}</div><footer className="flex shrink-0 justify-end border-t border-[var(--glass-hairline)] px-5 py-3"><button type="button" onClick={() => { void navigator.clipboard?.writeText(selected.trace_id); }} className="inline-flex items-center gap-2 rounded-xl border border-[var(--glass-border)] px-3 py-2 text-xs text-[var(--text-secondary)]">{navigator.clipboard ? <Copy className="h-3.5 w-3.5" /> : <Check className="h-3.5 w-3.5" />}复制 Trace ID</button></footer></motion.section></motion.div>}</AnimatePresence>
  </div>;
}
