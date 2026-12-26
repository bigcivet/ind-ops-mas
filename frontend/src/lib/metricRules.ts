import type {
  CommonMetricPresetItem,
  DeviceItem,
  DeviceMetricItem,
  DeviceMetricRuleInput,
  DeviceMetricRuleItem,
  DeviceTypeMetricTemplateItem,
  RuleSeverity,
} from "../types/api";
import {
  BUILTIN_METRIC_KEYS,
  MAX_CUSTOM_METRICS_PER_DEVICE,
  validateClientMetricKey,
} from "./thingModel.ts";

export const MAX_METRIC_RULES_PER_DEVICE = 32;

export interface MetricRuleDraft {
  id: number;
  metric_key: string;
  label: string;
  unit: string;
  min_threshold: string;
  max_threshold: string;
  severity: RuleSeverity;
  enabled: boolean;
  is_builtin: boolean;
  precision: number;
  visible: boolean;
  sort_order: number;
}

export const FALLBACK_COMMON_CUSTOM_METRICS: readonly CommonMetricPresetItem[] = [
  {
    metric_key: "oil_pressure_bar",
    label: "液压油压",
    unit: "bar",
    min_threshold: 4.5,
    max_threshold: 22.0,
    severity: "critical",
    precision: 1,
  },
  {
    metric_key: "discharge_pressure_mpa",
    label: "排气压力",
    unit: "MPa",
    min_threshold: 0.5,
    max_threshold: 1.0,
    severity: "critical",
    precision: 2,
  },
  {
    metric_key: "flow_rate_lpm",
    label: "冷却液流量",
    unit: "L/min",
    min_threshold: 15.0,
    max_threshold: 120.0,
    severity: "critical",
    precision: 1,
  },
  {
    metric_key: "tank_level_pct",
    label: "油箱/水箱液位",
    unit: "%",
    min_threshold: 25.0,
    max_threshold: 95.0,
    severity: "warning",
    precision: 1,
  },
  {
    metric_key: "power_kw",
    label: "运行功率",
    unit: "kW",
    min_threshold: null,
    max_threshold: 30.0,
    severity: "warning",
    precision: 1,
  },
  {
    metric_key: "spindle_load_pct",
    label: "主轴负载率",
    unit: "%",
    min_threshold: null,
    max_threshold: 85.0,
    severity: "warning",
    precision: 1,
  },
  {
    metric_key: "coolant_temp_c",
    label: "冷却液温度",
    unit: "°C",
    min_threshold: null,
    max_threshold: 45.0,
    severity: "warning",
    precision: 1,
  },
  {
    metric_key: "bearing_temp_c",
    label: "轴承温度",
    unit: "°C",
    min_threshold: null,
    max_threshold: 80.0,
    severity: "critical",
    precision: 1,
  },
];

function makeRule(
  metric_key: string,
  label: string,
  unit: string,
  min_threshold: number | null,
  max_threshold: number | null,
  severity: RuleSeverity,
  enabled: boolean,
  is_builtin: boolean,
  precision: number,
  sort_order: number,
): DeviceMetricRuleItem {
  return {
    metric_key,
    label,
    unit,
    min_threshold,
    max_threshold,
    severity,
    enabled,
    is_builtin,
    precision,
    visible: enabled,
    source: is_builtin ? "builtin" : "custom",
    sort_order,
  };
}

