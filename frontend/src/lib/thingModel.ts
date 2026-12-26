import type { DeviceItem, DeviceMetricItem, TelemetryPoint } from "../types/api";

export const METRIC_KEY_RE = /^[a-z][a-z0-9_]{1,47}$/;
export const MAX_CUSTOM_METRICS_PER_DEVICE = 24;

export const BUILTIN_METRIC_KEYS = new Set<string>([
  "temperature",
  "vibration",
  "current",
  "rpm",
]);

export const BUILTIN_UPPER_ONLY_KEYS = new Set<string>([
  "temperature",
  "vibration",
  "current",
]);

export const BUILTIN_MAX_LIMITS: ReadonlyMap<string, number> = new Map<string, number>([
  ["temperature", 250],
  ["vibration", 100],
  ["current", 500],
  ["rpm", 30000],
]);

export const FORBIDDEN_METRIC_KEYS = new Set<string>([
  "__proto__",
  "constructor",
  "prototype",
  "tostring",
  "valueof",
  "hasownproperty",
  "device_id",
  "line_id",
  "ts",
  "timestamp",
  "health_score",
  "is_anomaly",
  "status_hint",
  "extra",
]);

export function clampPrecision(precision: number | null | undefined): number {
  if (typeof precision !== "number" || !Number.isFinite(precision)) return 1;
  return Math.max(0, Math.min(3, Math.round(precision)));
}

export function validateClientMetricKey(
  rawKey: string,
  options?: { allowBuiltin?: boolean },
): { ok: true; key: string } | { ok: false; error: string } {
  const cleaned = rawKey.trim().toLowerCase();
  if (!cleaned) {
    return { ok: false, error: "请输入指标键名（如 oil_pressure）。" };
  }
  if (!METRIC_KEY_RE.test(cleaned)) {
    return {
      ok: false,
      error: "指标键名需为 2~48 位小写字母、数字或下划线，且以小写字母开头。",
    };
  }
  if (FORBIDDEN_METRIC_KEYS.has(cleaned)) {
    return { ok: false, error: `指标键名 '${cleaned}' 为系统保留字段，请更换其他名称。` };
  }
  if (!options?.allowBuiltin && BUILTIN_METRIC_KEYS.has(cleaned)) {
    return {
      ok: false,
      error: `指标键名 '${cleaned}' 与内置核心指标冲突，请直接在内置指标中编辑。`,
    };
  }
  return { ok: true, key: cleaned };
}

/**
 * Prototype-safe numeric metric extraction from a TelemetryPoint.
 * Returns null if the metric was not reported on this record (never fabricates 0).
 */
export function readTelemetryMetricValue(
  point: TelemetryPoint | null | undefined,
  metricKey: string,
): number | null {
  if (!point || !metricKey) return null;
  if (metricKey === "temperature") {
    return Number.isFinite(point.temperature) ? point.temperature : null;
  }
  if (metricKey === "vibration") {
    return Number.isFinite(point.vibration) ? point.vibration : null;
  }
  if (metricKey === "current") {
    return Number.isFinite(point.current) ? point.current : null;
  }
  if (metricKey === "rpm") {
    return Number.isFinite(point.rpm) ? point.rpm : null;
  }
  const extra = point.extra;
  if (!extra || typeof extra !== "object") return null;
  if (!Object.prototype.hasOwnProperty.call(extra, metricKey)) return null;
  const val = extra[metricKey];
  return typeof val === "number" && Number.isFinite(val) ? val : null;
}

export interface ThresholdEvaluation {
  exceeded: boolean;
  overMax: boolean;
  belowMin: boolean;
  hasThreshold: boolean;
}

export function evaluateMetricThresholds(
  value: number | null | undefined,
  minThreshold: number | null | undefined,
  maxThreshold: number | null | undefined,
): ThresholdEvaluation {
  const hasMin = typeof minThreshold === "number" && Number.isFinite(minThreshold);
  const hasMax = typeof maxThreshold === "number" && Number.isFinite(maxThreshold);
  const hasThreshold = hasMin || hasMax;
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return { exceeded: false, overMax: false, belowMin: false, hasThreshold };
  }
  const overMax = hasMax && value > maxThreshold;
  const belowMin = hasMin && value < minThreshold;
  return {
    exceeded: overMax || belowMin,
    overMax,
    belowMin,
    hasThreshold,
  };
}

export function formatThresholdRangeText(
  minThreshold: number | null | undefined,
  maxThreshold: number | null | undefined,
  unit: string,
  precision: number,
): string | null {
  const dec = clampPrecision(precision);
  const hasMin = typeof minThreshold === "number" && Number.isFinite(minThreshold);
  const hasMax = typeof maxThreshold === "number" && Number.isFinite(maxThreshold);
  const unitSuffix = unit ? ` ${unit}` : "";

  if (hasMin && hasMax) {
    return `${minThreshold.toFixed(dec)} – ${maxThreshold.toFixed(dec)}${unitSuffix}`;
  }
  if (hasMax) {
    return `≤ ${maxThreshold.toFixed(dec)}${unitSuffix}`;
  }
  if (hasMin) {
    return `≥ ${minThreshold.toFixed(dec)}${unitSuffix}`;
  }
  return null;
}

export function compactTabUnit(metricKey: string, unit: string): string {
  if (unit === "°C") return "°";
  if (metricKey === "vibration" && unit === "mm/s") return "";
  if (metricKey === "rpm" && unit.toUpperCase() === "RPM") return "";
  if (unit === "A" || unit === "%" || unit === "V") return unit;
  if (unit && unit.length <= 5) return ` ${unit}`;
  return "";
}

export function buildFallbackBuiltinMetrics(device: DeviceItem): DeviceMetricItem[] {
  return [
    {
      metric_key: "temperature",
      display_name: "温度",
      unit: "°C",
      min_threshold: null,
      max_threshold: device.temp_threshold,
      severity: "warning",
      enabled: true,
      precision: 1,
      visible: true,
      source: "builtin",
      sort_order: 10,
      is_builtin: true,
      last_value: null,
      last_seen_at: null,
    },
    {
      metric_key: "vibration",
      display_name: "振动",
      unit: "mm/s",
      min_threshold: null,
      max_threshold: device.vibration_threshold,
      severity: "warning",
      enabled: true,
      precision: 2,
      visible: true,
      source: "builtin",
      sort_order: 20,
      is_builtin: true,
      last_value: null,
      last_seen_at: null,
    },
    {
      metric_key: "current",
      display_name: "电流",
      unit: "A",
      min_threshold: null,
      max_threshold: device.current_threshold,
      severity: "warning",
      enabled: true,
      precision: 1,
      visible: true,
      source: "builtin",
      sort_order: 30,
      is_builtin: true,
      last_value: null,
      last_seen_at: null,
    },
    {
      metric_key: "rpm",
      display_name: "转速",
      unit: "RPM",
      min_threshold: device.rpm_min_threshold ?? null,
      max_threshold: device.rpm_max_threshold ?? null,
      severity: "warning",
      enabled: true,
      precision: 0,
      visible: true,
      source: "builtin",
      sort_order: 40,
      is_builtin: true,
      last_value: null,
      last_seen_at: null,
    },
  ];
}
