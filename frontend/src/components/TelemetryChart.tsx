import { useCallback, useId, useMemo, useRef, useState } from "react";
import { motion, useReducedMotion } from "motion/react";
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
import { ArrowRight, Radio } from "lucide-react";
import { useTheme } from "../context/ThemeContext";
import { APPLE_SPRING } from "../lib/motion";
import { cn, formatShortTime } from "../lib/utils";
import type { DeviceItem, TelemetryPoint } from "../types/api";
import { NumberTicker } from "./fx/NumberTicker";
import { RippleButton } from "./fx/RippleButton";
import { Skeleton } from "./ui/skeleton";

type MetricKey = "temperature" | "vibration" | "current" | "rpm";

interface MetricConfig {
  key: MetricKey;
  label: string;
  unit: string;
  compactUnit: string;
  threshold?: number;
  decimals: number;
  trendEpsilon: number;
}

interface TelemetryChartProps {
  device: DeviceItem;
  records: TelemetryPoint[];
  loading: boolean;
  liveEnabled?: boolean;
  onJumpToAssets?: () => void;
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

const SLIDING_WINDOW_SIZE = 30;

function formatFinite(value: number | null | undefined, decimals: number): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  return value.toFixed(decimals);
}

/**
 * Compute a quantized, stable candidate Y-axis envelope for a metric so live
 * 2.5s ticks never jitter axis bounds or tick labels unless a value genuinely
 * breaches the latched envelope.
 */
function computeCandidateEnvelope(
  metric: MetricKey,
  finiteVals: number[],
  threshold?: number,
): { domain: [number, number]; step: number } {
  const dataMin = Math.min(...finiteVals);
  const dataMax = Math.max(...finiteVals);
  const rawMin = threshold !== undefined ? Math.min(dataMin, threshold) : dataMin;
  const rawMax = threshold !== undefined ? Math.max(dataMax, threshold) : dataMax;

  if (metric === "temperature") {
    const step = 10;
    const lowAnchor =
      threshold !== undefined ? Math.min(rawMin, threshold * 0.72) : rawMin;
    const highAnchor =
      threshold !== undefined ? Math.max(rawMax, threshold * 1.22) : rawMax;
    const domainMin = Math.max(0, Math.floor((lowAnchor - 5) / step) * step);
    const domainMax = Math.max(
      domainMin + step * 3,
      Math.ceil((highAnchor + 5) / step) * step,
    );
    return { domain: [domainMin, domainMax], step };
  }

  if (metric === "vibration") {
    const step = 2;
    const lowAnchor =
      threshold !== undefined ? Math.min(rawMin, threshold * 0.35) : rawMin;
    const highAnchor =
      threshold !== undefined ? Math.max(rawMax, threshold * 1.32) : rawMax;
    const domainMin = Math.max(0, Math.floor((lowAnchor - 1) / step) * step);
    const domainMax = Math.max(
      domainMin + step * 3,
      Math.ceil((highAnchor + 1) / step) * step,
    );
    return { domain: [domainMin, domainMax], step };
  }

  if (metric === "current") {
    const step = 5;
    const lowAnchor =
      threshold !== undefined ? Math.min(rawMin, threshold * 0.58) : rawMin;
    const highAnchor =
      threshold !== undefined ? Math.max(rawMax, threshold * 1.22) : rawMax;
    const domainMin = Math.max(0, Math.floor((lowAnchor - 3) / step) * step);
    const domainMax = Math.max(
      domainMin + step * 3,
      Math.ceil((highAnchor + 3) / step) * step,
    );
    return { domain: [domainMin, domainMax], step };
  }

  // RPM: scale-aware regular step (handles idle 0 RPM up to 3000+ RPM cleanly)
  if (rawMax <= 0) {
    return { domain: [0, 200], step: 50 };
  }
  const step = rawMax >= 2000 ? 200 : rawMax >= 600 ? 100 : 50;
  const span = Math.max(rawMax - rawMin, step);
  const pad = Math.max(step * 0.75, span * 0.25);
  const domainMin = Math.max(0, Math.floor((rawMin - pad) / step) * step);
  const domainMax = Math.max(
    domainMin + step * 3,
    Math.ceil((rawMax + pad) / step) * step,
  );
  return { domain: [domainMin, domainMax], step };
}

