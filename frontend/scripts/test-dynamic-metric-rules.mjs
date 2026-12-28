import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const helperEntry = path.resolve(__dirname, "../src/lib/metricRules.ts");
const typesPath = path.resolve(__dirname, "../src/types/api.ts");
const clientPath = path.resolve(__dirname, "../src/api/client.ts");
const assetsPath = path.resolve(__dirname, "../src/components/AssetIngestView.tsx");
const chartPath = path.resolve(__dirname, "../src/components/TelemetryChart.tsx");
const thingModalPath = path.resolve(__dirname, "../src/components/ThingModelModal.tsx");

async function loadHelperModule() {
  try {
    return await import(pathToFileURL(helperEntry).href);
  } catch (err) {
    if (
      err &&
      typeof err === "object" &&
      "code" in err &&
      err.code === "ERR_UNKNOWN_FILE_EXTENSION"
    ) {
      const { build } = await import("esbuild");
      const result = await build({
        entryPoints: [helperEntry],
        bundle: true,
        format: "esm",
        platform: "browser",
        write: false,
      });
      const code = result.outputFiles[0].text;
      const dataUrl = `data:text/javascript;base64,${Buffer.from(code, "utf8").toString("base64")}`;
      return import(dataUrl);
    }
    throw err;
  }
}

