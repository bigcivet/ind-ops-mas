import { useId, useMemo, useState } from "react";
import { motion } from "motion/react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Activity, AlertTriangle, Gauge, Thermometer, Waves, Zap } from "lucide-react";
import { useTheme } from "../context/ThemeContext";
import { cn, formatShortTime, formatTimeHM } from "../lib/utils";
import type { DeviceItem, TelemetryPoint } from "../types/api";
import { LiquidGlassCard } from "./fx/LiquidGlassCard";
import { NumberTicker } from "./fx/NumberTicker";
import { Badge } from "./ui/badge";
import { Skeleton } from "./ui/skeleton";

type MetricKey = "temperature" | "vibration" | "current" | "rpm";

interface MetricConfig {
  key: MetricKey;
  label: string;
  unit: string;
  colorDark: string;
  colorLight: string;
  threshold?: number;
  decimals: number;
  icon: typeof Thermometer;
}

interface TelemetryChartProps {
  device: DeviceItem;
  records: TelemetryPoint[];
  loading: boolean;
}

interface ChartRow {
  ts: string;
  timeLabel: string;
  fullTime: string;
  temperature: number;
  vibration: number;
  current: number;
  rpm: number;
  health_score: number;
  is_anomaly: boolean;
}

function formatFinite(value: number | null | undefined, decimals: number): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  return value.toFixed(decimals);
}

interface CustomTooltipProps {
  active?: boolean;
  payload?: Array<{ payload: ChartRow }>;
  device: DeviceItem;
  activeKey: MetricKey;
}

function TelemetryTooltip({ active, payload, device, activeKey }: CustomTooltipProps) {
  if (!active || !payload || payload.length === 0) return null;
  const point = payload[0].payload;

  const rows: Array<{
    key: MetricKey;
    label: string;
    value: string;
    over: boolean;
  }> = [
    {
      key: "temperature",
      label: "温度",
      value: `${formatFinite(point.temperature, 1)} °C`,
      over: Number.isFinite(point.temperature) && point.temperature > device.temp_threshold,
    },
    {
      key: "vibration",
      label: "振动",
      value: `${formatFinite(point.vibration, 2)} mm/s`,
      over:
        Number.isFinite(point.vibration) && point.vibration > device.vibration_threshold,
    },
    {
      key: "current",
      label: "电流",
      value: `${formatFinite(point.current, 1)} A`,
      over: Number.isFinite(point.current) && point.current > device.current_threshold,
    },
    {
      key: "rpm",
      label: "转速",
      value: `${formatFinite(point.rpm, 0)} RPM`,
      over: false,
    },
  ];

  return (
    <div className="liquid-glass-elevated liquid-glass-rim min-w-[216px] rounded-2xl p-3.5">
      <div className="relative z-10">
        <div className="mb-2 flex items-center justify-between gap-2 border-b border-[var(--glass-border)] pb-2">
          <span className="font-mono text-[11px] font-medium tabular-nums text-[var(--text-secondary)]">
            {point.fullTime}
          </span>
          {point.is_anomaly ? (
            <Badge variant="danger" className="px-2 py-0 text-[10px]">
              越限异常
            </Badge>
          ) : (
            <Badge variant="ok" className="px-2 py-0 text-[10px]">
              正常
            </Badge>
          )}
        </div>

        <div className="space-y-1">
          {rows.map((row) => (
            <div
              key={row.key}
              className={cn(
                "flex items-center justify-between gap-4 rounded-lg px-2 py-1 text-xs",
                row.key === activeKey && "bg-[var(--glass-pill-bg)] font-medium",
              )}
            >
              <span className="text-[var(--text-secondary)]">{row.label}</span>
              <span
                className={cn(
                  "font-mono tabular-nums",
                  row.over
                    ? "font-semibold text-rose-500 dark:text-rose-400"
                    : "text-[var(--text-primary)]",
                )}
              >
                {row.value}
              </span>
            </div>
          ))}
        </div>

        <div className="mt-2 flex items-center justify-between border-t border-[var(--glass-border)] pt-2 text-[11px]">
          <span className="text-[var(--text-muted)]">健康度评分</span>
          <span
            className={cn(
              "font-mono font-semibold tabular-nums",
              point.health_score >= 80
                ? "text-emerald-600 dark:text-emerald-400"
                : point.health_score >= 60
                  ? "text-amber-600 dark:text-amber-400"
                  : "text-rose-600 dark:text-rose-400",
            )}
          >
            {formatFinite(point.health_score, 1)} / 100
          </span>
        </div>
      </div>
    </div>
  );
}

