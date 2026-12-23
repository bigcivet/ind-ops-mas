import { useCallback, useEffect, useMemo, useState } from "react";
import { motion } from "motion/react";
import {
  AlertTriangle,
  ArrowRight,
  BellRing,
  CheckCircle2,
  Cpu,
  Factory,
  RefreshCw,
  ShieldAlert,
  Thermometer,
  Waves,
  Zap,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient } from "../api/client";
import { cn, formatShortTime } from "../lib/utils";
import type {
  AlertItem,
  AlertSeverity,
  DeviceItem,
  DeviceStatus,
  TelemetryPoint,
} from "../types/api";
import { TelemetryChart } from "./TelemetryChart";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "./ui/card";
import { Skeleton } from "./ui/skeleton";

interface DashboardViewProps {
  pendingApprovalCount: number;
  onJumpToCollaborate: (deviceId: string, presetQuery: string) => void;
  onJumpToApprovals: () => void;
  onJumpToMcp: () => void;
}

const STATUS_META: Record<
  DeviceStatus,
  {
    label: string;
    variant: "ok" | "warn" | "danger" | "info" | "neutral";
    dotClass: string;
  }
> = {
  running: { label: "运行中", variant: "ok", dotClass: "bg-emerald-500" },
  idle: { label: "待机", variant: "neutral", dotClass: "bg-slate-400" },
  warning: { label: "预警", variant: "warn", dotClass: "bg-amber-500" },
  fault: { label: "故障", variant: "danger", dotClass: "bg-red-500" },
  maintenance: { label: "维护中", variant: "info", dotClass: "bg-blue-500" },
  offline: { label: "离线", variant: "neutral", dotClass: "bg-slate-500" },
};

const SEVERITY_ORDER: Record<AlertSeverity, number> = {
  critical: 0,
  warning: 1,
  info: 2,
};

const SEVERITY_META: Record<
  AlertSeverity,
  { label: string; variant: "danger" | "warn" | "info"; borderClass: string }
> = {
  critical: {
    label: "严重",
    variant: "danger",
    borderClass: "border-l-red-500",
  },
  warning: {
    label: "预警",
    variant: "warn",
    borderClass: "border-l-amber-500",
  },
  info: {
    label: "提示",
    variant: "info",
    borderClass: "border-l-blue-500",
  },
};