function buildStableYTicks(min: number, max: number, baseStep: number): number[] {
  const span = max - min;
  if (!Number.isFinite(span) || span <= 0) return [min];

  const multipliers = [1, 2, 3, 4, 5, 10, 20, 50];
  let chosenStep = baseStep;
  for (const mult of multipliers) {
    const candidate = baseStep * mult;
    const intervals = span / candidate;
    if (intervals <= 5.01) {
      chosenStep = candidate;
      break;
    }
  }

  const ticks: number[] = [];
  const count = Math.round(span / chosenStep);
  if (count >= 2 && count <= 6 && Math.abs(count * chosenStep - span) < 1e-6) {
    for (let i = 0; i <= count; i++) {
      ticks.push(Number((min + i * chosenStep).toFixed(4)));
    }
    return ticks;
  }

  const intervals = 4;
  for (let i = 0; i <= intervals; i++) {
    ticks.push(Number((min + (span * i) / intervals).toFixed(4)));
  }
  return ticks;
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
    <div className="liquid-popover min-w-[172px] rounded-2xl px-3.5 py-2.5">
      <div className="flex items-center justify-between gap-3 border-b border-[var(--glass-hairline)] pb-1.5">
        <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
          {point.timeLabel}
        </span>
        <span className="inline-flex items-center gap-1.5 text-[10.5px] font-medium text-[var(--text-secondary)]">
          <span
            className={cn(
              "h-1.5 w-1.5 rounded-full",
              isOver ? "bg-rose-500/90 dark:bg-rose-400" : "bg-emerald-500/80",
            )}
          />
          <span>{isOver ? "高于阈值" : "正常区间"}</span>
        </span>
      </div>

      <div className="mt-2 flex items-baseline justify-between gap-4">
        <span className="text-xs text-[var(--text-muted)]">{activeConfig.label}</span>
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

interface TipDotProps {
  cx?: number;
  cy?: number;
  index?: number;
}

export function TelemetryChart({
  device,
  records,
  loading,
  liveEnabled = true,
  onJumpToAssets,
}: TelemetryChartProps) {
  const { theme } = useTheme();
  const prefersReduced = useReducedMotion();
  const [metric, setMetric] = useState<MetricKey>("temperature");
  const safeUid = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const envelopeCacheRef = useRef<Map<string, [number, number]>>(new Map());

  const metrics: MetricConfig[] = useMemo(
    () => [
      {
        key: "temperature",
        label: "温度",
        unit: "°C",
        compactUnit: "°",
        threshold: device.temp_threshold,
        decimals: 1,
        trendEpsilon: 0.05,
      },
      {
        key: "vibration",
        label: "振动",
        unit: "mm/s",
        compactUnit: "",
        threshold: device.vibration_threshold,
        decimals: 1,
        trendEpsilon: 0.03,
      },
      {
        key: "current",
        label: "电流",
        unit: "A",
        compactUnit: "A",
        threshold: device.current_threshold,
        decimals: 1,
        trendEpsilon: 0.05,
      },
      {
        key: "rpm",
        label: "转速",
        unit: "RPM",
        compactUnit: "",
        decimals: 0,
        trendEpsilon: 2,
      },
    ],
    [device.current_threshold, device.temp_threshold, device.vibration_threshold],
  );

  const activeConfig = metrics.find((m) => m.key === metric) ?? metrics[0];

  const chartData: ChartRow[] = useMemo(() => {
    const sorted = [...records].sort((a, b) => {
      const diff = new Date(a.ts).getTime() - new Date(b.ts).getTime();
      if (diff !== 0) return diff;
      return (a.id ?? 0) - (b.id ?? 0);
    });
    const windowed =
      sorted.length > SLIDING_WINDOW_SIZE
        ? sorted.slice(-SLIDING_WINDOW_SIZE)
        : sorted;
    return windowed.map((r) => ({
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

  const latestRow = chartData.length > 0 ? chartData[chartData.length - 1] : null;

  const stats = useMemo(() => {
    if (chartData.length === 0) return null;
    const finiteVals = chartData
      .map((d) => d[activeConfig.key])
      .filter((v): v is number => Number.isFinite(v));
    if (finiteVals.length === 0) return null;

    const latest = chartData[chartData.length - 1];
    const prev = chartData.length >= 2 ? chartData[chartData.length - 2] : null;
    const latestVal = latest[activeConfig.key];
    const prevVal = prev ? prev[activeConfig.key] : null;
    const trendDiff =
      prevVal !== null && Number.isFinite(latestVal) && Number.isFinite(prevVal)
        ? latestVal - prevVal
        : null;
    const trendDirection: "up" | "down" | "flat" =
      trendDiff === null || Math.abs(trendDiff) <= activeConfig.trendEpsilon
        ? "flat"
        : trendDiff > 0
          ? "up"
          : "down";

    const peak = Math.max(...finiteVals);
    const avg = finiteVals.reduce((acc, v) => acc + v, 0) / finiteVals.length;
    const delta =
      activeConfig.threshold !== undefined && Number.isFinite(latestVal)
        ? latestVal - activeConfig.threshold
        : null;
    const isOver = delta !== null && delta > 0;
    const anyOver =
      activeConfig.threshold !== undefined && peak > activeConfig.threshold;

    const { domain: candidateDomain, step } = computeCandidateEnvelope(
      activeConfig.key,
      finiteVals,
      activeConfig.threshold,
    );
    const cacheKey = `${device.device_id}:${activeConfig.key}`;
    const latched = envelopeCacheRef.current.get(cacheKey);
    const dataMin = Math.min(...finiteVals);
    const dataMax = Math.max(...finiteVals);
    const requiredMin =
      activeConfig.threshold !== undefined
        ? Math.min(dataMin, activeConfig.threshold)
        : dataMin;
    const requiredMax =
      activeConfig.threshold !== undefined
        ? Math.max(dataMax, activeConfig.threshold)
        : dataMax;

    let lockedDomain: [number, number];
    if (!latched) {
      lockedDomain = candidateDomain;
    } else if (requiredMin >= latched[0] && requiredMax <= latched[1]) {
      lockedDomain = latched;
    } else {
      lockedDomain = [
        requiredMin < latched[0]
          ? Math.min(latched[0], candidateDomain[0])
          : latched[0],
        requiredMax > latched[1]
          ? Math.max(latched[1], candidateDomain[1])
          : latched[1],
      ];
    }
    envelopeCacheRef.current.set(cacheKey, lockedDomain);
    const yTicks = buildStableYTicks(lockedDomain[0], lockedDomain[1], step);

    return {
      latest,
      latestVal,
      trendDiff,
      trendDirection,
      peak,
      avg,
      delta,
      isOver,
      anyOver,
      domain: lockedDomain,
      yTicks,
    };
  }, [
    activeConfig.key,
    activeConfig.threshold,
    activeConfig.trendEpsilon,
    chartData,
    device.device_id,
  ]);

  // 95% monochrome architectural curve + 5% warm coral accent ONLY when over threshold
  const strokeColor = stats?.anyOver
    ? theme === "dark"
      ? "#fb7185"
      : "#e11d48"
    : theme === "dark"
      ? "#e4e4e7"
      : "#1d1d1f";

  const areaTopOpacity = stats?.anyOver
    ? theme === "dark"
      ? 0.13
      : 0.085
    : theme === "dark"
      ? 0.11
      : 0.065;

  const gridStroke = theme === "dark" ? "rgba(255,255,255,0.04)" : "rgba(0,0,0,0.045)";
  const axisStroke = theme === "dark" ? "#71717a" : "#71717a";
  const gradientId = `tel-grad-${safeUid}`;
  const lastIndex = chartData.length - 1;
  const tickerResetKey = `${device.device_id}:${activeConfig.key}`;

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

  const renderLiveTipDot = useCallback(
    (dotProps: TipDotProps) => {
      const { cx, cy, index } = dotProps;
      if (
        index !== lastIndex ||
        typeof cx !== "number" ||
        typeof cy !== "number" ||
        !Number.isFinite(cx) ||
        !Number.isFinite(cy)
      ) {
        return <g key={`empty-dot-${index ?? "x"}`} />;
      }

      const ringBg = theme === "dark" ? "#141418" : "#ffffff";
      const animateBreath = liveEnabled && !prefersReduced;

      return (
        <g key={`live-tip-${index}`} data-live-tip-dot="true">
          <circle
            cx={cx}
            cy={cy}
            r={animateBreath ? 6 : 5}
            fill={strokeColor}
            fillOpacity={animateBreath ? 0.3 : 0.14}
            className={animateBreath ? "telemetry-tip-halo" : undefined}
          />
          <circle
            cx={cx}
            cy={cy}
            r={3.25}
            fill={strokeColor}
            stroke={ringBg}
            strokeWidth={1.75}
          />
        </g>
      );
    },
    [lastIndex, liveEnabled, prefersReduced, strokeColor, theme],
  );

  const trendArrow =
    stats?.trendDirection === "up"
      ? "↗"
      : stats?.trendDirection === "down"
        ? "↘"
        : "—";

  const trendTitle =
    stats && stats.trendDiff !== null
      ? `较上一采样点 ${stats.trendDiff > 0 ? "+" : ""}${stats.trendDiff.toFixed(activeConfig.decimals)} ${activeConfig.unit}`
      : "等待更多采样点计算趋势";

  const statusInlineText = useMemo(() => {
    if (!stats) return null;
    if (stats.isOver && stats.delta !== null) {
      return `${trendArrow} 高于阈值 ${stats.delta.toFixed(activeConfig.decimals)}${activeConfig.unit}`;
    }
    if (stats.delta !== null) {
      return `${trendArrow} 低于阈值 ${Math.abs(stats.delta).toFixed(activeConfig.decimals)}${activeConfig.unit}`;
    }
    return `${trendArrow} 实时参考曲线`;
  }, [activeConfig.decimals, activeConfig.unit, stats, trendArrow]);

  return (
    <div className="space-y-6">
      {/* Apple Stocks Hero Primary Reading + Frameless Inline Spec Strip */}
      {stats ? (
        <div className="space-y-3" data-hero-telemetry="true">
          <div className="flex min-h-[46px] sm:min-h-[50px] items-baseline justify-between gap-x-3 sm:gap-x-4">
            <div className="flex min-w-0 items-baseline gap-x-3 sm:gap-x-3.5 overflow-hidden">
              <div
                data-hero-reading="true"
                className="flex shrink-0 items-baseline whitespace-nowrap font-sans text-[40px] sm:text-[46px] font-light leading-none tracking-[-0.035em] tabular-nums text-[var(--text-primary)]"
              >
                {Number.isFinite(stats.latestVal) ? (
                  <NumberTicker
                    value={stats.latestVal}
                    decimals={activeConfig.decimals}
                    resetKey={tickerResetKey}
                  />
                ) : (
                  "—"
                )}
                <span className="ml-1.5 text-base font-normal tracking-normal text-[var(--text-muted)]">
                  {activeConfig.unit}
                </span>
              </div>

              {statusInlineText && (
                <span
                  title={trendTitle}
                  data-trend-indicator={stats.trendDirection}
                  className={cn(
                    "min-w-0 truncate whitespace-nowrap text-[13px] leading-none font-medium tabular-nums",
                    stats.isOver
                      ? "text-rose-600/90 dark:text-rose-400/95"
                      : "text-[var(--text-muted)]",
                  )}
                >
                  {statusInlineText}
                </span>
              )}
            </div>

            <span className="shrink-0 whitespace-nowrap font-mono text-[11px] leading-none tabular-nums text-[var(--text-muted)]">
              更新于 {stats.latest.timeLabel}
            </span>
          </div>

          {/* Borderless Apple Spec Strip (Zero vertical divider table boxes) */}
          <div
            data-secondary-stats="true"
            className="flex min-h-[20px] flex-wrap sm:flex-nowrap items-center gap-x-4 sm:gap-x-5 gap-y-1 text-xs leading-[20px]"
          >
            <div className="inline-flex shrink-0 items-baseline gap-1.5 whitespace-nowrap">
              <span className="text-[var(--text-muted)]">峰值</span>
              <span className="font-mono font-medium tabular-nums text-[var(--text-secondary)]">
                {Number.isFinite(stats.peak) ? (
                  <NumberTicker
                    value={stats.peak}
                    decimals={activeConfig.decimals}
                    resetKey={tickerResetKey}
                  />
                ) : (
                  "—"
                )}
                <span className="ml-0.5 text-[11px] font-normal text-[var(--text-muted)]">
                  {activeConfig.unit}
                </span>
              </span>
            </div>

            <span className="text-[var(--glass-border-strong)] select-none">·</span>

            <div className="inline-flex shrink-0 items-baseline gap-1.5 whitespace-nowrap">
              <span className="text-[var(--text-muted)]">均值</span>
              <span className="font-mono font-medium tabular-nums text-[var(--text-secondary)]">
                {Number.isFinite(stats.avg) ? (
                  <NumberTicker
                    value={stats.avg}
                    decimals={activeConfig.decimals}
                    resetKey={tickerResetKey}
                  />
                ) : (
                  "—"
                )}
                <span className="ml-0.5 text-[11px] font-normal text-[var(--text-muted)]">
                  {activeConfig.unit}
                </span>
              </span>
            </div>

            <span className="text-[var(--glass-border-strong)] select-none">·</span>

            <div className="inline-flex shrink-0 items-baseline gap-1.5 whitespace-nowrap">
              <span className="text-[var(--text-muted)]">额定阈值</span>
              <span className="font-mono font-medium tabular-nums text-[var(--text-secondary)]">
                {activeConfig.threshold !== undefined ? (
                  <>
                    <NumberTicker
                      value={activeConfig.threshold}
                      decimals={activeConfig.decimals}
                      resetKey={tickerResetKey}
                    />
                    <span className="ml-0.5 text-[11px] font-normal text-[var(--text-muted)]">
                      {activeConfig.unit}
                    </span>
                  </>
                ) : (
                  <span className="font-sans font-normal text-[var(--text-muted)]">
                    参考曲线
                  </span>
                )}
              </span>
            </div>
          </div>
        </div>
      ) : (
        loading && (
          <div className="space-y-3">
            <Skeleton className="h-11 w-48 rounded-xl" />
            <Skeleton className="h-4 w-72 rounded-md" />
          </div>
        )
      )}

      {/* Restrained Monochrome Apple Segmented Metric Control */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div
          role="tablist"
          aria-label="遥测维度切换"
          className="inline-flex flex-wrap items-center gap-0.5 rounded-2xl sm:rounded-full bg-[var(--glass-pill-bg)] p-0.5"
        >
          {metrics.map((m) => {
            const active = metric === m.key;
            const previewVal = latestRow ? latestRow[m.key] : null;
            const hasPreview =
              typeof previewVal === "number" && Number.isFinite(previewVal);
            const metricOver =
              hasPreview && m.threshold !== undefined && previewVal > m.threshold;

            return (
              <button
                key={m.key}
                type="button"
                role="tab"
                aria-selected={active}
                data-metric-tab={m.key}
                onClick={() => setMetric(m.key)}
                className={cn(
                  "relative inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                  active
                    ? "text-[var(--text-primary)]"
                    : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                )}
              >
                {active && (
                  <motion.span
                    layoutId="monitor-metric-pill"
                    transition={APPLE_SPRING}
                    className="liquid-pill-active absolute inset-0 rounded-full"
                  />
                )}
                <span className="relative z-10 inline-flex items-center gap-1.5">
                  <span>{m.label}</span>
                  {hasPreview && (
                    <span
                      className={cn(
                        "font-mono text-[11px] tabular-nums transition-colors",
                        active
                          ? "text-[var(--text-secondary)]"
                          : "text-[var(--text-muted)]/80",
                      )}
                    >
                      {previewVal.toFixed(m.decimals)}
                      {m.compactUnit}
                    </span>
                  )}
                  {metricOver && (
                    <span
                      title={`${m.label}超过额定阈值`}
                      className="h-1 w-1 shrink-0 rounded-full bg-rose-500/85 dark:bg-rose-400/90"
                    />
                  )}
                </span>
              </button>
            );
          })}
        </div>
      </div>

      {/* Airy Unobstructed Recharts AreaChart Canvas */}
      <div>
        {loading ? (
          <Skeleton className="h-[292px] w-full rounded-2xl" />
        ) : chartData.length === 0 ? (
          <div
            data-telemetry-empty="true"
            className="flex h-[288px] flex-col items-center justify-center gap-3 px-6 text-center"
          >
            <div className="flex h-10 w-10 items-center justify-center rounded-full bg-[var(--glass-pill-bg)] text-[var(--text-muted)]">
              <Radio className="h-4 w-4" />
            </div>
            <div className="space-y-1">
              <p className="m-0 text-sm font-medium text-[var(--text-primary)]">
                等待设备推送首帧遥测数据
              </p>
              <p className="m-0 text-xs text-[var(--text-muted)]">
                设备 <code className="font-mono">{device.device_id}</code> 已完成注册，收到首帧数据后将自动呈现趋势曲线。
              </p>
            </div>
            {onJumpToAssets && (
              <RippleButton variant="glass" size="xs" onClick={onJumpToAssets}>
                <span>前往设备接入查看配置</span>
                <ArrowRight className="h-3 w-3" />
              </RippleButton>
            )}
          </div>
        ) : (
          <div
            data-telemetry-chart-canvas="true"
            className="h-[296px] w-full overflow-hidden"
          >
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart
                data={chartData}
                margin={{ top: 14, right: 14, left: 0, bottom: 2 }}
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
                  dy={8}
                />
                <YAxis
                  domain={stats?.domain}
                  ticks={stats?.yTicks}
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
                    stroke: theme === "dark" ? "rgba(255,255,255,0.14)" : "rgba(0,0,0,0.12)",
                    strokeWidth: 1,
                    strokeDasharray: "3 3",
                  }}
                  content={<TelemetryTooltip activeConfig={activeConfig} />}
                />
                {activeConfig.threshold !== undefined && (
                  <ReferenceLine
                    y={activeConfig.threshold}
                    stroke={
                      stats?.anyOver
                        ? theme === "dark"
                          ? "rgba(251,113,133,0.42)"
                          : "rgba(225,29,72,0.38)"
                        : theme === "dark"
                          ? "rgba(255,255,255,0.16)"
                          : "rgba(0,0,0,0.16)"
                    }
                    strokeWidth={1}
                    strokeDasharray="4 4"
                    label={{
                      value: `阈值 ${formatFinite(activeConfig.threshold, activeConfig.decimals)} ${activeConfig.unit}`,
                      position: "insideTopRight",
                      fill: stats?.anyOver
                        ? theme === "dark"
                          ? "rgba(251,113,133,0.82)"
                          : "rgba(190,18,60,0.85)"
                        : theme === "dark"
                          ? "rgba(161,161,170,0.85)"
                          : "rgba(82,82,91,0.85)",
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
                  dot={renderLiveTipDot}
                  activeDot={{
                    r: 4,
                    fill: strokeColor,
                    stroke: theme === "dark" ? "#141418" : "#ffffff",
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