export function TelemetryChart({ device, records, loading }: TelemetryChartProps) {
  const { theme } = useTheme();
  const [metric, setMetric] = useState<MetricKey>("temperature");
  const rawUid = useId();
  const safeUid = rawUid.replace(/[^a-zA-Z0-9_-]/g, "");

  const metrics: MetricConfig[] = useMemo(
    () => [
      {
        key: "temperature",
        label: "温度",
        unit: "°C",
        colorDark: "#fb7185",
        colorLight: "#e11d48",
        threshold: device.temp_threshold,
        decimals: 1,
        icon: Thermometer,
      },
      {
        key: "vibration",
        label: "振动",
        unit: "mm/s",
        colorDark: "#fbbf24",
        colorLight: "#d97706",
        threshold: device.vibration_threshold,
        decimals: 2,
        icon: Waves,
      },
      {
        key: "current",
        label: "电流",
        unit: "A",
        colorDark: "#38bdf8",
        colorLight: "#0284c7",
        threshold: device.current_threshold,
        decimals: 1,
        icon: Zap,
      },
      {
        key: "rpm",
        label: "转速",
        unit: "RPM",
        colorDark: "#34d399",
        colorLight: "#059669",
        decimals: 0,
        icon: Gauge,
      },
    ],
    [device.current_threshold, device.temp_threshold, device.vibration_threshold],
  );

  const activeConfig = metrics.find((m) => m.key === metric) ?? metrics[0];
  const strokeColor = theme === "dark" ? activeConfig.colorDark : activeConfig.colorLight;

  const chartData: ChartRow[] = useMemo(() => {
    return [...records]
      .sort((a, b) => new Date(a.ts).getTime() - new Date(b.ts).getTime())
      .map((r) => ({
        ts: r.ts,
        timeLabel: formatTimeHM(r.ts),
        fullTime: formatShortTime(r.ts),
        temperature: r.temperature,
        vibration: r.vibration,
        current: r.current,
        rpm: r.rpm,
        health_score: r.health_score,
        is_anomaly: r.is_anomaly,
      }));
  }, [records]);

  const stats = useMemo(() => {
    if (chartData.length === 0) return null;
    const finiteVals = chartData
      .map((d) => d[activeConfig.key])
      .filter((v): v is number => Number.isFinite(v));
    if (finiteVals.length === 0) return null;

    const latest = chartData[chartData.length - 1];
    const latestVal = latest[activeConfig.key];
    const peak = Math.max(...finiteVals);
    const avg = finiteVals.reduce((acc, v) => acc + v, 0) / finiteVals.length;
    const isOver =
      activeConfig.threshold !== undefined &&
      Number.isFinite(latestVal) &&
      latestVal > activeConfig.threshold;

    const allNums =
      activeConfig.threshold !== undefined
        ? [...finiteVals, activeConfig.threshold]
        : finiteVals;
    const minNum = Math.min(...allNums);
    const maxNum = Math.max(...allNums);
    const pad = Math.max((maxNum - minNum) * 0.2, maxNum * 0.06, 1);
    const domainMin =
      activeConfig.key === "vibration"
        ? Math.max(0, Math.floor((minNum - pad) * 2) / 2)
        : Math.max(0, Math.floor(minNum - pad));
    const domainMax =
      activeConfig.key === "vibration"
        ? Math.ceil((maxNum + pad) * 2) / 2
        : Math.ceil(maxNum + pad);

    return {
      latest,
      latestVal,
      peak,
      avg,
      isOver,
      domain: [domainMin, domainMax] as [number, number],
    };
  }, [activeConfig.key, activeConfig.threshold, chartData]);

  const gridStroke = theme === "dark" ? "rgba(148,163,184,0.12)" : "rgba(15,23,42,0.08)";
  const axisStroke = theme === "dark" ? "#94a3b8" : "#64748b";
  const gradientId = `osc-grad-${safeUid}-${activeConfig.key}`;
  const glowId = `osc-glow-${safeUid}`;

  return (
    <LiquidGlassCard elevated spotlight className="h-full p-5 sm:p-6 flex flex-col">
      {/* Header + Jelly-Spring 4-Metric Capsule Switcher */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="flex h-7 w-7 items-center justify-center rounded-xl border border-sky-400/35 bg-sky-500/15 text-sky-600 dark:text-sky-300">
              <Activity className="h-3.5 w-3.5" />
            </span>
            <h3 className="text-[15px] font-semibold tracking-tight text-[var(--text-primary)]">
              液态遥测示波器 · {device.name}
            </h3>
            <Badge variant="mono">{device.device_id}</Badge>
          </div>
          <p className="mt-1 text-[11px] text-[var(--text-muted)]">
            产线 {device.line_id} · {device.device_type} · 额定阈值 T≤
            <span className="font-mono tabular-nums">{formatFinite(device.temp_threshold, 0)}°C</span>{" "}
            / V≤
            <span className="font-mono tabular-nums">
              {formatFinite(device.vibration_threshold, 1)}mm/s
            </span>{" "}
            / I≤
            <span className="font-mono tabular-nums">
              {formatFinite(device.current_threshold, 0)}A
            </span>
          </p>
        </div>

        {/* Jelly-Spring Metric Capsule */}
        <div
          role="tablist"
          aria-label="遥测参数切换"
          className="inline-flex items-center gap-0.5 rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] p-1 shadow-[inset_0_1px_2px_rgba(0,0,0,0.12)]"
        >
          {metrics.map((m) => {
            const Icon = m.icon;
            const active = metric === m.key;
            return (
              <button
                key={m.key}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => setMetric(m.key)}
                className={cn(
                  "relative flex items-center gap-1 rounded-full px-3 py-1 text-xs font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-400",
                  active
                    ? "text-[var(--text-primary)]"
                    : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]",
                )}
              >
                {active && (
                  <motion.span
                    layoutId="oscilloscope-metric-pill"
                    transition={{ type: "spring", stiffness: 400, damping: 28 }}
                    className="liquid-pill-active absolute inset-0 rounded-full"
                  />
                )}
                <span className="relative z-10 inline-flex items-center gap-1">
                  <Icon className="h-3.5 w-3.5" />
                  <span>{m.label}</span>
                </span>
              </button>
            );
          })}
        </div>
      </div>

      {/* Prominent Live Readout + Compact Sub-Metrics */}
      {stats ? (
        <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-12 items-stretch">
          <div
            className={cn(
              "sm:col-span-5 flex items-center justify-between gap-3 rounded-2xl border px-4 py-3 backdrop-blur-md",
              stats.isOver
                ? "border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)]"
                : "border-[var(--glass-border)] bg-[var(--glass-subtle-bg)]",
            )}
          >
            <div>
              <div className="flex items-center gap-1.5 text-[11px] font-medium text-[var(--text-muted)]">
                <span>实时{activeConfig.label}</span>
                {stats.isOver && (
                  <span className="inline-flex items-center gap-0.5 rounded-full bg-rose-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-rose-600 dark:text-rose-300">
                    <AlertTriangle className="h-2.5 w-2.5" />
                    越限
                  </span>
                )}
              </div>
              <div
                className={cn(
                  "mt-0.5 font-mono text-2xl sm:text-[26px] font-bold tracking-tight tabular-nums leading-none",
                  stats.isOver
                    ? "text-rose-600 dark:text-rose-300"
                    : "text-[var(--text-primary)]",
                )}
              >
                {Number.isFinite(stats.latestVal) ? (
                  <NumberTicker
                    value={stats.latestVal}
                    decimals={activeConfig.decimals}
                    suffix={` ${activeConfig.unit}`}
                  />
                ) : (
                  "—"
                )}
              </div>
            </div>

            <div className="text-right">
              <div className="text-[10px] text-[var(--text-muted)]">最新采样</div>
              <div className="font-mono text-xs tabular-nums text-[var(--text-secondary)]">
                {stats.latest.fullTime}
              </div>
            </div>
          </div>

          <div className="sm:col-span-7 grid grid-cols-2 sm:grid-cols-4 gap-2">
            <div className="rounded-2xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)] px-3 py-2.5 backdrop-blur-md">
              <div className="text-[10px] text-[var(--text-muted)]">窗口峰值</div>
              <div className="mt-1 font-mono text-xs font-semibold tabular-nums text-[var(--text-primary)]">
                {formatFinite(stats.peak, activeConfig.decimals)} {activeConfig.unit}
              </div>
            </div>
            <div className="rounded-2xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)] px-3 py-2.5 backdrop-blur-md">
              <div className="text-[10px] text-[var(--text-muted)]">窗口均值</div>
              <div className="mt-1 font-mono text-xs font-semibold tabular-nums text-[var(--text-primary)]">
                {formatFinite(stats.avg, activeConfig.decimals)} {activeConfig.unit}
              </div>
            </div>
            <div className="rounded-2xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)] px-3 py-2.5 backdrop-blur-md">
              <div className="text-[10px] text-[var(--text-muted)]">额定阈值</div>
              <div className="mt-1 font-mono text-xs font-semibold tabular-nums text-[var(--text-primary)]">
                {activeConfig.threshold !== undefined
                  ? `${formatFinite(activeConfig.threshold, activeConfig.key === "vibration" ? 1 : 0)} ${activeConfig.unit}`
                  : "参考曲线"}
              </div>
            </div>
            <div className="rounded-2xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)] px-3 py-2.5 backdrop-blur-md">
              <div className="text-[10px] text-[var(--text-muted)]">实时健康度</div>
              <div
                className={cn(
                  "mt-1 font-mono text-xs font-semibold tabular-nums",
                  stats.latest.health_score >= 80
                    ? "text-emerald-600 dark:text-emerald-400"
                    : stats.latest.health_score >= 60
                      ? "text-amber-600 dark:text-amber-400"
                      : "text-rose-600 dark:text-rose-400",
                )}
              >
                {formatFinite(stats.latest.health_score, 1)}
                <span className="font-normal text-[var(--text-muted)]">/100</span>
              </div>
            </div>
          </div>
        </div>
      ) : (
        loading && <Skeleton className="mt-4 h-16 w-full" />
      )}

      {/* Recharts Luminous Glass Oscilloscope */}
      <div className="mt-4 flex-1 min-h-[296px]">
        {loading ? (
          <Skeleton className="h-[296px] w-full" />
        ) : chartData.length === 0 ? (
          <div className="flex h-[296px] items-center justify-center rounded-2xl border border-dashed border-[var(--glass-border)] text-xs text-[var(--text-muted)]">
            该设备暂无遥测采样记录。
          </div>
        ) : (
          <div className="h-[304px] w-full rounded-2xl border border-[var(--glass-border)] bg-[var(--glass-code-bg)]/55 p-3 pt-4 backdrop-blur-md">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart
                data={chartData}
                margin={{ top: 16, right: 18, left: 0, bottom: 4 }}
              >
                <defs>
                  <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor={strokeColor} stopOpacity={theme === "dark" ? 0.36 : 0.28} />
                    <stop offset="65%" stopColor={strokeColor} stopOpacity={theme === "dark" ? 0.08 : 0.06} />
                    <stop offset="100%" stopColor={strokeColor} stopOpacity={0.0} />
                  </linearGradient>
                  <filter id={glowId} x="-10%" y="-20%" width="120%" height="150%">
                    <feGaussianBlur stdDeviation="2.5" result="coloredBlur" />
                    <feMerge>
                      <feMergeNode in="coloredBlur" />
                      <feMergeNode in="SourceGraphic" />
                    </feMerge>
                  </filter>
                </defs>
                <CartesianGrid strokeDasharray="3 4" stroke={gridStroke} vertical={false} />
                <XAxis
                  dataKey="timeLabel"
                  tick={{ fontSize: 11, fill: axisStroke }}
                  tickLine={false}
                  axisLine={{ stroke: gridStroke }}
                  minTickGap={22}
                />
                <YAxis
                  domain={stats?.domain}
                  tick={{ fontSize: 11, fill: axisStroke }}
                  tickLine={false}
                  axisLine={false}
                  width={48}
                  tickFormatter={(v: number) =>
                    formatFinite(v, activeConfig.key === "rpm" ? 0 : 1)
                  }
                />
                <Tooltip
                  cursor={{
                    stroke: theme === "dark" ? "rgba(186,230,253,0.4)" : "rgba(2,132,199,0.35)",
                    strokeWidth: 1,
                    strokeDasharray: "4 4",
                  }}
                  content={
                    <TelemetryTooltip device={device} activeKey={activeConfig.key} />
                  }
                />
                {activeConfig.threshold !== undefined && (
                  <ReferenceLine
                    y={activeConfig.threshold}
                    stroke="#f43f5e"
                    strokeWidth={1.6}
                    strokeDasharray="6 4"
                    label={{
                      value: `告警阈值 ${formatFinite(activeConfig.threshold, activeConfig.key === "vibration" ? 1 : 0)} ${activeConfig.unit}`,
                      position: "insideTopRight",
                      fill: theme === "dark" ? "#fda4af" : "#e11d48",
                      fontSize: 11,
                      fontWeight: 600,
                    }}
                  />
                )}
                <Area
                  type="monotone"
                  dataKey={activeConfig.key}
                  stroke={strokeColor}
                  strokeWidth={2.6}
                  filter={`url(#${glowId})`}
                  fill={`url(#${gradientId})`}
                  isAnimationActive={true}
                  animationDuration={340}
                  dot={(dotProps) => {
                    const { cx, cy, payload, index } = dotProps as {
                      cx?: number;
                      cy?: number;
                      payload?: ChartRow;
                      index?: number;
                    };
                    if (cx === undefined || cy === undefined || !payload) {
                      return <g key={`empty-${index ?? 0}`} />;
                    }
                    const val = payload[activeConfig.key];
                    const over =
                      activeConfig.threshold !== undefined &&
                      Number.isFinite(val) &&
                      val > activeConfig.threshold;
                    if (!over && !payload.is_anomaly) {
                      return (
                        <circle
                          key={`dot-${index ?? 0}`}
                          cx={cx}
                          cy={cy}
                          r={2.5}
                          fill={theme === "dark" ? "#0b1224" : "#ffffff"}
                          stroke={strokeColor}
                          strokeWidth={1.6}
                        />
                      );
                    }
                    return (
                      <g key={`dot-anom-${index ?? 0}`}>
                        <circle cx={cx} cy={cy} r={7} fill="#f43f5e" fillOpacity={0.22} />
                        <circle
                          cx={cx}
                          cy={cy}
                          r={4}
                          fill="#f43f5e"
                          stroke={theme === "dark" ? "#0f172a" : "#ffffff"}
                          strokeWidth={1.5}
                        />
                      </g>
                    );
                  }}
                  activeDot={{
                    r: 6,
                    fill: strokeColor,
                    stroke: theme === "dark" ? "#0b1224" : "#ffffff",
                    strokeWidth: 2,
                  }}
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        )}
      </div>
    </LiquidGlassCard>
  );
}
