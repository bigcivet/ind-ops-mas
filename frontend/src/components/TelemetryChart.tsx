import { memo, useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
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
import { ArrowRight, Radio, SlidersHorizontal } from "lucide-react";
import { useTheme } from "../context/ThemeContext";
import { APPLE_SPRING } from "../lib/motion";
import {
  buildFallbackBuiltinMetrics,
  clampPrecision,
  compactTabUnit,
  evaluateMetricThresholds,
  formatThresholdRangeText,
  readTelemetryMetricValue,
} from "../lib/thingModel";
import { cn, formatShortTime } from "../lib/utils";
import type {
  DeviceItem,
  DeviceMetricItem,
  TelemetryPoint,
  UserRole,
} from "../types/api";
import { NumberTicker } from "./fx/NumberTicker";
import { RippleButton } from "./fx/RippleButton";
import { Skeleton } from "./ui/skeleton";

interface TelemetryChartProps {
  device: DeviceItem;
  records: TelemetryPoint[];
  metrics?: DeviceMetricItem[];
  metricsLoadedForDevice?: string | null;
  loading: boolean;
  liveEnabled?: boolean;
  userRole?: UserRole;
  onJumpToAssets?: () => void;
  onOpenThingModel?: () => void;
}

interface ChartRow {
  ts: string;
  timeLabel: string;
  activeValue: number | null;
  health_score: number;
  is_anomaly: boolean;
}

const SLIDING_WINDOW_SIZE = 30;

function formatFinite(value: number | null | undefined, decimals: number): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  return value.toFixed(decimals);
}

function trendEpsilonForMetric(metricKey: string, decimals: number): number {
  if (metricKey === "temperature" || metricKey === "current") return 0.05;
  if (metricKey === "vibration") return 0.03;
  if (metricKey === "rpm") return 2;
  if (decimals >= 3) return 0.005;
  if (decimals === 2) return 0.02;
  if (decimals === 1) return 0.05;
  return 0.5;
}

function computeNiceStep(roughStep: number): number {
  if (!Number.isFinite(roughStep) || roughStep <= 0) return 1;
  const exponent = Math.floor(Math.log10(roughStep));
  const magnitude = 10 ** exponent;
  const fraction = roughStep / magnitude;
  if (fraction <= 1) return 1 * magnitude;
  if (fraction <= 2) return 2 * magnitude;
  if (fraction <= 5) return 5 * magnitude;
  return 10 * magnitude;
}

/**
 * Compute a quantized, stable candidate Y-axis envelope for any built-in or
 * dynamic extension metric so live 2.5s ticks never jitter axis bounds or tick
 * labels unless a value genuinely breaches the latched envelope.
 */