async function runTests() {
  const helper = await loadHelperModule();

  let seq = 1;
  const nextId = () => seq++;

  // 1. Device-type template resolution (exact match + custom fallback)
  const pressRes = helper.resolveTemplateForDeviceType("hydraulic_press");
  assert.equal(pressRes.isFallback, false);
  assert.equal(pressRes.template.matched_preset, "hydraulic_press");
  const oilRule = pressRes.template.rules.find((r) => r.metric_key === "oil_pressure_bar");
  assert.ok(oilRule, "hydraulic_press template must include oil_pressure_bar");
  assert.equal(oilRule.min_threshold, 4.5);
  assert.equal(oilRule.max_threshold, 22.0);
  assert.equal(oilRule.severity, "critical");
  assert.equal(oilRule.is_builtin, false);

  const vibRes = helper.resolveTemplateForDeviceType("vibration_sensor");
  assert.equal(vibRes.isFallback, false);
  const vibRulesByKey = Object.fromEntries(
    vibRes.template.rules.map((r) => [r.metric_key, r]),
  );
  assert.equal(vibRulesByKey.vibration.enabled, true);
  assert.equal(vibRulesByKey.temperature.enabled, false);
  assert.equal(vibRulesByKey.current.enabled, false);
  assert.equal(vibRulesByKey.rpm.enabled, false);

  const coolRes = helper.resolveTemplateForDeviceType("cooling_pump");
  assert.equal(coolRes.isFallback, false);
  assert.ok(coolRes.template.rules.some((r) => r.metric_key === "flow_rate_lpm"));

  const customRes = helper.resolveTemplateForDeviceType("custom_rotary_kiln_09");
  assert.equal(customRes.isFallback, true);
  assert.equal(customRes.template.matched_preset, "generic_industrial");
  assert.equal(customRes.template.device_type, "custom_rotary_kiln_09");
  assert.ok(customRes.template.rules.length >= 3);

  // 2. Draft conversion & strict validation
  const drafts = helper.ruleItemsToDrafts(pressRes.template.rules, nextId);
  const valid = helper.validateMetricRuleDrafts(drafts);
  assert.equal(valid.ok, true);
  if (valid.ok) {
    assert.equal(valid.rules.length, pressRes.template.rules.length);
    const oilOut = valid.rules.find((r) => r.metric_key === "oil_pressure_bar");
    assert.equal(oilOut?.min_threshold, 4.5);
    assert.equal(oilOut?.max_threshold, 22.0);
    assert.equal(oilOut?.severity, "critical");
  }

  // Reject duplicate metric_key
  const dupDrafts = [
    ...drafts,
    helper.presetToRuleDraft(helper.FALLBACK_COMMON_CUSTOM_METRICS[0], nextId, 200),
  ];
  const dupRes = helper.validateMetricRuleDrafts(dupDrafts);
  assert.equal(dupRes.ok, false);

  // Reject min >= max
  const badRange = drafts.map((d) =>
    d.metric_key === "oil_pressure_bar"
      ? { ...d, min_threshold: "25", max_threshold: "20" }
      : d,
  );
  assert.equal(helper.validateMetricRuleDrafts(badRange).ok, false);

  // Reject invalid key & XSS in label
  const blank = helper.createBlankCustomRuleDraft(nextId, 300);
  assert.equal(
    helper.validateMetricRuleDrafts([{ ...blank, metric_key: "__proto__", label: "Bad" }]).ok,
    false,
  );
  assert.equal(
    helper.validateMetricRuleDrafts([
      { ...blank, metric_key: "custom_p", label: "<script>alert(1)</script>" },
    ]).ok,
    false,
  );

  // Reject > 24 custom (non-builtin) rules
  const tooManyCustom = Array.from({ length: 25 }, (_, i) => ({
    ...helper.createBlankCustomRuleDraft(nextId, 100 + i),
    metric_key: `extra_metric_${i}`,
    label: `扩展指标 ${i}`,
    max_threshold: "100",
  }));
  assert.equal(helper.validateMetricRuleDrafts(tooManyCustom).ok, false);

  // Reject > 32 total rules
  const tooMany = Array.from({ length: 33 }, (_, i) => ({
    ...helper.createBlankCustomRuleDraft(nextId, 100 + i),
    metric_key: `extra_metric_${i}`,
    label: `扩展指标 ${i}`,
    max_threshold: "100",
  }));
  assert.equal(helper.validateMetricRuleDrafts(tooMany).ok, false);

  // 3. TypeScript contracts, API client & UI invariants
  const typesSrc = fs.readFileSync(typesPath, "utf8");
  const clientSrc = fs.readFileSync(clientPath, "utf8");
  const assetsSrc = fs.readFileSync(assetsPath, "utf8");
  const chartSrc = fs.readFileSync(chartPath, "utf8");
  const thingModalSrc = fs.readFileSync(thingModalPath, "utf8");

  assert.match(typesSrc, /export type RuleSeverity = "warning" \| "critical";/);
  assert.match(typesSrc, /export interface DeviceMetricRuleInput/);
  assert.match(typesSrc, /export interface DeviceMetricRuleItem/);
  assert.match(typesSrc, /export interface DeviceTypeMetricTemplateItem/);
  assert.match(typesSrc, /export interface DeviceTypeTemplateListResponse/);
  assert.match(typesSrc, /metric_rules\?: DeviceMetricRuleInput\[\] \| null;/);

  assert.match(clientSrc, /getMetricTemplates/);
  assert.match(clientSrc, /\/api\/ingest\/metric-templates/);

  // AssetIngestView refactored away from fixed 4-slot inputs to dynamic rule cards
  assert.doesNotMatch(assetsSrc, /data-threshold-temp-input="true"/);
  assert.match(assetsSrc, /data-dynamic-metric-rules-editor="true"/);
  assert.match(assetsSrc, /data-reset-template-btn="true"/);
  assert.match(assetsSrc, /data-metric-rules-list="true"/);
  assert.match(assetsSrc, /data-metric-rule-card=/);
  assert.match(assetsSrc, /data-rule-enabled-switch=/);
  assert.match(assetsSrc, /data-rule-severity-select=/);
  assert.match(assetsSrc, /data-rule-min-input=/);
  assert.match(assetsSrc, /data-rule-max-input=/);
  assert.match(assetsSrc, /data-rule-delete-btn=/);
  assert.match(assetsSrc, /data-add-metric-rule-btn="true"/);
  assert.match(assetsSrc, /data-quick-metric-chip=/);
  assert.match(assetsSrc, /data-threshold-lock-badge="true"/);
  // P2-1: edit submit disabled during loadingEditRules & only sends metric_rules when dirty
  assert.match(assetsSrc, /disabled=\{savingDevice \|\| \(deviceModalMode === "edit" && loadingEditRules\)\}/);
  assert.match(assetsSrc, /const shouldSubmitMetricRules =\s*allowThresholds && \(deviceModalMode === "create" \|\| metricRulesDirty\)/);

  // TelemetryChart & ThingModelModal support severity, enabled, full min/max & extension rule overview strip
  assert.match(chartSrc, /data-extension-metrics-strip="true"/);
  assert.match(chartSrc, /data-extension-rule-pill=/);
  assert.match(chartSrc, /data-threshold-severity-badge="critical"/);
  assert.match(chartSrc, /data-threshold-summary="disabled"/);
  assert.match(chartSrc, /activeMetric\.enabled !== false &&\s*activeMetric\.max_threshold !== null/);
  assert.match(chartSrc, /activeMetric\.enabled !== false &&\s*activeMetric\.min_threshold !== null/);
  assert.match(
    chartSrc,
    /data-metric-discovered-dot=\{m\.metric_key\}[\s\S]*?border-\[var\(--text-muted\)\]/,
    "Auto-discovered metric tab indicator must use neutral muted ring rather than alarm/accent red dot",
  );
  assert.match(
    chartSrc,
    /const strokeColor = stats\?\.isExceeded/,
    "Telemetry chart curve color must track current live breach + device status so recovered devices turn green",
  );
  assert.match(thingModalSrc, /data-edit-metric-severity="true"/);
  assert.match(thingModalSrc, /data-edit-metric-enabled="true"/);
  assert.doesNotMatch(thingModalSrc, /isUpperOnlyBuiltin/);

  console.log(
    "PASS: dynamic metric threshold rules frontend tests (device-type templates, fallback, validation, UI & monitor linkage)",
  );
}

runTests().catch((err) => {
  console.error("FAIL:", err);
  process.exit(1);
});
