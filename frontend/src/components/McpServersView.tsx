import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Blocks,
  BookOpen,
  ClipboardCheck,
  Lock,
  RefreshCw,
  ShieldAlert,
  Wrench,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient } from "../api/client";
import { cn } from "../lib/utils";
import type { McpServerName, McpServerStatusItem } from "../types/api";
import { LiquidGlassCard } from "./fx/LiquidGlassCard";
import { NumberTicker } from "./fx/NumberTicker";
import { RippleButton } from "./fx/RippleButton";
import { Badge } from "./ui/badge";
import { Skeleton } from "./ui/skeleton";
import { Switch } from "./ui/switch";

interface McpServersViewProps {
  onStatusChanged: () => void;
}

const SERVER_META: Record<
  McpServerName,
  {
    title: string;
    plane: string;
    icon: typeof Activity;
    iconClass: string;
  }
> = {
  "telemetry-mcp": {
    title: "设备遥测与告警服务",
    plane: "TELEMETRY PLANE",
    icon: Activity,
    iconClass:
      "border-sky-500/25 bg-sky-500/10 text-sky-600 dark:text-sky-400",
  },
  "knowledge-mcp": {
    title: "工业 SOP 知识检索服务",
    plane: "KNOWLEDGE RAG PLANE",
    icon: BookOpen,
    iconClass:
      "border-emerald-500/25 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400",
  },
  "workorder-mcp": {
    title: "受控工单与停机审批服务",
    plane: "GUARDED WRITE PLANE",
    icon: ClipboardCheck,
    iconClass:
      "border-amber-500/25 bg-amber-500/10 text-amber-600 dark:text-amber-400",
  },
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
        toast.success(`MCP 模块状态已同步：${online}/${res.servers.length} 在线`);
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
        `MCP 模块 ${res.server_name} 已切换为「${res.enabled ? "在线运行" : "休眠隔离"}」`,
        {
          description: res.enabled
            ? "权限网关与健康探针已恢复该模块的工具调度。"
            : "依赖调用将返回 503 MCP_SERVER_DISABLED，调用链记录拦截审计。",
        },
      );
      await loadServers(false);
      onStatusChanged();
    } catch (err) {
      if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error("切换 MCP 模块状态失败");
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
  const totalTools = servers.reduce((acc, s) => acc + s.tools.length, 0);

  return (
    <div className="space-y-4 sm:space-y-5">
      {/* Architecture Header */}
      <LiquidGlassCard elevated className="p-4 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <Blocks className="h-4 w-4 shrink-0 text-[#0071e3] dark:text-[#0a84ff]" />
            <div>
              <h2 className="text-[15px] sm:text-base font-semibold tracking-tight text-[var(--text-primary)]">
                MCP 工具服务热插拔中心
              </h2>
              <p className="text-xs text-[var(--text-muted)]">
                实时管控 3 个标准 Model Context Protocol 工具平面与最小权限隔离
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Badge
              variant={onlineCount === servers.length && servers.length > 0 ? "ok" : "warn"}
              className="font-mono"
            >
              在线 <NumberTicker value={onlineCount} />/{servers.length || 3}
            </Badge>
            <Badge variant="neutral" className="font-mono">
              暴露工具 <NumberTicker value={totalTools} /> 个
            </Badge>
            <RippleButton
              variant="glass"
              size="sm"
              aria-label="刷新 MCP 模块状态"
              onClick={() => void loadServers(true)}
              disabled={loading}
            >
              <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
              刷新
            </RippleButton>
          </div>
        </div>
      </LiquidGlassCard>

      {errorMsg && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-4 py-3 text-xs text-rose-700 dark:text-rose-200">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>{errorMsg}</span>
          </div>
          <RippleButton variant="glass" size="xs" onClick={() => void loadServers(true)}>
            重试加载
          </RippleButton>
        </div>
      )}

      {/* 3 Calm, Architectural Glass Modules */}
      {loading && servers.length === 0 ? (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-[268px]" />
          ))}
        </div>
      ) : servers.length === 0 ? (
        <LiquidGlassCard className="p-10 text-center text-xs text-[var(--text-muted)]">
          暂无已注册的 MCP 工具服务。
        </LiquidGlassCard>
      ) : (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          {servers.map((srv) => {
            const meta = SERVER_META[srv.server_name];
            const ServerIcon = meta.icon;
            const isBusy = Boolean(togglingServers[srv.server_name]);
            const isReadOnly = srv.access_level === "read_only";

            return (
              <LiquidGlassCard
                key={srv.server_name}
                elevated={srv.enabled}
                className={cn(
                  "p-5 transition-opacity duration-200",
                  !srv.enabled && "opacity-70 grayscale-[40%]",
                )}
              >
                <div className="flex h-full flex-col justify-between">
                  <div>
                    <div className="flex items-start justify-between gap-3">
                      <div className="flex items-center gap-3 min-w-0">
                        <div
                          className={cn(
                            "flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border",
                            srv.enabled
                              ? meta.iconClass
                              : "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-muted)]",
                          )}
                        >
                          <ServerIcon className="h-4 w-4" />
                        </div>
                        <div className="min-w-0">
                          <div className="text-[10px] font-medium tracking-wider text-[var(--text-muted)]">
                            {meta.plane}
                          </div>
                          <div className="truncate font-mono text-sm font-semibold text-[var(--text-primary)]">
                            {srv.server_name}
                          </div>
                          <div className="text-xs text-[var(--text-secondary)]">
                            {meta.title}
                          </div>
                        </div>
                      </div>

                      <div className="flex flex-col items-end gap-1 shrink-0">
                        <Switch
                          checked={srv.enabled}
                          disabled={isBusy}
                          aria-label={`切换 ${srv.server_name} 热插拔状态`}
                          onCheckedChange={(checked) => void handleToggle(srv, checked)}
                        />
                        <span className="font-mono text-[10px] text-[var(--text-muted)]">
                          {isBusy ? "同步中…" : srv.enabled ? "ONLINE" : "STANDBY"}
                        </span>
                      </div>
                    </div>

                    <div className="mt-4 flex flex-wrap items-center gap-1.5">
                      <Badge variant={srv.enabled ? "ok" : "neutral"}>
                        <span
                          className={cn(
                            "h-1.5 w-1.5 rounded-full",
                            srv.enabled ? "bg-emerald-500" : "bg-slate-400",
                          )}
                        />
                        {srv.enabled ? "在线运行" : "已休眠"}
                      </Badge>

                      <Badge variant={isReadOnly ? "info" : "warn"}>
                        {isReadOnly ? (
                          <>
                            <Lock className="h-3 w-3" />
                            只读隔离
                          </>
                        ) : (
                          <>
                            <ShieldAlert className="h-3 w-3" />
                            读写受控 + 人工审批
                          </>
                        )}
                      </Badge>
                    </div>

                    <p className="mt-3 text-xs leading-relaxed text-[var(--text-secondary)]">
                      {srv.description}
                    </p>

                    {!srv.enabled && (
                      <div className="mt-3 rounded-lg border border-[var(--semantic-warn-border)] bg-[var(--semantic-warn-soft)] px-3 py-2 text-[11px] text-amber-800 dark:text-amber-200">
                        模块已热拔除：依赖调用将返回{" "}
                        <span className="font-mono font-medium">503 MCP_SERVER_DISABLED</span>
                      </div>
                    )}
                  </div>

                  <div className="mt-4 border-t border-[var(--glass-hairline)] pt-3.5">
                    <div className="mb-2 flex items-center justify-between text-[11px]">
                      <span className="inline-flex items-center gap-1 font-medium text-[var(--text-secondary)]">
                        <Wrench className="h-3 w-3 text-[var(--text-muted)]" />
                        暴露工具
                      </span>
                      <span className="font-mono tabular-nums text-[var(--text-muted)]">
                        {srv.tools.length} 个
                      </span>
                    </div>
                    <div className="flex min-h-[60px] flex-wrap content-start gap-1.5">
                      {srv.tools.map((tool) => (
                        <span
                          key={tool}
                          className="inline-flex items-center rounded-lg border border-[var(--glass-hairline)] bg-[var(--glass-code-bg)] px-2 py-1 font-mono text-[11px] text-[var(--text-primary)]"
                        >
                          {tool}
                        </span>
                      ))}
                    </div>
                  </div>
                </div>
              </LiquidGlassCard>
            );
          })}
        </div>
      )}
    </div>
  );
}
