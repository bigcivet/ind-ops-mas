import { useCallback, useEffect, useMemo, useState } from "react";
import { motion } from "motion/react";
import {
  AlertTriangle,
  ArrowRight,
  BellRing,
  CheckCircle2,
  ChevronDown,
  Factory,
  RefreshCw,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient } from "../api/client";
import { cn, formatShortTime } from "../lib/utils";
import type {
  AlertItem,
  AlertSeverity,
  DeviceItem,
  DeviceStatus,
  HealthResponse,
  TelemetryPoint,
} from "../types/api";
import { TelemetryChart } from "./TelemetryChart";
import { LiquidGlassCard } from "./fx/LiquidGlassCard";
import { NumberTicker } from "./fx/NumberTicker";
import { RippleButton } from "./fx/RippleButton";
import { Badge } from "./ui/badge";
import { Skeleton } from "./ui/skeleton";

interface DashboardViewProps {
  health: HealthResponse | null;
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
  fault: { label: "故障", variant: "danger", dotClass: "bg-rose-500" },
  maintenance: { label: "维护中", variant: "info", dotClass: "bg-sky-500" },
  offline: { label: "离线", variant: "neutral", dotClass: "bg-slate-500" },
};

const SEVERITY_ORDER: Record<AlertSeverity, number> = {
  critical: 0,
  warning: 1,
  info: 2,
};

const SEVERITY_META: Record<
  AlertSeverity,
  { label: string; variant: "danger" | "warn" | "info"; barClass: string }
> = {
  critical: { label: "严重", variant: "danger", barClass: "bg-rose-500" },
  warning: { label: "预警", variant: "warn", barClass: "bg-amber-500" },
  info: { label: "提示", variant: "info", barClass: "bg-sky-500" },
};

function PlantHealthRing({
  score,
  faultCount,
  totalDevices,
}: {
  score: number;
  faultCount: number;
  totalDevices: number;
}) {
  const radius = 52;
  const circumference = 2 * Math.PI * radius;
  const clamped = Math.min(100, Math.max(0, Number.isFinite(score) ? score : 0));
  const strokeDashoffset = circumference * (1 - clamped / 100);

  const ringStroke =
    clamped >= 80 ? "#10b981" : clamped >= 65 ? "#f59e0b" : "#e11d48";

  return (
    <div className="flex flex-col items-center justify-center">
      <div className="relative flex h-[132px] w-[132px] items-center justify-center">
        <svg viewBox="0 0 124 124" className="h-full w-full -rotate-90">
          <circle
            cx="62"
            cy="62"
            r={radius}
            fill="none"
            stroke="currentColor"
            strokeWidth="5.5"
            className="text-slate-400/20 dark:text-white/10"
          />
          <motion.circle
            cx="62"
            cy="62"
            r={radius}
            fill="none"
            stroke={ringStroke}
            strokeWidth="5.5"
            strokeLinecap="round"
            strokeDasharray={circumference}
            initial={{ strokeDashoffset: circumference }}
            animate={{ strokeDashoffset }}
            transition={{ duration: 0.6, ease: [0.22, 1, 0.36, 1] }}
          />
        </svg>

        <div className="absolute inset-0 flex flex-col items-center justify-center text-center">
          <span className="text-[10px] font-medium text-[var(--text-muted)]">
            全厂健康指数
          </span>
          <div className="mt-0.5 font-mono text-[28px] font-semibold leading-none tracking-tight text-[var(--text-primary)]">
            <NumberTicker value={clamped} decimals={1} />
          </div>
          <span className="mt-1 font-mono text-[10px] text-[var(--text-muted)]">
            / 100
          </span>
        </div>
      </div>

      <div className="mt-2 inline-flex items-center gap-1.5 text-[11px] text-[var(--text-secondary)]">
        <span
          className={cn(
            "h-1.5 w-1.5 rounded-full",
            faultCount > 0 ? "bg-rose-500" : "bg-emerald-500",
          )}
        />
        <span>
          {faultCount > 0
            ? `${faultCount}/${totalDevices} 台设备异常`
            : "产线运行平稳"}
        </span>
      </div>
    </div>
  );
}

