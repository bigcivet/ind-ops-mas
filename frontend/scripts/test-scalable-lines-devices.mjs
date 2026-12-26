import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const helperEntry = path.resolve(__dirname, "../src/lib/lineDeviceLayout.ts");
const selectorPath = path.resolve(__dirname, "../src/components/ui/SmartLineSelector.tsx");
const dashboardPath = path.resolve(__dirname, "../src/components/DashboardView.tsx");
const assetsPath = path.resolve(__dirname, "../src/components/AssetIngestView.tsx");

async function loadHelperModule() {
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

function makeLine(index, overrides = {}) {
  const num = String(index).padStart(2, "0");
  return {
    line_id: `line-${num}`,
    name: `智能装配产线 ${num}`,
    description: `自动化产线 ${num}`,
    location: `${index} 号车间`,
    created_at: "2026-01-01T00:00:00Z",
    device_count: 2,
    online_count: 2,
    alert_count: 0,
    fault_count: 0,
    ...overrides,
  };
}

function makeDevice(index, overrides = {}) {
  const num = String(index).padStart(2, "0");
  return {
    device_id: `dev-${num}`,
    name: `工业设备 ${num}`,
    line_id: `line-${String(((index - 1) % 10) + 1).padStart(2, "0")}`,
    device_type: index % 2 === 0 ? "hydraulic_pump" : "cnc_machine",
    status: "running",
    protocol: index % 2 === 0 ? "http" : "mqtt",
    mqtt_topic: `factory/line/dev-${num}/telemetry`,
    simulator_enabled: index % 3 !== 0,
    temp_threshold: 75,
    vibration_threshold: 6.0,
    current_threshold: 38,
    rpm_min_threshold: null,
    rpm_max_threshold: null,
    latest_health_score: 92.5,
    updated_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

function makeAlert(index, deviceId, lineId, status = "open") {
  return {
    alert_id: `alert-${index}`,
    device_id: deviceId,
    line_id: lineId,
    severity: "critical",
    category: "over_temperature",
    message: "主轴温度越限",
    status,
    created_at: "2026-01-01T00:00:00Z",
    resolved_at: null,
  };
}

async function runTests() {
  const helper = await loadHelperModule();

  // -------------------------------------------------------------------------
  // 1. Multi-line threshold switching (<= 4 segmented pills vs > 4 combobox)
  // -------------------------------------------------------------------------
  assert.equal(helper.LINE_SEGMENTED_THRESHOLD, 4);
  for (const count of [0, 1, 2, 3, 4]) {
    assert.equal(
      helper.shouldUseLineCombobox(count),
      false,
      `lineCount=${count} must use segmented pill mode`,
    );
  }
  for (const count of [5, 10, 12, 50]) {
    assert.equal(
      helper.shouldUseLineCombobox(count),
      true,
      `lineCount=${count} must switch to searchable combobox mode`,
    );
  }

  // -------------------------------------------------------------------------
  // 2. Line summaries, alert-first sorting, and fuzzy search
  // -------------------------------------------------------------------------
  const lines12 = Array.from({ length: 12 }, (_, idx) =>
    makeLine(idx + 1, {
      alert_count: idx === 7 ? 3 : idx === 2 ? 1 : 0,
      fault_count: idx === 7 ? 2 : idx === 2 ? 1 : idx === 9 ? 1 : 0,
      location: idx === 4 ? "东区精密车间" : `${idx + 1} 号车间`,
    }),
  );
  const devices18 = Array.from({ length: 18 }, (_, idx) =>
    makeDevice(idx + 1, {
      line_id: `line-${String((idx % 12) + 1).padStart(2, "0")}`,
      status:
        idx === 2
          ? "warning"
          : idx === 7
            ? "fault"
            : idx === 11
              ? "offline"
              : "running",
    }),
  );
  const alerts = [
    makeAlert(1, "dev-08", "line-08", "open"),
    makeAlert(2, "dev-08", "line-08", "open"),
    makeAlert(3, "dev-08", "line-08", "open"),
    makeAlert(4, "dev-03", "line-03", "acknowledged"),
    makeAlert(5, "dev-01", "line-01", "resolved"),
  ];

  const summaries = helper.buildLineSummaries(lines12, devices18, alerts);
  assert.equal(summaries.length, 12);

  const sorted = helper.sortLinesAlertFirst(summaries);
  assert.equal(sorted[0].line_id, "line-08", "line with 3 alerts must sort first");
  assert.equal(sorted[1].line_id, "line-03", "line with 1 alert must sort second");
  assert.equal(sorted[2].line_id, "line-01", "healthy lines follow in lexicographical order");

  // Fuzzy search by name, line_id, location, and multi-token
  assert.deepEqual(
    helper.filterLinesByQuery(sorted, "line-08").map((l) => l.line_id),
    ["line-08"],
  );
  assert.deepEqual(
    helper.filterLinesByQuery(sorted, "东区精密").map((l) => l.line_id),
    ["line-05"],
  );
  assert.deepEqual(
    helper.filterLinesByQuery(sorted, "装配 12").map((l) => l.line_id),
    ["line-12"],
  );
  assert.equal(helper.filterLinesByQuery(sorted, "nonexistent-line").length, 0);

  // -------------------------------------------------------------------------
  // 3. Device filtering (line, protocol, status, keyword across name/id/type/line)
  // -------------------------------------------------------------------------
  const lineNameById = new Map(summaries.map((l) => [l.line_id, l.name]));
  const activeAlertDeviceIds = new Set(["dev-08", "dev-03"]);

  const alertDevices = helper.filterDevices({
    devices: devices18,
    lineFilter: "all",
    statusFilter: "alert",
    query: "",
    activeAlertDeviceIds,
    lineNameById,
  });
  assert.deepEqual(
    alertDevices.map((d) => d.device_id),
    ["dev-03", "dev-08"],
  );

  const offlineDevices = helper.filterDevices({
    devices: devices18,
    lineFilter: "all",
    statusFilter: "offline",
    query: "",
    activeAlertDeviceIds,
    lineNameById,
  });
  assert.deepEqual(
    offlineDevices.map((d) => d.device_id),
    ["dev-12"],
  );

  const onlineDevices = helper.filterDevices({
    devices: devices18,
    lineFilter: "all",
    statusFilter: "online",
    query: "",
    activeAlertDeviceIds,
    lineNameById,
  });
  assert.equal(onlineDevices.length, 17);

  const httpPumps = helper.filterDevices({
    devices: devices18,
    lineFilter: "all",
    protocolFilter: "http",
    statusFilter: "all",
    query: "hydraulic_pump",
    lineNameById,
  });
  assert.equal(httpPumps.length, 9);
  assert.ok(httpPumps.every((d) => d.protocol === "http" && d.device_type === "hydraulic_pump"));

  // Search by resolved Chinese line name
  const byLineName = helper.filterDevices({
    devices: devices18,
    lineFilter: "all",
    statusFilter: "all",
    query: "智能装配产线 05",
    lineNameById,
  });
  assert.ok(byLineName.length >= 1 && byLineName.every((d) => d.line_id === "line-05"));

  // -------------------------------------------------------------------------
  // 4. Pagination & automatic page clamping (no empty pages)
  // -------------------------------------------------------------------------
  const monitorPage1 = helper.paginateItems(devices18, 1, helper.MONITOR_PAGE_SIZE);
  assert.equal(monitorPage1.hasPagination, true);
  assert.equal(monitorPage1.totalPages, 2);
  assert.equal(monitorPage1.items.length, 12);

  // Overshooting page index clamps cleanly to last valid page
  const monitorClamped = helper.paginateItems(devices18, 9, helper.MONITOR_PAGE_SIZE);
  assert.equal(monitorClamped.page, 2);
  assert.equal(monitorClamped.items.length, 6);
  assert.equal(monitorClamped.startIndex, 12);
  assert.equal(monitorClamped.endIndex, 18);

  // Shrinking filtered set clamps page back to 1
  const shrunk = helper.paginateItems(devices18.slice(0, 5), 4, helper.ASSET_PAGE_SIZE);
  assert.equal(shrunk.page, 1);
  assert.equal(shrunk.totalPages, 1);
  assert.equal(shrunk.hasPagination, false);
  assert.equal(shrunk.items.length, 5);

  // Empty set clamps safely to page 1
  const emptyPage = helper.paginateItems([], 3, helper.ASSET_PAGE_SIZE);
  assert.equal(emptyPage.page, 1);
  assert.equal(emptyPage.totalPages, 1);
  assert.equal(emptyPage.items.length, 0);

  // -------------------------------------------------------------------------
  // 5. Deleting active line falls back safely to "all"
  // -------------------------------------------------------------------------
  assert.equal(helper.resolveSelectedLineAfterDeletion("line-04", "line-04"), "all");
  assert.equal(helper.resolveSelectedLineAfterDeletion("line-04", "line-05"), "line-04");
  assert.equal(helper.resolveSelectedLineAfterDeletion("all", "line-04"), "all");

  assert.equal(
    helper.reconcileSelectedLineFilter("line-99", lines12),
    "all",
    "background removal of active line must reconcile back to all",
  );
  assert.equal(
    helper.reconcileSelectedLineFilter("line-03", lines12),
    "line-03",
    "existing active line must remain selected",
  );

  // -------------------------------------------------------------------------
  // 6. monitorTarget cross-page jump clears blocking filters & flips to target page
  // -------------------------------------------------------------------------
  const jumpOnPage2 = helper.resolveMonitorTargetNavigation({
    targetDeviceId: "dev-15",
    targetLineId: null,
    devices: devices18,
    currentLineFilter: "line-01",
    currentSearchQuery: "unmatched-search-keyword",
    currentStatusFilter: "offline",
    pageSize: helper.MONITOR_PAGE_SIZE,
    activeAlertDeviceIds,
    lineNameById,
  });
  assert.equal(jumpOnPage2.resolvedDeviceId, "dev-15");
  assert.equal(jumpOnPage2.nextLineFilter, "all", "mismatched line filter must be cleared");
  assert.equal(jumpOnPage2.nextSearchQuery, "", "blocking search query must be cleared");
  assert.equal(jumpOnPage2.nextStatusFilter, "all", "blocking status filter must be cleared");
  assert.equal(jumpOnPage2.nextPage, 2, "dev-15 (index 14) must resolve to page 2 at pageSize 12");
  assert.equal(jumpOnPage2.filtersCleared, true);

  // Explicit targetLineId aligns cleanly even if stale lineId conflicts with device's true line
  const jumpWithConflictLine = helper.resolveMonitorTargetNavigation({
    targetDeviceId: "dev-15",
    targetLineId: "line-01",
    devices: devices18,
    currentLineFilter: "all",
    currentSearchQuery: "dev-01",
    currentStatusFilter: "alert",
    pageSize: helper.MONITOR_PAGE_SIZE,
    activeAlertDeviceIds,
    lineNameById,
  });
  assert.equal(jumpWithConflictLine.nextLineFilter, "line-03", "must align to target device's true line");
  assert.equal(jumpWithConflictLine.nextSearchQuery, "");
  assert.equal(jumpWithConflictLine.nextStatusFilter, "all");
  assert.equal(jumpWithConflictLine.nextPage, 1);

  // -------------------------------------------------------------------------
  // 7. Static structural, Portal, RBAC & accessibility invariants
  // -------------------------------------------------------------------------
  const selectorSrc = fs.readFileSync(selectorPath, "utf8");
  const dashboardSrc = fs.readFileSync(dashboardPath, "utf8");
  const assetsSrc = fs.readFileSync(assetsPath, "utf8");

  // SmartLineSelector invariants
  assert.match(selectorSrc, /shouldUseLineCombobox\(lines\.length\)/);
  assert.match(selectorSrc, /createPortal\(/);
  assert.match(selectorSrc, /computeFloatingCoords\(/);
  assert.match(selectorSrc, /sortLinesAlertFirst\(lines\)/);
  assert.match(selectorSrc, /flex-nowrap[\s\S]*?rounded-full bg-\[var\(--glass-pill-bg\)\]/);
  assert.match(selectorSrc, /e\.key\s*===\s*"Escape"/);
  assert.match(selectorSrc, /document\.addEventListener\("mousedown"/);
  assert.match(selectorSrc, /data-line-combobox-clear="true"/);
  assert.match(selectorSrc, /canDelete\s*&&\s*onRequestDeleteLine/);

  // DashboardView invariants
  assert.match(dashboardSrc, /<SmartLineSelector[\s\S]*?mode="auto"/);
  assert.match(dashboardSrc, /data-monitor-device-search="true"/);
  assert.match(dashboardSrc, /data-monitor-status-filter="true"/);
  assert.match(dashboardSrc, /data-monitor-density-toggle="true"/);
  assert.match(dashboardSrc, /data-monitor-pagination="true"/);
  assert.match(dashboardSrc, /resolveMonitorTargetNavigation\(/);
  assert.match(dashboardSrc, /reconcileSelectedLineFilter\(/);
  assert.match(dashboardSrc, /const\s+canDiagnose\s*=\s*userRole\s*===\s*"admin"\s*\|\|\s*userRole\s*===\s*"operator"/);
  assert.match(dashboardSrc, /LIVE_POLL_INTERVAL_MS/);

  // AssetIngestView invariants
  assert.match(assetsSrc, /data-ingest-status-bar="true"/);
  assert.match(assetsSrc, /data-ingest-mqtt-count="true"/);
  assert.match(assetsSrc, /data-ingest-http-count="true"/);
  assert.match(assetsSrc, /active_simulated_devices/);
  assert.match(assetsSrc, /last_mqtt_ingest_at/);
  assert.match(assetsSrc, /last_http_ingest_at/);
  assert.match(assetsSrc, /lg:grid-cols-\[300px_minmax\(0,1fr\)\]/);
  assert.match(assetsSrc, /data-assets-line-sidebar="true"/);
  assert.match(assetsSrc, /data-assets-line-search="true"/);
  assert.match(assetsSrc, /data-line-nav-item="all"/);
  assert.match(assetsSrc, /data-assets-line-list="true"[\s\S]*?max-h-\[480px\] overflow-y-auto/);
  assert.match(assetsSrc, /data-assets-mobile-line-selector="true"[\s\S]*?<SmartLineSelector[\s\S]*?mode="combobox"/);
  assert.match(assetsSrc, /data-assets-device-search="true"/);
  assert.match(assetsSrc, /data-assets-protocol-filter="true"/);
  assert.match(assetsSrc, /data-assets-status-filter="true"/);
  assert.match(assetsSrc, /data-assets-pagination="true"/);
  assert.match(assetsSrc, /resolveSelectedLineAfterDeletion\(/);
  assert.match(assetsSrc, /reconcileSelectedLineFilter\(/);
  assert.match(assetsSrc, /const\s+canWrite\s*=\s*userRole\s*===\s*"admin"\s*\|\|\s*userRole\s*===\s*"operator"/);
  assert.match(assetsSrc, /const\s+canDelete\s*=\s*userRole\s*===\s*"admin"/);
  assert.match(assetsSrc, /const\s+canEditThresholds\s*=\s*userRole\s*===\s*"admin"/);
  assert.match(assetsSrc, /if\s*\(!canDelete\)\s*\{[\s\S]*?setDeleteLineTarget\(null\);[\s\S]*?setDeleteDeviceTarget\(null\);/);
  assert.match(assetsSrc, /if\s*\(!canWriteRef\.current/);
  assert.match(assetsSrc, /if\s*\(!canDeleteRef\.current/);

  console.log("PASS: scalable lines & devices layout tests (threshold, search, master-detail, delete fallback, pagination clamp, RBAC & monitorTarget)");
}

runTests().catch((err) => {
  console.error("FAIL:", err);
  process.exit(1);
});