export const FALLBACK_DEVICE_TYPE_TEMPLATES: readonly DeviceTypeMetricTemplateItem[] = [
  {
    device_type: "cnc_machine",
    label: "CNC 数控加工中心",
    description: "覆盖主轴温升、高频振动、进给电流、主轴转速及负载率/冷却液温度",
    matched_preset: "cnc_machine",
    is_fallback: false,
    rules: [
      makeRule("temperature", "主轴温度", "°C", null, 75, "warning", true, true, 1, 10),
      makeRule("vibration", "主轴振动", "mm/s", null, 6.0, "warning", true, true, 2, 20),
      makeRule("current", "运行电流", "A", null, 38, "warning", true, true, 1, 30),
      makeRule("rpm", "主轴转速", "RPM", 1200, 4500, "warning", true, true, 0, 40),
      makeRule("spindle_load_pct", "主轴负载率", "%", null, 85, "warning", true, false, 1, 110),
      makeRule("coolant_temp_c", "冷却液温度", "°C", null, 45, "warning", true, false, 1, 120),
    ],
  },
  {
    device_type: "air_compressor",
    label: "螺杆空气压缩机",
    description: "重点监控排气压力、排气温度、主机振动与润滑油温",
    matched_preset: "air_compressor",
    is_fallback: false,
    rules: [
      makeRule("temperature", "排气温度", "°C", null, 90, "critical", true, true, 1, 10),
      makeRule("vibration", "机头振动", "mm/s", null, 8.0, "warning", true, true, 2, 20),
      makeRule("current", "主电机电流", "A", null, 55, "warning", true, true, 1, 30),
      makeRule("rpm", "转子转速", "RPM", 1500, 3600, "warning", true, true, 0, 40),
      makeRule("discharge_pressure_mpa", "排气压力", "MPa", 0.5, 1.0, "critical", true, false, 2, 110),
      makeRule("oil_temp_c", "润滑油温", "°C", null, 85, "warning", true, false, 1, 120),
    ],
  },
  {
    device_type: "hydraulic_press",
    label: "液压机",
    description: "重点监控主缸油压上下限、油箱液位与液压油温",
    matched_preset: "hydraulic_press",
    is_fallback: false,
    rules: [
      makeRule("temperature", "液压油温", "°C", null, 68, "warning", true, true, 1, 10),
      makeRule("vibration", "机身振动", "mm/s", null, 6.5, "warning", true, true, 2, 20),
      makeRule("current", "油泵电流", "A", null, 42, "warning", true, true, 1, 30),
      makeRule("rpm", "油泵转速", "RPM", null, null, "warning", false, true, 0, 40),
      makeRule("oil_pressure_bar", "主缸油压", "bar", 4.5, 22.0, "critical", true, false, 1, 110),
      makeRule("tank_level_pct", "油箱液位", "%", 30, 95, "warning", true, false, 1, 120),
    ],
  },
  {
    device_type: "hydraulic_pump",
    label: "高压液压泵",
    description: "监控泵体温度、振动、电流、额定转速及出口油压",
    matched_preset: "hydraulic_pump",
    is_fallback: false,
    rules: [
      makeRule("temperature", "泵体温度", "°C", null, 70, "warning", true, true, 1, 10),
      makeRule("vibration", "泵体振动", "mm/s", null, 7.5, "warning", true, true, 2, 20),
      makeRule("current", "运行电流", "A", null, 32, "warning", true, true, 1, 30),
      makeRule("rpm", "泵轴转速", "RPM", 950, 2200, "warning", true, true, 0, 40),
      makeRule("oil_pressure_bar", "出口油压", "bar", 4.5, 20.0, "critical", true, false, 1, 110),
    ],
  },
  {
    device_type: "cooling_pump",
    label: "冷却循环泵",
    description: "监控冷却液流量防断流、水箱液位与电机温升",
    matched_preset: "cooling_pump",
    is_fallback: false,
    rules: [
      makeRule("temperature", "泵体温度", "°C", null, 65, "warning", true, true, 1, 10),
      makeRule("vibration", "运行振动", "mm/s", null, 5.5, "warning", true, true, 2, 20),
      makeRule("current", "电机电流", "A", null, 25, "warning", true, true, 1, 30),
      makeRule("rpm", "水泵转速", "RPM", null, null, "warning", false, true, 0, 40),
      makeRule("flow_rate_lpm", "冷却液流量", "L/min", 15, 120, "critical", true, false, 1, 110),
      makeRule("tank_level_pct", "水箱液位", "%", 25, 95, "warning", true, false, 1, 120),
    ],
  },
  {
    device_type: "vibration_sensor",
    label: "外部振动传感器（单指标）",
    description: "仅启用振动幅值告警，默认禁用温度/电流/转速避免单指标传感器误报",
    matched_preset: "vibration_sensor",
    is_fallback: false,
    rules: [
      makeRule("vibration", "振动速度 RMS", "mm/s", null, 6.5, "critical", true, true, 2, 10),
      makeRule("temperature", "温度", "°C", null, 75, "warning", false, true, 1, 20),
      makeRule("current", "电流", "A", null, 45, "warning", false, true, 1, 30),
      makeRule("rpm", "转速", "RPM", null, null, "warning", false, true, 0, 40),
    ],
  },
  {
    device_type: "spindle_motor",
    label: "高速主轴电机",
    description: "监控绕组温度、微幅振动、高转速区间、主轴负载与功率",
    matched_preset: "spindle_motor",
    is_fallback: false,
    rules: [
      makeRule("temperature", "绕组温度", "°C", null, 85, "critical", true, true, 1, 10),
      makeRule("vibration", "轴承振动", "mm/s", null, 4.5, "warning", true, true, 2, 20),
      makeRule("current", "相电流", "A", null, 40, "warning", true, true, 1, 30),
      makeRule("rpm", "主轴转速", "RPM", 800, 12000, "warning", true, true, 0, 40),
      makeRule("spindle_load_pct", "主轴负载率", "%", null, 85, "warning", true, false, 1, 110),
      makeRule("power_kw", "有功功率", "kW", null, 22, "warning", true, false, 1, 120),
    ],
  },
  {
    device_type: "induction_motor",
    label: "变频感应电机",
    description: "监控定子温度、轴承振动、负载电流、转速与功率",
    matched_preset: "induction_motor",
    is_fallback: false,
    rules: [
      makeRule("temperature", "定子温度", "°C", null, 85, "warning", true, true, 1, 10),
      makeRule("vibration", "轴承振动", "mm/s", null, 5.5, "warning", true, true, 2, 20),
      makeRule("current", "运行电流", "A", null, 45, "warning", true, true, 1, 30),
      makeRule("rpm", "电机转速", "RPM", 800, 2000, "warning", true, true, 0, 40),
      makeRule("power_kw", "运行功率", "kW", null, 30, "warning", true, false, 1, 110),
    ],
  },
  {
    device_type: "welding_robot",
    label: "焊接机械臂",
    description: "监控关节伺服温度、微振、焊接电流与功率",
    matched_preset: "welding_robot",
    is_fallback: false,
    rules: [
      makeRule("temperature", "伺服温度", "°C", null, 65, "warning", true, true, 1, 10),
      makeRule("vibration", "末端振动", "mm/s", null, 4.5, "warning", true, true, 2, 20),
      makeRule("current", "伺服电流", "A", null, 28, "warning", true, true, 1, 30),
      makeRule("rpm", "关节转速", "RPM", null, null, "warning", false, true, 0, 40),
      makeRule("power_kw", "焊接功率", "kW", null, 18, "warning", true, false, 1, 110),
    ],
  },
  {
    device_type: "conveyor_drive",
    label: "输送带驱动",
    description: "监控减速机温度、振动、过载电流与传动转速防打滑",
    matched_preset: "conveyor_drive",
    is_fallback: false,
    rules: [
      makeRule("temperature", "减速机温度", "°C", null, 68, "warning", true, true, 1, 10),
      makeRule("vibration", "传动振动", "mm/s", null, 6.5, "warning", true, true, 2, 20),
      makeRule("current", "驱动电流", "A", null, 24, "warning", true, true, 1, 30),
      makeRule("rpm", "驱动转速", "RPM", 600, 1800, "warning", true, true, 0, 40),
    ],
  },
  {
    device_type: "temperature_sensor",
    label: "外部温控传感节点（单指标）",
    description: "仅启用温度告警，默认禁用振动/电流/转速避免误报",
    matched_preset: "temperature_sensor",
    is_fallback: false,
    rules: [
      makeRule("temperature", "监测温度", "°C", null, 75, "critical", true, true, 1, 10),
      makeRule("vibration", "振动", "mm/s", null, 7.5, "warning", false, true, 2, 20),
      makeRule("current", "电流", "A", null, 45, "warning", false, true, 1, 30),
      makeRule("rpm", "转速", "RPM", null, null, "warning", false, true, 0, 40),
    ],
  },
  {
    device_type: "generic_industrial",
    label: "通用工业设备（轻量模板）",
    description: "适用于任意自定义工业设备类型，可自由增删改指标规则",
    matched_preset: "generic_industrial",
    is_fallback: false,
    rules: [
      makeRule("temperature", "温度", "°C", null, 80, "warning", true, true, 1, 10),
      makeRule("vibration", "振动", "mm/s", null, 7.5, "warning", true, true, 2, 20),
      makeRule("current", "电流", "A", null, 45, "warning", true, true, 1, 30),
      makeRule("rpm", "转速", "RPM", null, null, "warning", false, true, 0, 40),
    ],
  },
];