function computeCandidateEnvelope(
  metricKey: string,
  finiteVals: number[],
  minThreshold: number | null,
  maxThreshold: number | null,
): { domain: [number, number]; step: number } {
  const anchors = [...finiteVals];
  if (typeof minThreshold === "number" && Number.isFinite(minThreshold)) {
    anchors.push(minThreshold);
  }
  if (typeof maxThreshold === "number" && Number.isFinite(maxThreshold)) {
    anchors.push(maxThreshold);
  }
  const rawMin = Math.min(...anchors);
  const rawMax = Math.max(...anchors);

  if (metricKey === "temperature") {
    const step = 10;
    const lowAnchor =
      maxThreshold !== null ? Math.min(rawMin, maxThreshold * 0.72) : rawMin;
    const highAnchor =
      maxThreshold !== null ? Math.max(rawMax, maxThreshold * 1.22) : rawMax;
    const domainMin = Math.max(0, Math.floor((lowAnchor - 5) / step) * step);
    const domainMax = Math.max(
      domainMin + step * 3,
      Math.ceil((highAnchor + 5) / step) * step,
    );
    return { domain: [domainMin, domainMax], step };
  }

  if (metricKey === "vibration") {
    const step = 2;
    const lowAnchor =
      maxThreshold !== null ? Math.min(rawMin, maxThreshold * 0.35) : rawMin;
    const highAnchor =
      maxThreshold !== null ? Math.max(rawMax, maxThreshold * 1.32) : rawMax;
    const domainMin = Math.max(0, Math.floor((lowAnchor - 1) / step) * step);
    const domainMax = Math.max(
      domainMin + step * 3,
      Math.ceil((highAnchor + 1) / step) * step,
    );
    return { domain: [domainMin, domainMax], step };
  }

  if (metricKey === "current") {
    const step = 5;
    const lowAnchor =
      maxThreshold !== null ? Math.min(rawMin, maxThreshold * 0.58) : rawMin;
    const highAnchor =
      maxThreshold !== null ? Math.max(rawMax, maxThreshold * 1.22) : rawMax;
    const domainMin = Math.max(0, Math.floor((lowAnchor - 3) / step) * step);
    const domainMax = Math.max(
      domainMin + step * 3,
      Math.ceil((highAnchor + 3) / step) * step,
    );
    return { domain: [domainMin, domainMax], step };
  }

  if (metricKey === "rpm") {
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

  // Generic dynamic thing-model metric (supports arbitrary scales & negative values)
  const rawSpan = rawMax - rawMin;
  const baseScale = Math.max(rawSpan, Math.abs(rawMax) * 0.35, 1);
  const step = computeNiceStep(baseScale / 4);
  const pad = Math.max(step * 0.75, rawSpan * 0.22);
  const allowNegative = rawMin < 0;
  const unclampedMin = Math.floor((rawMin - pad) / step) * step;
  const domainMin = allowNegative ? unclampedMin : Math.max(0, unclampedMin);
  const domainMax = Math.max(
    domainMin + step * 3,
    Math.ceil((rawMax + pad) / step) * step,
  );
  return { domain: [Number(domainMin.toFixed(4)), Number(domainMax.toFixed(4))], step };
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
  activeMetric: DeviceMetricItem;
}

function TelemetryTooltip({ active, payload, activeMetric }: CustomTooltipProps) {
  if (!active || !payload || payload.length === 0) return null;
  const point = payload[0].payload;
  const val = point.activeValue;
  const dec = clampPrecision(activeMetric.precision);
  const ruleEnabled = activeMetric.enabled !== false;
  const evalResult = ruleEnabled
    ? evaluateMetricThresholds(
        val,
        activeMetric.min_threshold,
        activeMetric.max_threshold,
      )
    : { exceeded: false, overMax: false, belowMin: false, hasThreshold: false };
  const hasVal = typeof val === "number" && Number.isFinite(val);

  let statusLabel = "正常区间";
  if (!hasVal) {
    statusLabel = "未上报";
  } else if (!ruleEnabled) {
    statusLabel = "已禁用告警";
  } else if (evalResult.overMax) {
    statusLabel = activeMetric.severity === "critical" ? "严重超上限" : "高于上限";
  } else if (evalResult.belowMin) {
    statusLabel = activeMetric.severity === "critical" ? "严重低于下限" : "低于下限";
  } else if (!evalResult.hasThreshold) {
    statusLabel = "参考读数";
  }

  let deltaLabel: string | null = null;
  let deltaText: string | null = null;
  if (hasVal) {
    if (evalResult.overMax && activeMetric.max_threshold !== null) {
      deltaLabel = "超出上限";
      deltaText = `+${(val - activeMetric.max_threshold).toFixed(dec)}${activeMetric.unit ? ` ${activeMetric.unit}` : ""}`;
    } else if (evalResult.belowMin && activeMetric.min_threshold !== null) {
      deltaLabel = "低于下限";
      deltaText = `-${(activeMetric.min_threshold - val).toFixed(dec)}${activeMetric.unit ? ` ${activeMetric.unit}` : ""}`;
    } else if (activeMetric.max_threshold !== null && activeMetric.min_threshold === null) {
      const diff = val - activeMetric.max_threshold;
      deltaLabel = "距上限";
      deltaText = `${diff > 0 ? "+" : ""}${diff.toFixed(dec)}${activeMetric.unit ? ` ${activeMetric.unit}` : ""}`;
    } else if (activeMetric.min_threshold !== null && activeMetric.max_threshold === null) {
      const diff = val - activeMetric.min_threshold;
      deltaLabel = "距下限";
      deltaText = `${diff > 0 ? "+" : ""}${diff.toFixed(dec)}${activeMetric.unit ? ` ${activeMetric.unit}` : ""}`;
    } else if (activeMetric.min_threshold !== null && activeMetric.max_threshold !== null) {
      deltaLabel = "额定区间";
      deltaText = `${activeMetric.min_threshold.toFixed(dec)} – ${activeMetric.max_threshold.toFixed(dec)}${activeMetric.unit ? ` ${activeMetric.unit}` : ""}`;
    }
  }

  return (
    <div className="liquid-popover min-w-[184px] rounded-2xl px-3.5 py-2.5">
      <div className="flex items-center justify-between gap-3 border-b border-[var(--glass-hairline)] pb-1.5">
        <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
          {point.timeLabel}
        </span>
        <span className="inline-flex items-center gap-1.5 text-[10.5px] font-medium text-[var(--text-secondary)]">
          <span
            className={cn(
              "h-1.5 w-1.5 rounded-full",
              evalResult.exceeded
                ? activeMetric.severity === "critical"
                  ? "bg-[var(--fault)]"
                  : "bg-[var(--warn)]"
                : hasVal
                  ? "bg-[var(--ok)]"
                  : "bg-[var(--text-muted)]",
            )}
          />
          <span>{statusLabel}</span>
        </span>
      </div>

      <div className="mt-2 flex items-baseline justify-between gap-4">
        <span className="text-xs text-[var(--text-muted)]">{activeMetric.display_name}</span>
        <span className="font-mono text-sm font-medium tabular-nums text-[var(--text-primary)]">
          {formatFinite(val, dec)}
          {activeMetric.unit && (
            <span className="ml-1 text-[11px] font-normal text-[var(--text-muted)]">
              {activeMetric.unit}
            </span>
          )}
        </span>
      </div>

      {deltaLabel && deltaText && (
        <div className="mt-1 flex items-center justify-between gap-4 text-[11px]">
          <span className="text-[var(--text-muted)]">{deltaLabel}</span>
          <span
            className={cn(
              "font-mono tabular-nums",
              evalResult.exceeded
                ? activeMetric.severity === "critical"
                  ? "text-[var(--fault)]"
                  : "text-[var(--warn)]"
                : "text-[var(--text-secondary)]",
            )}
          >
            {deltaText}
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

export const TelemetryChart = memo(function TelemetryChart({
  device,
  records,
  metrics,
  metricsLoadedForDevice,
  loading,
  liveEnabled = true,
  userRole = "viewer",
  onJumpToAssets,
  onOpenThingModel,
}: TelemetryChartProps) {
  const { theme } = useTheme();
  const prefersReduced = useReducedMotion();
  const [activeMetricKey, setActiveMetricKey] = useState<string>("temperature");
  const safeUid = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const envelopeCacheRef = useRef<Map<string, [number, number]>>(new Map());
  const activeTabRef = useRef<HTMLButtonElement | null>(null);

  const isMetricsReadyForDevice = metricsLoadedForDevice === device.device_id;

  const effectiveMetrics = useMemo<DeviceMetricItem[]>(() => {
    if (isMetricsReadyForDevice && metrics) {
      return metrics;
    }
    if (metrics && metrics.length > 0 && metricsLoadedForDevice === undefined) {
      return metrics;
    }
    return buildFallbackBuiltinMetrics(device);
  }, [device, isMetricsReadyForDevice, metrics, metricsLoadedForDevice]);

  const visibleMetrics = useMemo(
    () => effectiveMetrics.filter((m) => m.visible),
    [effectiveMetrics],
  );

  // Sync activeMetricKey only after metrics for this device have loaded, preserving
  // the same key across devices when available and gracefully falling back otherwise.
  useEffect(() => {
    if (!isMetricsReadyForDevice) return;
    if (visibleMetrics.length === 0) return;
    if (!visibleMetrics.some((m) => m.metric_key === activeMetricKey)) {
      setActiveMetricKey(visibleMetrics[0].metric_key);
    }
  }, [activeMetricKey, isMetricsReadyForDevice, visibleMetrics]);

  const activeMetric: DeviceMetricItem | null = useMemo(() => {
    if (visibleMetrics.length === 0) return null;
    return (
      visibleMetrics.find((m) => m.metric_key === activeMetricKey) ?? visibleMetrics[0]
    );
  }, [activeMetricKey, visibleMetrics]);

  // Keep the active metric tab scrolled into view only when the horizontal scroller actually overflows (e.g. mobile 390px)
  useEffect(() => {
    const el = activeTabRef.current;
    if (!el || typeof el.scrollIntoView !== "function") return;
    const scroller = el.closest("[data-metric-tab-scroller='true']");
    if (scroller && scroller.scrollWidth <= scroller.clientWidth + 1) return;
    el.scrollIntoView({
      behavior: prefersReduced ? "auto" : "smooth",
      inline: "nearest",
      block: "nearest",
    });
  }, [activeMetric?.metric_key, device.device_id, prefersReduced]);

  const activeDecimals = clampPrecision(activeMetric?.precision ?? 1);

  const sortedWindowedRecords = useMemo(() => {
    const sorted = [...records].sort((a, b) => {
      const diff = new Date(a.ts).getTime() - new Date(b.ts).getTime();
      if (diff !== 0) return diff;
      return (a.id ?? 0) - (b.id ?? 0);
    });
    return sorted.length > SLIDING_WINDOW_SIZE
      ? sorted.slice(-SLIDING_WINDOW_SIZE)
      : sorted;
  }, [records]);

  const chartData: ChartRow[] = useMemo(() => {
    const key = activeMetric?.metric_key ?? "temperature";
    return sortedWindowedRecords.map((r) => ({
      ts: r.ts,
      timeLabel: formatShortTime(r.ts),
      activeValue: readTelemetryMetricValue(r, key),
      health_score: r.health_score,
      is_anomaly: r.is_anomaly,
    }));
  }, [activeMetric?.metric_key, sortedWindowedRecords]);

  // Prototype-safe latest finite value map for every visible metric tab
  const latestTabValueByKey = useMemo(() => {
    const map = new Map<string, number>();
    for (const m of visibleMetrics) {
      let found: number | null = null;
      for (let i = sortedWindowedRecords.length - 1; i >= 0; i--) {
        const v = readTelemetryMetricValue(sortedWindowedRecords[i], m.metric_key);
        if (v !== null) {
          found = v;
          break;
        }
      }
      if (found === null && typeof m.last_value === "number" && Number.isFinite(m.last_value)) {
        found = m.last_value;
      }
      if (found !== null) {
        map.set(m.metric_key, found);
      }
    }
    return map;
  }, [sortedWindowedRecords, visibleMetrics]);

  const stats = useMemo(() => {
    if (!activeMetric || chartData.length === 0) return null;

    const finiteEntries: Array<{ idx: number; val: number; row: ChartRow }> = [];
    for (let i = 0; i < chartData.length; i++) {
      const val = chartData[i].activeValue;
      if (typeof val === "number" && Number.isFinite(val)) {
        finiteEntries.push({ idx: i, val, row: chartData[i] });
      }
    }

    const latestFrame = chartData[chartData.length - 1];
    const ruleEnabled = activeMetric.enabled !== false;
    if (finiteEntries.length === 0) {
      const fallbackVal =
        typeof activeMetric.last_value === "number" && Number.isFinite(activeMetric.last_value)
          ? activeMetric.last_value
          : null;
      const evalFallback = ruleEnabled
        ? evaluateMetricThresholds(
            fallbackVal,
            activeMetric.min_threshold,
            activeMetric.max_threshold,
          )
        : { exceeded: false, overMax: false, belowMin: false, hasThreshold: false };
      return {
        hasSeriesPoints: false,
        latestTimeLabel: activeMetric.last_seen_at
          ? formatShortTime(activeMetric.last_seen_at)
          : latestFrame.timeLabel,
        latestVal: fallbackVal,
        lastFiniteIndex: -1,
        trendDiff: null as number | null,
        trendDirection: "flat" as "up" | "down" | "flat",
        peak: null as number | null,
        avg: null as number | null,
        overMax: evalFallback.overMax,
        belowMin: evalFallback.belowMin,
        isExceeded: evalFallback.exceeded,
        anyExceeded: evalFallback.exceeded,
        domain: [0, 10] as [number, number],
        yTicks: [0, 2.5, 5, 7.5, 10],
      };
    }

    const finiteVals = finiteEntries.map((e) => e.val);
    const lastEntry = finiteEntries[finiteEntries.length - 1];
    const prevEntry =
      finiteEntries.length >= 2 ? finiteEntries[finiteEntries.length - 2] : null;
    const latestVal = lastEntry.val;
    const trendDiff = prevEntry ? latestVal - prevEntry.val : null;
    const eps = trendEpsilonForMetric(activeMetric.metric_key, activeDecimals);
    const trendDirection: "up" | "down" | "flat" =
      trendDiff === null || Math.abs(trendDiff) <= eps
        ? "flat"
        : trendDiff > 0
          ? "up"
          : "down";

    const peak = Math.max(...finiteVals);
    const trough = Math.min(...finiteVals);
    const avg = finiteVals.reduce((acc, v) => acc + v, 0) / finiteVals.length;
    const evalLatest = ruleEnabled
      ? evaluateMetricThresholds(
          latestVal,
          activeMetric.min_threshold,
          activeMetric.max_threshold,
        )
      : { exceeded: false, overMax: false, belowMin: false, hasThreshold: false };
    const anyOverMax =
      ruleEnabled &&
      activeMetric.max_threshold !== null &&
      peak > activeMetric.max_threshold;
    const anyBelowMin =
      ruleEnabled &&
      activeMetric.min_threshold !== null &&
      trough < activeMetric.min_threshold;
    const anyExceeded = anyOverMax || anyBelowMin;

    const effMinAnchor = ruleEnabled ? activeMetric.min_threshold : null;
    const effMaxAnchor = ruleEnabled ? activeMetric.max_threshold : null;
    const { domain: candidateDomain, step } = computeCandidateEnvelope(
      activeMetric.metric_key,
      finiteVals,
      effMinAnchor,
      effMaxAnchor,
    );
    const cacheKey = `${device.device_id}:${activeMetric.metric_key}:${ruleEnabled ? 1 : 0}:${effMinAnchor ?? "n"}:${effMaxAnchor ?? "n"}`;
    const latched = envelopeCacheRef.current.get(cacheKey);
    const anchors = [trough, peak];
    if (effMinAnchor !== null) anchors.push(effMinAnchor);
    if (effMaxAnchor !== null) anchors.push(effMaxAnchor);
    const requiredMin = Math.min(...anchors);
    const requiredMax = Math.max(...anchors);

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
      hasSeriesPoints: true,
      latestTimeLabel: lastEntry.row.timeLabel,
      latestVal,
      lastFiniteIndex: lastEntry.idx,
      trendDiff,
      trendDirection,
      peak,
      avg,
      overMax: evalLatest.overMax,
      belowMin: evalLatest.belowMin,
      isExceeded: evalLatest.exceeded,
      anyExceeded,
      domain: lockedDomain,
      yTicks,
    };
  }, [activeDecimals, activeMetric, chartData, device.device_id]);

  const configuredExtensionMetrics = useMemo(
    () =>
      visibleMetrics.filter(
        (m) =>
          !m.is_builtin &&
          (m.min_threshold !== null || m.max_threshold !== null),
      ),
    [visibleMetrics],
  );

  // Strictly aligned with Claude status palette: fault red / warn amber / healthy sage green (zero cold blue)
  const isCriticalRule = activeMetric?.severity === "critical";
  const strokeColor = stats?.anyExceeded
    ? isCriticalRule
      ? theme === "dark"
        ? "#e05a4d"
        : "#c0392b"
      : theme === "dark"
        ? "#dfb94a"
        : "#c9a227"
    : device.status === "fault"
      ? theme === "dark"
        ? "#e05a4d"
        : "#c0392b"
      : device.status === "warning"
        ? theme === "dark"
          ? "#dfb94a"
          : "#c9a227"
        : theme === "dark"
          ? "#5ba36a"
          : "#3d7a4a";

  const areaTopOpacity = stats?.anyExceeded
    ? theme === "dark"
      ? 0.16
      : 0.11
    : theme === "dark"
      ? 0.14
      : 0.08;

  const gridStroke = theme === "dark" ? "#38332c" : "#e8e0d0";
  const axisStroke = theme === "dark" ? "#9e9587" : "#7a7264";
  const gradientId = `tel-grad-${safeUid}`;
  const lastFiniteIndex = stats?.lastFiniteIndex ?? -1;
  const tickerResetKey = `${device.device_id}:${activeMetric?.metric_key ?? "none"}`;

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
        lastFiniteIndex < 0 ||
        index !== lastFiniteIndex ||
        typeof cx !== "number" ||
        typeof cy !== "number" ||
        !Number.isFinite(cx) ||
        !Number.isFinite(cy)
      ) {
        return <g key={`empty-dot-${index ?? "x"}`} />;
      }

      const ringBg = theme === "dark" ? "#25221e" : "#fffdf9";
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
    [lastFiniteIndex, liveEnabled, prefersReduced, strokeColor, theme],
  );

  const trendArrow =
    stats?.trendDirection === "up"
      ? "↗"
      : stats?.trendDirection === "down"
        ? "↘"
        : "—";

  const trendTitle =
    stats && stats.trendDiff !== null && activeMetric
      ? `较上一采样点 ${stats.trendDiff > 0 ? "+" : ""}${stats.trendDiff.toFixed(activeDecimals)}${activeMetric.unit ? ` ${activeMetric.unit}` : ""}`
      : "等待更多采样点计算趋势";

  const statusInlineText = useMemo(() => {
    if (!stats || !activeMetric) return null;
    const unitSuffix = activeMetric.unit
      ? activeMetric.unit === "°C" || activeMetric.unit === "%"
        ? activeMetric.unit
        : ` ${activeMetric.unit}`
      : "";
    if (stats.latestVal === null) {
      return "等待上报采样";
    }
    if (activeMetric.enabled === false) {
      return `${trendArrow} 告警规则已禁用`;
    }
    if (stats.overMax && activeMetric.max_threshold !== null) {
      return `${trendArrow} 高于上限 ${(stats.latestVal - activeMetric.max_threshold).toFixed(activeDecimals)}${unitSuffix}`;
    }
    if (stats.belowMin && activeMetric.min_threshold !== null) {
      return `${trendArrow} 低于下限 ${(activeMetric.min_threshold - stats.latestVal).toFixed(activeDecimals)}${unitSuffix}`;
    }
    if (activeMetric.min_threshold !== null && activeMetric.max_threshold !== null) {
      return `${trendArrow} 位于额定区间`;
    }
    if (activeMetric.max_threshold !== null) {
      return `${trendArrow} 低于上限 ${(activeMetric.max_threshold - stats.latestVal).toFixed(activeDecimals)}${unitSuffix}`;
    }
    if (activeMetric.min_threshold !== null) {
      return `${trendArrow} 高于下限 ${(stats.latestVal - activeMetric.min_threshold).toFixed(activeDecimals)}${unitSuffix}`;
    }
    return activeMetric.source === "discovered"
      ? `${trendArrow} 自动发现参考曲线`
      : `${trendArrow} 实时参考曲线`;
  }, [activeDecimals, activeMetric, stats, trendArrow]);

  const thresholdRangeText = activeMetric
    ? formatThresholdRangeText(
        activeMetric.min_threshold,
        activeMetric.max_threshold,
        activeMetric.unit,
        activeDecimals,
      )
    : null;

  // Graceful fallback when an admin has hidden every metric on this device
  if (isMetricsReadyForDevice && visibleMetrics.length === 0) {
    return (
      <div
        data-metrics-all-hidden="true"
        className="monitor-chart-canvas flex flex-col items-center justify-center gap-3 px-6 text-center"
      >
        <div className="flex h-10 w-10 items-center justify-center rounded-full bg-[var(--glass-pill-bg)] text-[var(--text-muted)]">
          <SlidersHorizontal className="h-4 w-4" />
        </div>
        <div className="space-y-1">
          <p className="m-0 text-sm font-medium text-[var(--text-primary)]">
            当前设备暂无可见监控指标
          </p>
          <p className="m-0 text-xs text-[var(--text-muted)]">
            设备 <code className="font-mono">{device.device_id}</code> 的所有物模型指标已被设为隐藏，请重新开启至少一项展示指标。
          </p>
        </div>
        {onOpenThingModel && (
          <RippleButton variant="glass" size="xs" onClick={onOpenThingModel}>
            <SlidersHorizontal className="h-3 w-3" />
            <span>{userRole === "admin" ? "配置物模型指标" : "查看物模型指标"}</span>
          </RippleButton>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-2.5">
      {/* Compact Hero Primary Reading + Inline Spec Strip (0.000px jitter lock) */}
      {stats && activeMetric ? (
        <div className="space-y-1" data-hero-telemetry="true">
          <div className="flex h-[34px] sm:h-[38px] items-baseline justify-between gap-x-3">
            <div className="flex min-w-0 items-baseline gap-x-2.5 sm:gap-x-3 overflow-hidden">
              <div
                data-hero-reading="true"
                className="flex h-[32px] sm:h-[36px] shrink-0 items-baseline whitespace-nowrap font-mono text-[26px] sm:text-[30px] font-medium leading-none tracking-[-0.02em] tabular-nums text-[var(--text)]"
              >
                <span
                  className={cn(
                    stats.isExceeded
                      ? isCriticalRule
                        ? "text-[var(--fault)]"
                        : "text-[var(--warn)]"
                      : "text-[var(--text)]",
                  )}
                >
                  {stats.latestVal !== null && Number.isFinite(stats.latestVal) ? (
                    <NumberTicker
                      value={stats.latestVal}
                      decimals={activeDecimals}
                      resetKey={tickerResetKey}
                    />
                  ) : (
                    "—"
                  )}
                </span>
                {activeMetric.unit && (
                  <span className="ml-1 font-sans text-xs font-normal leading-none tracking-normal text-[var(--text-muted)]">
                    {activeMetric.unit}
                  </span>
                )}
              </div>

              {statusInlineText && (
                <span
                  title={trendTitle}
                  data-trend-indicator={stats.trendDirection}
                  className={cn(
                    "min-w-0 truncate whitespace-nowrap text-[12px] leading-none font-medium tabular-nums",
                    stats.isExceeded
                      ? isCriticalRule
                        ? "text-[var(--fault)]"
                        : "text-[var(--warn)]"
                      : "text-[var(--text-muted)]",
                  )}
                >
                  {statusInlineText}
                </span>
              )}
            </div>

            <span className="shrink-0 whitespace-nowrap font-mono text-[11px] leading-none tabular-nums text-[var(--text-muted)]">
              更新于 {stats.latestTimeLabel}
            </span>
          </div>

          {/* Borderless Inline Spec Strip (Strict single-line height on sm+ for 0.000px shift) */}
          <div
            data-secondary-stats="true"
            className="flex min-h-[18px] sm:h-[18px] flex-wrap sm:flex-nowrap items-center gap-x-3 sm:gap-x-4 gap-y-0.5 text-[11.5px] leading-[18px] overflow-hidden"
          >
            <div className="inline-flex shrink-0 items-baseline gap-1 whitespace-nowrap">
              <span className="text-[var(--text-muted)]">峰值</span>
              <span className="font-mono font-medium tabular-nums text-[var(--text-secondary)]">
                {stats.peak !== null && Number.isFinite(stats.peak) ? (
                  <NumberTicker
                    value={stats.peak}
                    decimals={activeDecimals}
                    resetKey={tickerResetKey}
                  />
                ) : (
                  "—"
                )}
                {activeMetric.unit && stats.peak !== null && (
                  <span className="ml-0.5 text-[10.5px] font-normal text-[var(--text-muted)]">
                    {activeMetric.unit}
                  </span>
                )}
              </span>
            </div>

            <span className="text-[var(--glass-border-strong)] select-none">·</span>

            <div className="inline-flex shrink-0 items-baseline gap-1 whitespace-nowrap">
              <span className="text-[var(--text-muted)]">均值</span>
              <span className="font-mono font-medium tabular-nums text-[var(--text-secondary)]">
                {stats.avg !== null && Number.isFinite(stats.avg) ? (
                  <NumberTicker
                    value={stats.avg}
                    decimals={activeDecimals}
                    resetKey={tickerResetKey}
                  />
                ) : (
                  "—"
                )}
                {activeMetric.unit && stats.avg !== null && (
                  <span className="ml-0.5 text-[10.5px] font-normal text-[var(--text-muted)]">
                    {activeMetric.unit}
                  </span>
                )}
              </span>
            </div>

            <span className="text-[var(--glass-border-strong)] select-none">·</span>

            <div className="inline-flex min-w-0 items-baseline gap-1 whitespace-nowrap">
              <span className="shrink-0 text-[var(--text-muted)]">额定阈值</span>
              {activeMetric.enabled === false ? (
                <span
                  data-threshold-summary="disabled"
                  className="font-sans text-[11px] text-[var(--text-muted)]"
                >
                  已禁用告警
                </span>
              ) : thresholdRangeText ? (
                <span
                  data-threshold-summary="true"
                  className="inline-flex items-center gap-1 font-mono font-medium tabular-nums text-[var(--text-secondary)]"
                >
                  <span>{thresholdRangeText}</span>
                  {activeMetric.severity === "critical" && (
                    <span
                      data-threshold-severity-badge="critical"
                      className="rounded-full border border-[var(--fault-border)] bg-[var(--fault-soft)] px-1.5 py-0.2 font-sans text-[10px] font-medium text-[var(--fault)]"
                    >
                      严重
                    </span>
                  )}
                </span>
              ) : (
                <span
                  data-threshold-summary="unset"
                  className="inline-flex items-center gap-1.5 font-sans font-normal text-[var(--text-muted)]"
                >
                  <span>未设阈值</span>
                  {userRole === "admin" && onOpenThingModel && (
                    <button
                      type="button"
                      data-inline-config-metric-btn="true"
                      onClick={onOpenThingModel}
                      className="inline-flex items-center gap-0.5 text-[11px] font-medium text-[var(--accent)] underline-offset-2 hover:underline leading-none cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60 rounded"
                    >
                      <span>配置物模型指标</span>
                    </button>
                  )}
                </span>
              )}
            </div>
          </div>
        </div>
      ) : loading ? (
        <div className="space-y-1" data-hero-telemetry="loading">
          <Skeleton className="h-[34px] sm:h-[38px] w-44 rounded-xl" />
          <Skeleton className="h-[18px] w-64 rounded-md" />
        </div>
      ) : (
        <div className="space-y-1" data-hero-telemetry="empty">
          <div className="flex h-[34px] sm:h-[38px] items-baseline justify-between gap-x-3">
            <div className="flex min-w-0 items-baseline gap-x-2.5 sm:gap-x-3 overflow-hidden">
              <div
                data-hero-reading="true"
                className="flex h-[32px] sm:h-[36px] shrink-0 items-baseline whitespace-nowrap font-mono text-[26px] sm:text-[30px] font-medium leading-none tracking-[-0.02em] tabular-nums text-[var(--text-muted)]"
              >
                <span>—</span>
                {activeMetric?.unit && (
                  <span className="ml-1 font-sans text-xs font-normal leading-none tracking-normal text-[var(--text-muted)]">
                    {activeMetric.unit}
                  </span>
                )}
              </div>
              <span className="min-w-0 truncate whitespace-nowrap text-[12px] leading-none font-medium text-[var(--text-muted)]">
                等待首帧遥测采样
              </span>
            </div>
            <span className="shrink-0 whitespace-nowrap font-mono text-[11px] leading-none tabular-nums text-[var(--text-muted)]">
              暂无采样
            </span>
          </div>

          <div
            data-secondary-stats="true"
            className="flex min-h-[18px] sm:h-[18px] flex-wrap sm:flex-nowrap items-center gap-x-3 sm:gap-x-4 gap-y-0.5 text-[11.5px] leading-[18px] overflow-hidden"
          >
            <div className="inline-flex shrink-0 items-baseline gap-1 whitespace-nowrap">
              <span className="text-[var(--text-muted)]">峰值</span>
              <span className="font-mono font-medium tabular-nums text-[var(--text-secondary)]">
                —
              </span>
            </div>
            <span className="text-[var(--glass-border-strong)] select-none">·</span>
            <div className="inline-flex shrink-0 items-baseline gap-1 whitespace-nowrap">
              <span className="text-[var(--text-muted)]">均值</span>
              <span className="font-mono font-medium tabular-nums text-[var(--text-secondary)]">
                —
              </span>
            </div>
            <span className="text-[var(--glass-border-strong)] select-none">·</span>
            <div className="inline-flex min-w-0 items-baseline gap-1 whitespace-nowrap">
              <span className="shrink-0 text-[var(--text-muted)]">额定阈值</span>
              {activeMetric?.enabled === false ? (
                <span
                  data-threshold-summary="disabled"
                  className="font-sans text-[11px] text-[var(--text-muted)]"
                >
                  已禁用告警
                </span>
              ) : thresholdRangeText ? (
                <span
                  data-threshold-summary="true"
                  className="font-mono font-medium tabular-nums text-[var(--text-secondary)]"
                >
                  {thresholdRangeText}
                </span>
              ) : (
                <span
                  data-threshold-summary="unset"
                  className="font-sans font-normal text-[var(--text-muted)]"
                >
                  未设阈值
                </span>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Restrained Monochrome Apple Single-Row Horizontally Scrollable Metric Tab Strip */}
      <div className="min-w-0 max-w-full">
        <div
          data-metric-tab-scroller="true"
          className="no-scrollbar flex h-[32px] max-w-full items-center overflow-x-auto"
        >
          <div
            role="tablist"
            aria-label="遥测维度切换"
            className="inline-flex flex-nowrap items-center gap-0.5 rounded-full bg-[var(--glass-pill-bg)] p-0.5 whitespace-nowrap"
          >
            {visibleMetrics.map((m) => {
              const active = activeMetric?.metric_key === m.metric_key;
              const dec = clampPrecision(m.precision);
              const previewVal = latestTabValueByKey.get(m.metric_key);
              const hasPreview =
                typeof previewVal === "number" && Number.isFinite(previewVal);
              const evalTab =
                m.enabled === false
                  ? { exceeded: false, overMax: false, belowMin: false, hasThreshold: false }
                  : evaluateMetricThresholds(
                      previewVal,
                      m.min_threshold,
                      m.max_threshold,
                    );
              const compactUnit = compactTabUnit(m.metric_key, m.unit);
              const isDiscovered = m.source === "discovered";

              return (
                <button
                  key={m.metric_key}
                  ref={active ? activeTabRef : undefined}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  data-metric-tab={m.metric_key}
                  data-metric-source={m.source}
                  title={
                    isDiscovered
                      ? `${m.display_name}（自动发现指标 · 可前往物模型纳管并配置阈值）`
                      : m.display_name
                  }
                  onClick={() => setActiveMetricKey(m.metric_key)}
                  className={cn(
                    "relative inline-flex h-[28px] shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-3 text-xs font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60",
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
                    {isDiscovered && (
                      <span
                        data-metric-discovered-dot={m.metric_key}
                        aria-label="自动发现指标"
                        className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--accent)]"
                      />
                    )}
                    <span>{m.display_name}</span>
                    {hasPreview && (
                      <span
                        className={cn(
                          "font-mono text-[11px] tabular-nums transition-colors",
                          active
                            ? "text-[var(--text-secondary)]"
                            : "text-[var(--text-muted)]/80",
                        )}
                      >
                        {previewVal.toFixed(dec)}
                        {compactUnit}
                      </span>
                    )}
                    {evalTab.exceeded && (
                      <span
                        data-metric-exceeded-dot={m.metric_key}
                        title={`${m.display_name}${evalTab.overMax ? "超过上限阈值" : "低于下限阈值"}`}
                        className={cn(
                          "h-1.5 w-1.5 shrink-0 rounded-full",
                          m.severity === "critical" ? "bg-[var(--fault)]" : "bg-[var(--warn)]",
                        )}
                      />
                    )}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      </div>

      {/* Airy Unobstructed Recharts AreaChart Canvas (Adaptive zero-scroll height) */}
      <div data-monitor-chart-slot="true">
        {loading ? (
          <Skeleton className="monitor-chart-canvas w-full rounded-2xl" />
        ) : chartData.length === 0 ? (
          <div
            data-telemetry-empty="true"
            className="monitor-chart-canvas flex flex-col items-center justify-center gap-2.5 px-6 text-center"
          >
            <div className="flex h-9 w-9 items-center justify-center rounded-full bg-[var(--glass-pill-bg)] text-[var(--text-muted)]">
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
        ) : !stats?.hasSeriesPoints && activeMetric ? (
          <div
            data-metric-no-points="true"
            className="monitor-chart-canvas flex flex-col items-center justify-center gap-2.5 px-6 text-center"
          >
            <div className="flex h-9 w-9 items-center justify-center rounded-full bg-[var(--glass-pill-bg)] text-[var(--text-muted)]">
              <Radio className="h-4 w-4" />
            </div>
            <div className="space-y-1">
              <p className="m-0 text-sm font-medium text-[var(--text-primary)]">
                指标「{activeMetric.display_name}」暂无遥测曲线数据
              </p>
              <p className="m-0 text-xs text-[var(--text-muted)]">
                最近 {chartData.length} 帧遥测尚未上报字段{" "}
                <code className="font-mono">{activeMetric.metric_key}</code>
                ，推送包含该字段的 HTTP / MQTT 数据后将自动绘制曲线。
              </p>
            </div>
            {onJumpToAssets && (
              <RippleButton variant="glass" size="xs" onClick={onJumpToAssets}>
                <span>前往设备接入推送测试帧</span>
                <ArrowRight className="h-3 w-3" />
              </RippleButton>
            )}
          </div>
        ) : (
          <div
            data-telemetry-chart-canvas="true"
            className="monitor-chart-canvas w-full overflow-hidden"
          >
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart
                data={chartData}
                margin={{ top: 10, right: 12, left: 0, bottom: 2 }}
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
                  tickFormatter={(v: number) => formatFinite(v, activeDecimals)}
                />
                {activeMetric && (
                  <Tooltip
                    cursor={{
                      stroke: theme === "dark" ? "#4b443b" : "#d5cab7",
                      strokeWidth: 1,
                      strokeDasharray: "3 3",
                    }}
                    content={<TelemetryTooltip activeMetric={activeMetric} />}
                  />
                )}
                {activeMetric &&
                  activeMetric.enabled !== false &&
                  activeMetric.max_threshold !== null && (
                  <ReferenceLine
                    y={activeMetric.max_threshold}
                    stroke={
                      stats?.anyExceeded
                        ? theme === "dark"
                          ? "rgba(224,90,77,0.55)"
                          : "rgba(192,57,43,0.48)"
                        : theme === "dark"
                          ? "rgba(158,149,135,0.4)"
                          : "rgba(122,114,100,0.4)"
                    }
                    strokeWidth={1}
                    strokeDasharray="4 4"
                    label={{
                      value: `${activeMetric.min_threshold !== null ? "上限" : "阈值"} ${formatFinite(activeMetric.max_threshold, activeDecimals)}${activeMetric.unit ? ` ${activeMetric.unit}` : ""}`,
                      position: "insideTopRight",
                      fill: stats?.anyExceeded
                        ? theme === "dark"
                          ? "#e05a4d"
                          : "#c0392b"
                        : theme === "dark"
                          ? "#9e9587"
                          : "#7a7264",
                      fontSize: 10.5,
                      fontWeight: 500,
                    }}
                  />
                )}
                {activeMetric &&
                  activeMetric.enabled !== false &&
                  activeMetric.min_threshold !== null && (
                  <ReferenceLine
                    y={activeMetric.min_threshold}
                    stroke={
                      stats?.anyExceeded
                        ? theme === "dark"
                          ? "rgba(224,90,77,0.55)"
                          : "rgba(192,57,43,0.48)"
                        : theme === "dark"
                          ? "rgba(158,149,135,0.4)"
                          : "rgba(122,114,100,0.4)"
                    }
                    strokeWidth={1}
                    strokeDasharray="4 4"
                    label={{
                      value: `下限 ${formatFinite(activeMetric.min_threshold, activeDecimals)}${activeMetric.unit ? ` ${activeMetric.unit}` : ""}`,
                      position: "insideBottomRight",
                      fill: stats?.anyExceeded
                        ? theme === "dark"
                          ? "#e05a4d"
                          : "#c0392b"
                        : theme === "dark"
                          ? "#9e9587"
                          : "#7a7264",
                      fontSize: 10.5,
                      fontWeight: 500,
                    }}
                  />
                )}
                <Area
                  type="monotone"
                  dataKey="activeValue"
                  connectNulls={false}
                  stroke={strokeColor}
                  strokeWidth={1.75}
                  fill={`url(#${gradientId})`}
                  isAnimationActive={false}
                  dot={renderLiveTipDot}
                  activeDot={{
                    r: 4,
                    fill: strokeColor,
                    stroke: theme === "dark" ? "#25221e" : "#fffdf9",
                    strokeWidth: 2,
                  }}
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        )}
      </div>

      {/* Dynamic Extension Metric Threshold Overview Strip (Single-row scroll below chart so chart Y never shifts) */}
      {configuredExtensionMetrics.length > 0 && (
        <div
          data-extension-metrics-strip="true"
          className="no-scrollbar flex flex-nowrap items-center gap-2 overflow-x-auto"
        >
          {configuredExtensionMetrics.map((ext) => {
            const dec = clampPrecision(ext.precision);
            const val = latestTabValueByKey.get(ext.metric_key);
            const hasVal = typeof val === "number" && Number.isFinite(val);
            const isEnabled = ext.enabled !== false;
            const evalExt = isEnabled
              ? evaluateMetricThresholds(val, ext.min_threshold, ext.max_threshold)
              : { exceeded: false, overMax: false, belowMin: false, hasThreshold: false };
            const rangeText = formatThresholdRangeText(
              ext.min_threshold,
              ext.max_threshold,
              ext.unit,
              dec,
            );
            const selected = activeMetric?.metric_key === ext.metric_key;

            return (
              <button
                key={ext.metric_key}
                type="button"
                data-extension-rule-pill={ext.metric_key}
                data-exceeded={evalExt.exceeded ? "true" : "false"}
                onClick={() => setActiveMetricKey(ext.metric_key)}
                className={cn(
                  "inline-flex shrink-0 items-center gap-2 whitespace-nowrap rounded-xl border px-2.5 py-1 text-left text-[11.5px] transition-colors cursor-pointer",
                  evalExt.exceeded
                    ? ext.severity === "critical"
                      ? "border-[var(--fault-border)] bg-[var(--fault-soft)] text-[var(--fault)]"
                      : "border-[var(--warn-border)] bg-[var(--warn-soft)] text-[var(--warn)]"
                    : selected
                      ? "border-[var(--border-strong)] bg-[var(--surface-hover)] text-[var(--text)]"
                      : "border-[var(--border)] bg-[var(--glass-subtle-bg)] text-[var(--text-secondary)] hover:border-[var(--border-strong)]",
                )}
              >
                <span
                  className={cn(
                    "h-1.5 w-1.5 shrink-0 rounded-full",
                    !isEnabled
                      ? "bg-[var(--text-muted)]"
                      : evalExt.exceeded
                        ? ext.severity === "critical"
                          ? "bg-[var(--fault)]"
                          : "bg-[var(--warn)]"
                        : "bg-[var(--ok)]",
                  )}
                />
                <span className="font-medium text-[var(--text-primary)]">
                  {ext.display_name}
                </span>
                <span className="font-mono tabular-nums">
                  {hasVal ? `${val.toFixed(dec)}${ext.unit ? ` ${ext.unit}` : ""}` : "—"}
                </span>
                {rangeText && (
                  <span className="font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
                    ({isEnabled ? rangeText : "已禁用"})
                  </span>
                )}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
});
