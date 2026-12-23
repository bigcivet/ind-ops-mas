import { useCallback, useEffect, useId, useMemo, useState } from "react";
import { motion } from "motion/react";
import {
  AlertTriangle,
  ArrowRight,
  BellRing,
  Blocks,
  CheckCircle2,
  Cpu,
  Factory,
  RefreshCw,
  ShieldAlert,
  Sparkles,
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
  HealthResponse,
  TelemetryPoint,
} from "../types/api";
import { TelemetryChart } from "./TelemetryChart";
import { BorderBeam } from "./fx/BorderBeam";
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
    glowClass: string;
  }
> = {
  running: {
    label: "运行中",
    variant: "ok",
    dotClass: "bg-emerald-400",
    glowClass: "shadow-[0_0_10px_rgba(52,211,153,0.8)]",
  },
  idle: {
    label: "待机",
    variant: "neutral",
    dotClass: "bg-slate-400",
    glowClass: "",
  },
  warning: {
    label: "预警",
    variant: "warn",
    dotClass: "bg-amber-400",
    glowClass: "shadow-[0_0_10px_rgba(251,191,36,0.8)]",
  },
  fault: {
    label: "故障",
    variant: "danger",
    dotClass: "bg-rose-500",
    glowClass: "shadow-[0_0_10px_rgba(244,63,94,0.85)]",
  },
  maintenance: {
    label: "维护中",
    variant: "info",
    dotClass: "bg-sky-400",
    glowClass: "shadow-[0_0_10px_rgba(56,189,248,0.8)]",
  },
  offline: {
    label: "离线",
    variant: "neutral",
    dotClass: "bg-slate-500",
    glowClass: "",
  },
};

const SEVERITY_ORDER: Record<AlertSeverity, number> = {
  critical: 0,
  warning: 1,
  info: 2,
};

const SEVERITY_META: Record<
  AlertSeverity,
  { label: string; variant: "danger" | "warn" | "info"; accentBar: string }
> = {
  critical: {
    label: "严重",
    variant: "danger",
    accentBar: "from-rose-400 via-rose-500 to-orange-500",
  },
  warning: {
    label: "预警",
    variant: "warn",
    accentBar: "from-amber-300 via-amber-500 to-orange-400",
  },
  info: {
    label: "提示",
    variant: "info",
    accentBar: "from-sky-400 via-blue-500 to-indigo-400",
  },
};

