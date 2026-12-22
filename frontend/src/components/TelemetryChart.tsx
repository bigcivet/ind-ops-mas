import { useMemo, useState } from "react";
import type { DeviceItem, TelemetryPoint } from "../types/api";

type MetricKey = "temperature" | "vibration" | "current" | "rpm";

interface MetricConfig {
  key: MetricKey;
  label: string;
  unit: string;
  color: string;
  threshold?: number;
}

interface TelemetryChartProps {
  device: DeviceItem;
  records: TelemetryPoint[];
  loading: boolean;
}

function formatTimeLabel(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso.slice(11, 16);
  const hh = String(date.getHours()).padStart(2, "0");
  const mm = String(date.getMinutes()).padStart(2, "0");
  return `${hh}:${mm}`;
}

export function TelemetryChart({ device, records, loading }: TelemetryChartProps) {
  const [metric, setMetric] = useState<MetricKey>("temperature");
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  const metrics: MetricConfig[] = useMemo(
    () => [
      {
        key: "temperature",
        label: "温度",
        unit: "°C",
        color: "#dc2626",
        threshold: device.temp_threshold,
      },
      {
        key: "vibration",
        label: "振动",
        unit: "mm/s",
        color: "#d97706",
        threshold: device.vibration_threshold,
      },
      {
        key: "current",
        label: "电流",
        unit: "A",
        color: "#2563eb",
        threshold: device.current_threshold,
      },
      {
        key: "rpm",
        label: "转速",
        unit: "RPM",
        color: "#0d9488",
      },
    ],
    [device.current_threshold, device.temp_threshold, device.vibration_threshold],
  );

  const activeConfig = metrics.find((m) => m.key === metric) ?? metrics[0];
  const sortedRecords = useMemo(
    () =>
      [...records].sort(
        (a, b) => new Date(a.ts).getTime() - new Date(b.ts).getTime(),
      ),
    [records],
  );

  const latest = sortedRecords.length > 0 ? sortedRecords[sortedRecords.length - 1] : null;
  const inspected =
    hoverIdx !== null && sortedRecords[hoverIdx] ? sortedRecords[hoverIdx] : latest;

  // SVG chart dimensions
  const width = 760;
  const height = 250;
  const padLeft = 56;
  const padRight = 24;
  const padTop = 20;
  const padBottom = 34;
  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;

  const chartData = useMemo(() => {
    if (sortedRecords.length === 0) return null;
    const values = sortedRecords.map((r) => r[activeConfig.key]);
    const allNums =
      activeConfig.threshold !== undefined ? [...values, activeConfig.threshold] : values;
    const rawMin = Math.min(...allNums);
    const rawMax = Math.max(...allNums);
    const span = rawMax - rawMin || Math.max(Math.abs(rawMax) * 0.2, 10);
    const minVal = Math.max(0, rawMin - span * 0.15);
    const maxVal = rawMax + span * 0.15;

    const toX = (idx: number) =>
      sortedRecords.length === 1
        ? padLeft + plotW / 2
        : padLeft + (idx / (sortedRecords.length - 1)) * plotW;
    const toY = (val: number) =>
      padTop + plotH - ((val - minVal) / (maxVal - minVal || 1)) * plotH;

    const points = sortedRecords.map((r, idx) => ({
      x: toX(idx),
      y: toY(r[activeConfig.key]),
      val: r[activeConfig.key],
      record: r,
    }));

    const linePath = points
      .map((p, i) => `${i === 0 ? "M" : "L"} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`)
      .join(" ");

    const areaPath =
      points.length > 1
        ? `${linePath} L ${points[points.length - 1].x.toFixed(1)} ${(padTop + plotH).toFixed(1)} L ${points[0].x.toFixed(1)} ${(padTop + plotH).toFixed(1)} Z`
        : "";

    const yTicks = [0, 0.25, 0.5, 0.75, 1].map((ratio) => {
      const val = minVal + (maxVal - minVal) * (1 - ratio);
      return {
        val,
        y: padTop + plotH * ratio,
      };
    });

    const thresholdY =
      activeConfig.threshold !== undefined ? toY(activeConfig.threshold) : null;

    return { points, linePath, areaPath, yTicks, thresholdY };
  }, [activeConfig.key, activeConfig.threshold, plotH, plotW, sortedRecords]);

  return (
    <div className="panel">
      <div className="panel-header">
        <div>
          <h3 className="panel-title">
            设备遥测趋势监控 · {device.name}
            <span className="mono-tag">{device.device_id}</span>
          </h3>
          <p className="panel-subtitle">
            产线 {device.line_id} · 类型 {device.device_type} · 阈值：温度 {device.temp_threshold}°C / 振动{" "}
            {device.vibration_threshold} mm/s / 电流 {device.current_threshold} A
          </p>
        </div>
        <div className="metric-pills">
          {metrics.map((m) => (
            <button
              key={m.key}
              type="button"
              className={`pill-btn ${metric === m.key ? "pill-btn-active" : ""}`}
              onClick={() => setMetric(m.key)}
            >
              {m.label} ({m.unit})
            </button>
          ))}
        </div>
      </div>

      {inspected && (
        <div className="telemetry-stat-strip">
          <div className="stat-chip">
            <span className="stat-chip-label">采样时间</span>
            <span className="stat-chip-val mono">{formatTimeLabel(inspected.ts)}</span>
          </div>
          <div className={`stat-chip ${inspected.temperature > device.temp_threshold ? "stat-chip-alert" : ""}`}>
            <span className="stat-chip-label">温度</span>
            <span className="stat-chip-val mono">{inspected.temperature.toFixed(1)} °C</span>
          </div>
          <div className={`stat-chip ${inspected.vibration > device.vibration_threshold ? "stat-chip-alert" : ""}`}>
            <span className="stat-chip-label">振动</span>
            <span className="stat-chip-val mono">{inspected.vibration.toFixed(2)} mm/s</span>
          </div>
          <div className={`stat-chip ${inspected.current > device.current_threshold ? "stat-chip-alert" : ""}`}>
            <span className="stat-chip-label">电流</span>
            <span className="stat-chip-val mono">{inspected.current.toFixed(1)} A</span>
          </div>
          <div className="stat-chip">
            <span className="stat-chip-label">转速</span>
            <span className="stat-chip-val mono">{inspected.rpm.toFixed(0)} RPM</span>
          </div>
          <div className="stat-chip">
            <span className="stat-chip-label">健康度</span>
            <span className="stat-chip-val mono">{inspected.health_score.toFixed(1)}</span>
          </div>
        </div>
      )}

      {loading ? (
        <div className="empty-box">正在加载遥测曲线...</div>
      ) : !chartData ? (
        <div className="empty-box">该设备暂无遥测采样记录。</div>
      ) : (
        <div className="chart-wrapper">
          <svg
            viewBox={`0 0 ${width} ${height}`}
            className="telemetry-svg"
            role="img"
            aria-label={`${device.name} ${activeConfig.label} 趋势图`}
            onMouseLeave={() => setHoverIdx(null)}
          >
            <defs>
              <linearGradient id="metricAreaGrad" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={activeConfig.color} stopOpacity="0.22" />
                <stop offset="100%" stopColor={activeConfig.color} stopOpacity="0.01" />
              </linearGradient>
            </defs>

            {/* Horizontal grid lines & Y axis labels */}
            {chartData.yTicks.map((tick, i) => (
              <g key={i}>
                <line
                  x1={padLeft}
                  y1={tick.y}
                  x2={width - padRight}
                  y2={tick.y}
                  stroke="#e2e8f0"
                  strokeDasharray="3 3"
                />
                <text
                  x={padLeft - 8}
                  y={tick.y + 4}
                  textAnchor="end"
                  fontSize="11"
                  fill="#64748b"
                  fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                >
                  {tick.val.toFixed(activeConfig.key === "rpm" ? 0 : 1)}
                </text>
              </g>
            ))}

            {/* Threshold reference line */}
            {chartData.thresholdY !== null && activeConfig.threshold !== undefined && (
              <g>
                <line
                  x1={padLeft}
                  y1={chartData.thresholdY}
                  x2={width - padRight}
                  y2={chartData.thresholdY}
                  stroke="#ef4444"
                  strokeWidth="1.5"
                  strokeDasharray="6 4"
                />
                <text
                  x={width - padRight - 4}
                  y={chartData.thresholdY - 6}
                  textAnchor="end"
                  fontSize="11"
                  fontWeight="600"
                  fill="#dc2626"
                >
                  告警阈值 {activeConfig.threshold} {activeConfig.unit}
                </text>
              </g>
            )}

            {/* Area & line */}
            {chartData.areaPath && (
              <path d={chartData.areaPath} fill="url(#metricAreaGrad)" />
            )}
            <path
              d={chartData.linePath}
              fill="none"
              stroke={activeConfig.color}
              strokeWidth="2.5"
              strokeLinejoin="round"
              strokeLinecap="round"
            />

            {/* Data points & X axis labels */}
            {chartData.points.map((pt, idx) => {
              const isOver =
                activeConfig.threshold !== undefined && pt.val > activeConfig.threshold;
              const isHighlighted = hoverIdx === idx;
              const showXTick =
                chartData.points.length <= 8 ||
                idx === 0 ||
                idx === chartData.points.length - 1 ||
                idx % 2 === 0;
              return (
                <g key={idx}>
                  {showXTick && (
                    <text
                      x={pt.x}
                      y={height - 10}
                      textAnchor="middle"
                      fontSize="11"
                      fill="#64748b"
                      fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                    >
                      {formatTimeLabel(pt.record.ts)}
                    </text>
                  )}
                  <circle
                    cx={pt.x}
                    cy={pt.y}
                    r={isHighlighted ? 6 : isOver || pt.record.is_anomaly ? 4.5 : 3.2}
                    fill={isOver || pt.record.is_anomaly ? "#dc2626" : "#ffffff"}
                    stroke={isOver || pt.record.is_anomaly ? "#991b1b" : activeConfig.color}
                    strokeWidth="2"
                    style={{ cursor: "pointer" }}
                    onMouseEnter={() => setHoverIdx(idx)}
                  />
                </g>
              );
            })}
          </svg>
        </div>
      )}
    </div>
  );
}
