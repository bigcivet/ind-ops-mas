import type {
  AlertItem,
  DeviceItem,
  DeviceProtocol,
  ProductionLineItem,
} from "../types/api";

export const LINE_SEGMENTED_THRESHOLD = 4;
export const MONITOR_PAGE_SIZE = 12;
export const ASSET_PAGE_SIZE = 10;

export type DeviceStatusFilter = "all" | "alert" | "online" | "offline";
export type MonitorDensity = "standard" | "compact";

export interface LineSummaryItem {
  line_id: string;
  name: string;
  location: string;
  description: string;
  device_count: number;
  online_count: number;
  alert_count: number;
  fault_count: number;
  /** Original ProductionLineItem reference when backed by backend line record */
  raw?: ProductionLineItem;
}

export interface PaginatedResult<T> {
  items: T[];
  page: number;
  pageSize: number;
  totalItems: number;
  totalPages: number;
  startIndex: number;
  endIndex: number;
  hasPagination: boolean;
}

export interface FilterDevicesOptions {
  devices: readonly DeviceItem[];
  lineFilter: string;
  protocolFilter?: "all" | DeviceProtocol;
  statusFilter: DeviceStatusFilter;
  query: string;
  activeAlertDeviceIds?: ReadonlySet<string>;
  lineNameById?: ReadonlyMap<string, string>;
}

export interface ResolveMonitorTargetOptions {
  targetDeviceId: string | null | undefined;
  targetLineId: string | null | undefined;
  devices: readonly DeviceItem[];
  currentLineFilter: string;
  currentSearchQuery: string;
  currentStatusFilter: DeviceStatusFilter;
  pageSize?: number;
  activeAlertDeviceIds?: ReadonlySet<string>;
  lineNameById?: ReadonlyMap<string, string>;
}

export interface MonitorTargetResolution {
  nextLineFilter: string;
  nextSearchQuery: string;
  nextStatusFilter: DeviceStatusFilter;
  nextPage: number;
  resolvedDeviceId: string | null;
  filtersCleared: boolean;
}

/**
 * Threshold rule:
 * - <= 4 production lines: single-line Liquid Glass segmented pills
 * - > 4 production lines: compact "All" pill + searchable Combobox/Popover
 */
export function shouldUseLineCombobox(lineCount: number): boolean {
  return lineCount > LINE_SEGMENTED_THRESHOLD;
}

/**
 * Builds unified line summary objects combining backend ProductionLineItem records
 * with any fallback line_ids found only on devices.
 */
export function buildLineSummaries(
  productionLines: readonly ProductionLineItem[],
  devices: readonly DeviceItem[],
  activeAlerts?: readonly AlertItem[],
): LineSummaryItem[] {
  const byId = new Map<string, LineSummaryItem>();

  const devicesByLine = new Map<string, DeviceItem[]>();
  for (const dev of devices) {
    const list = devicesByLine.get(dev.line_id);
    if (list) list.push(dev);
    else devicesByLine.set(dev.line_id, [dev]);
  }

  const alertsByLine = new Map<string, number>();
  if (activeAlerts) {
    for (const alert of activeAlerts) {
      if (alert.status === "resolved") continue;
      alertsByLine.set(alert.line_id, (alertsByLine.get(alert.line_id) ?? 0) + 1);
    }
  }

  for (const line of productionLines) {
    const lineDevs = devicesByLine.get(line.line_id);
    const computedAlertCount = activeAlerts
      ? Math.max(line.alert_count, alertsByLine.get(line.line_id) ?? 0)
      : line.alert_count;
    byId.set(line.line_id, {
      line_id: line.line_id,
      name: line.name || line.line_id,
      location: line.location || "",
      description: line.description || "",
      device_count: lineDevs ? lineDevs.length : line.device_count,
      online_count: lineDevs
        ? lineDevs.filter((d) => d.status !== "offline").length
        : line.online_count,
      alert_count: computedAlertCount,
      fault_count: lineDevs
        ? lineDevs.filter((d) => d.status === "warning" || d.status === "fault").length
        : line.fault_count,
      raw: line,
    });
  }

  for (const [lineId, lineDevs] of devicesByLine.entries()) {
    if (byId.has(lineId)) continue;
    byId.set(lineId, {
      line_id: lineId,
      name: lineId,
      location: "",
      description: "",
      device_count: lineDevs.length,
      online_count: lineDevs.filter((d) => d.status !== "offline").length,
      alert_count: alertsByLine.get(lineId) ?? 0,
      fault_count: lineDevs.filter(
        (d) => d.status === "warning" || d.status === "fault",
      ).length,
    });
  }

  return Array.from(byId.values());
}