export function resolveTemplateForDeviceType(
  deviceType: string,
  templates: readonly DeviceTypeMetricTemplateItem[] = FALLBACK_DEVICE_TYPE_TEMPLATES,
): { template: DeviceTypeMetricTemplateItem; isFallback: boolean } {
  const normalized = deviceType.trim().toLowerCase();
  const list = templates.length > 0 ? templates : FALLBACK_DEVICE_TYPE_TEMPLATES;
  const exact = list.find((t) => t.device_type.toLowerCase() === normalized);
  if (exact) {
    return { template: exact, isFallback: false };
  }
  const fallback =
    list.find((t) => t.device_type === "generic_industrial") ??
    FALLBACK_DEVICE_TYPE_TEMPLATES[FALLBACK_DEVICE_TYPE_TEMPLATES.length - 1];
  return {
    template: {
      ...fallback,
      device_type: deviceType.trim() || "generic_industrial",
      matched_preset: fallback.device_type,
      is_fallback: Boolean(normalized && normalized !== "generic_industrial"),
    },
    isFallback: Boolean(normalized && normalized !== "generic_industrial"),
  };
}

export function ruleItemsToDrafts(
  rules: readonly DeviceMetricRuleItem[],
  nextId: () => number,
): MetricRuleDraft[] {
  return rules.map((r, idx) => ({
    id: nextId(),
    metric_key: r.metric_key,
    label: r.label,
    unit: r.unit ?? "",
    min_threshold: r.min_threshold !== null && r.min_threshold !== undefined ? String(r.min_threshold) : "",
    max_threshold: r.max_threshold !== null && r.max_threshold !== undefined ? String(r.max_threshold) : "",
    severity: r.severity === "critical" ? "critical" : "warning",
    enabled: Boolean(r.enabled),
    is_builtin: Boolean(r.is_builtin || BUILTIN_METRIC_KEYS.has(r.metric_key)),
    precision: Number.isInteger(r.precision) ? r.precision : 1,
    visible: r.visible !== undefined ? Boolean(r.visible) : Boolean(r.enabled),
    sort_order: Number.isInteger(r.sort_order) ? r.sort_order : (idx + 1) * 10,
  }));
}

