import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const helperEntry = path.resolve(__dirname, "../src/lib/lineDeviceLayout.ts");
const selectorPath = path.resolve(__dirname, "../src/components/ui/SmartLineSelector.tsx");
const dashboardPath = path.resolve(__dirname, "../src/components/DashboardView.tsx");
const assetsPath = path.resolve(__dirname, "../src/components/AssetIngestView.tsx");

/**
 * Loads the pure TypeScript helper module directly via Node native TS execution
 * (zero dependency on node_modules/esbuild on Node >= 22.6), falling back to
 * esbuild only on older Node runtimes that lack native TS type-stripping.
 */
async function loadHelperModule() {
  try {
    return await import(pathToFileURL(helperEntry).href);
  } catch (err) {
    if (err && typeof err === "object" && "code" in err && err.code === "ERR_UNKNOWN_FILE_EXTENSION") {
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

function extractBetween(text, startPattern, endPattern) {
  const startMatch = text.match(startPattern);
  assert.ok(startMatch, `Start pattern not found: ${startPattern}`);
  const startIdx = startMatch.index;
  const rest = text.slice(startIdx);
  const endMatch = rest.match(endPattern);
  assert.ok(endMatch, `End pattern not found: ${endPattern}`);
  return rest.slice(0, endMatch.index + endMatch[0].length);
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

  // Offline device WITH open alerts (e.g., prior over_temperature + comm_loss after shutdown)
  // MUST still be classified into the "offline" partition, excluded from "online", and deducted
  // from line online_count / total onlineCount across both Dashboard and Assets views.
  const devicesWithAlertingOffline = [
    ...devices18,
    makeDevice(19, {
      device_id: "ext-mqtt-stopped-01",
      name: "外部停机告警设备 01",
      line_id: "line-08",
      protocol: "mqtt",
      simulator_enabled: false,
      status: "offline",
    }),
  ];
  const alertsWithOfflineCommLoss = [
    ...alerts,
    makeAlert(6, "ext-mqtt-stopped-01", "line-08", "open"),
    {
      ...makeAlert(7, "ext-mqtt-stopped-01", "line-08", "open"),
      category: "comm_loss",
      message: "设备心跳超时，已自动判定为 offline。",
    },
  ];
  const activeAlertsWithOfflineIds = new Set([
    ...activeAlertDeviceIds,
    "ext-mqtt-stopped-01",
  ]);
  const offlinePartitionWithAlerts = helper.filterDevices({
    devices: devicesWithAlertingOffline,
    lineFilter: "all",
    statusFilter: "offline",
    query: "",
    activeAlertDeviceIds: activeAlertsWithOfflineIds,
    lineNameById,
  });
  assert.ok(
    offlinePartitionWithAlerts.some((d) => d.device_id === "ext-mqtt-stopped-01"),
    "offline device with open alerts must be included in offline partition",
  );
  const onlinePartitionWithAlerts = helper.filterDevices({
    devices: devicesWithAlertingOffline,
    lineFilter: "all",
    statusFilter: "online",
    query: "",
    activeAlertDeviceIds: activeAlertsWithOfflineIds,
    lineNameById,
  });
  assert.ok(
    !onlinePartitionWithAlerts.some((d) => d.device_id === "ext-mqtt-stopped-01"),
    "offline device with open alerts must NOT appear in online partition",
  );
  const summariesWithOffline = helper.buildLineSummaries(
    lines12,
    devicesWithAlertingOffline,
    alertsWithOfflineCommLoss,
  );
  const line08Before = summaries.find((l) => l.line_id === "line-08");
  const line08After = summariesWithOffline.find((l) => l.line_id === "line-08");
  assert.equal(line08After.device_count, line08Before.device_count + 1);
  assert.equal(
    line08After.online_count,
    line08Before.online_count,
    "offline device must not increase line online_count",
  );
  const totalsWithOffline = helper.getLineTotalStats(
    summariesWithOffline,
    devicesWithAlertingOffline,
    alertsWithOfflineCommLoss,
  );
  assert.equal(totalsWithOffline.deviceCount, 19);
  assert.equal(totalsWithOffline.onlineCount, 17);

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

  const monitorClamped = helper.paginateItems(devices18, 9, helper.MONITOR_PAGE_SIZE);
  assert.equal(monitorClamped.page, 2);
  assert.equal(monitorClamped.items.length, 6);
  assert.equal(monitorClamped.startIndex, 12);
  assert.equal(monitorClamped.endIndex, 18);

  const shrunk = helper.paginateItems(devices18.slice(0, 5), 4, helper.ASSET_PAGE_SIZE);
  assert.equal(shrunk.page, 1);
  assert.equal(shrunk.totalPages, 1);
  assert.equal(shrunk.hasPagination, false);
  assert.equal(shrunk.items.length, 5);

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
  // 6. monitorTarget cross-page jump + P1-2 missing device guard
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

  // P1-2: Missing / deleted target device when devices are loaded must return resolvedDeviceId: null
  const jumpMissingDevice = helper.resolveMonitorTargetNavigation({
    targetDeviceId: "dev-deleted-999",
    targetLineId: "line-05",
    devices: devices18,
    currentLineFilter: "all",
    currentSearchQuery: "old",
    currentStatusFilter: "offline",
    pageSize: helper.MONITOR_PAGE_SIZE,
    activeAlertDeviceIds,
    lineNameById,
  });
  assert.equal(
    jumpMissingDevice.resolvedDeviceId,
    null,
    "P1-2: missing device when devices are loaded must resolve to null (never dangling ID)",
  );
  assert.equal(jumpMissingDevice.nextLineFilter, "line-05");
  assert.equal(jumpMissingDevice.nextSearchQuery, "");
  assert.equal(jumpMissingDevice.nextStatusFilter, "all");
  assert.equal(jumpMissingDevice.nextPage, 1);

  // -------------------------------------------------------------------------
  // 7. Static structural, Portal, P1/P2, RBAC & accessibility invariants
  // -------------------------------------------------------------------------
  const selectorSrc = fs.readFileSync(selectorPath, "utf8");
  const dashboardSrc = fs.readFileSync(dashboardPath, "utf8");
  const assetsSrc = fs.readFileSync(assetsPath, "utf8");

  // SmartLineSelector invariants + P1-1 + P2-3
  assert.match(selectorSrc, /shouldUseLineCombobox\(lines\.length\)/);
  assert.match(selectorSrc, /createPortal\(/);
  assert.match(selectorSrc, /computeFloatingCoords\(/);
  assert.match(selectorSrc, /sortLinesAlertFirst\(lines\)/);
  assert.match(selectorSrc, /flex-nowrap[\s\S]*?rounded-full bg-\[var\(--glass-pill-bg\)\]/);
  assert.match(selectorSrc, /e\.key\s*===\s*"Escape"/);
  assert.match(selectorSrc, /document\.addEventListener\("pointerdown"/, "P2-3: outside close must use pointerdown");
  assert.doesNotMatch(selectorSrc, /document\.addEventListener\("mousedown"/);
  assert.match(selectorSrc, /data-line-combobox-clear="true"/);
  assert.match(selectorSrc, /canDelete\s*&&\s*onRequestDeleteLine/);

  // P1-1: out-of-viewport closes via closePopover(false); capture scroll ignores internal popover scroll; focus effect does not depend on filteredLines.length
  const updatePosBlock = extractBetween(selectorSrc, /const\s+updatePosition\s*=\s*useCallback\(/, /\[\s*closePopover\s*\]\s*\);/);
  assert.match(updatePosBlock, /if\s*\(isTriggerOutsideViewport\(rect\)\)\s*\{\s*closePopover\(false\);/);
  assert.doesNotMatch(updatePosBlock, /\bsetOpen\(false\)/);

  const focusAndListenersEffect = extractBetween(
    selectorSrc,
    /\/\/\s*Bind window resize\/scroll listeners and focus search input only on open/,
    /\[\s*open,\s*updatePosition\s*\]\s*\);/,
  );
  assert.match(
    focusAndListenersEffect,
    /event\.target\s+instanceof\s+Node\s*&&\s*popoverRef\.current\?\.contains\(event\.target\)/,
    "P1-1: capture scroll listener must ignore scroll events inside popoverRef",
  );
  assert.match(focusAndListenersEffect, /searchInputRef\.current\?\.focus\(\)/);
  assert.doesNotMatch(focusAndListenersEffect, /filteredLines\.length/);

  const filterPositionEffect = extractBetween(
    selectorSrc,
    /\/\/\s*Lightweight position refresh when filtered option count changes/,
    /\[\s*open,\s*filteredLines\.length,\s*updatePosition\s*\]\s*\);/,
  );
  assert.match(filterPositionEffect, /updatePosition\(\);/);
  assert.doesNotMatch(filterPositionEffect, /focus\(|addEventListener/);

  // P2-3: combobox search input ARIA wiring & option IDs
  const searchInputBlock = extractBetween(selectorSrc, /<input[\s\S]*?ref=\{searchInputRef\}/, /\/>/);
  assert.match(searchInputBlock, /aria-controls=\{listboxId\}/);
  assert.match(searchInputBlock, /aria-activedescendant=\{activeOptionId\}/);
  assert.match(selectorSrc, /id=\{`\$\{listboxId\}-opt-0`\}/);
  assert.match(selectorSrc, /id=\{`\$\{listboxId\}-opt-\$\{optionIndex\}`\}/);

  // DashboardView invariants + P1-2
  assert.match(dashboardSrc, /<SmartLineSelector[\s\S]*?mode="auto"/);
  assert.match(dashboardSrc, /data-monitor-device-search="true"/);
  assert.match(dashboardSrc, /data-monitor-status-filter="true"/);
  assert.match(dashboardSrc, /data-monitor-density-toggle="true"/);
  assert.match(dashboardSrc, /data-monitor-pagination="true"/);
  assert.match(dashboardSrc, /resolveMonitorTargetNavigation\(/);
  assert.match(dashboardSrc, /reconcileSelectedLineFilter\(/);
  assert.match(dashboardSrc, /const\s+canDiagnose\s*=\s*userRole\s*===\s*"admin"\s*\|\|\s*userRole\s*===\s*"operator"/);
  assert.match(dashboardSrc, /LIVE_POLL_INTERVAL_MS/);
  assert.match(dashboardSrc, /comm_loss:\s*"通信离线"/);
  assert.match(dashboardSrc, /data-monitor-offline-count="true"/);

  const monitorTargetResolveEffect = extractBetween(
    dashboardSrc,
    /\/\/\s*Resolve pending monitorTarget once devices arrive/,
    /\]\s*\);/,
  );
  assert.match(monitorTargetResolveEffect, /\binitialDeviceId\b/, "P1-2: monitorTarget effect must include initialDeviceId");
  assert.match(monitorTargetResolveEffect, /\binitialLineFilter\b/, "P1-2: monitorTarget effect must include initialLineFilter");
  assert.match(monitorTargetResolveEffect, /\binitialSelectSeq\b/, "P1-2: monitorTarget effect must include initialSelectSeq");

  // AssetIngestView invariants + P1-3 + P2-1 + P2-2 + P2-4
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

  // P1-3: Desktop Master sidebar rows must NOT nest interactive <button> inside <div role="button">
  const desktopLineListBlock = extractBetween(
    assetsSrc,
    /data-assets-line-list="true"/,
    /<\/AppleSurface>\s*<\/aside>/,
  );
  assert.doesNotMatch(
    desktopLineListBlock,
    /role="button"/,
    "P1-3: desktop line list must not use <div role='button'> wrapping nested buttons",
  );
  assert.match(
    desktopLineListBlock,
    /<button[\s\S]*?data-line-nav-item=\{line\.line_id\}[\s\S]*?<\/button>[\s\S]*?\{canDelete\s*&&\s*\([\s\S]*?<button[\s\S]*?data-line-delete-btn=\{line\.line_id\}/,
    "P1-3: select line button and admin delete line button must be siblings",
  );

  // P2-1: Reconcile devLineInput while device modal is open
  const reconcileModalLineEffect = extractBetween(
    assetsSrc,
    /\/\/\s*Reconcile devLineInput if the selected line is deleted while the device modal is open/,
    /\[\s*devLineInput,\s*deviceModalMode,\s*lines\s*\]\s*\);/,
  );
  assert.match(reconcileModalLineEffect, /if\s*\(deviceModalMode\s*===\s*null\)\s*return;/);
  assert.match(reconcileModalLineEffect, /setDevLineInput\(lines\[0\]\.line_id\)/);

  // P2-2: Empty state separates hasDeviceFilters clear button and selectedLineFilter reset button
  const emptyDevicesBlock = extractBetween(
    assetsSrc,
    /data-assets-empty-devices="true"/,
    /data-assets-device-list="true"/,
  );
  assert.match(emptyDevicesBlock, /\{hasDeviceFilters\s*&&\s*\([\s\S]*?data-assets-clear-filters-btn="true"/);
  assert.match(
    emptyDevicesBlock,
    /\{selectedLineFilter\s*!==\s*"all"\s*&&\s*\([\s\S]*?data-assets-empty-reset-line-btn="true"[\s\S]*?setSelectedLineFilter\("all"\)/,
  );

  // P2-4: RBAC runtime downgrade clears justCreatedConn, banner requires canWrite, openConnectionModal guards canWriteRef
  assert.match(assetsSrc, /const\s+canWrite\s*=\s*userRole\s*===\s*"admin"\s*\|\|\s*userRole\s*===\s*"operator"/);
  assert.match(assetsSrc, /const\s+canDelete\s*=\s*userRole\s*===\s*"admin"/);
  assert.match(assetsSrc, /const\s+canEditThresholds\s*=\s*userRole\s*===\s*"admin"/);
  const roleDowngradeEffect = extractBetween(
    assetsSrc,
    /if\s*\(!canDelete\)\s*\{/,
    /\[\s*canDelete,\s*canWrite\s*\]\s*\);/,
  );
  assert.match(roleDowngradeEffect, /setJustCreatedConn\(null\);/, "P2-4: !canWrite must clear justCreatedConn token cache");
  assert.match(assetsSrc, /\{canWrite\s*&&\s*justCreatedConn\s*&&\s*\(/, "P2-4: justCreatedConn banner must gate on canWrite");
  const openConnBlock = extractBetween(assetsSrc, /const\s+openConnectionModal\s*=\s*async/, /setConnModalOpen\(true\);/);
  assert.match(openConnBlock, /if\s*\(!canWriteRef\.current\)\s*return;/, "P2-4: openConnectionModal must guard on canWriteRef");

  console.log("PASS: scalable lines & devices layout tests (P1-1..P1-3, P2-1..P2-4, threshold, search, master-detail, delete fallback, pagination clamp, RBAC & monitorTarget)");
}

runTests().catch((err) => {
  console.error("FAIL:", err);
  process.exit(1);
});
