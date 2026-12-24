import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { motion, useReducedMotion } from "motion/react";
import { Check, Copy, RefreshCw, Search, X } from "lucide-react";
import { toast } from "sonner";
import { apiClient, isAbortError } from "../api/client";
import type {
  AuditLogItem,
  AuditLogListResponse,
  AuditLogStatus,
  UserRole,
} from "../types/api";
import { GhostSelect, type GhostSelectOption } from "./ui/ghost-select";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "./ui/dialog";

const PAGE_SIZE = 50;

const STATUS_TABS: Array<{ id: AuditLogStatus | "all"; label: string }> = [
  { id: "all", label: "全部" },
  { id: "success", label: "成功" },
  { id: "blocked", label: "拦截" },
  { id: "error", label: "异常" },
];

function formatTimestamp(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString();
}

function statusLabel(status: AuditLogStatus): string {
  if (status === "success") return "成功";
  if (status === "blocked") return "拦截";
  return "异常";
}

function statusDotClass(status: AuditLogStatus): string {
  if (status === "success") return "bg-emerald-500";
  if (status === "blocked") return "bg-amber-500";
  return "bg-rose-500";
}

export function AuditLogsView({ userRole }: { userRole: UserRole }) {
  const prefersReduced = useReducedMotion();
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
  const [copied, setCopied] = useState(false);

  const controllerRef = useRef<AbortController | null>(null);
  const debounceRef = useRef<number | null>(null);
  const copiedTimerRef = useRef<number | null>(null);

  const load = useCallback(async () => {
    if (userRole !== "admin") return;

    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    setLoading(true);
    setError("");

    try {
      const response = await apiClient.getAuditLogs(
        {
          limit: PAGE_SIZE,
          offset,
          server_name: server,
          caller_agent: agent,
          keyword: query,
          ...(status === "all" ? {} : { status }),
        },
        controller.signal,
      );
      setData(response);
    } catch (requestError) {
      if (!isAbortError(requestError)) {
        setError(
          requestError instanceof Error
            ? requestError.message
            : "审计日志加载失败，请重试。",
        );
      }
    } finally {
      if (controllerRef.current === controller) {
        controllerRef.current = null;
      }
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [agent, offset, query, server, status, userRole]);

  useEffect(() => {
    void load();
    return () => controllerRef.current?.abort();
  }, [load]);

  useEffect(
    () => () => {
      if (debounceRef.current !== null) window.clearTimeout(debounceRef.current);
      if (copiedTimerRef.current !== null) window.clearTimeout(copiedTimerRef.current);
    },
    [],
  );

  const options = useMemo(() => {
    const servers: GhostSelectOption[] = [
      { value: "", label: "全部服务" },
      ...(data?.available_servers ?? []).map((value) => ({ value, label: value })),
    ];
    const agents: GhostSelectOption[] = [
      { value: "", label: "全部主体" },
      ...(data?.available_agents ?? []).map((value) => ({ value, label: value })),
    ];
    return { servers, agents };
  }, [data?.available_agents, data?.available_servers]);

  const counts = data?.status_counts ?? {};
  const allCount = Object.entries(counts).reduce(
    (total, [, count]) => total + (typeof count === "number" ? count : 0),
    0,
  );
  const pageCount = Math.max(1, Math.ceil((data?.total ?? 0) / PAGE_SIZE));
  const currentPage = Math.floor(offset / PAGE_SIZE) + 1;

  const resetFilters = () => {
    if (debounceRef.current !== null) {
      window.clearTimeout(debounceRef.current);
      debounceRef.current = null;
    }
    setServer("");
    setAgent("");
    setKeyword("");
    setQuery("");
    setStatus("all");
    setOffset(0);
  };

  const clearKeyword = () => {
    if (debounceRef.current !== null) {
      window.clearTimeout(debounceRef.current);
      debounceRef.current = null;
    }
    setKeyword("");
    setQuery("");
    setOffset(0);
  };

  const selectStatus = (nextStatus: AuditLogStatus | "all") => {
    setStatus(nextStatus);
    setOffset(0);
  };

  const selectServer = (value: string) => {
    setServer(value);
    setOffset(0);
  };

  const selectAgent = (value: string) => {
    setAgent(value);
    setOffset(0);
  };

  const handleKeywordChange = (value: string) => {
    setKeyword(value);
    if (debounceRef.current !== null) window.clearTimeout(debounceRef.current);
    debounceRef.current = window.setTimeout(() => {
      debounceRef.current = null;
      setQuery(value);
      setOffset(0);
    }, 320);
  };

  const handleKeywordKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key !== "Enter") return;
    if (debounceRef.current !== null) {
      window.clearTimeout(debounceRef.current);
      debounceRef.current = null;
    }
    setQuery(keyword);
    setOffset(0);
  };

  const copyTraceId = async () => {
    if (!selected) return;
    let didCopy = false;

    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(selected.trace_id);
        didCopy = true;
      }
    } catch {
      didCopy = false;
    }

    if (!didCopy) {
      const textarea = document.createElement("textarea");
      textarea.value = selected.trace_id;
      textarea.setAttribute("readonly", "");
      textarea.style.position = "fixed";
      textarea.style.opacity = "0";
      document.body.appendChild(textarea);
      textarea.select();
      try {
        didCopy = document.execCommand("copy");
      } catch {
        didCopy = false;
      }
      document.body.removeChild(textarea);
    }

    if (!didCopy) {
      toast.error("复制失败，请手动选择 Trace ID");
      return;
    }

    setCopied(true);
    toast.success("已复制 Trace ID");
    if (copiedTimerRef.current !== null) window.clearTimeout(copiedTimerRef.current);
    copiedTimerRef.current = window.setTimeout(() => {
      copiedTimerRef.current = null;
      setCopied(false);
    }, 1800);
  };

  if (userRole !== "admin") {
    return (
      <section className="rounded-2xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)] p-8 text-center text-sm text-[var(--text-secondary)]">
        仅管理员可查看审计日志
      </section>
    );
  }

  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h1 className="text-xl font-semibold tracking-tight text-[var(--text-primary)]">
            安全审计日志
          </h1>
          <p className="mt-1 text-xs text-[var(--text-muted)]">
            防篡改 Append-Only 记录 · 工具调用、阈值变更、工单与审批全链路可追溯
          </p>
        </div>
        <button
          type="button"
          onClick={() => void load()}
          disabled={loading}
          className="inline-flex h-9 shrink-0 items-center gap-2 rounded-xl border border-[var(--glass-border)] px-3 text-xs font-medium text-[var(--text-secondary)] transition-colors hover:bg-[var(--surface-hover)] disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          刷新
        </button>
      </header>

      <div
        role="tablist"
        aria-label="审计状态筛选"
        className="inline-flex max-w-full flex-wrap items-center rounded-full bg-[var(--glass-pill-bg)] p-0.5"
      >
        {STATUS_TABS.map((tab) => {
          const active = status === tab.id;
          const count =
            tab.id === "all"
              ? allCount
              : Object.prototype.hasOwnProperty.call(counts, tab.id)
                ? counts[tab.id]
                : 0;

          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => selectStatus(tab.id)}
              className={`relative inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 text-xs transition-colors ${active ? "text-[var(--text-primary)]" : "text-[var(--text-muted)] hover:text-[var(--text-primary)]"}`}
            >
              {active && (
                <motion.span
                  layoutId="audit-status-pill"
                  transition={
                    prefersReduced
                      ? { duration: 0 }
                      : { type: "spring", stiffness: 420, damping: 34 }
                  }
                  aria-hidden="true"
                  className="pointer-events-none absolute inset-0 rounded-full bg-[var(--surface-hover)]"
                />
              )}
              <span className="relative z-10">{tab.label}</span>
              <span className="relative z-10 font-mono text-[10.5px] tabular-nums opacity-75">
                {count}
              </span>
            </button>
          );
        })}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <GhostSelect
          ariaLabel="来源服务"
          value={server}
          options={options.servers}
          onChange={selectServer}
          align="left"
          triggerClassName="border border-[var(--glass-border)] bg-[var(--glass-input-bg)]"
        />
        <GhostSelect
          ariaLabel="调用主体"
          value={agent}
          options={options.agents}
          onChange={selectAgent}
          align="left"
          triggerClassName="border border-[var(--glass-border)] bg-[var(--glass-input-bg)]"
        />

        <div className="relative min-w-[180px] flex-1">
          <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-[var(--text-muted)]" />
          <input
            value={keyword}
            onChange={(event) => handleKeywordChange(event.target.value)}
            onKeyDown={handleKeywordKeyDown}
            placeholder="搜索审计记录"
            aria-label="关键词搜索"
            className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] py-0 pl-9 pr-8 text-xs text-[var(--text-primary)] outline-none placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)]"
          />
          {keyword && (
            <button
              type="button"
              aria-label="清空关键词"
              onClick={clearKeyword}
              className="absolute right-2.5 top-2.5 text-[var(--text-muted)] transition-colors hover:text-[var(--text-primary)]"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>

        <button
          type="button"
          onClick={resetFilters}
          className="h-9 rounded-xl px-3 text-xs text-[var(--text-muted)] transition-colors hover:text-[var(--text-primary)]"
        >
          重置筛选
        </button>
      </div>

      {error && (
        <div className="flex items-center justify-between gap-3 rounded-xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-4 py-3 text-xs text-rose-700 dark:text-rose-200">
          <span>{error}</span>
          <button
            type="button"
            onClick={() => void load()}
            className="shrink-0 font-medium underline-offset-2 hover:underline"
          >
            重试
          </button>
        </div>
      )}

      <section className="overflow-hidden rounded-2xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)]">
        {loading && !data ? (
          <div className="p-8 text-center text-xs text-[var(--text-muted)]">
            正在读取审计记录…
          </div>
        ) : !data?.items.length ? (
          <div className="p-10 text-center text-xs text-[var(--text-muted)]">
            暂无符合条件的审计记录
          </div>
        ) : (
          <div className="divide-y divide-[var(--glass-hairline)]">
            {data.items.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => setSelected(item)}
                className="grid w-full min-w-0 grid-cols-1 gap-1.5 px-4 py-3 text-left transition-colors hover:bg-[var(--surface-hover)] sm:grid-cols-[145px_minmax(0,1fr)_90px_100px] sm:items-center sm:gap-3 sm:px-5"
              >
                <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                  {formatTimestamp(item.created_at)}
                </span>
                <span className="min-w-0">
                  <span className="flex min-w-0 items-center gap-2">
                    <i
                      className={`h-1.5 w-1.5 shrink-0 rounded-full ${statusDotClass(item.status)}`}
                      aria-hidden="true"
                    />
                    <span className="truncate text-xs font-medium text-[var(--text-primary)]">
                      {item.tool_name}
                    </span>
                    <span className="truncate text-[10px] text-[var(--text-muted)]">
                      {item.server_name} · {item.caller_agent}
                    </span>
                  </span>
                  <span className="mt-1 block truncate pl-3.5 text-[11px] text-[var(--text-muted)]">
                    {item.error_message || item.result_summary || item.args_summary}
                  </span>
                </span>
                <span className="text-[11px] text-[var(--text-secondary)]">
                  {statusLabel(item.status)}
                </span>
                <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                  {item.latency_ms} ms
                </span>
              </button>
            ))}
          </div>
        )}

        <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--glass-hairline)] px-4 py-3 text-[11px] text-[var(--text-muted)]">
          <span>
            第 {currentPage} / {pageCount} 页（共 {data?.total ?? 0} 条）
          </span>
          <div className="flex gap-2">
            <button
              type="button"
              disabled={offset === 0 || loading}
              onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
              className="rounded-lg px-2.5 py-1 transition-colors hover:text-[var(--text-primary)] disabled:pointer-events-none disabled:opacity-35"
            >
              上一页
            </button>
            <button
              type="button"
              disabled={offset + PAGE_SIZE >= (data?.total ?? 0) || loading}
              onClick={() => setOffset(offset + PAGE_SIZE)}
              className="rounded-lg px-2.5 py-1 transition-colors hover:text-[var(--text-primary)] disabled:pointer-events-none disabled:opacity-35"
            >
              下一页
            </button>
          </div>
        </footer>
      </section>

      <Dialog
        open={selected !== null}
        onOpenChange={(open) => {
          if (!open) {
            setSelected(null);
            setCopied(false);
          }
        }}
      >
        <DialogContent className="max-h-[88vh] w-[min(92vw,720px)] max-w-[720px] overflow-hidden bg-[var(--surface-elevated)] p-0">
          {selected && (
            <div className="flex h-[88vh] max-h-[88vh] min-h-0 flex-col">
              <DialogHeader className="shrink-0 border-b border-[var(--glass-hairline)] px-5 py-4">
                <DialogTitle className="text-sm">审计记录详情</DialogTitle>
                <DialogDescription className="font-mono text-[10px]">
                  记录 #{selected.id}
                </DialogDescription>
              </DialogHeader>

              <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-5 py-4">
                <DetailField label="Trace ID" value={selected.trace_id} />
                <DetailField label="调用主体" value={selected.caller_agent} />
                <DetailField label="来源服务" value={selected.server_name} />
                <DetailField label="工具 / 操作" value={selected.tool_name} />
                <DetailField label="状态" value={statusLabel(selected.status)} />
                <DetailField label="耗时" value={`${selected.latency_ms} ms`} />
                <DetailField label="时间" value={formatTimestamp(selected.created_at)} />
                <DetailField label="参数摘要" value={selected.args_summary} />
                <DetailField label="结果摘要" value={selected.result_summary} />
                <DetailField label="错误信息" value={selected.error_message || "无"} />
              </div>

              <div className="flex shrink-0 justify-end border-t border-[var(--glass-hairline)] px-5 py-3">
                <button
                  type="button"
                  onClick={() => void copyTraceId()}
                  className="inline-flex items-center gap-2 rounded-xl border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-3 py-2 text-xs text-[var(--text-secondary)] transition-colors hover:bg-[var(--surface-hover)] hover:text-[var(--text-primary)]"
                >
                  {copied ? (
                    <Check className="h-3.5 w-3.5 text-emerald-500" />
                  ) : (
                    <Copy className="h-3.5 w-3.5" />
                  )}
                  {copied ? "已复制" : "复制 Trace ID"}
                </button>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}

function DetailField({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <div className="mb-1 text-[10px] font-medium text-[var(--text-muted)]">
        {label}
      </div>
      <pre className="whitespace-pre-wrap break-all font-mono text-xs text-[var(--text-primary)]">
        {value}
      </pre>
    </div>
  );
}
