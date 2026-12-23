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
import { useTheme } from "../context/ThemeContext";
import { cn, formatShortTime } from "../lib/utils";
import type { DeviceItem, TelemetryPoint } from "../types/api";
import { NumberTicker } from "./fx/NumberTicker";
import { Skeleton } from "./ui/skeleton";

type MetricKey = "temperature" | "vibration" | "current" | "rpm";

interface MetricConfig {
  key: MetricKey;
  label: string;
  unit: string;
  threshold?: number;
  decimals: number;
}

interface TelemetryChartProps {
  device: DeviceItem;
  records: TelemetryPoint[];
  loading: boolean;
}

interface ChartRow {
  ts: string;
  timeLabel: string;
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
  activeConfig: MetricConfig;
}

function TelemetryTooltip({ active, payload, activeConfig }: CustomTooltipProps) {
  if (!active || !payload || payload.length === 0) return null;
  const point = payload[0].payload;
  const val = point[activeConfig.key];
  const hasVal = Number.isFinite(val);
  const delta =
    hasVal && activeConfig.threshold !== undefined ? val - activeConfig.threshold : null;
  const isOver = delta !== null && delta > 0;

  return (
    <div className="liquid-glass-elevated min-w-[176px] rounded-xl px-3.5 py-2.5 shadow-xl">
      <div className="flex items-center justify-between gap-3 border-b border-[var(--glass-hairline)] pb-1.5">
        <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
          {point.timeLabel}
        </span>
        {isOver ? (
          <span className="rounded-full bg-rose-500/12 px-1.5 py-0.5 text-[10px] font-medium text-rose-600 dark:text-rose-400">
            越限
          </span>
        ) : (
          <span className="rounded-full bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700 dark:text-emerald-400">
            正常
          </span>
        )}
      </div>

      <div className="mt-2 flex items-baseline justify-between gap-4">
        <span className="text-xs text-[var(--text-secondary)]">{activeConfig.label}</span>
        <span className="font-mono text-sm font-medium tabular-nums text-[var(--text-primary)]">
          {formatFinite(val, activeConfig.decimals)}
          <span className="ml-1 text-[11px] font-normal text-[var(--text-muted)]">
            {activeConfig.unit}
          </span>
        </span>
      </div>

      {delta !== null && (
        <div className="mt-1 flex items-center justify-between gap-4 text-[11px]">
          <span className="text-[var(--text-muted)]">距阈值</span>
          <span
            className={cn(
              "font-mono tabular-nums",
              isOver
                ? "text-rose-600 dark:text-rose-400"
                : "text-[var(--text-secondary)]",
            )}
          >
            {delta > 0 ? "+" : ""}
            {delta.toFixed(activeConfig.decimals)} {activeConfig.unit}
          </span>
        </div>
      )}
    </div>
  );
}