export function DashboardView({
  health,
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
  const [showAllAlerts, setShowAllAlerts] = useState<boolean>(false);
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
        toast.success(
          `台账已刷新：${devRes.devices.length} 台设备，${alertRes.alerts.filter((a) => a.status !== "resolved").length} 条活跃告警`,
        );
      }
    } catch (err) {
      const code = err instanceof ApiClientError ? err.errorCode : "NETWORK_ERROR";
      const message = err instanceof Error ? err.message : "加载监控数据失败";
      setErrorBanner({ code, message });
      if (manual) toast.error(`[${code}] ${message}`);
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
          const message = err instanceof Error ? err.message : "加载设备遥测数据失败";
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

  const lines = useMemo(
    () => Array.from(new Set(devices.map((d) => d.line_id))).sort(),
    [devices],
  );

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

  const visibleAlerts = showAllAlerts ? activeAlerts : activeAlerts.slice(0, 2);

  const warningOrFaultCount = useMemo(
    () => devices.filter((d) => d.status === "warning" || d.status === "fault").length,
    [devices],
  );

  const criticalAlertCount = useMemo(
    () => activeAlerts.filter((a) => a.severity === "critical").length,
    [activeAlerts],
  );

  const avgHealthScore = useMemo(() => {
    const scored = devices
      .map((d) => d.latest_health_score)
      .filter((s): s is number => typeof s === "number" && Number.isFinite(s));
    if (scored.length === 0) return 100;
    return scored.reduce((a, b) => a + b, 0) / scored.length;
  }, [devices]);

  const enabledMcpCount = health
    ? Object.values(health.mcp_servers_enabled).filter(Boolean).length
    : 3;
  const totalMcpCount = health ? Object.keys(health.mcp_servers_enabled).length : 3;

  return (
    <div className="space-y-4 sm:space-y-5">
      {errorBanner && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-4 py-3 text-xs text-rose-700 dark:text-rose-200">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>
              <strong className="font-mono">[{errorBanner.code}]</strong>{" "}
              {errorBanner.message}
            </span>
          </div>
          <div className="flex items-center gap-2">
            {errorBanner.code === "MCP_SERVER_DISABLED" && (
              <RippleButton variant="primary" size="xs" onClick={onJumpToMcp}>
                前往 MCP 重新启用
              </RippleButton>
            )}
            <RippleButton variant="glass" size="xs" onClick={() => void fetchOverview(true)}>
              重试
            </RippleButton>
          </div>
        </div>
      )}

      {/* ================================================================
          HERO BENTO ROW (Restrained 6 + 6: Clean Hairlines, Zero Cutoffs)
         ================================================================ */}
      <div className="grid grid-cols-1 gap-4 sm:gap-5 lg:grid-cols-12 items-stretch">
        {/* Left 6 Cols: Plant Health Ring + Hairline-Divided 2x2 Metrics */}
        <LiquidGlassCard elevated className="lg:col-span-6 flex flex-col justify-between p-4 sm:p-5">
          <div className="flex items-center justify-between gap-2 pb-4 border-b border-[var(--glass-hairline)]">
            <div>
              <h2 className="text-[15px] font-semibold tracking-tight text-[var(--text-primary)]">
                全厂智能运维态势总览
              </h2>
              <p className="mt-0.5 text-xs text-[var(--text-muted)]">
                覆盖产线 {lines.length > 0 ? lines.join(" / ") : "加载中…"} · 实时感知与协同护栏
              </p>
            </div>
            <RippleButton
              variant="glass"
              size="xs"
              aria-label="同步产线设备与告警数据"
              onClick={() => void fetchOverview(true)}
              disabled={loadingDevices}
            >
              <RefreshCw className={cn("h-3 w-3", loadingDevices && "animate-spin")} />
              同步
            </RippleButton>
          </div>

          {loadingDevices && devices.length === 0 ? (
            <div className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-12 items-center">
              <Skeleton className="sm:col-span-5 h-[156px]" />
              <Skeleton className="sm:col-span-7 h-[156px]" />
            </div>
          ) : (
            <div className="mt-4 grid flex-1 grid-cols-1 gap-5 sm:grid-cols-12 items-center">
              <div className="sm:col-span-5">
                <PlantHealthRing
                  score={avgHealthScore}
                  faultCount={warningOrFaultCount}
                  totalDevices={devices.length}
                />
              </div>

              {/* Clean Hairline-Divided 2x2 Metric Grid (No Box-in-Box Noise) */}
              <div className="sm:col-span-7 grid grid-cols-2 border-t sm:border-t-0 sm:border-l border-[var(--glass-hairline)] pt-4 sm:pt-0 sm:pl-5">
                <div className="pb-3.5 pr-3 border-b border-r border-[var(--glass-hairline)]">
                  <div className="text-[11px] font-medium text-[var(--text-muted)]">
                    接入工业设备
                  </div>
                  <div className="mt-1 font-mono text-2xl font-semibold tabular-nums text-[var(--text-primary)]">
                    <NumberTicker value={devices.length} />
                  </div>
                  <div className="mt-0.5 font-mono text-[11px] text-[var(--text-muted)]">
                    {lines.join(" · ") || "—"}
                  </div>
                </div>

                <div className="pb-3.5 pl-4 border-b border-[var(--glass-hairline)]">
                  <div className="text-[11px] font-medium text-[var(--text-muted)]">
                    活跃未闭环告警
                  </div>
                  <div
                    className={cn(
                      "mt-1 font-mono text-2xl font-semibold tabular-nums",
                      activeAlerts.length > 0
                        ? "text-amber-600 dark:text-amber-400"
                        : "text-emerald-600 dark:text-emerald-400",
                    )}
                  >
                    <NumberTicker value={activeAlerts.length} />
                  </div>
                  <div className="mt-0.5 text-[11px] text-[var(--text-muted)]">
                    含{" "}
                    <span className="font-mono font-medium text-rose-600 dark:text-rose-400">
                      {criticalAlertCount}
                    </span>{" "}
                    条严重级
                  </div>
                </div>

                <div
                  role="button"
                  tabIndex={0}
                  onClick={onJumpToApprovals}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      onJumpToApprovals();
                    }
                  }}
                  className="group pt-3.5 pr-3 border-r border-[var(--glass-hairline)] cursor-pointer rounded-bl-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500"
                >
                  <div className="text-[11px] font-medium text-[var(--text-muted)]">
                    待人工审批
                  </div>
                  <div className="mt-1 font-mono text-2xl font-semibold tabular-nums text-[#0071e3] dark:text-[#38bdf8]">
                    <NumberTicker value={pendingApprovalCount} />
                  </div>
                  <div className="mt-0.5 inline-flex items-center gap-1 text-[11px] font-medium text-[#0071e3] dark:text-sky-400 group-hover:underline">
                    <span>审批工作台</span>
                    <ArrowRight className="h-3 w-3" />
                  </div>
                </div>

                <div
                  role="button"
                  tabIndex={0}
                  onClick={onJumpToMcp}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      onJumpToMcp();
                    }
                  }}
                  className="group pt-3.5 pl-4 cursor-pointer rounded-br-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500"
                >
                  <div className="text-[11px] font-medium text-[var(--text-muted)]">
                    MCP 工具网关
                  </div>
                  <div className="mt-1 font-mono text-2xl font-semibold tabular-nums text-[var(--text-primary)]">
                    <NumberTicker value={enabledMcpCount} />
                    <span className="text-sm font-normal text-[var(--text-muted)]">
                      /{totalMcpCount}
                    </span>
                  </div>
                  <div className="mt-0.5 inline-flex items-center gap-1 text-[11px] font-medium text-[var(--text-secondary)] group-hover:text-[var(--text-primary)]">
                    <span>热插拔管理</span>
                    <ArrowRight className="h-3 w-3" />
                  </div>
                </div>
              </div>
            </div>
          )}
        </LiquidGlassCard>

        {/* Right 6 Cols: Crisp Active Alerts Stream (Zero Half-Cut Cards) */}
        <LiquidGlassCard elevated className="lg:col-span-6 flex flex-col justify-between p-4 sm:p-5">
          <div className="flex items-center justify-between gap-2 pb-3.5 border-b border-[var(--glass-hairline)]">
            <div className="flex items-center gap-2 min-w-0">
              <BellRing className="h-4 w-4 shrink-0 text-amber-600 dark:text-amber-400" />
              <h2 className="truncate text-[15px] font-semibold tracking-tight text-[var(--text-primary)]">
                活跃设备告警
              </h2>
              {activeAlerts.length > 0 && (
                <Badge variant={criticalAlertCount > 0 ? "danger" : "warn"}>
                  {activeAlerts.length} 条未闭环
                </Badge>
              )}
            </div>
            {activeAlerts.length > 2 && (
              <button
                type="button"
                onClick={() => setShowAllAlerts((v) => !v)}
                className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium text-[#0071e3] dark:text-sky-400 hover:bg-[var(--glass-pill-bg)] transition-colors cursor-pointer"
              >
                <span>{showAllAlerts ? "收起" : `查看全部 ${activeAlerts.length} 条`}</span>
                <ChevronDown
                  className={cn(
                    "h-3.5 w-3.5 transition-transform duration-150",
                    showAllAlerts && "rotate-180",
                  )}
                />
              </button>
            )}
          </div>

          <div className="mt-3.5 flex-1">
            {loadingDevices && alerts.length === 0 ? (
              <div className="space-y-2.5">
                <Skeleton className="h-[82px]" />
                <Skeleton className="h-[82px]" />
              </div>
            ) : activeAlerts.length === 0 ? (
              <div className="flex h-[176px] flex-col items-center justify-center gap-1.5 rounded-xl border border-dashed border-[var(--glass-border)] text-center">
                <CheckCircle2 className="h-7 w-7 text-emerald-500" />
                <p className="text-sm font-medium text-[var(--text-primary)]">
                  当前产线无活跃告警
                </p>
                <p className="text-xs text-[var(--text-muted)]">
                  全部接入设备均在额定阈值范围内运行
                </p>
              </div>
            ) : (
              <div className="space-y-2.5">
                {visibleAlerts.map((alert) => {
                  const sev = SEVERITY_META[alert.severity];
                  return (
                    <div
                      key={alert.alert_id}
                      className="relative overflow-hidden rounded-xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-3.5 py-3 pl-4 transition-colors hover:border-[var(--glass-border-strong)]"
                    >
                      <span
                        aria-hidden="true"
                        className={cn(
                          "absolute inset-y-2.5 left-1.5 w-[2.5px] rounded-full",
                          sev.barClass,
                        )}
                      />
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Badge variant={sev.variant}>{sev.label}</Badge>
                          <Badge variant="mono">{alert.device_id}</Badge>
                          <span className="font-mono text-[11px] text-[var(--text-muted)]">
                            {alert.category}
                          </span>
                        </div>
                        <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                          {formatShortTime(alert.created_at)}
                        </span>
                      </div>

                      <div className="mt-2 flex flex-col sm:flex-row sm:items-center justify-between gap-2.5">
                        <p className="min-w-0 flex-1 text-xs leading-relaxed text-[var(--text-primary)]">
                          {alert.message}
                        </p>
                        <RippleButton
                          variant="primary"
                          size="xs"
                          className="self-end sm:self-auto shrink-0"
                          onClick={() =>
                            onJumpToCollaborate(
                              alert.device_id,
                              `${alert.device_id} 触发 ${alert.category} 告警（${alert.message}），请多智能体协同诊断根因、检索 SOP 并起草维修工单`,
                            )
                          }
                        >
                          <span>协同诊断</span>
                          <ArrowRight className="h-3 w-3" />
                        </RippleButton>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </LiquidGlassCard>
      </div>

      {/* ================================================================
          CORE WORKSPACE ROW (Asymmetric 5 + 7: Clean Device Rack + Chart)
         ================================================================ */}
      <div className="grid grid-cols-1 gap-4 sm:gap-5 xl:grid-cols-12 items-stretch">
        {/* Left 5 Cols: Clean 2-Column Device Matrix */}
        <LiquidGlassCard className="xl:col-span-5 flex flex-col p-4 sm:p-5">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-3.5">
            <div className="flex items-center gap-2">
              <Factory className="h-4 w-4 text-[#0071e3] dark:text-[#0a84ff]" />
              <h3 className="text-[15px] font-medium tracking-tight text-[var(--text-primary)]">
                产线设备台账
              </h3>
            </div>

            <div className="inline-flex items-center gap-0.5 rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] p-0.5">
              {(["all", ...lines] as const).map((line) => {
                const active = lineFilter === line;
                return (
                  <button
                    key={line}
                    type="button"
                    onClick={() => setLineFilter(line)}
                    className={cn(
                      "relative rounded-full px-2.5 py-1 text-[11px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500",
                      line !== "all" && "font-mono",
                      active
                        ? "text-[var(--text-primary)]"
                        : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]",
                    )}
                  >
                    {active && (
                      <motion.span
                        layoutId="line-filter-pill"
                        transition={{ type: "spring", stiffness: 420, damping: 32 }}
                        className="liquid-pill-active absolute inset-0 rounded-full"
                      />
                    )}
                    <span className="relative z-10">
                      {line === "all" ? "全部" : line}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>

          {loadingDevices && devices.length === 0 ? (
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              {[0, 1, 2, 3, 4, 5].map((i) => (
                <Skeleton key={i} className="h-[112px]" />
              ))}
            </div>
          ) : filteredDevices.length === 0 ? (
            <div className="flex flex-1 items-center justify-center rounded-xl border border-dashed border-[var(--glass-border)] py-10 text-xs text-[var(--text-muted)]">
              当前产线筛选下无设备记录。
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              {filteredDevices.map((dev) => {
                const score = dev.latest_health_score;
                const barClass =
                  score === null
                    ? "bg-slate-400"
                    : score >= 80
                      ? "bg-emerald-500"
                      : score >= 60
                        ? "bg-amber-500"
                        : "bg-rose-500";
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
                      "rounded-xl border p-3.5 text-left transition-all duration-150 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500",
                      isSelected
                        ? "border-[#0071e3]/70 dark:border-[#0a84ff]/70 bg-[#0071e3]/[0.06] dark:bg-[#0a84ff]/[0.09] ring-1 ring-[#0071e3]/25 dark:ring-[#0a84ff]/30"
                        : "border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] hover:border-[var(--glass-border-strong)]",
                    )}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="truncate text-[13px] font-medium text-[var(--text-primary)]">
                          {dev.name}
                        </div>
                        <div className="mt-0.5 font-mono text-[10.5px] text-[var(--text-muted)]">
                          {dev.device_id} · {dev.line_id}
                        </div>
                      </div>
                      <Badge variant={statusInfo.variant} className="shrink-0 px-2 py-0.5 text-[10px]">
                        <span className={cn("h-1.5 w-1.5 rounded-full", statusInfo.dotClass)} />
                        {statusInfo.label}
                      </Badge>
                    </div>

                    <div className="mt-3">
                      <div className="mb-1 flex items-center justify-between text-[11px]">
                        <span className="text-[var(--text-muted)]">健康度</span>
                        <span className="font-mono font-medium tabular-nums text-[var(--text-primary)]">
                          {score !== null && Number.isFinite(score) ? (
                            <NumberTicker value={score} decimals={1} />
                          ) : (
                            "—"
                          )}
                        </span>
                      </div>
                      <div className="h-1 w-full overflow-hidden rounded-full bg-slate-500/20">
                        <motion.div
                          initial={false}
                          animate={{
                            width: `${score !== null && Number.isFinite(score) ? Math.min(100, Math.max(5, score)) : 0}%`,
                          }}
                          transition={{ duration: 0.3, ease: [0.22, 1, 0.36, 1] }}
                          className={cn("h-full rounded-full", barClass)}
                        />
                      </div>
                    </div>

                    <div className="mt-2.5 truncate border-t border-[var(--glass-hairline)] pt-2 font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
                      T≤{dev.temp_threshold}°C · V≤{dev.vibration_threshold} · I≤
                      {dev.current_threshold}A
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </LiquidGlassCard>

        {/* Right 7 Cols: Precision Recharts Telemetry Chart */}
        <div className="xl:col-span-7">
          {selectedDevice ? (
            <TelemetryChart
              device={selectedDevice}
              records={telemetry}
              loading={loadingTelemetry}
            />
          ) : (
            <LiquidGlassCard className="flex h-[380px] items-center justify-center p-6 text-xs text-[var(--text-muted)]">
              请选择左侧任意工业设备查看实时遥测趋势图。
            </LiquidGlassCard>
          )}
        </div>
      </div>
    </div>
  );
}
