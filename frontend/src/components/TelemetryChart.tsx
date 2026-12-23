import { useMemo, useState } from "react";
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
import { Badge } from "./ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "./ui/card";
import { Skeleton } from "./ui/skeleton";
import { Tabs, TabsList, TabsTrigger } from "./ui/tabs";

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
      value: `${point.temperature.toFixed(1)} °C`,
      over: point.temperature > device.temp_threshold,
    },
    {
      key: "vibration",
      label: "振动",
      value: `${point.vibration.toFixed(2)} mm/s`,
      over: point.vibration > device.vibration_threshold,
    },
    {
      key: "current",
      label: "电流",
      value: `${point.current.toFixed(1)} A`,
      over: point.current > device.current_threshold,
    },
    {
      key: "rpm",
      label: "转速",
      value: `${point.rpm.toFixed(0)} RPM`,
      over: false,
    },
  ];

  return (
    <div className="min-w-[200px] rounded-xl border border-[var(--border-default)] bg-[var(--surface-elevated)] p-3 shadow-xl backdrop-blur-md">
      <div className="mb-2 flex items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-1.5">
        <span className="font-mono text-[11px] font-medium tabular-nums text-[var(--text-secondary)]">
          {point.fullTime}
        </span>
        {point.is_anomaly ? (
          <Badge variant="danger" className="px-1.5 py-0 text-[10px]">
            异常采样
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
              "flex items-center justify-between gap-4 rounded px-1.5 py-0.5 text-xs",
              row.key === activeKey && "bg-[var(--surface-subtle)] font-medium",
            )}
          >
            <span className="text-[var(--text-secondary)]">{row.label}</span>
            <span
              className={cn(
                "font-mono tabular-nums",
                row.over
                  ? "font-semibold text-red-500 dark:text-red-400"
                  : "text-[var(--text-primary)]",
              )}
            >
              {row.value}
            </span>
          </div>
        ))}
      </div>

      <div className="mt-2 flex items-center justify-between border-t border-[var(--border-subtle)] pt-1.5 text-[11px]">
        <span className="text-[var(--text-muted)]">健康度评分</span>
        <span
          className={cn(
            "font-mono font-semibold tabular-nums",
            point.health_score >= 80
              ? "text-emerald-600 dark:text-emerald-400"
              : point.health_score >= 60
                ? "text-amber-600 dark:text-amber-400"
                : "text-red-600 dark:text-red-400",
          )}
        >
          {point.health_score.toFixed(1)} / 100
        </span>
      </div>
    </div>
  );
}

