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
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "./ui/card";
import { Skeleton } from "./ui/skeleton";
import { Switch } from "./ui/switch";

interface McpServersViewProps {
  onStatusChanged: () => void;
}

const SERVER_META: Record<
  McpServerName,
  {
    title: string;
    role: string;
    icon: typeof Activity;
    accentClass: string;
  }
> = {
  "telemetry-mcp": {
    title: "设备遥测与告警服务",
    role: "实时感知数据平面",
    icon: Activity,
    accentClass: "border-blue-500/35 bg-blue-500/12 text-blue-600 dark:text-blue-400",
  },
  "knowledge-mcp": {
    title: "工业 SOP 知识检索服务",
    role: "RAG 规程出处平面",
    icon: BookOpen,
    accentClass:
      "border-emerald-500/35 bg-emerald-500/12 text-emerald-600 dark:text-emerald-400",
  },
  "workorder-mcp": {
    title: "受控工单与停机审批服务",
    role: "Human-in-the-Loop 写平面",
    icon: ClipboardCheck,
    accentClass: "border-amber-500/35 bg-amber-500/12 text-amber-600 dark:text-amber-400",
  },
};

export function McpServersView({ onStatusChanged }: McpServersViewProps) {
  const [servers, setServers] = useState<McpServerStatusItem[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [togglingName, setTogglingName] = useState<McpServerName | null>(null);

  const loadServers = useCallback(async (manual = false) => {
    setLoading(true);
    try {
      const res = await apiClient.listMcpServers();
      setServers(res.servers);
      if (manual) {
        const online = res.servers.filter((s) => s.enabled).length;
        toast.success(`MCP 服务状态已同步：${online}/${res.servers.length} 在线`);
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
    setTogglingName(server.server_name);
    try {
      const res = await apiClient.toggleMcpServer(server.server_name, nextEnabled);
      toast.success(
        `MCP 服务 ${res.server_name} 已热插拔切换为「${res.enabled ? "在线运行" : "已停用"}」`,
        {
          description: res.enabled
            ? "权限网关与健康探针已同步恢复该服务的工具调度。"
            : "依赖该服务的接口将返回 503 MCP_SERVER_DISABLED，调用链将记录拦截审计。",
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
      setTogglingName(null);
    }
  };

  const onlineCount = servers.filter((s) => s.enabled).length;
  const totalTools = servers.reduce((acc, s) => acc + s.tools.length, 0);

  return (
    <div className="space-y-5">
      {/* Architecture Header Banner */}
      <Card>
        <CardHeader>
          <div>
            <CardTitle>
              <Blocks className="h-4 w-4 text-blue-500 dark:text-blue-400" />
              MCP 工具服务热插拔架构（Model Context Protocol）
            </CardTitle>
            <CardDescription>
              动态管控 3 个标准 MCP Server 的启用/停用与最小权限隔离；任意服务热拔除后，系统自动返回 503 MCP_SERVER_DISABLED 并在调用链留存拦截审计
            </CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge
              variant={onlineCount === servers.length && servers.length > 0 ? "ok" : "warn"}
              className="font-mono tabular-nums"
            >
              在线服务 {onlineCount}/{servers.length || 3}
            </Badge>
            <Badge variant="neutral" className="font-mono tabular-nums">
              暴露工具总计 {totalTools}
            </Badge>
            <Button
              variant="outline"
              size="sm"
              onClick={() => void loadServers(true)}
              disabled={loading}
            >
              <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
              刷新状态
            </Button>
          </div>
        </CardHeader>

        <CardContent>
          {loading && servers.length === 0 ? (
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
              {[0, 1, 2].map((i) => (
                <Skeleton key={i} className="h-64 rounded-xl" />
              ))}
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
              {servers.map((srv) => {
                const meta = SERVER_META[srv.server_name];
                const ServerIcon = meta.icon;
                const isBusy = togglingName === srv.server_name;
                const isReadOnly = srv.access_level === "read_only";

                return (
                  <Card
                    key={srv.server_name}
                    interactive
                    className={cn(
                      "flex flex-col justify-between p-5 transition-all",
                      srv.enabled
                        ? "border-[var(--border-default)]"
                        : "border-dashed border-[var(--border-strong)] opacity-85",
                    )}
                  >
                    <div>
                      {/* Top row: Icon + Name + Radix Switch */}
                      <div className="flex items-start justify-between gap-3">
                        <div className="flex items-center gap-3 min-w-0">
                          <div
                            className={cn(
                              "flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border",
                              srv.enabled
                                ? meta.accentClass
                                : "border-[var(--border-subtle)] bg-[var(--surface-subtle)] text-[var(--text-muted)]",
                            )}
                          >
                            <ServerIcon className="h-5 w-5" />
                          </div>
                          <div className="min-w-0">
                            <div className="truncate font-mono text-sm font-bold text-[var(--text-primary)]">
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
                            {isBusy ? "同步中..." : srv.enabled ? "已启用" : "已停用"}
                          </span>
                        </div>
                      </div>

                      {/* Live LED + Access Level Badges */}
                      <div className="mt-4 flex flex-wrap items-center gap-2">
                        <Badge variant={srv.enabled ? "ok" : "neutral"}>
                          <span className="relative flex h-2 w-2">
                            {srv.enabled && (
                              <span className="animate-pulse-ring absolute inline-flex h-full w-full rounded-full bg-emerald-400" />
                            )}
                            <span
                              className={cn(
                                "relative inline-flex h-2 w-2 rounded-full",
                                srv.enabled ? "bg-emerald-500" : "bg-slate-400",
                              )}
                            />
                          </span>
                          {srv.enabled ? "在线运行" : "已热拔除"}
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
                              读写隔离 + 强制人工审批
                            </>
                          )}
                        </Badge>
                      </div>

                      <p className="mt-3.5 text-xs leading-relaxed text-[var(--text-secondary)]">
                        {srv.description}
                      </p>

                      {!srv.enabled && (
                        <div className="mt-3 rounded-lg border border-[var(--semantic-warn-border)] bg-[var(--semantic-warn-soft)] px-3 py-2 text-[11px] text-amber-800 dark:text-amber-300">
                          当前处于停用隔离状态：调用此服务工具将返回{" "}
                          <span className="font-mono font-semibold">503 MCP_SERVER_DISABLED</span>
                        </div>
                      )}
                    </div>

                    {/* Exposed Tools Section */}
                    <div className="mt-4 border-t border-[var(--border-subtle)] pt-3.5">
                      <div className="mb-2 flex items-center justify-between text-[11px]">
                        <span className="inline-flex items-center gap-1 font-medium text-[var(--text-secondary)]">
                          <Wrench className="h-3 w-3 text-[var(--text-muted)]" />
                          暴露工具清单
                        </span>
                        <span className="font-mono tabular-nums text-[var(--text-muted)]">
                          {srv.tools.length} 个工具
                        </span>
                      </div>
                      <div className="flex min-h-[62px] flex-wrap content-start gap-1.5">
                        {srv.tools.map((tool) => (
                          <span
                            key={tool}
                            className="inline-flex items-center rounded-md border border-[var(--border-subtle)] bg-[var(--surface-code)] px-2 py-1 font-mono text-[11px] text-[var(--text-primary)]"
                          >
                            {tool}
                          </span>
                        ))}
                      </div>
                    </div>
                  </Card>
                );
              })}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
