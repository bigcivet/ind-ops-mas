import { useCallback, useEffect, useState } from "react";
import {
  Activity,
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
import type { BeamTone } from "./fx/BorderBeam";
import { LiquidGlassCard, type GlassTone } from "./fx/LiquidGlassCard";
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
    tone: GlassTone;
    beamTone: BeamTone;
    iconAura: string;
    topGlow: string;
  }
> = {
  "telemetry-mcp": {
    title: "设备遥测与告警服务",
    plane: "REALTIME TELEMETRY PLANE",
    icon: Activity,
    tone: "blue",
    beamTone: "blue",
    iconAura:
      "border-sky-400/45 bg-gradient-to-br from-sky-400/25 to-blue-600/20 text-sky-600 dark:text-sky-300 shadow-[0_0_24px_rgba(56,189,248,0.28)]",
    topGlow: "from-sky-400/25 via-cyan-400/10 to-transparent",
  },
  "knowledge-mcp": {
    title: "工业 SOP 知识检索服务",
    plane: "SOP KNOWLEDGE RAG PLANE",
    icon: BookOpen,
    tone: "emerald",
    beamTone: "emerald",
    iconAura:
      "border-emerald-400/45 bg-gradient-to-br from-emerald-400/25 to-teal-600/20 text-emerald-600 dark:text-emerald-300 shadow-[0_0_24px_rgba(52,211,153,0.28)]",
    topGlow: "from-emerald-400/25 via-teal-400/10 to-transparent",
  },
  "workorder-mcp": {
    title: "受控工单与停机审批服务",
    plane: "GUARDED HITL WRITE PLANE",
    icon: ClipboardCheck,
    tone: "amber",
    beamTone: "amber",
    iconAura:
      "border-amber-400/45 bg-gradient-to-br from-amber-400/25 to-orange-500/20 text-amber-600 dark:text-amber-300 shadow-[0_0_24px_rgba(251,191,36,0.28)]",
    topGlow: "from-amber-400/25 via-orange-400/10 to-transparent",
  },
};

