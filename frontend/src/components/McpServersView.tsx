import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  BookOpen,
  ClipboardCheck,
  RefreshCw,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient } from "../api/client";
import { cn } from "../lib/utils";
import type { McpServerName, McpServerStatusItem } from "../types/api";
import { RippleButton } from "./fx/RippleButton";
import { Skeleton } from "./ui/skeleton";
import { Switch } from "./ui/switch";

interface McpServersViewProps {
  onStatusChanged: () => void;
}

const SERVER_META: Record<
  McpServerName,
  {
    title: string;
    icon: typeof Activity;
  }
> = {
  "telemetry-mcp": { title: "设备遥测与告警", icon: Activity },
  "knowledge-mcp": { title: "工业 SOP 知识库", icon: BookOpen },
  "workorder-mcp": { title: "受控工单与审批", icon: ClipboardCheck },
};

export function McpServersView({ onStatusChanged }: McpServersViewProps) {
  const [servers, setServers] = useState<McpServerStatusItem[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [togglingServers, setTogglingServers] = useState<Record<string, boolean>>({});

  const loadServers = useCallback(async (manual = false) => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const res = await apiClient.listMcpServers();
      setServers(res.servers);
      if (manual) {
        const online = res.servers.filter((s) => s.enabled).length;
        toast.success(`MCP 状态已同步：${online}/${res.servers.length} 在线`);
      }
    } catch (err) {
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "加载 MCP 服务状态失败";
      setErrorMsg(msg);
      toast.error(msg);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadServers(false);
  }, [loadServers]);

  const handleToggle = async (server: McpServerStatusItem, nextEnabled: boolean) => {
    const name = server.server_name;
    if (togglingServers[name]) return;

    setTogglingServers((prev) => ({ ...prev, [name]: true }));
    try {
      const res = await apiClient.toggleMcpServer(name, nextEnabled);
      toast.success(
        `${res.server_name} 已${res.enabled ? "启用" : "停用"}`,
        {
          description: res.enabled
            ? "权限网关已恢复工具调度。"
            : "依赖调用将返回 503 MCP_SERVER_DISABLED。",
        },
      );
      await loadServers(false);
      onStatusChanged();
    } catch (err) {
      if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error("切换 MCP 服务状态失败");
      }
    } finally {
      setTogglingServers((prev) => {
        const next = { ...prev };
        delete next[name];
        return next;
      });
    }
  };

  const onlineCount = servers.filter((s) => s.enabled).length;

  return (
    <div className="mx-auto max-w-5xl space-y-6">
      {/* Minimal Editorial Header */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="text-[10.5px] font-medium uppercase tracking-[0.2em] text-[var(--text-muted)]">
            MODEL CONTEXT PROTOCOL
          </div>
          <h2 className="mt-1 text-2xl font-semibold tracking-tight text-[var(--text-primary)]">
            MCP 热插拔模块
          </h2>
        </div>

        <div className="flex items-center gap-3">
          <span className="font-mono text-xs tabular-nums text-[var(--text-muted)]">
            {onlineCount}/{servers.length || 3} 在线
          </span>
          <button
            type="button"
            aria-label="刷新 MCP 模块状态"
            onClick={() => void loadServers(true)}
            disabled={loading}
            className="flex h-7 w-7 items-center justify-center rounded-full text-[var(--text-muted)] hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-40"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
          </button>
        </div>
      </div>

      {errorMsg && (
        <div className="flex items-center justify-between gap-3 rounded-2xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-4 py-3 text-xs text-rose-700 dark:text-rose-200">
          <span>{errorMsg}</span>
          <RippleButton variant="glass" size="xs" onClick={() => void loadServers(true)}>
            重试
          </RippleButton>
        </div>
      )}

      {/* 3 Equal-Height Balanced Hardware Modules */}
      {loading && servers.length === 0 ? (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-[268px] rounded-2xl" />
          ))}
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3 items-stretch">
          {servers.map((srv) => {
            const meta = SERVER_META[srv.server_name];
            const ServerIcon = meta.icon;
            const isBusy = Boolean(togglingServers[srv.server_name]);
            const isReadOnly = srv.access_level === "read_only";

            return (
              <div
                key={srv.server_name}
                className={cn(
                  "liquid-glass-elevated flex h-full flex-col rounded-2xl p-6 shadow-[inset_0_1px_0_rgba(255,255,255,0.06)] transition-opacity duration-200",
                  !srv.enabled && "opacity-60",
                )}
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="flex items-center gap-3 min-w-0">
                    <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-primary)]">
                      <ServerIcon className="h-4 w-4" />
                    </div>
                    <div className="min-w-0">
                      <div className="truncate font-mono text-sm font-semibold text-[var(--text-primary)]">
                        {srv.server_name}
                      </div>
                      <div className="text-xs text-[var(--text-muted)]">
                        {meta.title}
                      </div>
                    </div>
                  </div>

                  <Switch
                    checked={srv.enabled}
                    disabled={isBusy}
                    aria-label={`切换 ${srv.server_name} 热插拔状态`}
                    onCheckedChange={(checked) => void handleToggle(srv, checked)}
                  />
                </div>

                {/* Clean Status + Access Level Line */}
                <div className="mt-4 flex items-center gap-2 text-xs text-[var(--text-secondary)]">
                  <span
                    className={cn(
                      "h-1.5 w-1.5 rounded-full",
                      srv.enabled ? "bg-emerald-500/90" : "bg-zinc-500",
                    )}
                  />
                  <span>{srv.enabled ? "在线" : "已停用"}</span>
                  <span className="text-[var(--text-muted)]">·</span>
                  <span className="text-[var(--text-muted)]">
                    {isReadOnly ? "只读权限" : "写操作人工审批"}
                  </span>
                </div>

                <p className="mt-3 mb-5 text-xs leading-relaxed text-[var(--text-secondary)]">
                  {srv.description}
                </p>

                {/* Aligned Bottom Tools Matrix with Clear Count Header */}
                <div className="mt-auto border-t border-[var(--glass-hairline)] pt-4">
                  <div className="mb-2.5 flex items-center justify-between text-[11px] text-[var(--text-muted)]">
                    <span>暴露工具</span>
                    <span className="font-mono tabular-nums">{srv.tools.length} 项工具</span>
                  </div>
                  <div className="flex min-h-[68px] flex-wrap content-start gap-1.5">
                    {srv.tools.map((tool) => (
                      <span
                        key={tool}
                        className="rounded-lg border border-[var(--glass-hairline)] bg-[var(--glass-code-bg)] px-2.5 py-1 font-mono text-[11px] text-[var(--text-secondary)]"
                      >
                        {tool}
                      </span>
                    ))}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