export function TelemetryChart({ device, records, loading }: TelemetryChartProps) {
  const { theme } = useTheme();
  const [metric, setMetric] = useState<MetricKey>("temperature");
  const safeUid = useId().replace(/[^a-zA-Z0-9_-]/g, "");

  // Unified 1-decimal precision for temperature / vibration / current; 0 for rpm
  const metrics: MetricConfig[] = useMemo(
    () => [
      {
        key: "temperature",
        label: "温度",
        unit: "°C",
        threshold: device.temp_threshold,
        decimals: 1,
      },
      {
        key: "vibration",
        label: "振动",
        unit: "mm/s",
        threshold: device.vibration_threshold,
        decimals: 1,
      },
      {
        key: "current",
        label: "电流",
        unit: "A",
        threshold: device.current_threshold,
        decimals: 1,
      },
      {
        key: "rpm",
        label: "转速",
        unit: "RPM",
        decimals: 0,
      },
    ],
    [device.current_threshold, device.temp_threshold, device.vibration_threshold],
  );

  const activeConfig = metrics.find((m) => m.key === metric) ?? metrics[0];

  const chartData: ChartRow[] = useMemo(() => {
    return [...records]
      .sort((a, b) => new Date(a.ts).getTime() - new Date(b.ts).getTime())
      .map((r) => ({
        ts: r.ts,
        timeLabel: formatShortTime(r.ts),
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
    const delta =
      activeConfig.threshold !== undefined && Number.isFinite(latestVal)
        ? latestVal - activeConfig.threshold
        : null;
    const isOver = delta !== null && delta > 0;
    const anyOver =
      activeConfig.threshold !== undefined && peak > activeConfig.threshold;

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
      delta,
      isOver,
      anyOver,
      domain: [domainMin, domainMax] as [number, number],
    };
  }, [activeConfig.key, activeConfig.threshold, chartData]);

  // Refined palette: glacier blue when normal, warm muted coral when over threshold
  const strokeColor = stats?.anyOver
    ? theme === "dark"
      ? "#f87171"
      : "#e11d48"
    : theme === "dark"
      ? "#38bdf8"
      : "#0284c7";

  const areaTopOpacity = stats?.anyOver
    ? theme === "dark"
      ? 0.14
      : 0.1
    : theme === "dark"
      ? 0.15
      : 0.11;

  const gridStroke = theme === "dark" ? "rgba(255,255,255,0.045)" : "rgba(0,0,0,0.05)";
  const axisStroke = theme === "dark" ? "#71717a" : "#71717a";
  const gradientId = `tel-grad-${safeUid}-${activeConfig.key}`;

  // Pick 5 evenly spaced unique timestamps for X axis so labels never repeat or crowd
  const xTicks = useMemo(() => {
    if (chartData.length <= 5) return chartData.map((d) => d.timeLabel);
    const desired = 5;
    const ticks: string[] = [];
    const seen = new Set<string>();
    for (let i = 0; i < desired; i++) {
      const idx = Math.round((i * (chartData.length - 1)) / (desired - 1));
      const label = chartData[idx]?.timeLabel;
      if (label && !seen.has(label)) {
        seen.add(label);
        ticks.push(label);
      }
    }
    return ticks;
  }, [chartData]);

  return (
    <div className="space-y-6">
      {/* Apple / Vercel Smooth Segmented Control + Timestamp */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div
          role="tablist"
          aria-label="遥测维度切换"
          className="inline-flex items-center gap-0.5 rounded-full bg-[var(--glass-pill-bg)] p-0.5"
        >
          {metrics.map((m) => {
            const active = metric === m.key;
            return (
              <button
                key={m.key}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => setMetric(m.key)}
                className={cn(
                  "relative rounded-full px-3.5 py-1 text-xs font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                  active
                    ? "text-[var(--text-primary)]"
                    : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                )}
              >
                {active && (
                  <motion.span
                    layoutId="monitor-metric-pill"
                    transition={{ type: "spring", stiffness: 420, damping: 32 }}
                    className="liquid-pill-active absolute inset-0 rounded-full"
                  />
                )}
                <span className="relative z-10">{m.label}</span>
              </button>
            );
          })}
        </div>

        {stats && (
          <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
            更新于 {stats.latest.timeLabel}
          </span>
        )}
      </div>

      {/* Magazine-Grade 4-Column KPI Strip (Calm Neutral Numerals + Hairline Dividers) */}
      {stats ? (
        <div className="grid grid-cols-2 gap-y-4 sm:grid-cols-4 border-y border-[var(--glass-hairline)] py-4 sm:divide-x sm:divide-[var(--glass-hairline)]">
          <div className="pr-3 sm:pr-4">
            <div className="flex min-h-[22px] flex-wrap items-center gap-1.5 text-[11px] text-[var(--text-muted)]">
              <span>最新读数</span>
              {stats.isOver && stats.delta !== null && (
                <span className="inline-flex items-center rounded-full border border-rose-500/20 bg-rose-500/10 px-1.5 py-0.5 font-mono text-[10px] leading-none font-medium tabular-nums text-rose-600 dark:text-rose-400/90">
                  超阈值 +{stats.delta.toFixed(activeConfig.decimals)}
                  {activeConfig.unit}
                </span>
              )}
            </div>
            <div className="mt-1.5 flex items-baseline font-mono text-[22px] font-medium tabular-nums tracking-tight text-[var(--text-primary)]">
              {Number.isFinite(stats.latestVal) ? (
                <NumberTicker value={stats.latestVal} decimals={activeConfig.decimals} />
              ) : (
                "—"
              )}
              <span className="ml-1 text-xs font-normal text-[var(--text-muted)]">
                {activeConfig.unit}
              </span>
            </div>
          </div>

          <div className="pl-3 sm:px-4">
            <div className="flex min-h-[22px] items-center text-[11px] text-[var(--text-muted)]">
              窗口峰值
            </div>
            <div className="mt-1.5 flex items-baseline font-mono text-[22px] font-medium tabular-nums tracking-tight text-[var(--text-primary)]">
              <span>{formatFinite(stats.peak, activeConfig.decimals)}</span>
              <span className="ml-1 text-xs font-normal text-[var(--text-muted)]">
                {activeConfig.unit}
              </span>
            </div>
          </div>

          <div className="pr-3 sm:px-4">
            <div className="flex min-h-[22px] items-center text-[11px] text-[var(--text-muted)]">
              窗口均值
            </div>
            <div className="mt-1.5 flex items-baseline font-mono text-[22px] font-medium tabular-nums tracking-tight text-[var(--text-primary)]">
              <span>{formatFinite(stats.avg, activeConfig.decimals)}</span>
              <span className="ml-1 text-xs font-normal text-[var(--text-muted)]">
                {activeConfig.unit}
              </span>
            </div>
          </div>

          <div className="pl-3 sm:pl-4">
            <div className="flex min-h-[22px] items-center text-[11px] text-[var(--text-muted)]">
              额定阈值
            </div>
            <div className="mt-1.5 flex items-baseline font-mono text-[22px] font-medium tabular-nums tracking-tight text-[var(--text-primary)]">
              {activeConfig.threshold !== undefined ? (
                <>
                  <span>{formatFinite(activeConfig.threshold, activeConfig.decimals)}</span>
                  <span className="ml-1 text-xs font-normal text-[var(--text-muted)]">
                    {activeConfig.unit}
                  </span>
                </>
              ) : (
                <span className="text-sm font-normal text-[var(--text-muted)]">参考曲线</span>
              )}
            </div>
          </div>
        </div>
      ) : (
        loading && <Skeleton className="h-[74px] w-full" />
      )}

      {/* Clean Linear/Vercel AreaChart (dot={false}, unique HH:MM:SS ticks, subtle threshold) */}
      <div>
        {loading ? (
          <Skeleton className="h-[300px] w-full" />
        ) : chartData.length === 0 ? (
          <div className="flex h-[300px] items-center justify-center rounded-xl border border-dashed border-[var(--glass-border)] text-xs text-[var(--text-muted)]">
            该设备暂无遥测采样记录。
          </div>
        ) : (
          <div className="h-[306px] w-full">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart
                data={chartData}
                margin={{ top: 18, right: 12, left: -8, bottom: 2 }}
              >
                <defs>
                  <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor={strokeColor} stopOpacity={areaTopOpacity} />
                    <stop offset="100%" stopColor={strokeColor} stopOpacity={0.0} />
                  </linearGradient>
                </defs>
                <CartesianGrid stroke={gridStroke} vertical={false} />
                <XAxis
                  dataKey="timeLabel"
                  ticks={xTicks}
                  tick={{ fontSize: 11, fill: axisStroke }}
                  tickLine={false}
                  axisLine={false}
                  minTickGap={56}
                  dy={6}
                />
                <YAxis
                  domain={stats?.domain}
                  tick={{ fontSize: 11, fill: axisStroke }}
                  tickLine={false}
                  axisLine={false}
                  width={48}
                  tickFormatter={(v: number) =>
                    formatFinite(v, activeConfig.decimals)
                  }
                />
                <Tooltip
                  cursor={{
                    stroke: theme === "dark" ? "rgba(255,255,255,0.16)" : "rgba(0,0,0,0.14)",
                    strokeWidth: 1,
                    strokeDasharray: "3 3",
                  }}
                  content={<TelemetryTooltip activeConfig={activeConfig} />}
                />
                {activeConfig.threshold !== undefined && (
                  <ReferenceLine
                    y={activeConfig.threshold}
                    stroke={theme === "dark" ? "rgba(248,113,113,0.48)" : "rgba(225,29,72,0.45)"}
                    strokeWidth={1}
                    strokeDasharray="4 4"
                    label={{
                      value: `阈值 ${formatFinite(activeConfig.threshold, activeConfig.decimals)} ${activeConfig.unit}`,
                      position: "insideTopRight",
                      fill: theme === "dark" ? "rgba(252,165,165,0.85)" : "#be123c",
                      fontSize: 10.5,
                      fontWeight: 500,
                    }}
                  />
                )}
                <Area
                  type="monotone"
                  dataKey={activeConfig.key}
                  stroke={strokeColor}
                  strokeWidth={1.75}
                  fill={`url(#${gradientId})`}
                  isAnimationActive={false}
                  dot={false}
                  activeDot={{
                    r: 4.5,
                    fill: strokeColor,
                    stroke: theme === "dark" ? "#121215" : "#ffffff",
                    strokeWidth: 2,
                  }}
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        )}
      </div>
    </div>
  );
}