/**
 * Sorts lines with alerting/faulted lines prioritized first, then by alert count,
 * fault count, and lexicographical line_id.
 */
export function sortLinesAlertFirst(
  lines: readonly LineSummaryItem[],
): LineSummaryItem[] {
  return [...lines].sort((a, b) => {
    const aHasAlert = a.alert_count > 0 || a.fault_count > 0 ? 0 : 1;
    const bHasAlert = b.alert_count > 0 || b.fault_count > 0 ? 0 : 1;
    if (aHasAlert !== bHasAlert) return aHasAlert - bHasAlert;
    if (b.alert_count !== a.alert_count) return b.alert_count - a.alert_count;
    if (b.fault_count !== a.fault_count) return b.fault_count - a.fault_count;
    return a.line_id.localeCompare(b.line_id);
  });
}

/**
 * Multi-token case-insensitive fuzzy search across line name, line_id, and location.
 */
export function filterLinesByQuery(
  lines: readonly LineSummaryItem[],
  query: string,
): LineSummaryItem[] {
  const normalized = query.trim().toLowerCase();
  if (!normalized) return [...lines];

  const tokens = normalized.split(/\s+/).filter(Boolean);
  return lines.filter((line) => {
    const haystack = `${line.name} ${line.line_id} ${line.location}`.toLowerCase();
    return tokens.every((token) => haystack.includes(token));
  });
}

export function getLineTotalStats(
  lines: readonly LineSummaryItem[],
  devices: readonly DeviceItem[],
  activeAlerts?: readonly AlertItem[],
): { deviceCount: number; onlineCount: number; alertCount: number; faultCount: number } {
  const deviceCount = devices.length;
  const onlineCount = devices.filter((d) => d.status !== "offline").length;
  const faultCount = devices.filter(
    (d) => d.status === "warning" || d.status === "fault",
  ).length;

  let alertCount = 0;
  if (activeAlerts) {
    alertCount = activeAlerts.filter((a) => a.status !== "resolved").length;
  } else {
    for (const line of lines) {
      alertCount += line.alert_count;
    }
  }

  return { deviceCount, onlineCount, alertCount, faultCount };
}

export function matchesDeviceStatusFilter(
  device: DeviceItem,
  statusFilter: DeviceStatusFilter,
  activeAlertDeviceIds?: ReadonlySet<string>,
): boolean {
  if (statusFilter === "all") return true;
  if (statusFilter === "offline") return device.status === "offline";
  if (statusFilter === "online") return device.status !== "offline";
  // "alert": warning / fault status or open/acknowledged alert attached
  return (
    device.status === "warning" ||
    device.status === "fault" ||
    Boolean(activeAlertDeviceIds?.has(device.device_id))
  );
}

export function filterDevices({
  devices,
  lineFilter,
  protocolFilter = "all",
  statusFilter,
  query,
  activeAlertDeviceIds,
  lineNameById,
}: FilterDevicesOptions): DeviceItem[] {
  const normalized = query.trim().toLowerCase();
  const tokens = normalized ? normalized.split(/\s+/).filter(Boolean) : [];

  return devices.filter((dev) => {
    if (lineFilter !== "all" && dev.line_id !== lineFilter) {
      return false;
    }
    if (protocolFilter !== "all" && dev.protocol !== protocolFilter) {
      return false;
    }
    if (!matchesDeviceStatusFilter(dev, statusFilter, activeAlertDeviceIds)) {
      return false;
    }
    if (tokens.length > 0) {
      const lineName = lineNameById?.get(dev.line_id) ?? "";
      const haystack =
        `${dev.name} ${dev.device_id} ${dev.device_type} ${dev.line_id} ${lineName}`.toLowerCase();
      if (!tokens.every((token) => haystack.includes(token))) {
        return false;
      }
    }
    return true;
  });
}

export function clampPage(page: number, totalPages: number): number {
  const safeTotal = Math.max(1, Math.floor(Number.isFinite(totalPages) ? totalPages : 1));
  const safePage = Math.floor(Number.isFinite(page) ? page : 1);
  return Math.min(Math.max(1, safePage), safeTotal);
}

