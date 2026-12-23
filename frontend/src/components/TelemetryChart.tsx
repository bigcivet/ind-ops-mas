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
import { cn, formatShortTime, formatTimeHM } from "../lib/utils";
import type { DeviceItem, TelemetryPoint } from "../types/api";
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
    <div className="liquid-glass-elevated min-w-[196px] rounded-xl p-3">
      <div className="mb-1.5 flex items-center justify-between gap-2 border-b border-[var(--glass-hairline)] pb-1.5">
        <span className="font-mono text-[11px] font-medium tabular-nums text-[var(--text-secondary)]">
          {point.fullTime}
        </span>
        {point.is_anomaly ? (
          <Badge variant="danger" className="px-1.5 py-0 text-[10px]">
            越限
          </Badge>
        ) : (
          <Badge variant="ok" className="px-1.5 py-0 text-[10px]">
            正常
          </Badge>
        )}
      </div>

      <div className="space-y-1">
        {rows.map((row) => (
          <div
            key={row.key}
            className={cn(
              "flex items-center justify-between gap-4 rounded-md px-1.5 py-0.5 text-xs",
              row.key === activeKey && "bg-[var(--glass-pill-bg)] font-medium",
            )}
          >
            <span className="text-[var(--text-secondary)]">{row.label}</span>
            <span
              className={cn(
                "font-mono tabular-nums",
                row.over
                  ? "font-semibold text-rose-500"
                  : "text-[var(--text-primary)]",
              )}
            >
              {row.value}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

export function TelemetryChart({ device, records, loading }: TelemetryChartProps) {
  const { theme } = useTheme();
  const [metric, setMetric] = useState<MetricKey>("temperature");
  const safeUid = useId().replace(/[^a-zA-Z0-9_-]/g, "");

  const metrics: MetricConfig[] = useMemo(
    () => [
      {
        key: "temperature",
        label: "温度",
        unit: "°C",
        colorDark: "#ff453a",
        colorLight: "#d70015",
        threshold: device.temp_threshold,
        decimals: 1,
      },
      {
        key: "vibration",
        label: "振动",
        unit: "mm/s",
        colorDark: "#ff9f0a",
        colorLight: "#c93400",
        threshold: device.vibration_threshold,
        decimals: 2,
      },
      {
        key: "current",
        label: "电流",
        unit: "A",
        colorDark: "#0a84ff",
        colorLight: "#0071e3",
        threshold: device.current_threshold,
        decimals: 1,
      },
      {
        key: "rpm",
        label: "转速",
        unit: "RPM",
        colorDark: "#30d158",
        colorLight: "#1b8a42",
        decimals: 0,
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
    const pad = Math.max((maxNum - minNum) * 0.18, maxNum * 0.06, 1);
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

  const gridStroke = theme === "dark" ? "rgba(255,255,255,0.07)" : "rgba(0,0,0,0.06)";
  const axisStroke = theme === "dark" ? "#8a8a95" : "#59595e";
  const gradientId = `tel-grad-${safeUid}-${activeConfig.key}`;

  return (
    <div className="space-y-5">
      {/* Metric Segmented Control + Naked 4-Number Editorial Readouts */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div
          role="tablist"
          aria-label="遥测维度切换"
          className="inline-flex items-center gap-0.5 rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] p-0.5"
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
                  "relative rounded-full px-3 py-1 text-xs font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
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
            最新采样 {stats.latest.fullTime}
          </span>
        )}
      </div>

      {/* Naked 4 High-Contrast Tabular Numbers (Zero Small Boxes!) */}
      {stats ? (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-4 border-y border-[var(--glass-hairline)] py-4">
          <div>
            <div className="flex items-center gap-1.5 text-[11px] text-[var(--text-muted)]">
              <span>最新读数</span>
              {stats.isOver && (
                <span className="text-[10px] font-semibold text-rose-500">越限</span>
              )}
            </div>
            <div
              className={cn(
                "mt-1 font-mono text-2xl font-semibold tabular-nums tracking-tight",
                stats.isOver ? "text-rose-500" : "text-[var(--text-primary)]",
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

          <div>
            <div className="text-[11px] text-[var(--text-muted)]">窗口峰值</div>
            <div className="mt-1 font-mono text-xl font-medium tabular-nums text-[var(--text-primary)]">
              {formatFinite(stats.peak, activeConfig.decimals)}
              <span className="ml-1 text-xs font-normal text-[var(--text-muted)]">
                {activeConfig.unit}
              </span>
            </div>
          </div>

          <div>
            <div className="text-[11px] text-[var(--text-muted)]">窗口均值</div>
            <div className="mt-1 font-mono text-xl font-medium tabular-nums text-[var(--text-primary)]">
              {formatFinite(stats.avg, activeConfig.decimals)}
              <span className="ml-1 text-xs font-normal text-[var(--text-muted)]">
                {activeConfig.unit}
              </span>
            </div>
          </div>

          <div>
            <div className="text-[11px] text-[var(--text-muted)]">额定阈值</div>
            <div className="mt-1 font-mono text-xl font-medium tabular-nums text-[var(--text-primary)]">
              {activeConfig.threshold !== undefined ? (
                <>
                  {formatFinite(
                    activeConfig.threshold,
                    activeConfig.key === "vibration" ? 1 : 0,
                  )}
                  <span className="ml-1 text-xs font-normal text-[var(--text-muted)]">
                    {activeConfig.unit}
                  </span>
                </>
              ) : (
                <span className="text-sm text-[var(--text-muted)]">参考曲线</span>
              )}
            </div>
          </div>
        </div>
      ) : (
        loading && <Skeleton className="h-16 w-full" />
      )}

      {/* Full-Width Immediate-Draw Recharts AreaChart (isAnimationActive={false} guarantees 100% complete curve!) */}
      <div>
        {loading ? (
          <Skeleton className="h-[310px] w-full" />
        ) : chartData.length === 0 ? (
          <div className="flex h-[310px] items-center justify-center rounded-2xl border border-dashed border-[var(--glass-border)] text-xs text-[var(--text-muted)]">
            该设备暂无遥测采样记录。
          </div>
        ) : (
          <div className="h-[316px] w-full">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart
                data={chartData}
                margin={{ top: 14, right: 12, left: -8, bottom: 2 }}
              >
                <defs>
                  <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
                    <stop
                      offset="0%"
                      stopColor={strokeColor}
                      stopOpacity={theme === "dark" ? 0.18 : 0.12}
                    />
                    <stop offset="100%" stopColor={strokeColor} stopOpacity={0.0} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke={gridStroke} vertical={false} />
                <XAxis
                  dataKey="timeLabel"
                  tick={{ fontSize: 11, fill: axisStroke }}
                  tickLine={false}
                  axisLine={{ stroke: gridStroke }}
                  minTickGap={26}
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
                    stroke: theme === "dark" ? "rgba(255,255,255,0.22)" : "rgba(0,0,0,0.18)",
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
                    stroke="#ff453a"
                    strokeOpacity={0.78}
                    strokeWidth={1.25}
                    strokeDasharray="5 4"
                    label={{
                      value: `告警阈值 ${formatFinite(activeConfig.threshold, activeConfig.key === "vibration" ? 1 : 0)} ${activeConfig.unit}`,
                      position: "insideTopRight",
                      fill: theme === "dark" ? "#ff8a80" : "#c81e32",
                      fontSize: 11,
                      fontWeight: 500,
                    }}
                  />
                )}
                <Area
                  type="monotone"
                  dataKey={activeConfig.key}
                  stroke={strokeColor}
                  strokeWidth={2}
                  fill={`url(#${gradientId})`}
                  isAnimationActive={false}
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
                          r={2.2}
                          fill={theme === "dark" ? "#121215" : "#ffffff"}
                          stroke={strokeColor}
                          strokeWidth={1.5}
                        />
                      );
                    }
                    return (
                      <circle
                        key={`dot-anom-${index ?? 0}`}
                        cx={cx}
                        cy={cy}
                        r={3.5}
                        fill="#ff453a"
                        stroke={theme === "dark" ? "#121215" : "#ffffff"}
                        strokeWidth={1.5}
                      />
                    );
                  }}
                  activeDot={{
                    r: 5,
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