export function deviceToRuleDrafts(
  device: DeviceItem,
  nextId: () => number,
  fetchedMetrics?: readonly DeviceMetricItem[] | null,
): MetricRuleDraft[] {
  if (fetchedMetrics && fetchedMetrics.length > 0) {
    return fetchedMetrics.map((m, idx) => ({
      id: nextId(),
      metric_key: m.metric_key,
      label: m.display_name,
      unit: m.unit ?? "",
      min_threshold: m.min_threshold !== null && m.min_threshold !== undefined ? String(m.min_threshold) : "",
      max_threshold: m.max_threshold !== null && m.max_threshold !== undefined ? String(m.max_threshold) : "",
      severity: m.severity === "critical" ? "critical" : "warning",
      enabled: m.enabled !== undefined ? Boolean(m.enabled) : true,
      is_builtin: Boolean(m.is_builtin || BUILTIN_METRIC_KEYS.has(m.metric_key)),
      precision: Number.isInteger(m.precision) ? m.precision : 1,
      visible: Boolean(m.visible),
      sort_order: Number.isInteger(m.sort_order) ? m.sort_order : (idx + 1) * 10,
    }));
  }
  if (device.metric_rules && device.metric_rules.length > 0) {
    return ruleItemsToDrafts(device.metric_rules, nextId);
  }
  return ruleItemsToDrafts(
    [
      makeRule("temperature", "温度", "°C", null, device.temp_threshold, "warning", true, true, 1, 10),
      makeRule("vibration", "振动", "mm/s", null, device.vibration_threshold, "warning", true, true, 2, 20),
      makeRule("current", "电流", "A", null, device.current_threshold, "warning", true, true, 1, 30),
      makeRule(
        "rpm",
        "转速",
        "RPM",
        device.rpm_min_threshold ?? null,
        device.rpm_max_threshold ?? null,
        "warning",
        true,
        true,
        0,
        40,
      ),
    ],
    nextId,
  );
}

export function presetToRuleDraft(
  preset: CommonMetricPresetItem,
  nextId: () => number,
  sortOrder: number,
): MetricRuleDraft {
  return {
    id: nextId(),
    metric_key: preset.metric_key,
    label: preset.label,
    unit: preset.unit,
    min_threshold:
      preset.min_threshold !== null && preset.min_threshold !== undefined
        ? String(preset.min_threshold)
        : "",
    max_threshold:
      preset.max_threshold !== null && preset.max_threshold !== undefined
        ? String(preset.max_threshold)
        : "",
    severity: preset.severity === "critical" ? "critical" : "warning",
    enabled: true,
    is_builtin: BUILTIN_METRIC_KEYS.has(preset.metric_key),
    precision: preset.precision,
    visible: true,
    sort_order: sortOrder,
  };
}