export function McpServersView({ onStatusChanged }: McpServersViewProps) {
  const [servers, setServers] = useState<McpServerStatusItem[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [togglingServers, setTogglingServers] = useState<Record<string, boolean>>({});

  const loadServers = useCallback(async (manual = false) => {
    setLoading(true);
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
        `MCP 模块 ${res.server_name} 已热插拔切换为「${res.enabled ? "在线运行" : "休眠隔离"}」`,
        {
          description: res.enabled
            ? "权限网关与健康探针已即时恢复该模块的工具调度。"
            : "依赖该模块的接口将返回 503 MCP_SERVER_DISABLED，调用链将记录拦截审计。",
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
    <div className="space-y-5">
      {/* Architecture Summary Glass Strip */}
      <LiquidGlassCard elevated spotlight className="p-5 sm:p-6">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-3.5">
            <span className="flex h-10 w-10 items-center justify-center rounded-2xl border border-sky-400/40 bg-sky-500/15 text-sky-600 dark:text-sky-300 shadow-[0_0_20px_rgba(56,189,248,0.22)]">
              <Blocks className="h-5 w-5" />
            </span>
            <div>
              <h2 className="text-base font-semibold tracking-tight text-[var(--text-primary)]">
                MCP 硬件模块化热插拔中心（Model Context Protocol）
              </h2>
              <p className="mt-0.5 text-xs text-[var(--text-muted)]">
                独立管控 3 个标准 MCP 工具平面 · 热拔除后模块进入雾化休眠并返回 503 MCP_SERVER_DISABLED
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Badge
              variant={onlineCount === servers.length && servers.length > 0 ? "ok" : "warn"}
              className="font-mono px-3 py-1"
            >
              在线模块 <NumberTicker value={onlineCount} />/{servers.length || 3}
            </Badge>
            <Badge variant="neutral" className="font-mono px-3 py-1">
              暴露工具 <NumberTicker value={totalTools} /> 个
            </Badge>
            <RippleButton
              variant="glass"
              size="sm"
              onClick={() => void loadServers(true)}
              disabled={loading}
            >
              <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
              刷新状态
            </RippleButton>
          </div>
        </div>
      </LiquidGlassCard>

      {/* 3 Hardware-Like Liquid Glass Modules */}
      {loading && servers.length === 0 ? (
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-3">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-[310px]" />
          ))}
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-3">
          {servers.map((srv) => {
            const meta = SERVER_META[srv.server_name];
            const ServerIcon = meta.icon;
            const isBusy = Boolean(togglingServers[srv.server_name]);
            const isReadOnly = srv.access_level === "read_only";

            return (
              <LiquidGlassCard
                key={srv.server_name}
                elevated={srv.enabled}
                spotlight={srv.enabled}
                tilt={srv.enabled}
                beam={srv.enabled}
                beamTone={meta.beamTone}
                beamDuration={8.5}
                tone={srv.enabled ? meta.tone : "default"}
                className={cn(
                  "overflow-hidden p-6 transition-all duration-300",
                  !srv.enabled && "grayscale-[55%] opacity-75",
                )}
              >
                {/* Ambient optical top sheen inside module */}
                {srv.enabled && (
                  <div
                    aria-hidden="true"
                    className={cn(
                      "pointer-events-none absolute -top-14 inset-x-0 h-32 bg-gradient-to-b blur-2xl opacity-70",
                      meta.topGlow,
                    )}
                  />
                )}

                <div className="relative z-10 flex h-full flex-col justify-between">
                  <div>
                    {/* Header: Optical Icon + Name + Physical Switch */}
                    <div className="flex items-start justify-between gap-3">
                      <div className="flex items-center gap-3.5 min-w-0">
                        <div
                          className={cn(
                            "flex h-12 w-12 shrink-0 items-center justify-center rounded-2xl border backdrop-blur-md transition-all",
                            srv.enabled
                              ? meta.iconAura
                              : "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-muted)]",
                          )}
                        >
                          <ServerIcon className="h-5 w-5" />
                        </div>
                        <div className="min-w-0">
                          <div className="text-[10px] font-semibold tracking-wider text-[var(--text-muted)]">
                            {meta.plane}
                          </div>
                          <div className="mt-0.5 truncate font-mono text-[15px] font-bold text-[var(--text-primary)]">
                            {srv.server_name}
                          </div>
                          <div className="text-xs text-[var(--text-secondary)]">
                            {meta.title}
                          </div>
                        </div>
                      </div>

                      <div className="flex flex-col items-end gap-1.5 shrink-0">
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

                    {/* Live LED + Access Level Pills */}
                    <div className="mt-5 flex flex-wrap items-center gap-2">
                      <Badge variant={srv.enabled ? "ok" : "neutral"}>
                        <span className="relative flex h-2 w-2">
                          {srv.enabled && (
                            <span className="animate-pulse-ring absolute inline-flex h-full w-full rounded-full bg-emerald-400" />
                          )}
                          <span
                            className={cn(
                              "relative inline-flex h-2 w-2 rounded-full",
                              srv.enabled ? "bg-emerald-400" : "bg-slate-400",
                            )}
                          />
                        </span>
                        {srv.enabled ? "在线运行" : "雾化休眠"}
                      </Badge>

                      <Badge variant={isReadOnly ? "info" : "warn"}>
                        {isReadOnly ? (
                          <>
                            <Lock className="h-3 w-3" />
                            只读隔离 (read_only)
                          </>
                        ) : (
                          <>
                            <ShieldAlert className="h-3 w-3" />
                            受控读写 + 人工审批
                          </>
                        )}
                      </Badge>
                    </div>

                    <p className="mt-4 text-xs leading-relaxed text-[var(--text-secondary)]">
                      {srv.description}
                    </p>

                    {!srv.enabled && (
                      <div className="mt-3.5 rounded-xl border border-[var(--semantic-warn-border)] bg-[var(--semantic-warn-soft)] px-3 py-2 text-[11px] text-amber-800 dark:text-amber-200">
                        模块已热拔除：依赖调用将返回{" "}
                        <span className="font-mono font-semibold">503 MCP_SERVER_DISABLED</span>
                      </div>
                    )}
                  </div>

                  {/* Exposed Tool Chip Matrix */}
                  <div className="mt-5 border-t border-[var(--glass-border)] pt-4">
                    <div className="mb-2.5 flex items-center justify-between text-[11px]">
                      <span className="inline-flex items-center gap-1.5 font-medium text-[var(--text-secondary)]">
                        <Wrench className="h-3 w-3 text-[var(--text-muted)]" />
                        暴露工具芯片矩阵
                      </span>
                      <span className="font-mono tabular-nums text-[var(--text-muted)]">
                        {srv.tools.length} 个工具
                      </span>
                    </div>
                    <div className="flex min-h-[68px] flex-wrap content-start gap-1.5">
                      {srv.tools.map((tool) => (
                        <span
                          key={tool}
                          className="inline-flex items-center rounded-xl border border-[var(--glass-border)] bg-[var(--glass-code-bg)]/75 px-2.5 py-1 font-mono text-[11px] text-[var(--text-primary)] backdrop-blur-md"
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