export function DashboardView({
  pendingApprovalCount,
  onJumpToCollaborate,
  onJumpToApprovals,
  onJumpToMcp,
}: DashboardViewProps) {
  const [devices, setDevices] = useState<DeviceItem[]>([]);
  const [alerts, setAlerts] = useState<AlertItem[]>([]);
  const [lineFilter, setLineFilter] = useState<string>("all");
  const [selectedDeviceId, setSelectedDeviceId] = useState<string | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetryPoint[]>([]);
  const [loadingDevices, setLoadingDevices] = useState<boolean>(true);
  const [loadingTelemetry, setLoadingTelemetry] = useState<boolean>(false);
  const [errorBanner, setErrorBanner] = useState<{ code: string; message: string } | null>(
    null,
  );

  const fetchOverview = useCallback(async (manual = false) => {
    setLoadingDevices(true);
    setErrorBanner(null);
    try {
      const [devRes, alertRes] = await Promise.all([
        apiClient.listDevices(),
        apiClient.listAlerts(),
      ]);
      setDevices(devRes.devices);
      setAlerts(alertRes.alerts);
      setSelectedDeviceId((prev) => {
        if (prev && devRes.devices.some((d) => d.device_id === prev)) return prev;
        const prioritized =
          devRes.devices.find((d) => d.status === "fault" || d.status === "warning") ??
          devRes.devices[0];
        return prioritized ? prioritized.device_id : null;
      });
      if (manual) {
        toast.success(`已刷新产线台账：${devRes.devices.length} 台设备，${alertRes.alerts.filter((a) => a.status !== "resolved").length} 条活跃告警`);
      }
    } catch (err) {
      const code = err instanceof ApiClientError ? err.errorCode : "NETWORK_ERROR";
      const message =
        err instanceof Error ? err.message : "加载监控数据失败";
      setErrorBanner({ code, message });
      if (manual) {
        toast.error(`[${code}] ${message}`);
      }
    } finally {
      setLoadingDevices(false);
    }
  }, []);

  useEffect(() => {
    void fetchOverview(false);
  }, [fetchOverview]);

  useEffect(() => {
    if (!selectedDeviceId) {
      setTelemetry([]);
      return;
    }
    let cancelled = false;
    setLoadingTelemetry(true);
    apiClient
      .getDeviceTelemetry(selectedDeviceId, { limit: 30 })
      .then((res) => {
        if (!cancelled) setTelemetry(res.records);
      })
      .catch((err) => {
        if (!cancelled) {
          setTelemetry([]);
          const code = err instanceof ApiClientError ? err.errorCode : "NETWORK_ERROR";
          const message =
            err instanceof Error ? err.message : "加载设备遥测数据失败";
          setErrorBanner({ code, message });
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingTelemetry(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedDeviceId]);

  const lines = useMemo(() => {
    return Array.from(new Set(devices.map((d) => d.line_id))).sort();
  }, [devices]);

  const filteredDevices = useMemo(() => {
    if (lineFilter === "all") return devices;
    return devices.filter((d) => d.line_id === lineFilter);
  }, [devices, lineFilter]);

  const selectedDevice = useMemo(
    () => devices.find((d) => d.device_id === selectedDeviceId) ?? null,
    [devices, selectedDeviceId],
  );

  const activeAlerts = useMemo(() => {
    return alerts
      .filter((a) => a.status !== "resolved")
      .sort((a, b) => {
        const sevDiff = SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity];
        if (sevDiff !== 0) return sevDiff;
        return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
      });
  }, [alerts]);

  const warningOrFaultCount = useMemo(
    () => devices.filter((d) => d.status === "warning" || d.status === "fault").length,
    [devices],
  );

  const criticalAlertCount = useMemo(
    () => activeAlerts.filter((a) => a.severity === "critical").length,
    [activeAlerts],
  );

  return (
    <div className="space-y-5">
      {errorBanner && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-4 py-3 text-xs text-red-700 dark:text-red-300">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>
              <strong className="font-mono">[{errorBanner.code}]</strong> {errorBanner.message}
            </span>
          </div>
          <div className="flex items-center gap-2">
            {errorBanner.code === "MCP_SERVER_DISABLED" && (
              <Button variant="primary" size="sm" onClick={onJumpToMcp}>
                前往 MCP 状态页重新启用
              </Button>
            )}
            <Button variant="outline" size="sm" onClick={() => void fetchOverview(true)}>
              重试刷新
            </Button>
          </div>
        </div>
      )}

      {/* 4 KPI Summary Cards */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Card interactive className="p-4">
          <div className="flex items-start justify-between gap-3">
            <div>
              <p className="text-xs font-medium text-[var(--text-secondary)]">
                接入工业设备总数
              </p>
              <div className="mt-2 font-mono text-3xl font-bold tracking-tight tabular-nums text-[var(--text-primary)]">
                {devices.length}
              </div>
            </div>
            <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-[var(--accent-blue-border)] bg-[var(--accent-blue-soft)] text-blue-600 dark:text-blue-400">
              <Cpu className="h-5 w-5" />
            </div>
          </div>
          <div className="mt-3 flex items-center gap-1.5 text-[11px] text-[var(--text-muted)]">
            <Factory className="h-3.5 w-3.5" />
            <span>覆盖产线：{lines.length > 0 ? lines.join(" / ") : "加载中..."}</span>
          </div>
        </Card>

        <Card interactive className="p-4">
          <div className="flex items-start justify-between gap-3">
            <div>
              <p className="text-xs font-medium text-[var(--text-secondary)]">
                预警 / 故障设备
              </p>
              <div
                className={cn(
                  "mt-2 font-mono text-3xl font-bold tracking-tight tabular-nums",
                  warningOrFaultCount > 0
                    ? "text-red-600 dark:text-red-400"
                    : "text-emerald-600 dark:text-emerald-400",
                )}
              >
                {warningOrFaultCount}
                <span className="ml-1 text-sm font-normal text-[var(--text-muted)]">
                  / {devices.length}
                </span>
              </div>
            </div>
            <div
              className={cn(
                "flex h-10 w-10 items-center justify-center rounded-xl border",
                warningOrFaultCount > 0
                  ? "border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] text-red-600 dark:text-red-400"
                  : "border-[var(--semantic-ok-border)] bg-[var(--semantic-ok-soft)] text-emerald-600 dark:text-emerald-400",
              )}
            >
              <AlertTriangle className="h-5 w-5" />
            </div>
          </div>
          <p className="mt-3 text-[11px] text-[var(--text-muted)]">
            实时监测温升、高频振动与电流越限状态
          </p>
        </Card>

        <Card interactive className="p-4">
          <div className="flex items-start justify-between gap-3">
            <div>
              <p className="text-xs font-medium text-[var(--text-secondary)]">
                活跃未闭环告警
              </p>
              <div
                className={cn(
                  "mt-2 font-mono text-3xl font-bold tracking-tight tabular-nums",
                  activeAlerts.length > 0
                    ? "text-amber-600 dark:text-amber-400"
                    : "text-emerald-600 dark:text-emerald-400",
                )}
              >
                {activeAlerts.length}
              </div>
            </div>
            <div
              className={cn(
                "flex h-10 w-10 items-center justify-center rounded-xl border",
                activeAlerts.length > 0
                  ? "border-[var(--semantic-warn-border)] bg-[var(--semantic-warn-soft)] text-amber-600 dark:text-amber-400"
                  : "border-[var(--semantic-ok-border)] bg-[var(--semantic-ok-soft)] text-emerald-600 dark:text-emerald-400",
              )}
            >
              <BellRing className="h-5 w-5" />
            </div>
          </div>
          <p className="mt-3 text-[11px] text-[var(--text-muted)]">
            含 <span className="font-mono font-medium tabular-nums text-[var(--text-secondary)]">{criticalAlertCount}</span> 条严重级告警 · 支持一键多智能体诊断
          </p>
        </Card>

        <Card
          interactive
          onClick={pendingApprovalCount > 0 ? onJumpToApprovals : undefined}
          className={cn(
            "p-4",
            pendingApprovalCount > 0 && "cursor-pointer",
          )}
        >
          <div className="flex items-start justify-between gap-3">
            <div>
              <p className="text-xs font-medium text-[var(--text-secondary)]">
                待人工审批请求
              </p>
              <div
                className={cn(
                  "mt-2 font-mono text-3xl font-bold tracking-tight tabular-nums",
                  pendingApprovalCount > 0
                    ? "text-blue-600 dark:text-blue-400"
                    : "text-[var(--text-primary)]",
                )}
              >
                {pendingApprovalCount}
              </div>
            </div>
            <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-indigo-500/30 bg-indigo-500/12 text-indigo-600 dark:text-indigo-400">
              <ShieldAlert className="h-5 w-5" />
            </div>
          </div>
          <div className="mt-3 flex items-center justify-between text-[11px] text-[var(--text-muted)]">
            <span>Human-in-the-Loop 受控写隔离</span>
            {pendingApprovalCount > 0 && (
              <span className="inline-flex items-center gap-0.5 font-medium text-blue-600 dark:text-blue-400">
                前往审批 <ArrowRight className="h-3 w-3" />
              </span>
            )}
          </div>
        </Card>
      </div>

      {/* Device Registry Grid */}
      <Card>
        <CardHeader>
          <div>
            <CardTitle>
              <Factory className="h-4 w-4 text-blue-500 dark:text-blue-400" />
              产线设备台账概览
            </CardTitle>
            <CardDescription>
              点击任意设备卡片切换下方交互式遥测趋势图与阈值越限详情
            </CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <div className="inline-flex items-center gap-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-subtle)] p-1">
              <button
                type="button"
                onClick={() => setLineFilter("all")}
                className={cn(
                  "rounded-md px-2.5 py-1 text-xs font-medium transition-all cursor-pointer",
                  lineFilter === "all"
                    ? "bg-[var(--surface-card)] text-[var(--text-primary)] shadow-sm"
                    : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]",
                )}
              >
                全部产线 <span className="font-mono tabular-nums opacity-75">({devices.length})</span>
              </button>
              {lines.map((line) => {
                const count = devices.filter((d) => d.line_id === line).length;
                return (
                  <button
                    key={line}
                    type="button"
                    onClick={() => setLineFilter(line)}
                    className={cn(
                      "rounded-md px-2.5 py-1 font-mono text-xs font-medium transition-all cursor-pointer",
                      lineFilter === line
                        ? "bg-[var(--surface-card)] text-[var(--text-primary)] shadow-sm"
                        : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]",
                    )}
                  >
                    {line} <span className="tabular-nums opacity-75">({count})</span>
                  </button>
                );
              })}
            </div>

            <Button
              variant="outline"
              size="sm"
              onClick={() => void fetchOverview(true)}
              disabled={loadingDevices}
            >
              <RefreshCw className={cn("h-3.5 w-3.5", loadingDevices && "animate-spin")} />
              刷新台账
            </Button>
          </div>
        </CardHeader>

        <CardContent>
          {loadingDevices && devices.length === 0 ? (
            <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-3">
              {[0, 1, 2, 3, 4, 5].map((i) => (
                <Skeleton key={i} className="h-[146px] rounded-xl" />
              ))}
            </div>
          ) : filteredDevices.length === 0 ? (
            <div className="rounded-xl border border-dashed border-[var(--border-default)] py-10 text-center text-xs text-[var(--text-muted)]">
              当前筛选条件下无设备记录。
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-3">
              {filteredDevices.map((dev) => {
                const score = dev.latest_health_score;
                const barColor =
                  score === null
                    ? "bg-slate-500"
                    : score >= 80
                      ? "bg-emerald-500"
                      : score >= 60
                        ? "bg-amber-500"
                        : "bg-red-500";
                const statusInfo = STATUS_META[dev.status];
                const isSelected = dev.device_id === selectedDeviceId;

                return (
                  <div
                    key={dev.device_id}
                    role="button"
                    tabIndex={0}
                    onClick={() => setSelectedDeviceId(dev.device_id)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        setSelectedDeviceId(dev.device_id);
                      }
                    }}
                    className={cn(
                      "group relative rounded-xl border p-4 text-left transition-all duration-150 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500/70",
                      isSelected
                        ? "border-blue-500/70 bg-[var(--accent-blue-soft)]/50 shadow-md shadow-blue-950/15 ring-1 ring-blue-500/30"
                        : "border-[var(--border-subtle)] bg-[var(--surface-elevated)]/70 hover:border-[var(--border-strong)] hover:bg-[var(--surface-hover)]/60",
                    )}
                  >
                    {isSelected && (
                      <div className="pointer-events-none absolute inset-x-6 top-0 h-[2px] rounded-full bg-gradient-to-r from-transparent via-blue-500 to-transparent" />
                    )}

                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <span className="truncate text-sm font-semibold text-[var(--text-primary)]">
                            {dev.name}
                          </span>
                          {isSelected && (
                            <span className="rounded bg-blue-500/15 px-1.5 py-0.5 text-[10px] font-medium text-blue-600 dark:text-blue-300">
                              监控中
                            </span>
                          )}
                        </div>
                        <div className="mt-0.5 flex items-center gap-1.5 font-mono text-[11px] text-[var(--text-muted)]">
                          <span>{dev.device_id}</span>
                          <span>·</span>
                          <span>{dev.line_id}</span>
                          <span>·</span>
                          <span className="truncate">{dev.device_type}</span>
                        </div>
                      </div>

                      <Badge variant={statusInfo.variant} className="shrink-0">
                        <span className={cn("h-1.5 w-1.5 rounded-full", statusInfo.dotClass)} />
                        {statusInfo.label}
                      </Badge>
                    </div>

                    {/* Health Score Progress */}
                    <div className="mt-3.5">
                      <div className="mb-1.5 flex items-center justify-between text-xs">
                        <span className="text-[var(--text-secondary)]">健康度评分</span>
                        <span
                          className={cn(
                            "font-mono font-semibold tabular-nums",
                            score === null
                              ? "text-[var(--text-muted)]"
                              : score >= 80
                                ? "text-emerald-600 dark:text-emerald-400"
                                : score >= 60
                                  ? "text-amber-600 dark:text-amber-400"
                                  : "text-red-600 dark:text-red-400",
                          )}
                        >
                          {score !== null ? `${score.toFixed(1)} / 100` : "暂无采样"}
                        </span>
                      </div>
                      <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--surface-subtle)]">
                        <motion.div
                          initial={false}
                          animate={{
                            width: `${score !== null ? Math.min(100, Math.max(4, score)) : 0}%`,
                          }}
                          transition={{ duration: 0.35, ease: [0.22, 1, 0.36, 1] }}
                          className={cn("h-full rounded-full", barColor)}
                        />
                      </div>
                    </div>

                    {/* Threshold Micro-Tags */}
                    <div className="mt-3 flex flex-wrap items-center gap-1.5 border-t border-[var(--border-subtle)] pt-2.5 font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                      <span className="inline-flex items-center gap-1 rounded bg-[var(--surface-subtle)] px-1.5 py-0.5">
                        <Thermometer className="h-3 w-3 text-red-400" />
                        T≤{dev.temp_threshold}°C
                      </span>
                      <span className="inline-flex items-center gap-1 rounded bg-[var(--surface-subtle)] px-1.5 py-0.5">
                        <Waves className="h-3 w-3 text-amber-400" />
                        V≤{dev.vibration_threshold}mm/s
                      </span>
                      <span className="inline-flex items-center gap-1 rounded bg-[var(--surface-subtle)] px-1.5 py-0.5">
                        <Zap className="h-3 w-3 text-blue-400" />
                        I≤{dev.current_threshold}A
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Bottom Responsive Dual-Column: Recharts Telemetry + Active Alerts Center */}
      <div className="grid grid-cols-1 gap-5 xl:grid-cols-12">
        <div className="xl:col-span-7">
          {selectedDevice ? (
            <TelemetryChart
              device={selectedDevice}
              records={telemetry}
              loading={loadingTelemetry}
            />
          ) : (
            <Card className="flex h-[380px] items-center justify-center p-6 text-xs text-[var(--text-muted)]">
              请选择一台设备查看实时遥测趋势图。
            </Card>
          )}
        </div>

        <div className="xl:col-span-5">
          <Card className="h-full flex flex-col">
            <CardHeader className="pb-3">
              <div>
                <CardTitle>
                  <BellRing className="h-4 w-4 text-amber-500 dark:text-amber-400" />
                  活跃设备告警中心
                </CardTitle>
                <CardDescription>
                  按严重级别自动排序 · 当前共{" "}
                  <span className="font-mono font-semibold tabular-nums text-[var(--text-primary)]">
                    {activeAlerts.length}
                  </span>{" "}
                  条未闭环告警
                </CardDescription>
              </div>
              {activeAlerts.length > 0 && (
                <Badge variant={criticalAlertCount > 0 ? "danger" : "warn"} className="tabular-nums">
                  {activeAlerts.length} 活跃
                </Badge>
              )}
            </CardHeader>

            <CardContent className="flex-1">
              {activeAlerts.length === 0 ? (
                <div className="flex h-[320px] flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-[var(--border-default)] text-center">
                  <CheckCircle2 className="h-8 w-8 text-emerald-500/80" />
                  <p className="text-sm font-medium text-[var(--text-primary)]">
                    当前产线无活跃告警
                  </p>
                  <p className="text-xs text-[var(--text-muted)]">
                    全部接入设备传感器指标处于安全阈值区间
                  </p>
                </div>
              ) : (
                <div className="space-y-3 max-h-[395px] overflow-y-auto pr-1">
                  {activeAlerts.map((alert) => {
                    const sev = SEVERITY_META[alert.severity];
                    return (
                      <div
                        key={alert.alert_id}
                        className={cn(
                          "rounded-xl border border-[var(--border-subtle)] border-l-[3px] bg-[var(--surface-elevated)]/80 p-3.5 transition-colors hover:border-[var(--border-strong)]",
                          sev.borderClass,
                        )}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Badge variant={sev.variant}>{sev.label}</Badge>
                            <Badge variant="mono">{alert.device_id}</Badge>
                            <Badge variant="neutral" className="font-mono text-[11px]">
                              {alert.category}
                            </Badge>
                          </div>
                          <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                            {formatShortTime(alert.created_at)}
                          </span>
                        </div>

                        <p className="mt-2 text-xs leading-relaxed text-[var(--text-primary)]">
                          {alert.message}
                        </p>

                        <div className="mt-3 flex items-center justify-between gap-2 border-t border-[var(--border-subtle)] pt-2.5">
                          <span className="font-mono text-[11px] text-[var(--text-muted)]">
                            产线 {alert.line_id}
                          </span>
                          <Button
                            variant="primary"
                            size="sm"
                            onClick={() =>
                              onJumpToCollaborate(
                                alert.device_id,
                                `${alert.device_id} 触发 ${alert.category} 告警（${alert.message}），请多智能体协同诊断根因、检索 SOP 并起草维修工单`,
                              )
                            }
                          >
                            <span>一键发起协同诊断</span>
                            <ArrowRight className="h-3.5 w-3.5" />
                          </Button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}