export function createBlankCustomRuleDraft(
  nextId: () => number,
  sortOrder: number,
): MetricRuleDraft {
  return {
    id: nextId(),
    metric_key: "",
    label: "",
    unit: "",
    min_threshold: "",
    max_threshold: "",
    severity: "warning",
    enabled: true,
    is_builtin: false,
    precision: 1,
    visible: true,
    sort_order: sortOrder,
  };
}

function parseOptionalFiniteNumber(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : Number.NaN;
}

export function validateMetricRuleDrafts(
  drafts: readonly MetricRuleDraft[],
):
  | { ok: true; rules: DeviceMetricRuleInput[] }
  | { ok: false; error: string } {
  if (drafts.length > MAX_METRIC_RULES_PER_DEVICE) {
    return {
      ok: false,
      error: `单台设备最多允许配置 ${MAX_METRIC_RULES_PER_DEVICE} 条指标告警规则。`,
    };
  }

  const seenKeys = new Set<string>();
  const rules: DeviceMetricRuleInput[] = [];
  let customCount = 0;

  for (let i = 0; i < drafts.length; i++) {
    const draft = drafts[i];
    const keyRes = validateClientMetricKey(draft.metric_key, { allowBuiltin: true });
    if (!keyRes.ok) {
      return { ok: false, error: `第 ${i + 1} 条规则：${keyRes.error}` };
    }
    if (seenKeys.has(keyRes.key)) {
      return {
        ok: false,
        error: `指标键名 '${keyRes.key}' 重复，每台设备的指标键必须唯一。`,
      };
    }
    seenKeys.add(keyRes.key);
    if (!BUILTIN_METRIC_KEYS.has(keyRes.key)) {
      customCount += 1;
      if (customCount > MAX_CUSTOM_METRICS_PER_DEVICE) {
        return {
          ok: false,
          error: `单台设备最多允许配置 ${MAX_CUSTOM_METRICS_PER_DEVICE} 个非内置自定义指标规则。`,
        };
      }
    }

    const cleanLabel = draft.label.trim();
    const cleanUnit = draft.unit.trim();
    if (!cleanLabel || cleanLabel.length > 64) {
      return {
        ok: false,
        error: `指标 '${keyRes.key}' 请填写 1~64 字符的中文显示名称。`,
      };
    }
    if (cleanLabel.includes("<") || cleanLabel.includes(">")) {
      return {
        ok: false,
        error: `指标 '${keyRes.key}' 显示名称不允许包含 '<' 或 '>' 字符。`,
      };
    }
    if (cleanUnit.length > 24 || cleanUnit.includes("<") || cleanUnit.includes(">")) {
      return {
        ok: false,
        error: `指标 '${keyRes.key}' 单位不合法或超过 24 字符。`,
      };
    }

    const minVal = parseOptionalFiniteNumber(draft.min_threshold);
    const maxVal = parseOptionalFiniteNumber(draft.max_threshold);
    if ((minVal !== null && Number.isNaN(minVal)) || (maxVal !== null && Number.isNaN(maxVal))) {
      return {
        ok: false,
        error: `指标「${cleanLabel}」的告警上下限必须为有限数字。`,
      };
    }
    if (minVal !== null && maxVal !== null && minVal >= maxVal) {
      return {
        ok: false,
        error: `指标「${cleanLabel}」的告警下限必须严格小于告警上限。`,
      };
    }

    const builtinMaxCaps: Record<string, number> = {
      temperature: 250,
      vibration: 100,
      current: 500,
      rpm: 30000,
    };
    if (keyRes.key in builtinMaxCaps) {
      const cap = builtinMaxCaps[keyRes.key];
      if (maxVal !== null && (maxVal <= 0 || maxVal > cap)) {
        return {
          ok: false,
          error: `内置指标「${cleanLabel}」上限需在 (0, ${cap}] 范围内。`,
        };
      }
      const minFloor = keyRes.key === "temperature" ? -40 : 0;
      if (minVal !== null && (minVal < minFloor || minVal > cap)) {
        return {
          ok: false,
          error: `内置指标「${cleanLabel}」下限需在 [${minFloor}, ${cap}] 范围内。`,
        };
      }
    }

    rules.push({
      metric_key: keyRes.key,
      label: cleanLabel,
      unit: cleanUnit,
      min_threshold: minVal,
      max_threshold: maxVal,
      severity: draft.severity === "critical" ? "critical" : "warning",
      enabled: Boolean(draft.enabled),
      precision: draft.precision,
      visible: draft.enabled ? true : draft.visible,
      sort_order: Number.isInteger(draft.sort_order) ? draft.sort_order : (i + 1) * 10,
    });
  }

  return { ok: true, rules };
}