export function TelemetryChart({ device, records, loading }: TelemetryChartProps) {
  const { theme } = useTheme();
  const [metric, setMetric] = useState<MetricKey>("temperature");

  const metrics: MetricConfig[] = useMemo(
    () => [
      {
        key: "temperature",
        label: "温度",
        unit: "°C",
        colorDark: "#f87171",
        colorLight: "#dc2626",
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
        colorDark: "#60a5fa",
        colorLight: "#2563eb",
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
  const strokeColor =
    theme === "dark" ? activeConfig.colorDark : activeConfig.colorLight;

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
    const vals = chartData.map((d) => d[activeConfig.key]);
    const latest = chartData[chartData.length - 1];
    const latestVal = latest[activeConfig.key];
    const peak = Math.max(...vals);
    const avg = vals.reduce((acc, v) => acc + v, 0) / vals.length;
    const isOver =
      activeConfig.threshold !== undefined && latestVal > activeConfig.threshold;

    const allNums =
      activeConfig.threshold !== undefined
        ? [...vals, activeConfig.threshold]
        : vals;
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

  const gridStroke = theme === "dark" ? "rgba(148,163,184,0.12)" : "#e2e8f0";
  const axisStroke = theme === "dark" ? "#64748b" : "#64748b";
  const gradientId = `telemetry-grad-${device.device_id}-${activeConfig.key}`;

  return (
    <Card className="h-full flex flex-col">
      <CardHeader className="pb-3">
        <div className="min-w-0">
          <CardTitle className="flex-wrap">
            <Activity className="h-4 w-4 text-blue-500 dark:text-blue-400 shrink-0" />
            <span>遥测趋势监控 · {device.name}</span>
            <Badge variant="mono">{device.device_id}</Badge>
          </CardTitle>
          <CardDescription>
            产线 {device.line_id} · 类型 {device.device_type} · 额定阈值：T ≤{" "}
            <span className="font-mono tabular-nums">{device.temp_threshold}°C</span> / V ≤{" "}
            <span className="font-mono tabular-nums">{device.vibration_threshold}mm/s</span> / I ≤{" "}
            <span className="font-mono tabular-nums">{device.current_threshold}A</span>
          </CardDescription>
        </div>

        <Tabs
          value={metric}
          onValueChange={(val) => setMetric(val as MetricKey)}
          className="shrink-0"
        >
          <TabsList>
            {metrics.map((m) => {
              const Icon = m.icon;
              return (
                <TabsTrigger key={m.key} value={m.key}>
                  <Icon className="h-3.5 w-3.5" />
                  <span>{m.label}</span>
                </TabsTrigger>
              );
            })}
          </TabsList>
        </Tabs>
      </CardHeader>

      <CardContent className="flex flex-1 flex-col gap-4">
        {/* Metric Summary Strip */}
        {stats ? (
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-5">
            <div
              className={cn(
                "rounded-lg border px-3 py-2",
                stats.isOver
                  ? "border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)]"
                  : "border-[var(--border-subtle)] bg-[var(--surface-subtle)]",
              )}
            >
              <div className="flex items-center justify-between text-[11px] text-[var(--text-muted)]">
                <span>最新读数</span>
                {stats.isOver && (
                  <AlertTriangle className="h-3 w-3 text-red-500 dark:text-red-400" />
                )}
              </div>
              <div
                className={cn(
                  "mt-0.5 font-mono text-sm font-semibold tabular-nums",
                  stats.isOver
                    ? "text-red-600 dark:text-red-400"
                    : "text-[var(--text-primary)]",
                )}
              >
                {stats.latestVal.toFixed(activeConfig.decimals)} {activeConfig.unit}
              </div>
            </div>

            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-subtle)] px-3 py-2">
              <div className="text-[11px] text-[var(--text-muted)]">窗口峰值</div>
              <div className="mt-0.5 font-mono text-sm font-semibold tabular-nums text-[var(--text-primary)]">
                {stats.peak.toFixed(activeConfig.decimals)} {activeConfig.unit}
              </div>
            </div>

            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-subtle)] px-3 py-2">
              <div className="text-[11px] text-[var(--text-muted)]">窗口均值</div>
              <div className="mt-0.5 font-mono text-sm font-semibold tabular-nums text-[var(--text-primary)]">
                {stats.avg.toFixed(activeConfig.decimals)} {activeConfig.unit}
              </div>
            </div>

            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-subtle)] px-3 py-2">
              <div className="text-[11px] text-[var(--text-muted)]">额定阈值</div>
              <div className="mt-0.5 font-mono text-sm font-semibold tabular-nums text-[var(--text-primary)]">
                {activeConfig.threshold !== undefined
                  ? `${activeConfig.threshold} ${activeConfig.unit}`
                  : "参考曲线"}
              </div>
            </div>

            <div className="col-span-2 sm:col-span-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-subtle)] px-3 py-2">
              <div className="text-[11px] text-[var(--text-muted)]">实时健康度</div>
              <div
                className={cn(
                  "mt-0.5 font-mono text-sm font-semibold tabular-nums",
                  stats.latest.health_score >= 80
                    ? "text-emerald-600 dark:text-emerald-400"
                    : stats.latest.health_score >= 60
                      ? "text-amber-600 dark:text-amber-400"
                      : "text-red-600 dark:text-red-400",
                )}
              >
                {stats.latest.health_score.toFixed(1)}
                <span className="text-[11px] font-normal text-[var(--text-muted)]"> /100</span>
              </div>
            </div>
          </div>
        ) : (
          loading && <Skeleton className="h-14 w-full" />
        )}

        {/* Recharts AreaChart Container */}
        {loading ? (
          <Skeleton className="h-[270px] w-full" />
        ) : chartData.length === 0 ? (
          <div className="flex h-[270px] items-center justify-center rounded-xl border border-dashed border-[var(--border-default)] text-xs text-[var(--text-muted)]">
            该设备暂无遥测采样记录。
          </div>
        ) : (
          <div className="h-[276px] w-full rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-elevated)]/60 p-3 pt-4">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart
                data={chartData}
                margin={{ top: 14, right: 18, left: 0, bottom: 4 }}
              >
                <defs>
                  <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor={strokeColor} stopOpacity={0.28} />
                    <stop offset="95%" stopColor={strokeColor} stopOpacity={0.01} />
                  </linearGradient>
                </defs>
                <CartesianGrid
                  strokeDasharray="3 3"
                  stroke={gridStroke}
                  vertical={false}
                />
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
                    v.toFixed(activeConfig.key === "rpm" ? 0 : 1)
                  }
                />
                <Tooltip
                  cursor={{
                    stroke: theme === "dark" ? "rgba(148,163,184,0.35)" : "#94a3b8",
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
                    stroke="#ef4444"
                    strokeWidth={1.5}
                    strokeDasharray="6 4"
                    label={{
                      value: `告警阈值 ${activeConfig.threshold} ${activeConfig.unit}`,
                      position: "insideTopRight",
                      fill: theme === "dark" ? "#f87171" : "#dc2626",
                      fontSize: 11,
                      fontWeight: 600,
                    }}
                  />
                )}
                <Area
                  type="monotone"
                  dataKey={activeConfig.key}
                  stroke={strokeColor}
                  strokeWidth={2.25}
                  fill={`url(#${gradientId})`}
                  isAnimationActive={true}
                  animationDuration={320}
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
                    const over =
                      activeConfig.threshold !== undefined &&
                      payload[activeConfig.key] > activeConfig.threshold;
                    if (!over && !payload.is_anomaly) {
                      return (
                        <circle
                          key={`dot-${index ?? 0}`}
                          cx={cx}
                          cy={cy}
                          r={2.5}
                          fill={theme === "dark" ? "#0b0f17" : "#ffffff"}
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
                        r={4.2}
                        fill="#ef4444"
                        stroke={theme === "dark" ? "#111827" : "#ffffff"}
                        strokeWidth={1.5}
                      />
                    );
                  }}
                  activeDot={{
                    r: 5.5,
                    fill: strokeColor,
                    stroke: theme === "dark" ? "#0b0f17" : "#ffffff",
                    strokeWidth: 2,
                  }}
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