export function paginateItems<T>(
  items: readonly T[],
  page: number,
  pageSize: number,
): PaginatedResult<T> {
  const safePageSize = Math.max(1, Math.floor(Number.isFinite(pageSize) ? pageSize : 10));
  const totalItems = items.length;
  const totalPages = Math.max(1, Math.ceil(totalItems / safePageSize));
  const clampedPage = clampPage(page, totalPages);
  const startIndex = totalItems === 0 ? 0 : (clampedPage - 1) * safePageSize;
  const endIndex = Math.min(totalItems, startIndex + safePageSize);

  return {
    items: items.slice(startIndex, endIndex),
    page: clampedPage,
    pageSize: safePageSize,
    totalItems,
    totalPages,
    startIndex,
    endIndex,
    hasPagination: totalItems > safePageSize,
  };
}

/**
 * Safely falls back to "all" if the currently selected production line was deleted.
 */
export function resolveSelectedLineAfterDeletion(
  currentLineFilter: string,
  deletedLineId: string,
): string {
  return currentLineFilter === deletedLineId ? "all" : currentLineFilter;
}

/**
 * Reconciles selected line filter after background refreshes in case another user
 * deleted the active line.
 */
export function reconcileSelectedLineFilter(
  currentLineFilter: string,
  availableLines: readonly { line_id: string }[],
): string {
  if (currentLineFilter === "all") return "all";
  if (availableLines.length === 0) return currentLineFilter;
  return availableLines.some((line) => line.line_id === currentLineFilter)
    ? currentLineFilter
    : "all";
}

/**
 * Resolves cross-page `monitorTarget` jumps (e.g., from Collaboration or Assets).
 * Automatically clears any filter blocking the target device and computes the exact
 * page index containing that device.
 */
export function resolveMonitorTargetNavigation({
  targetDeviceId,
  targetLineId,
  devices,
  currentLineFilter,
  currentSearchQuery,
  currentStatusFilter,
  pageSize = MONITOR_PAGE_SIZE,
  activeAlertDeviceIds,
  lineNameById,
}: ResolveMonitorTargetOptions): MonitorTargetResolution {
  const targetDevice = targetDeviceId
    ? devices.find((d) => d.device_id === targetDeviceId) ?? null
    : null;

  let nextLineFilter = currentLineFilter;
  let nextSearchQuery = currentSearchQuery;
  let nextStatusFilter = currentStatusFilter;
  let filtersCleared = false;

  if (targetDevice) {
    if (targetLineId) {
      nextLineFilter =
        targetLineId === targetDevice.line_id ? targetLineId : targetDevice.line_id;
    } else if (nextLineFilter !== "all" && nextLineFilter !== targetDevice.line_id) {
      nextLineFilter = "all";
      filtersCleared = true;
    }

    if (
      nextStatusFilter !== "all" &&
      !matchesDeviceStatusFilter(targetDevice, nextStatusFilter, activeAlertDeviceIds)
    ) {
      nextStatusFilter = "all";
      filtersCleared = true;
    }

    if (nextSearchQuery.trim()) {
      const matched = filterDevices({
        devices: [targetDevice],
        lineFilter: "all",
        statusFilter: "all",
        query: nextSearchQuery,
        activeAlertDeviceIds,
        lineNameById,
      });
      if (matched.length === 0) {
        nextSearchQuery = "";
        filtersCleared = true;
      }
    }

    const resultingList = filterDevices({
      devices,
      lineFilter: nextLineFilter,
      statusFilter: nextStatusFilter,
      query: nextSearchQuery,
      activeAlertDeviceIds,
      lineNameById,
    });
    const idx = resultingList.findIndex((d) => d.device_id === targetDevice.device_id);
    const safePageSize = Math.max(1, pageSize);
    const nextPage = idx >= 0 ? Math.floor(idx / safePageSize) + 1 : 1;

    return {
      nextLineFilter,
      nextSearchQuery,
      nextStatusFilter,
      nextPage,
      resolvedDeviceId: targetDevice.device_id,
      filtersCleared,
    };
  }

  // Only targetLineId provided (no specific device or device not yet present)
  if (targetLineId) {
    nextLineFilter = targetLineId;
    if (nextSearchQuery.trim()) {
      nextSearchQuery = "";
      filtersCleared = true;
    }
    if (nextStatusFilter !== "all") {
      nextStatusFilter = "all";
      filtersCleared = true;
    }
  }

  return {
    nextLineFilter,
    nextSearchQuery,
    nextStatusFilter,
    nextPage: 1,
    // When devices are loaded but targetDeviceId was not found, do not return a dangling ID
    resolvedDeviceId: devices.length > 0 ? null : (targetDeviceId ?? null),
    filtersCleared,
  };
}