function PlantHealthGauge({
  score,
  faultCount,
  totalDevices,
}: {
  score: number;
  faultCount: number;
  totalDevices: number;
}) {
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const radius = 58;
  const circumference = 2 * Math.PI * radius;
  const clamped = Math.min(100, Math.max(0, Number.isFinite(score) ? score : 0));
  const strokeDashoffset = circumference * (1 - clamped / 100);

  const gradColors =
    clamped >= 80
      ? ["#34d399", "#06b6d4"]
      : clamped >= 65
        ? ["#fbbf24", "#f97316"]
        : ["#fb7185", "#f43f5e"];

  return (
    <div className="flex flex-col items-center justify-center">
      <div className="relative flex h-[156px] w-[156px] items-center justify-center">
        {/* Soft optical backlight behind ring */}
        <div
          aria-hidden="true"
          className="absolute inset-4 rounded-full blur-2xl opacity-35"
          style={{
            background: `radial-gradient(circle, ${gradColors[0]} 0%, transparent 72%)`,
          }}
        />
        <svg viewBox="0 0 144 144" className="h-full w-full -rotate-90 overflow-visible">
          <defs>
            <linearGradient id={`gauge-${uid}`} x1="0%" y1="0%" x2="100%" y2="100%">
              <stop offset="0%" stopColor={gradColors[0]} />
              <stop offset="100%" stopColor={gradColors[1]} />
            </linearGradient>
          </defs>
          <circle
            cx="72"
            cy="72"
            r={radius}
            fill="none"
            stroke="currentColor"
            strokeWidth="10"
            className="text-slate-400/20 dark:text-white/10"
          />
          <motion.circle
            cx="72"
            cy="72"
            r={radius}
            fill="none"
            stroke={`url(#gauge-${uid})`}
            strokeWidth="10"
            strokeLinecap="round"
            strokeDasharray={circumference}
            initial={{ strokeDashoffset: circumference }}
            animate={{ strokeDashoffset }}
            transition={{ duration: 0.75, ease: [0.22, 1, 0.36, 1] }}
            style={{ filter: `drop-shadow(0 0 8px ${gradColors[0]}80)` }}
          />
        </svg>

        <div className="absolute inset-0 flex flex-col items-center justify-center text-center">
          <span className="text-[10px] font-medium uppercase tracking-wider text-[var(--text-muted)]">
            全厂健康指数
          </span>
          <div className="mt-0.5 font-mono text-[32px] font-bold leading-none tracking-tight text-[var(--text-primary)]">
            <NumberTicker value={clamped} decimals={1} />
          </div>
          <span className="mt-1 font-mono text-[10px] text-[var(--text-muted)]">
            / 100.0
          </span>
        </div>
      </div>

      <div className="mt-2 inline-flex items-center gap-1.5 rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-3 py-1 text-[11px] font-medium text-[var(--text-secondary)]">
        <span className="relative flex h-2 w-2">
          <span
            className={cn(
              "animate-pulse-ring absolute inline-flex h-full w-full rounded-full",
              faultCount > 0 ? "bg-rose-400" : "bg-emerald-400",
            )}
          />
          <span
            className={cn(
              "relative inline-flex h-2 w-2 rounded-full",
              faultCount > 0 ? "bg-rose-500" : "bg-emerald-500",
            )}
          />
        </span>
        <span>
          {faultCount > 0
            ? `${faultCount}/${totalDevices} 台设备预警或故障`
            : "全厂产线平稳运行"}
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
          `台账已刷新：${devRes.devices.length} 台工业设备，${alertRes.alerts.filter((a) => a.status !== "resolved").length} 条活跃告警`,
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
    <div className="space-y-5">
      {errorBanner && (
        <LiquidGlassCard tone="danger" className="px-4 py-3">
          <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-rose-700 dark:text-rose-200">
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
                  前往 MCP 模块重新启用
                </RippleButton>
              )}
              <RippleButton variant="glass" size="xs" onClick={() => void fetchOverview(true)}>
                重试刷新
              </RippleButton>
            </div>
          </div>
        </LiquidGlassCard>
      )}

      {/* ================================================================
          HERO BENTO ROW (Asymmetric 6 + 6 Spatial Command Deck)
         ================================================================ */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        {/* Left 6 Cols: Hero Plant Health Radial Gauge + 2x2 Glass Capsules */}
        <LiquidGlassCard
          elevated
          spotlight
          tilt
          tone="blue"
          className="lg:col-span-6 p-5 sm:p-6"
        >
          <div className="flex items-center justify-between gap-2 mb-4">
            <div>
              <div className="inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-sky-600 dark:text-sky-300">
                <Sparkles className="h-3.5 w-3.5" />
                <span>Spatial Operations Telemetry</span>
              </div>
              <h2 className="mt-0.5 text-lg font-semibold tracking-tight text-[var(--text-primary)]">
                全厂智能运维态势总览
              </h2>
            </div>
            <RippleButton
              variant="glass"
              size="xs"
              onClick={() => void fetchOverview(true)}
              disabled={loadingDevices}
            >
              <RefreshCw className={cn("h-3 w-3", loadingDevices && "animate-spin")} />
              同步数据
            </RippleButton>
          </div>

          <div className="grid grid-cols-1 gap-5 sm:grid-cols-12 items-center">
            {/* Radial Health Gauge */}
            <div className="sm:col-span-5">
              <PlantHealthGauge
                score={avgHealthScore}
                faultCount={warningOrFaultCount}
                totalDevices={devices.length}
              />
            </div>

            {/* 2x2 Glass Sub-Metric Capsules */}
            <div className="sm:col-span-7 grid grid-cols-2 gap-3">
              {/* Capsule 1: Devices */}
              <div className="rounded-2xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)] p-3.5 backdrop-blur-md">
                <div className="flex items-center justify-between text-[11px] text-[var(--text-muted)]">
                  <span>接入设备</span>
                  <Cpu className="h-3.5 w-3.5 text-sky-500 dark:text-sky-400" />
                </div>
                <div className="mt-1.5 font-mono text-2xl font-bold text-[var(--text-primary)]">
                  <NumberTicker value={devices.length} />
                </div>
                <div className="mt-1 truncate font-mono text-[10px] text-[var(--text-muted)]">
                  {lines.length > 0 ? lines.join(" · ") : "加载产线…"}
                </div>
              </div>

              {/* Capsule 2: Active Alerts */}
              <div className="rounded-2xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)] p-3.5 backdrop-blur-md">
                <div className="flex items-center justify-between text-[11px] text-[var(--text-muted)]">
                  <span>异常告警</span>
                  <BellRing className="h-3.5 w-3.5 text-amber-500 dark:text-amber-400" />
                </div>
                <div
                  className={cn(
                    "mt-1.5 font-mono text-2xl font-bold",
                    activeAlerts.length > 0
                      ? "text-amber-600 dark:text-amber-300"
                      : "text-emerald-600 dark:text-emerald-400",
                  )}
                >
                  <NumberTicker value={activeAlerts.length} />
                </div>
                <div className="mt-1 text-[10px] text-[var(--text-muted)]">
                  含 <span className="font-mono font-semibold text-rose-500 dark:text-rose-400">{criticalAlertCount}</span> 条严重级
                </div>
              </div>

              {/* Capsule 3: Pending Approvals (Keyboard-Accessible Interactive Glass Tile) */}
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
                className="group rounded-2xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)] p-3.5 backdrop-blur-md transition-all cursor-pointer hover:border-[var(--glass-border-strong)] hover:bg-white/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-400"
              >
                <div className="flex items-center justify-between text-[11px] text-[var(--text-muted)]">
                  <span>待人工审批</span>
                  <ShieldAlert className="h-3.5 w-3.5 text-violet-500 dark:text-violet-400" />
                </div>
                <div className="mt-1.5 font-mono text-2xl font-bold text-sky-600 dark:text-sky-300">
                  <NumberTicker value={pendingApprovalCount} />
                </div>
                <div className="mt-1 flex items-center justify-between text-[10px] text-[var(--text-muted)]">
                  <span>HITL 写隔离</span>
                  <span className="inline-flex items-center gap-0.5 font-medium text-sky-600 dark:text-sky-300 group-hover:translate-x-0.5 transition-transform">
                    审批 <ArrowRight className="h-2.5 w-2.5" />
                  </span>
                </div>
              </div>

              {/* Capsule 4: MCP Gateway (Keyboard-Accessible Interactive Glass Tile) */}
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
                className="group rounded-2xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)] p-3.5 backdrop-blur-md transition-all cursor-pointer hover:border-[var(--glass-border-strong)] hover:bg-white/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-400"
              >
                <div className="flex items-center justify-between text-[11px] text-[var(--text-muted)]">
                  <span>MCP 在线</span>
                  <Blocks className="h-3.5 w-3.5 text-emerald-500 dark:text-emerald-400" />
                </div>
                <div className="mt-1.5 font-mono text-2xl font-bold tabular-nums text-[var(--text-primary)]">
                  <NumberTicker value={enabledMcpCount} />
                  <span className="text-sm font-normal text-[var(--text-muted)]">
                    /{totalMcpCount}
                  </span>
                </div>
                <div className="mt-1 flex items-center justify-between text-[10px] text-[var(--text-muted)]">
                  <span>热插拔协议</span>
                  <span className="inline-flex items-center gap-0.5 font-medium text-emerald-600 dark:text-emerald-300 group-hover:translate-x-0.5 transition-transform">
                    管理 <ArrowRight className="h-2.5 w-2.5" />
                  </span>
                </div>
              </div>
            </div>
          </div>
        </LiquidGlassCard>

        {/* Right 6 Cols: Live Floating Alert Stream Glass Card */}
        <LiquidGlassCard
          elevated
          spotlight
          beam={criticalAlertCount > 0}
          beamTone="danger"
          beamDuration={8}
          tone={criticalAlertCount > 0 ? "danger" : "default"}
          className="lg:col-span-6 p-5 sm:p-6 flex flex-col"
        >
          <div className="flex items-center justify-between gap-3 mb-3.5">
            <div>
              <div className="flex items-center gap-2">
                <span className="flex h-7 w-7 items-center justify-center rounded-xl border border-rose-400/35 bg-rose-500/15 text-rose-500 dark:text-rose-300">
                  <BellRing className="h-3.5 w-3.5" />
                </span>
                <h2 className="text-[15px] font-semibold tracking-tight text-[var(--text-primary)]">
                  实时告警灵动流
                </h2>
                {activeAlerts.length > 0 && (
                  <Badge variant={criticalAlertCount > 0 ? "danger" : "warn"}>
                    {activeAlerts.length} 条活跃
                  </Badge>
                )}
              </div>
              <p className="mt-1 text-[11px] text-[var(--text-muted)]">
                严重告警自动置顶 · 点击直接唤醒多智能体根因协同与 SOP 检索
              </p>
            </div>
          </div>

          {activeAlerts.length === 0 ? (
            <div className="flex flex-1 min-h-[195px] flex-col items-center justify-center gap-2 rounded-2xl border border-dashed border-[var(--glass-border)] text-center">
              <CheckCircle2 className="h-8 w-8 text-emerald-500/80" />
              <p className="text-sm font-medium text-[var(--text-primary)]">
                当前产线无活跃告警
              </p>
              <p className="text-xs text-[var(--text-muted)]">
                全部设备传感器指标处于安全阈值区间
              </p>
            </div>
          ) : (
            <div className="space-y-2.5 max-h-[224px] overflow-y-auto pr-1 [mask-image:linear-gradient(to_bottom,black_86%,transparent_100%)]">
              {activeAlerts.map((alert) => {
                const sev = SEVERITY_META[alert.severity];
                return (
                  <div
                    key={alert.alert_id}
                    className="relative overflow-hidden rounded-2xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)] p-3 pl-4 backdrop-blur-md transition-colors hover:border-[var(--glass-border-strong)]"
                  >
                    <span
                      aria-hidden="true"
                      className={cn(
                        "absolute inset-y-2.5 left-1.5 w-[3px] rounded-full bg-gradient-to-b",
                        sev.accentBar,
                      )}
                    />
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge variant={sev.variant}>{sev.label}</Badge>
                        <Badge variant="mono">{alert.device_id}</Badge>
                        <span className="rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-2 py-0.5 font-mono text-[10px] text-[var(--text-secondary)]">
                          {alert.category}
                        </span>
                      </div>
                      <span className="font-mono text-[10px] tabular-nums text-[var(--text-muted)]">
                        {formatShortTime(alert.created_at)}
                      </span>
                    </div>

                    <div className="mt-2 flex flex-wrap items-center justify-between gap-3">
                      <p className="min-w-0 flex-1 text-xs leading-relaxed text-[var(--text-primary)]">
                        {alert.message}
                      </p>
                      <RippleButton
                        variant="primary"
                        size="xs"
                        className="shrink-0"
                        onClick={() =>
                          onJumpToCollaborate(
                            alert.device_id,
                            `${alert.device_id} 触发 ${alert.category} 告警（${alert.message}），请多智能体协同诊断根因、检索 SOP 并起草维修工单`,
                          )
                        }
                      >
                        <span>启动协同诊断</span>
                        <ArrowRight className="h-3 w-3" />
                      </RippleButton>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </LiquidGlassCard>
      </div>

      {/* ================================================================
          CORE SPATIAL WORKSPACE ROW (Asymmetric 5 + 7 Bento)
         ================================================================ */}
      <div className="grid grid-cols-1 gap-5 xl:grid-cols-12 items-stretch">
        {/* Left 5 Cols: Spatial 2-Column Device Glass Rack */}
        <LiquidGlassCard spotlight className="xl:col-span-5 p-5 sm:p-6 flex flex-col">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
            <div className="flex items-center gap-2">
              <span className="flex h-7 w-7 items-center justify-center rounded-xl border border-indigo-400/35 bg-indigo-500/15 text-indigo-600 dark:text-indigo-300">
                <Factory className="h-3.5 w-3.5" />
              </span>
              <div>
                <h3 className="text-[15px] font-semibold tracking-tight text-[var(--text-primary)]">
                  产线设备空间矩阵
                </h3>
                <p className="text-[11px] text-[var(--text-muted)]">
                  点击设备切换右侧液态示波器
                </p>
              </div>
            </div>

            {/* Jelly-Spring Line Filter Capsule */}
            <div className="inline-flex items-center gap-0.5 rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] p-1">
              {(["all", ...lines] as const).map((line) => {
                const active = lineFilter === line;
                return (
                  <button
                    key={line}
                    type="button"
                    onClick={() => setLineFilter(line)}
                    className={cn(
                      "relative rounded-full px-2.5 py-1 text-[11px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-400",
                      line !== "all" && "font-mono",
                      active
                        ? "text-[var(--text-primary)]"
                        : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]",
                    )}
                  >
                    {active && (
                      <motion.span
                        layoutId="line-filter-pill"
                        transition={{ type: "spring", stiffness: 380, damping: 28 }}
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
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              {[0, 1, 2, 3, 4, 5].map((i) => (
                <Skeleton key={i} className="h-[126px]" />
              ))}
            </div>
          ) : filteredDevices.length === 0 ? (
            <div className="flex flex-1 items-center justify-center rounded-2xl border border-dashed border-[var(--glass-border)] py-10 text-xs text-[var(--text-muted)]">
              当前产线筛选下无设备记录。
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              {filteredDevices.map((dev) => {
                const score = dev.latest_health_score;
                const barGradient =
                  score === null
                    ? "from-slate-400 to-slate-500"
                    : score >= 80
                      ? "from-emerald-400 to-cyan-400"
                      : score >= 60
                        ? "from-amber-400 to-orange-400"
                        : "from-rose-400 to-red-500";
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
                      "group relative rounded-2xl border p-3.5 text-left transition-all duration-200 cursor-pointer backdrop-blur-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-400",
                      isSelected
                        ? "bg-[var(--glass-bg-elevated)] border-sky-400/50 shadow-[0_12px_30px_-14px_rgba(56,189,248,0.45)]"
                        : "bg-[var(--glass-subtle-bg)] border-[var(--glass-border)] hover:border-[var(--glass-border-strong)] hover:bg-white/[0.08]",
                    )}
                  >
                    {isSelected && <BorderBeam tone="blue" duration={5.5} />}

                    <div className="relative z-10">
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="truncate text-[13px] font-semibold text-[var(--text-primary)]">
                            {dev.name}
                          </div>
                          <div className="mt-0.5 flex items-center gap-1 font-mono text-[10px] text-[var(--text-muted)]">
                            <span>{dev.device_id}</span>
                            <span>·</span>
                            <span>{dev.line_id}</span>
                          </div>
                        </div>

                        <Badge variant={statusInfo.variant} className="shrink-0 px-2 py-0.5 text-[10px]">
                          <span
                            className={cn(
                              "h-1.5 w-1.5 rounded-full",
                              statusInfo.dotClass,
                              statusInfo.glowClass,
                            )}
                          />
                          {statusInfo.label}
                        </Badge>
                      </div>

                      {/* Health Liquid Bar */}
                      <div className="mt-3">
                        <div className="mb-1 flex items-center justify-between text-[11px]">
                          <span className="text-[var(--text-muted)]">健康度</span>
                          <span
                            className={cn(
                              "font-mono font-semibold tabular-nums",
                              score === null
                                ? "text-[var(--text-muted)]"
                                : score >= 80
                                  ? "text-emerald-600 dark:text-emerald-400"
                                  : score >= 60
                                    ? "text-amber-600 dark:text-amber-400"
                                    : "text-rose-600 dark:text-rose-400",
                            )}
                          >
                            {score !== null && Number.isFinite(score) ? (
                              <NumberTicker value={score} decimals={1} />
                            ) : (
                              "—"
                            )}
                          </span>
                        </div>
                        <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-500/20">
                          <motion.div
                            initial={false}
                            animate={{
                              width: `${score !== null && Number.isFinite(score) ? Math.min(100, Math.max(5, score)) : 0}%`,
                            }}
                            transition={{ duration: 0.4, ease: [0.22, 1, 0.36, 1] }}
                            className={cn(
                              "h-full rounded-full bg-gradient-to-r",
                              barGradient,
                            )}
                          />
                        </div>
                      </div>

                      {/* Compact Threshold Micro-Chips */}
                      <div className="mt-2.5 flex items-center justify-between gap-1 border-t border-[var(--glass-border)] pt-2 font-mono text-[10px] tabular-nums text-[var(--text-muted)]">
                        <span className="inline-flex items-center gap-0.5">
                          <Thermometer className="h-2.5 w-2.5 text-rose-400" />
                          {dev.temp_threshold}°
                        </span>
                        <span className="inline-flex items-center gap-0.5">
                          <Waves className="h-2.5 w-2.5 text-amber-400" />
                          {dev.vibration_threshold}
                        </span>
                        <span className="inline-flex items-center gap-0.5">
                          <Zap className="h-2.5 w-2.5 text-sky-400" />
                          {dev.current_threshold}A
                        </span>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </LiquidGlassCard>

        {/* Right 7 Cols: Full-Size Immersive Liquid Glass Oscilloscope */}
        <div className="xl:col-span-7">
          {selectedDevice ? (
            <TelemetryChart
              device={selectedDevice}
              records={telemetry}
              loading={loadingTelemetry}
            />
          ) : (
            <LiquidGlassCard className="flex h-[420px] items-center justify-center p-6 text-xs text-[var(--text-muted)]">
              请选择左侧任意工业设备以查看实时液态遥测示波器。
            </LiquidGlassCard>
          )}
        </div>
      </div>
    </div>
  );
}
