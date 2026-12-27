import {
  memo,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import {
  AlertTriangle,
  ArrowRight,
  Bell,
  BookOpen,
  ChevronLeft,
  ChevronRight,
  Cpu,
  LayoutGrid,
  List,
  Lock,
  MoreHorizontal,
  RefreshCw,
  Search,
  SlidersHorizontal,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient, isAbortError } from "../api/client";
import { useTheme } from "../context/ThemeContext";
import {
  computeFloatingCoords,
  isTriggerOutsideViewport,
  type FloatingCoords,
} from "../lib/floating";
import {
  MONITOR_PAGE_SIZE,
  buildLineSummaries,
  filterDevices,
  getLineTotalStats,
  paginateItems,
  reconcileSelectedLineFilter,
  resolveMonitorTargetNavigation,
  type DeviceStatusFilter,
} from "../lib/lineDeviceLayout";
import {
  APPLE_EASE,
  APPLE_POPOVER_TRANSITION,
} from "../lib/motion";
import {
  readEnumParam,
  readMonitorDensityParam,
  readSafeLineParam,
  syncScopedUrlParams,
  type MonitorViewMode,
} from "../lib/urlState";
import { cn, formatShortTime } from "../lib/utils";
import type {
  AlertItem,
  AlertSeverity,
  ApprovalItem,
  DeviceItem,
  DeviceMetricItem,
  DeviceStatus,
  ProductionLineItem,
  TelemetryPoint,
  UserRole,
} from "../types/api";
import { TelemetryChart } from "./TelemetryChart";
import { AppleSurface } from "./fx/AppleSurface";
import { NumberTicker } from "./fx/NumberTicker";
import { RippleButton } from "./fx/RippleButton";
import { Skeleton } from "./ui/skeleton";
import { SmartLineSelector } from "./ui/SmartLineSelector";

interface DashboardViewProps {
  userRole: UserRole;
  initialLineFilter?: string | null;
  initialDeviceId?: string | null;
  initialSelectSeq?: number;
  pendingApprovalCount?: number;
  pendingApprovalItems?: ApprovalItem[];
  onJumpToApprovals?: () => void;
  onJumpToCollaborate: (deviceId: string, presetQuery: string) => void;
  onJumpToMcp: () => void;
  onJumpToAssets: () => void;
  onJumpToKnowledge?: (deviceId?: string) => void;
  onJumpToDeviceMetrics?: (deviceId: string) => void;
}

const LIVE_POLL_INTERVAL_MS = 2500;
const TELEMETRY_WINDOW_LIMIT = 30;
const SPARKLINE_LIMIT = 16;

const STATUS_DOT: Record<
  DeviceStatus,
  { label: string; desc: string; dot: string; text: string }
> = {
  running: {
    label: "运行正常",
    desc: "各项传感指标稳定",
    dot: "bg-[var(--ok)]",
    text: "text-[var(--ok)]",
  },
  idle: {
    label: "待机",
    desc: "设备处于待机状态",
    dot: "bg-[var(--text-muted)]",
    text: "text-[var(--text-muted)]",
  },
  warning: {
    label: "预警",
    desc: "指标接近或超过预警阈值",
    dot: "bg-[var(--warn)]",
    text: "text-[var(--warn)]",
  },
  fault: {
    label: "故障",
    desc: "触发严重越限，需尽快排查",
    dot: "bg-[var(--fault)]",
    text: "text-[var(--fault)]",
  },
  maintenance: {
    label: "维护中",
    desc: "计划停机检修中",
    dot: "bg-[var(--text-muted)]",
    text: "text-[var(--text-muted)]",
  },
  offline: {
    label: "离线",
    desc: "心跳超时或通信断开",
    dot: "bg-[var(--text-muted)]",
    text: "text-[var(--text-muted)]",
  },
};

function getHealthScoreColorClass(
  status: DeviceStatus,
  score: number | null,
): string {
  if (status === "fault") return "text-[var(--fault)]";
  if (status === "warning") return "text-[var(--warn)]";
  if (status === "offline" || status === "idle" || status === "maintenance") {
    return "text-[var(--text-muted)]";
  }
  if (typeof score === "number" && Number.isFinite(score)) {
    if (score < 60) return "text-[var(--fault)]";
    if (score < 80) return "text-[var(--warn)]";
  }
  return "text-[var(--ok)]";
}

const ALERT_CATEGORY_LABELS: Record<string, string> = {
  over_temperature: "温度越限",
  high_vibration: "振动异常",
  overcurrent: "电流过载",
  rpm_drop: "转速失速",
  overspeed: "超速越限",
  pressure_anomaly: "压力异常",
  comm_loss: "通信离线",
  offline: "通信离线",
  anomaly: "运行异常",
  maintenance_required: "需停机检修",
};

const SEVERITY_ORDER: Record<AlertSeverity, number> = {
  critical: 0,
  warning: 1,
  info: 2,
};

function getOwn<T>(
  map: Record<string, T>,
  key: string | null | undefined,
): T | undefined {
  if (!key) return undefined;
  return Object.prototype.hasOwnProperty.call(map, key) ? map[key] : undefined;
}

function formatAlertCategory(
  category: string,
  metricLabelMap?: ReadonlyMap<string, string>,
): string {
  const normalized = category.trim().toLowerCase();
  const mapped = getOwn(ALERT_CATEGORY_LABELS, normalized);
  if (mapped) return mapped;
  if (normalized.startsWith("custom_")) {
    const key = normalized.slice(7);
    const label = metricLabelMap?.get(key);
    return label ? `${label}越限` : "扩展指标越限";
  }
  return "设备告警";
}

function sortTelemetryAsc(records: TelemetryPoint[]): TelemetryPoint[] {
  return [...records].sort((a, b) => {
    const diff = new Date(a.ts).getTime() - new Date(b.ts).getTime();
    if (diff !== 0) return diff;
    return (a.id ?? 0) - (b.id ?? 0);
  });
}

interface MiniSparklineProps {
  points: TelemetryPoint[];
  threshold: number;
  status: DeviceStatus;
  theme: "dark" | "light";
  width?: number;
  height?: number;
}

const MiniSparkline = memo(function MiniSparkline({
  points,
  threshold,
  status,
  theme,
  width = 56,
  height = 18,
}: MiniSparklineProps) {
  const padX = 2.5;
  const padY = 2.5;

  const vals = points
    .map((p) => p.temperature)
    .filter((v) => Number.isFinite(v));

  if (vals.length < 2) {
    return (
      <svg
        width={width}
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        aria-hidden="true"
        className="shrink-0 opacity-35"
      >
        <line
          x1={padX}
          y1={height / 2}
          x2={width - padX}
          y2={height / 2}
          stroke="currentColor"
          strokeWidth={1.25}
          strokeDasharray="2 2"
        />
      </svg>
    );
  }

  const latest = vals[vals.length - 1];
  const minVal = Math.min(...vals);
  const maxVal = Math.max(...vals);
  const span = maxVal - minVal;
  const innerW = width - padX * 2;
  const innerH = height - padY * 2;

  const coords = vals.map((v, i) => {
    const x = padX + (i / (vals.length - 1)) * innerW;
    const norm = span < 0.05 ? 0.5 : (v - minVal) / span;
    const y = padY + (1 - norm) * innerH;
    return { x, y };
  });

  const polylinePoints = coords
    .map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`)
    .join(" ");
  const lastCoord = coords[coords.length - 1];

  // Strictly use semantic state colors (1.5-2px line width per spec)
  const isFault = status === "fault" || latest > threshold;
  const isWarn = !isFault && status === "warning";
  const isMuted =
    !isFault &&
    !isWarn &&
    (status === "offline" || status === "idle" || status === "maintenance");

  const stroke = isFault
    ? theme === "dark"
      ? "#e05a4d"
      : "#c0392b"
    : isWarn
      ? theme === "dark"
        ? "#dfb94a"
        : "#c9a227"
      : isMuted
        ? theme === "dark"
          ? "#9e9587"
          : "#7a7264"
        : theme === "dark"
          ? "#5ba36a"
          : "#3d7a4a";

  return (
    <svg
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      aria-hidden="true"
      data-device-sparkline="true"
      className="shrink-0 overflow-visible"
    >
      <polyline
        fill="none"
        stroke={stroke}
        strokeWidth={1.75}
        strokeLinecap="round"
        strokeLinejoin="round"
        points={polylinePoints}
      />
      <circle cx={lastCoord.x} cy={lastCoord.y} r={2} fill={stroke} />
    </svg>
  );
});

export function DashboardView({
  userRole,
  initialLineFilter,
  initialDeviceId,
  initialSelectSeq,
  pendingApprovalCount = 0,
  pendingApprovalItems = [],
  onJumpToApprovals,
  onJumpToCollaborate,
  onJumpToMcp,
  onJumpToAssets,
  onJumpToKnowledge,
  onJumpToDeviceMetrics,
}: DashboardViewProps) {
  const prefersReduced = useReducedMotion();
  const canDiagnose = userRole === "admin" || userRole === "operator";
  const { theme } = useTheme();
  const [productionLines, setProductionLines] = useState<ProductionLineItem[]>([]);
  const [devices, setDevices] = useState<DeviceItem[]>([]);
  const [alerts, setAlerts] = useState<AlertItem[]>([]);
  const [lineFilter, setLineFilter] = useState<string>(
    () => initialLineFilter || readSafeLineParam("all"),
  );
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [statusFilter, setStatusFilter] = useState<DeviceStatusFilter>(() =>
    readEnumParam<DeviceStatusFilter>(
      "status",
      ["all", "alert", "online", "offline"],
      "all",
    ),
  );
  const [viewMode, setViewMode] = useState<MonitorViewMode>(() =>
    readMonitorDensityParam("table"),
  );
  const [currentPage, setCurrentPage] = useState<number>(1);
  const [selectedDeviceId, setSelectedDeviceId] = useState<string | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetryPoint[]>([]);
  const [deviceMetrics, setDeviceMetrics] = useState<DeviceMetricItem[]>([]);
  const [metricsLoadedForDevice, setMetricsLoadedForDevice] = useState<string | null>(null);
  const [sparklinesByDevice, setSparklinesByDevice] = useState<
    Record<string, TelemetryPoint[]>
  >(() => Object.create(null) as Record<string, TelemetryPoint[]>);
  const [otherAlertsOpen, setOtherAlertsOpen] = useState<boolean>(false);
  const [moreMenuOpen, setMoreMenuOpen] = useState<boolean>(false);
  const [moreMenuCoords, setMoreMenuCoords] = useState<FloatingCoords | null>(null);
  const [loadingDevices, setLoadingDevices] = useState<boolean>(true);
  const [loadingTelemetry, setLoadingTelemetry] = useState<boolean>(false);
  const [manualRefreshing, setManualRefreshing] = useState<boolean>(false);
  const [liveEnabled, setLiveEnabled] = useState<boolean>(true);
  const [errorBanner, setErrorBanner] = useState<{ code: string; message: string } | null>(
    null,
  );

  const selectedDeviceIdRef = useRef<string | null>(null);
  const visibleDevicesRef = useRef<DeviceItem[]>([]);
  const sparklinesByDeviceRef = useRef<Record<string, TelemetryPoint[]>>(sparklinesByDevice);
  const pendingTargetRef = useRef<{
    lineId: string | null;
    deviceId: string | null;
    seq: number;
  } | null>(
    initialDeviceId || initialLineFilter
      ? {
          lineId: initialLineFilter ?? null,
          deviceId: initialDeviceId ?? null,
          seq: initialSelectSeq ?? 0,
        }
      : null,
  );
  const lastHandledTargetSeqRef = useRef<number>(-1);
  const overviewAbortRef = useRef<AbortController | null>(null);
  const sparklinesAbortRef = useRef<AbortController | null>(null);
  const silentInFlightRef = useRef<boolean>(false);
  const silentAbortRef = useRef<AbortController | null>(null);
  const silentTickRef = useRef<number>(0);

  const moreTriggerRef = useRef<HTMLButtonElement | null>(null);
  const moreMenuRef = useRef<HTMLDivElement | null>(null);
  const moreFocusRafRef = useRef<number | null>(null);
  const moreMenuId = useId();

  useEffect(() => {
    selectedDeviceIdRef.current = selectedDeviceId;
  }, [selectedDeviceId]);

  useEffect(() => {
    sparklinesByDeviceRef.current = sparklinesByDevice;
  }, [sparklinesByDevice]);

  useEffect(() => {
    return () => {
      if (moreFocusRafRef.current !== null) {
        cancelAnimationFrame(moreFocusRafRef.current);
        moreFocusRafRef.current = null;
      }
    };
  }, []);

  // Capture incoming cross-page monitorTarget jumps
  useEffect(() => {
    const seq = initialSelectSeq ?? 0;
    if (!initialDeviceId && !initialLineFilter) return;
    if (lastHandledTargetSeqRef.current === seq) return;
    pendingTargetRef.current = {
      lineId: initialLineFilter ?? null,
      deviceId: initialDeviceId ?? null,
      seq,
    };
    if (!initialDeviceId && initialLineFilter) {
      setLineFilter(initialLineFilter);
      setCurrentPage(1);
    }
  }, [initialDeviceId, initialLineFilter, initialSelectSeq]);

  const updateMoreMenuPos = useCallback(() => {
    const triggerEl = moreTriggerRef.current;
    if (!triggerEl) return;
    const rect = triggerEl.getBoundingClientRect();
    if (isTriggerOutsideViewport(rect)) {
      setMoreMenuOpen(false);
      return;
    }
    const width = moreMenuRef.current?.offsetWidth || 236;
    const height = moreMenuRef.current?.offsetHeight || 168;
    setMoreMenuCoords(
      computeFloatingCoords({
        triggerRect: rect,
        menuWidth: width,
        menuHeight: height,
        align: "right",
        gap: 8,
        viewportPadding: 12,
        maxMenuHeight: 280,
        minMenuWidth: 224,
      }),
    );
  }, []);

  const closeMoreMenu = useCallback((restoreFocus = false) => {
    setMoreMenuOpen(false);
    if (moreFocusRafRef.current !== null) {
      cancelAnimationFrame(moreFocusRafRef.current);
      moreFocusRafRef.current = null;
    }
    if (restoreFocus) {
      moreFocusRafRef.current = requestAnimationFrame(() => {
        moreFocusRafRef.current = null;
        moreTriggerRef.current?.focus();
      });
    }
  }, []);

  useEffect(() => {
    closeMoreMenu(false);
  }, [selectedDeviceId, closeMoreMenu]);

  useLayoutEffect(() => {
    if (!moreMenuOpen) return;
    updateMoreMenuPos();
    const rafId = requestAnimationFrame(updateMoreMenuPos);
    window.addEventListener("resize", updateMoreMenuPos);
    window.addEventListener("scroll", updateMoreMenuPos, true);
    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener("resize", updateMoreMenuPos);
      window.removeEventListener("scroll", updateMoreMenuPos, true);
    };
  }, [moreMenuOpen, updateMoreMenuPos]);

  useEffect(() => {
    if (!moreMenuOpen) return;
    const onPointerDown = (e: MouseEvent) => {
      const target = e.target as Node | null;
      if (!target) return;
      if (
        moreTriggerRef.current?.contains(target) ||
        moreMenuRef.current?.contains(target)
      ) {
        return;
      }
      closeMoreMenu(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        closeMoreMenu(true);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [closeMoreMenu, moreMenuOpen]);

  const fetchSparklinesForDevices = useCallback(
    async (
      deviceList: DeviceItem[],
      parentSignal?: AbortSignal,
      skipDeviceId?: string | null,
    ) => {
      const targets = deviceList.filter((d) => d.device_id !== skipDeviceId);
      if (targets.length === 0) return;

      sparklinesAbortRef.current?.abort();
      const controller = new AbortController();
      sparklinesAbortRef.current = controller;

      const onParentAbort = () => controller.abort();
      if (parentSignal) {
        if (parentSignal.aborted) {
          controller.abort();
        } else {
          parentSignal.addEventListener("abort", onParentAbort, { once: true });
        }
      }

      try {
        if (controller.signal.aborted) return;
        const settled = await Promise.allSettled(
          targets.map((dev) =>
            apiClient.getDeviceTelemetry(dev.device_id, {
              limit: SPARKLINE_LIMIT,
              signal: controller.signal,
            }),
          ),
        );
        if (controller.signal.aborted || sparklinesAbortRef.current !== controller) return;

        const patch: Record<string, TelemetryPoint[]> = Object.create(null);
        let updated = false;
        for (const res of settled) {
          if (res.status === "fulfilled") {
            patch[res.value.device_id] = sortTelemetryAsc(res.value.records).slice(
              -SPARKLINE_LIMIT,
            );
            updated = true;
          }
        }
        if (updated) {
          setSparklinesByDevice((prev) =>
            Object.assign(Object.create(null) as Record<string, TelemetryPoint[]>, prev, patch),
          );
        }
      } finally {
        parentSignal?.removeEventListener("abort", onParentAbort);
        if (sparklinesAbortRef.current === controller) {
          sparklinesAbortRef.current = null;
        }
      }
    },
    [],
  );

  const fetchOverview = useCallback(
    async (manual = false) => {
      overviewAbortRef.current?.abort();
      const controller = new AbortController();
      overviewAbortRef.current = controller;
      const { signal } = controller;

      if (manual) {
        setManualRefreshing(true);
      } else {
        setLoadingDevices(true);
      }
      setErrorBanner(null);
      try {
        const targetDeviceId = selectedDeviceIdRef.current;
        const [linesRes, devRes, alertRes, telRes, metricsRes] = await Promise.all([
          apiClient.listLines({ signal }).catch((err) => {
            if (isAbortError(err)) throw err;
            return null;
          }),
          apiClient.listDevices({ signal }),
          apiClient.listAlerts({ signal }),
          manual && targetDeviceId
            ? apiClient.getDeviceTelemetry(targetDeviceId, {
                limit: TELEMETRY_WINDOW_LIMIT,
                signal,
              })
            : Promise.resolve(null),
          manual && targetDeviceId
            ? apiClient.getDeviceMetrics(targetDeviceId, { signal }).catch((err) => {
                if (isAbortError(err)) throw err;
                return null;
              })
            : Promise.resolve(null),
        ]);
        if (signal.aborted) return;

        if (linesRes) {
          setProductionLines((prev) =>
            JSON.stringify(prev) === JSON.stringify(linesRes.lines) ? prev : linesRes.lines,
          );
        }
        setDevices((prev) =>
          JSON.stringify(prev) === JSON.stringify(devRes.devices) ? prev : devRes.devices,
        );
        setAlerts((prev) =>
          JSON.stringify(prev) === JSON.stringify(alertRes.alerts) ? prev : alertRes.alerts,
        );
        if (telRes && targetDeviceId && targetDeviceId === selectedDeviceIdRef.current) {
          setTelemetry((prev) => {
            const next = telRes.records;
            if (
              prev.length === next.length &&
              prev.length > 0 &&
              prev[0]?.ts === next[0]?.ts &&
              prev[0]?.id === next[0]?.id &&
              prev[prev.length - 1]?.ts === next[next.length - 1]?.ts &&
              prev[prev.length - 1]?.id === next[next.length - 1]?.id
            ) {
              return prev;
            }
            return next;
          });
          setSparklinesByDevice((prev) => {
            const sliced = sortTelemetryAsc(telRes.records).slice(-SPARKLINE_LIMIT);
            const cur = getOwn(prev, targetDeviceId);
            if (
              cur &&
              cur.length === sliced.length &&
              cur.length > 0 &&
              cur[cur.length - 1]?.ts === sliced[sliced.length - 1]?.ts
            ) {
              return prev;
            }
            const next = Object.assign(
              Object.create(null) as Record<string, TelemetryPoint[]>,
              prev,
            );
            next[targetDeviceId] = sliced;
            return next;
          });
        }
        if (metricsRes && targetDeviceId && targetDeviceId === selectedDeviceIdRef.current) {
          setDeviceMetrics((prev) =>
            JSON.stringify(prev) === JSON.stringify(metricsRes.items) ? prev : metricsRes.items,
          );
          setMetricsLoadedForDevice(targetDeviceId);
        }
        setSelectedDeviceId((prev) => {
          const pendingId = pendingTargetRef.current?.deviceId;
          if (pendingId && devRes.devices.some((d) => d.device_id === pendingId)) {
            return pendingId;
          }
          if (prev && devRes.devices.some((d) => d.device_id === prev)) return prev;
          const prioritized =
            devRes.devices.find((d) => d.status === "fault" || d.status === "warning") ??
            devRes.devices[0];
          return prioritized ? prioritized.device_id : null;
        });

        const sparklineTargets =
          visibleDevicesRef.current.length > 0
            ? visibleDevicesRef.current
            : devRes.devices.slice(0, MONITOR_PAGE_SIZE);
        void fetchSparklinesForDevices(
          sparklineTargets,
          signal,
          telRes ? targetDeviceId : null,
        );

        if (manual) {
          toast.success(`已同步 ${devRes.devices.length} 台设备台账与实时遥测`);
        }
      } catch (err) {
        if (signal.aborted || isAbortError(err)) return;
        const code = err instanceof ApiClientError ? err.errorCode : "NETWORK_ERROR";
        const message = err instanceof Error ? err.message : "加载监控数据失败";
        setErrorBanner({ code, message });
        if (manual) toast.error(`[${code}] ${message}`);
      } finally {
        if (overviewAbortRef.current === controller) {
          overviewAbortRef.current = null;
        }
        if (!signal.aborted) {
          if (manual) {
            setManualRefreshing(false);
          } else {
            setLoadingDevices(false);
          }
        }
      }
    },
    [fetchSparklinesForDevices],
  );

  useEffect(() => {
    void fetchOverview(false);
    return () => {
      overviewAbortRef.current?.abort();
      overviewAbortRef.current = null;
      sparklinesAbortRef.current?.abort();
      sparklinesAbortRef.current = null;
    };
  }, [fetchOverview]);

  useEffect(() => {
    if (!selectedDeviceId) {
      setTelemetry([]);
      setDeviceMetrics([]);
      setMetricsLoadedForDevice(null);
      return;
    }
    const controller = new AbortController();
    setLoadingTelemetry(true);

    const loadDeviceStream = async () => {
      try {
        const [telResult, metricsResult] = await Promise.allSettled([
          apiClient.getDeviceTelemetry(selectedDeviceId, {
            limit: TELEMETRY_WINDOW_LIMIT,
            signal: controller.signal,
          }),
          apiClient.getDeviceMetrics(selectedDeviceId, {
            signal: controller.signal,
          }),
        ]);
        if (controller.signal.aborted) return;

        if (telResult.status === "fulfilled") {
          setTelemetry(telResult.value.records);
          setSparklinesByDevice((prev) => {
            const next = Object.assign(
              Object.create(null) as Record<string, TelemetryPoint[]>,
              prev,
            );
            next[selectedDeviceId] = sortTelemetryAsc(telResult.value.records).slice(
              -SPARKLINE_LIMIT,
            );
            return next;
          });
        } else if (!isAbortError(telResult.reason)) {
          setTelemetry([]);
          const err = telResult.reason;
          const code = err instanceof ApiClientError ? err.errorCode : "NETWORK_ERROR";
          const message = err instanceof Error ? err.message : "加载设备遥测数据失败";
          setErrorBanner({ code, message });
        }

        if (metricsResult.status === "fulfilled") {
          setDeviceMetrics(metricsResult.value.items);
          setMetricsLoadedForDevice(selectedDeviceId);
        } else if (!isAbortError(metricsResult.reason)) {
          setDeviceMetrics([]);
          setMetricsLoadedForDevice(null);
        }
      } finally {
        if (!controller.signal.aborted) setLoadingTelemetry(false);
      }
    };

    void loadDeviceStream();
    return () => {
      controller.abort();
    };
  }, [selectedDeviceId]);

  // Silent background polling (2.5s cadence for primary stage + throttled 5s sparklines, pauses when hidden)
  useEffect(() => {
    if (!liveEnabled) {
      silentAbortRef.current?.abort();
      silentAbortRef.current = null;
      silentInFlightRef.current = false;
      sparklinesAbortRef.current?.abort();
      sparklinesAbortRef.current = null;
      return;
    }

    let disposed = false;

    const runSilentSync = async () => {
      if (
        disposed ||
        silentInFlightRef.current ||
        (typeof document !== "undefined" && document.visibilityState !== "visible")
      ) {
        return;
      }

      silentInFlightRef.current = true;
      silentTickRef.current += 1;
      const shouldSyncAllSparklines = silentTickRef.current % 2 === 0;
      const controller = new AbortController();
      silentAbortRef.current = controller;
      const targetDeviceId = selectedDeviceIdRef.current;

      try {
        const [linesRes, devRes, alertRes, telRes, metricsRes] = await Promise.all([
          apiClient.listLines({ signal: controller.signal }).catch((err) => {
            if (isAbortError(err)) throw err;
            return null;
          }),
          apiClient.listDevices({ signal: controller.signal }),
          apiClient.listAlerts({ signal: controller.signal }),
          targetDeviceId
            ? apiClient.getDeviceTelemetry(targetDeviceId, {
                limit: TELEMETRY_WINDOW_LIMIT,
                signal: controller.signal,
              })
            : Promise.resolve(null),
          targetDeviceId
            ? apiClient
                .getDeviceMetrics(targetDeviceId, { signal: controller.signal })
                .catch((err) => {
                  if (isAbortError(err)) throw err;
                  return null;
                })
            : Promise.resolve(null),
        ]);

        if (disposed || controller.signal.aborted) return;

        if (linesRes) {
          setProductionLines((prev) =>
            JSON.stringify(prev) === JSON.stringify(linesRes.lines) ? prev : linesRes.lines,
          );
        }
        setDevices((prev) =>
          JSON.stringify(prev) === JSON.stringify(devRes.devices) ? prev : devRes.devices,
        );
        setAlerts((prev) =>
          JSON.stringify(prev) === JSON.stringify(alertRes.alerts) ? prev : alertRes.alerts,
        );
        if (telRes && targetDeviceId && targetDeviceId === selectedDeviceIdRef.current) {
          setTelemetry((prev) => {
            const next = telRes.records;
            if (
              prev.length === next.length &&
              prev.length > 0 &&
              prev[0]?.ts === next[0]?.ts &&
              prev[0]?.id === next[0]?.id &&
              prev[prev.length - 1]?.ts === next[next.length - 1]?.ts &&
              prev[prev.length - 1]?.id === next[next.length - 1]?.id
            ) {
              return prev;
            }
            return next;
          });
          setSparklinesByDevice((prev) => {
            const sliced = sortTelemetryAsc(telRes.records).slice(-SPARKLINE_LIMIT);
            const cur = getOwn(prev, targetDeviceId);
            if (
              cur &&
              cur.length === sliced.length &&
              cur.length > 0 &&
              cur[cur.length - 1]?.ts === sliced[sliced.length - 1]?.ts
            ) {
              return prev;
            }
            const next = Object.assign(
              Object.create(null) as Record<string, TelemetryPoint[]>,
              prev,
            );
            next[targetDeviceId] = sliced;
            return next;
          });
        }
        if (metricsRes && targetDeviceId && targetDeviceId === selectedDeviceIdRef.current) {
          setDeviceMetrics((prev) =>
            JSON.stringify(prev) === JSON.stringify(metricsRes.items) ? prev : metricsRes.items,
          );
          setMetricsLoadedForDevice(targetDeviceId);
        }
        setSelectedDeviceId((prev) => {
          const pendingId = pendingTargetRef.current?.deviceId;
          if (pendingId && devRes.devices.some((d) => d.device_id === pendingId)) {
            return pendingId;
          }
          if (prev && devRes.devices.some((d) => d.device_id === prev)) return prev;
          const prioritized =
            devRes.devices.find((d) => d.status === "fault" || d.status === "warning") ??
            devRes.devices[0];
          return prioritized ? prioritized.device_id : null;
        });

        if (shouldSyncAllSparklines) {
          const sparklineTargets =
            visibleDevicesRef.current.length > 0
              ? visibleDevicesRef.current
              : devRes.devices.slice(0, MONITOR_PAGE_SIZE);
          await fetchSparklinesForDevices(
            sparklineTargets,
            controller.signal,
            targetDeviceId,
          );
        }

        if (!disposed && !controller.signal.aborted) {
          setErrorBanner(null);
        }
      } catch (err) {
        if (disposed || controller.signal.aborted || isAbortError(err)) return;
        const code = err instanceof ApiClientError ? err.errorCode : "NETWORK_ERROR";
        const message = err instanceof Error ? err.message : "实时遥测同步失败";
        setErrorBanner({ code, message });
      } finally {
        if (silentAbortRef.current === controller) {
          silentAbortRef.current = null;
          silentInFlightRef.current = false;
        }
      }
    };

    const timerId = window.setInterval(() => {
      void runSilentSync();
    }, LIVE_POLL_INTERVAL_MS);

    const handleVisibilityChange = () => {
      if (document.visibilityState === "hidden") {
        const current = silentAbortRef.current;
        if (current) {
          silentAbortRef.current = null;
          silentInFlightRef.current = false;
          current.abort();
        }
        sparklinesAbortRef.current?.abort();
        sparklinesAbortRef.current = null;
      } else if (document.visibilityState === "visible") {
        void runSilentSync();
      }
    };
    document.addEventListener("visibilitychange", handleVisibilityChange);

    return () => {
      disposed = true;
      window.clearInterval(timerId);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      const current = silentAbortRef.current;
      silentAbortRef.current = null;
      silentInFlightRef.current = false;
      current?.abort();
      sparklinesAbortRef.current?.abort();
      sparklinesAbortRef.current = null;
    };
  }, [fetchSparklinesForDevices, liveEnabled]);

  const activeAlerts = useMemo(() => {
    return alerts
      .filter((a) => a.status !== "resolved")
      .sort((a, b) => {
        const diff =
          (getOwn(SEVERITY_ORDER, a.severity) ?? 99) -
          (getOwn(SEVERITY_ORDER, b.severity) ?? 99);
        if (diff !== 0) return diff;
        return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
      });
  }, [alerts]);

  const activeAlertDeviceIds = useMemo(() => {
    const set = new Set<string>();
    for (const alert of activeAlerts) {
      set.add(alert.device_id);
    }
    return set;
  }, [activeAlerts]);

  const activeAlertCountByDevice = useMemo(() => {
    const counts: Record<string, number> = Object.create(null);
    for (const alert of activeAlerts) {
      counts[alert.device_id] = (counts[alert.device_id] ?? 0) + 1;
    }
    return counts;
  }, [activeAlerts]);

  const lineSummaries = useMemo(
    () => buildLineSummaries(productionLines, devices, activeAlerts),
    [activeAlerts, devices, productionLines],
  );

  const lineTotals = useMemo(
    () => getLineTotalStats(lineSummaries, devices, activeAlerts),
    [activeAlerts, devices, lineSummaries],
  );

  const lineNameById = useMemo(() => {
    const map = new Map<string, string>();
    for (const line of lineSummaries) {
      map.set(line.line_id, line.name);
    }
    return map;
  }, [lineSummaries]);

  const deviceNameById = useMemo(() => {
    const map: Record<string, string> = Object.create(null);
    for (const d of devices) {
      map[d.device_id] = d.name;
    }
    return map;
  }, [devices]);

  // Reconcile lineFilter if selected line disappears after refresh
  useEffect(() => {
    if (lineSummaries.length === 0) return;
    setLineFilter((prev) => reconcileSelectedLineFilter(prev, lineSummaries));
  }, [lineSummaries]);

  // Sync non-sensitive monitor filters to URL (replaceState, zero history clutter)
  useEffect(() => {
    syncScopedUrlParams("monitor", {
      line: lineFilter === "all" ? null : lineFilter,
      status: statusFilter === "all" ? null : statusFilter,
      density: viewMode === "table" ? null : viewMode,
    });
  }, [lineFilter, statusFilter, viewMode]);

  // Resolve pending monitorTarget once devices arrive or when a new initialSelectSeq arrives
  useEffect(() => {
    const pending = pendingTargetRef.current;
    if (!pending) return;
    if (devices.length === 0) return;

    const resolution = resolveMonitorTargetNavigation({
      targetDeviceId: pending.deviceId,
      targetLineId: pending.lineId,
      devices,
      currentLineFilter: lineFilter,
      currentSearchQuery: searchQuery,
      currentStatusFilter: statusFilter,
      pageSize: MONITOR_PAGE_SIZE,
      activeAlertDeviceIds,
      lineNameById,
    });

    pendingTargetRef.current = null;
    lastHandledTargetSeqRef.current = pending.seq;

    if (resolution.nextLineFilter !== lineFilter) {
      setLineFilter(resolution.nextLineFilter);
    }
    if (resolution.nextSearchQuery !== searchQuery) {
      setSearchQuery(resolution.nextSearchQuery);
    }
    if (resolution.nextStatusFilter !== statusFilter) {
      setStatusFilter(resolution.nextStatusFilter);
    }
    setCurrentPage(resolution.nextPage);
    if (resolution.resolvedDeviceId) {
      setSelectedDeviceId(resolution.resolvedDeviceId);
    } else if (pending.deviceId && selectedDeviceIdRef.current === pending.deviceId) {
      setSelectedDeviceId(null);
    }
  }, [
    activeAlertDeviceIds,
    devices,
    initialDeviceId,
    initialLineFilter,
    initialSelectSeq,
    lineFilter,
    lineNameById,
    searchQuery,
    statusFilter,
  ]);

  const lineScopedDevices = useMemo(() => {
    if (lineFilter === "all") return devices;
    return devices.filter((d) => d.line_id === lineFilter);
  }, [devices, lineFilter]);

  const filteredDevices = useMemo(
    () =>
      filterDevices({
        devices,
        lineFilter,
        statusFilter,
        query: searchQuery,
        activeAlertDeviceIds,
        lineNameById,
      }),
    [activeAlertDeviceIds, devices, lineFilter, lineNameById, searchQuery, statusFilter],
  );

  const paginatedDevices = useMemo(
    () => paginateItems(filteredDevices, currentPage, MONITOR_PAGE_SIZE),
    [currentPage, filteredDevices],
  );

  // Clamp page automatically when filtered total shrinks
  useEffect(() => {
    if (paginatedDevices.page !== currentPage) {
      setCurrentPage(paginatedDevices.page);
    }
  }, [currentPage, paginatedDevices.page]);

  // Keep visible page devices synced for bounded sparkline fetches (table & cards both render live readings + sparklines)
  useEffect(() => {
    visibleDevicesRef.current = paginatedDevices.items;
    if (paginatedDevices.items.length === 0) return;
    const missing = paginatedDevices.items.filter(
      (dev) =>
        dev.device_id !== selectedDeviceIdRef.current &&
        !getOwn(sparklinesByDeviceRef.current, dev.device_id),
    );
    if (missing.length > 0) {
      void fetchSparklinesForDevices(missing, undefined, selectedDeviceIdRef.current);
    }
  }, [fetchSparklinesForDevices, paginatedDevices.items]);

  // Keep a valid device selected when filters narrow the list (without overriding pending monitorTarget)
  useEffect(() => {
    if (pendingTargetRef.current) return;
    if (filteredDevices.length === 0) return;
    if (!selectedDeviceId || !filteredDevices.some((d) => d.device_id === selectedDeviceId)) {
      setSelectedDeviceId(filteredDevices[0].device_id);
    }
  }, [filteredDevices, selectedDeviceId]);

  const navigateToMonitorDevice = useCallback(
    (deviceId: string, preferredLineId?: string | null) => {
      const resolution = resolveMonitorTargetNavigation({
        targetDeviceId: deviceId,
        targetLineId: preferredLineId ?? null,
        devices,
        currentLineFilter: lineFilter,
        currentSearchQuery: searchQuery,
        currentStatusFilter: statusFilter,
        pageSize: MONITOR_PAGE_SIZE,
        activeAlertDeviceIds,
        lineNameById,
      });
      setLineFilter(resolution.nextLineFilter);
      setSearchQuery(resolution.nextSearchQuery);
      setStatusFilter(resolution.nextStatusFilter);
      setCurrentPage(resolution.nextPage);
      if (resolution.resolvedDeviceId) {
        setSelectedDeviceId(resolution.resolvedDeviceId);
      }
    },
    [activeAlertDeviceIds, devices, lineFilter, lineNameById, searchQuery, statusFilter],
  );

  const selectedDevice = useMemo(
    () => devices.find((d) => d.device_id === selectedDeviceId) ?? null,
    [devices, selectedDeviceId],
  );

  const hasActiveFilters =
    lineFilter !== "all" || statusFilter !== "all" || searchQuery.trim().length > 0;

  const selectedDeviceAlerts = useMemo(
    () => activeAlerts.filter((a) => a.device_id === selectedDeviceId),
    [activeAlerts, selectedDeviceId],
  );

  const otherDeviceAlerts = useMemo(
    () => activeAlerts.filter((a) => a.device_id !== selectedDeviceId),
    [activeAlerts, selectedDeviceId],
  );

  const selectedStatus = selectedDevice
    ? (getOwn(STATUS_DOT, selectedDevice.status) ?? STATUS_DOT.running)
    : STATUS_DOT.running;

  const metricLabelMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const m of deviceMetrics) {
      map.set(m.metric_key, m.display_name);
    }
    return map;
  }, [deviceMetrics]);

  const activeAlertByDevice = useMemo(() => {
    const map: Record<string, AlertItem> = Object.create(null);
    for (const alert of activeAlerts) {
      if (!map[alert.device_id]) {
        map[alert.device_id] = alert;
      }
    }
    return map;
  }, [activeAlerts]);

  const fleetSummary = useMemo(() => {
    let faultCount = 0;
    let warningCount = 0;
    let onlineCount = 0;
    let offlineCount = 0;
    for (const dev of lineScopedDevices) {
      if (dev.status === "fault") faultCount += 1;
      else if (dev.status === "warning") warningCount += 1;
      if (dev.status === "offline") offlineCount += 1;
      else onlineCount += 1;
    }
    return {
      total: lineScopedDevices.length,
      faultCount,
      warningCount,
      onlineCount,
      offlineCount,
    };
  }, [lineScopedDevices]);

  const topPendingApproval = pendingApprovalItems[0] ?? null;

  return (
    <div className="space-y-3">
      {errorBanner && (
        <div className="flex flex-wrap items-center justify-between gap-2.5 rounded-[14px] border border-[var(--fault-border)] bg-[var(--fault-soft)] px-3.5 py-2 text-xs text-[var(--fault)]">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
            <span>
              <strong className="font-mono">[{errorBanner.code}]</strong>{" "}
              {errorBanner.message}
            </span>
          </div>
          <div className="flex items-center gap-2">
            {errorBanner.code === "MCP_SERVER_DISABLED" && (
              <RippleButton variant="apple" size="xs" onClick={onJumpToMcp}>
                前往 MCP 重新启用
              </RippleButton>
            )}
            <RippleButton
              variant="glass"
              size="xs"
              disabled={manualRefreshing}
              onClick={() => void fetchOverview(true)}
            >
              重试
            </RippleButton>
          </div>
        </div>
      )}

      {/* ================================================================
          SECTION 1: SINGLE-ROW COMPACT STATUS & CONTROL STRIP (~44–52px)
         ================================================================ */}
      <section
        data-monitor-top-bar="true"
        data-fleet-summary-strip="true"
        className="flex flex-wrap items-center justify-between gap-2.5"
      >
        {/* Left: Serif Title + 4 Clickable Status Indicators (+ All Reset) */}
        <div className="flex min-w-0 flex-wrap items-center gap-2 sm:gap-2.5">
          <h1 className="m-0 shrink-0 font-serif-display text-[20px] sm:text-[22px] leading-none text-[var(--text)]">
            设备监控
          </h1>

          <span
            aria-hidden="true"
            className="hidden sm:inline-block h-4 w-px shrink-0 bg-[var(--border)]"
          />

          <div
            role="tablist"
            aria-label="设备状态筛选"
            data-monitor-status-filter="true"
            className="inline-flex flex-wrap items-center gap-1"
          >
            <button
              type="button"
              role="tab"
              aria-selected={statusFilter === "all"}
              data-monitor-status-tab="all"
              onClick={() => {
                setStatusFilter("all");
                setCurrentPage(1);
              }}
              className={cn(
                "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-[12px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60",
                statusFilter === "all"
                  ? "border-[var(--border-strong)] bg-[var(--surface)] text-[var(--text)] shadow-[0_1px_2px_rgba(45,36,24,0.05)]"
                  : "border-transparent bg-transparent text-[var(--text-muted)] hover:bg-[var(--surface-hover)] hover:text-[var(--text)]",
              )}
            >
              <span>全部</span>
              <span className="font-mono text-[12px] tabular-nums">
                {fleetSummary.total}
              </span>
            </button>

            <button
              type="button"
              role="tab"
              aria-selected={statusFilter === "alert"}
              data-monitor-status-tab="alert"
              data-summary-fault-count="true"
              onClick={() => {
                setStatusFilter((prev) => (prev === "alert" ? "all" : "alert"));
                setCurrentPage(1);
              }}
              className={cn(
                "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-[12px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60",
                statusFilter === "alert"
                  ? "border-[var(--fault-border)] bg-[var(--fault-soft)] text-[var(--text)]"
                  : "border-[var(--border)] bg-[var(--surface)] text-[var(--text-secondary)] hover:border-[var(--border-strong)]",
              )}
            >
              <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--fault)]" />
              <span>故障</span>
              <span
                className={cn(
                  "font-mono text-[12.5px] font-medium tabular-nums",
                  fleetSummary.faultCount > 0
                    ? "text-[var(--fault)]"
                    : "text-[var(--text-muted)]",
                )}
              >
                {fleetSummary.faultCount}
              </span>
            </button>

            <button
              type="button"
              role="tab"
              aria-selected={statusFilter === "alert"}
              data-summary-warn-count="true"
              onClick={() => {
                setStatusFilter((prev) => (prev === "alert" ? "all" : "alert"));
                setCurrentPage(1);
              }}
              className={cn(
                "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-[12px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60",
                statusFilter === "alert"
                  ? "border-[var(--warn-border)] bg-[var(--warn-soft)] text-[var(--text)]"
                  : "border-[var(--border)] bg-[var(--surface)] text-[var(--text-secondary)] hover:border-[var(--border-strong)]",
              )}
            >
              <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--warn)]" />
              <span>预警</span>
              <span
                className={cn(
                  "font-mono text-[12.5px] font-medium tabular-nums",
                  fleetSummary.warningCount > 0
                    ? "text-[var(--warn)]"
                    : "text-[var(--text-muted)]",
                )}
              >
                {fleetSummary.warningCount}
              </span>
            </button>

            <button
              type="button"
              role="tab"
              aria-selected={statusFilter === "online"}
              data-monitor-status-tab="online"
              data-summary-online-count="true"
              onClick={() => {
                setStatusFilter((prev) => (prev === "online" ? "all" : "online"));
                setCurrentPage(1);
              }}
              className={cn(
                "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-[12px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60",
                statusFilter === "online"
                  ? "border-[var(--ok-border)] bg-[var(--ok-soft)] text-[var(--text)]"
                  : "border-[var(--border)] bg-[var(--surface)] text-[var(--text-secondary)] hover:border-[var(--border-strong)]",
              )}
            >
              <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--ok)]" />
              <span>在线</span>
              <span className="font-mono text-[12.5px] font-medium tabular-nums text-[var(--ok)]">
                {fleetSummary.onlineCount}
              </span>
            </button>

            <button
              type="button"
              role="tab"
              aria-selected={statusFilter === "offline"}
              data-monitor-status-tab="offline"
              data-summary-offline-count="true"
              onClick={() => {
                setStatusFilter((prev) => (prev === "offline" ? "all" : "offline"));
                setCurrentPage(1);
              }}
              className={cn(
                "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-[12px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60",
                statusFilter === "offline"
                  ? "border-[var(--border-strong)] bg-[var(--surface-subtle)] text-[var(--text)]"
                  : "border-[var(--border)] bg-[var(--surface)] text-[var(--text-secondary)] hover:border-[var(--border-strong)]",
              )}
            >
              <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--text-muted)]" />
              <span>离线</span>
              <span
                data-monitor-offline-count="true"
                className="font-mono text-[12.5px] font-medium tabular-nums text-[var(--text-muted)]"
              >
                {fleetSummary.offlineCount}
              </span>
            </button>
          </div>
        </div>

        {/* Right: Sole Dark Emphasis Approval Capsule (when pending > 0) + Live Sync & Refresh */}
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          {pendingApprovalCount > 0 && (
            <div
              data-dashboard-approval-anchor="true"
              className="inline-flex h-8.5 items-center gap-2 rounded-full border border-[var(--card-dark-border)] bg-[var(--surface-dark)] pl-3 pr-1 text-[12px] text-[var(--card-dark-text)] shadow-[var(--shadow-card)]"
            >
              <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--accent)]" />
              <span className="whitespace-nowrap">
                待审批{" "}
                <span className="font-mono font-medium tabular-nums">
                  {pendingApprovalCount}
                </span>
              </span>
              {topPendingApproval && (
                <span className="hidden xl:inline max-w-[136px] truncate text-[11.5px] text-[var(--card-dark-muted)]">
                  · {topPendingApproval.target_id}
                </span>
              )}
              {onJumpToApprovals && (
                <button
                  type="button"
                  data-dashboard-go-approvals="true"
                  onClick={onJumpToApprovals}
                  className="claude-btn-primary h-6.5 px-2.5 text-[11.5px]"
                >
                  <span>前往审批</span>
                  <ArrowRight className="h-3 w-3" />
                </button>
              )}
            </div>
          )}

          <button
            type="button"
            role="switch"
            aria-checked={liveEnabled}
            aria-label={liveEnabled ? "暂停实时遥测刷新" : "恢复实时遥测刷新"}
            title={
              liveEnabled
                ? "每 2.5 秒静默刷新，点击定格当前画面"
                : "已暂停实时流，点击恢复自动刷新"
            }
            data-live-toggle="true"
            onClick={() => setLiveEnabled((v) => !v)}
            className="inline-flex h-8 items-center gap-1.5 rounded-full border border-[var(--border)] bg-[var(--surface)] px-2.5 text-[12px] font-medium text-[var(--text-secondary)] transition-colors hover:border-[var(--border-strong)] hover:text-[var(--text)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60"
          >
            <span
              className={cn(
                "h-1.5 w-1.5 rounded-full",
                liveEnabled ? "bg-[var(--ok)]" : "bg-[var(--text-muted)]",
              )}
            />
            <span>{liveEnabled ? "实时同步" : "已暂停"}</span>
          </button>

          <button
            type="button"
            aria-label="刷新设备列表"
            onClick={() => void fetchOverview(true)}
            disabled={manualRefreshing}
            className="flex h-8 w-8 items-center justify-center rounded-full border border-[var(--border)] bg-[var(--surface)] text-[var(--text-muted)] transition-colors hover:border-[var(--border-strong)] hover:text-[var(--text)] cursor-pointer disabled:opacity-45 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", manualRefreshing && "animate-spin")} />
          </button>
        </div>
      </section>

      {/* ================================================================
          SECTION 2: ONE-SCREEN SIDE-BY-SIDE WORKSPACE (TABLE LEFT | CHART + ALERTS RIGHT)
         ================================================================ */}
      <section className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,47fr)_minmax(0,53fr)] lg:items-start">
        {/* LEFT PANE: Table-First Device Monitoring Overview */}
        <div
          data-monitor-table-pane="true"
          className="claude-card flex min-w-0 flex-col overflow-hidden lg:max-h-[calc(100vh-148px)]"
        >
          {/* Compact Left Pane Toolbar: Line Selector + Search + Table/Cards Switch */}
          <div
            data-monitor-filter-toolbar="true"
            className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-[var(--border)] px-3.5 py-2.5"
          >
            <div data-monitor-line-bar="true" className="min-w-0 max-w-full">
              <SmartLineSelector
                lines={lineSummaries}
                value={lineFilter}
                onChange={(nextLine) => {
                  setLineFilter(nextLine);
                  setCurrentPage(1);
                }}
                totalDevices={lineTotals.deviceCount}
                totalOnline={lineTotals.onlineCount}
                totalAlerts={lineTotals.alertCount}
                mode="auto"
                pillLayoutId="monitor-line-filter-pill"
                testScope="monitor"
              />
            </div>

            <div className="flex w-full sm:w-auto min-w-0 items-center justify-between sm:justify-end gap-1.5">
              <div className="relative min-w-[120px] flex-1 sm:w-[152px] xl:w-[172px] sm:flex-none">
                <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-[var(--text-muted)]" />
                <input
                  type="text"
                  value={searchQuery}
                  onChange={(e) => {
                    setSearchQuery(e.target.value);
                    setCurrentPage(1);
                  }}
                  placeholder="搜索设备 / ID…"
                  aria-label="搜索监控设备"
                  data-monitor-device-search="true"
                  className="h-7 w-full rounded-full border border-[var(--border)] bg-[var(--surface-subtle)]/55 pl-7 pr-6 text-[11.5px] text-[var(--text)] placeholder:text-[var(--text-muted)] focus:border-[var(--border-strong)] focus:bg-[var(--surface)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60"
                />
                {searchQuery && (
                  <button
                    type="button"
                    aria-label="清空设备搜索"
                    data-monitor-search-clear="true"
                    onClick={() => {
                      setSearchQuery("");
                      setCurrentPage(1);
                    }}
                    className="absolute right-2 top-1.5 flex h-4 w-4 items-center justify-center rounded-full text-[var(--text-muted)] hover:text-[var(--text)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60"
                  >
                    <X className="h-3 w-3" />
                  </button>
                )}
              </div>

              <div
                role="group"
                aria-label="设备列表视图切换"
                data-monitor-density-toggle="true"
                data-density={viewMode}
                className="inline-flex shrink-0 items-center rounded-full bg-[var(--glass-pill-bg)] p-0.5"
              >
                <button
                  type="button"
                  aria-pressed={viewMode === "table"}
                  title="表格视图（默认）"
                  data-monitor-density-btn="table"
                  onClick={() => setViewMode("table")}
                  className={cn(
                    "inline-flex h-6.5 items-center gap-1 rounded-full px-2 text-[11px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60",
                    viewMode === "table"
                      ? "liquid-pill-active text-[var(--text)]"
                      : "text-[var(--text-muted)] hover:text-[var(--text)]",
                  )}
                >
                  <List className="h-3 w-3" />
                  <span>表格</span>
                </button>
                <button
                  type="button"
                  aria-pressed={viewMode === "cards"}
                  title="卡片视图"
                  data-monitor-density-btn="cards"
                  onClick={() => setViewMode("cards")}
                  className={cn(
                    "inline-flex h-6.5 items-center gap-1 rounded-full px-2 text-[11px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60",
                    viewMode === "cards"
                      ? "liquid-pill-active text-[var(--text)]"
                      : "text-[var(--text-muted)] hover:text-[var(--text)]",
                  )}
                >
                  <LayoutGrid className="h-3 w-3" />
                  <span>卡片</span>
                </button>
              </div>
            </div>
          </div>

          {/* Device Table / Cards Body (hugs rows tightly; soft internal scroll only when exceeding viewport budget) */}
          <div
            data-monitor-table-body="true"
            className="min-h-0 shrink overflow-x-auto lg:overflow-y-auto"
          >
            {loadingDevices && devices.length === 0 ? (
              <div className="space-y-2 p-3.5">
                {[0, 1, 2, 3, 4, 5].map((i) => (
                  <Skeleton key={i} className="h-[46px] rounded-xl" />
                ))}
              </div>
            ) : filteredDevices.length === 0 ? (
              <div
                data-monitor-empty-list="true"
                className="flex min-h-[240px] flex-col items-center justify-center gap-2.5 px-4 py-8 text-center text-[13px] text-[var(--text-muted)]"
              >
                <div>当前筛选条件下暂无匹配设备。</div>
                {hasActiveFilters && (
                  <button
                    type="button"
                    data-monitor-reset-filters="true"
                    onClick={() => {
                      setLineFilter("all");
                      setSearchQuery("");
                      setStatusFilter("all");
                      setCurrentPage(1);
                    }}
                    className="claude-btn-secondary h-7.5 px-3 text-xs"
                  >
                    <X className="h-3 w-3" />
                    <span>清除全部筛选</span>
                  </button>
                )}
              </div>
            ) : viewMode === "table" ? (
              <table
                data-monitor-device-list="true"
                data-monitor-device-table="true"
                data-density={viewMode}
                className="claude-table-monitor"
              >
                <thead className="sticky top-0 z-10">
                  <tr>
                    <th className="text-left">设备</th>
                    <th className="text-right">温度</th>
                    <th className="hidden sm:table-cell text-right">振动 mm/s</th>
                    <th className="hidden sm:table-cell text-right">电流</th>
                    <th className="text-right">健康 / 走势</th>
                  </tr>
                </thead>
                <tbody>
                  {paginatedDevices.items.map((dev) => {
                    const isSelected = dev.device_id === selectedDeviceId;
                    const st = getOwn(STATUS_DOT, dev.status) ?? STATUS_DOT.running;
                    const score = dev.latest_health_score;
                    const scoreClass = getHealthScoreColorClass(dev.status, score);
                    const sparkPoints = getOwn(sparklinesByDevice, dev.device_id) ?? [];
                    const latestPoint =
                      sparkPoints.length > 0 ? sparkPoints[sparkPoints.length - 1] : null;
                    const topDevAlert = getOwn(activeAlertByDevice, dev.device_id);
                    const tempExceeded =
                      latestPoint !== null &&
                      Number.isFinite(latestPoint.temperature) &&
                      latestPoint.temperature > dev.temp_threshold;
                    const vibExceeded =
                      latestPoint !== null &&
                      Number.isFinite(latestPoint.vibration) &&
                      latestPoint.vibration > dev.vibration_threshold;
                    const curExceeded =
                      latestPoint !== null &&
                      Number.isFinite(latestPoint.current) &&
                      latestPoint.current > dev.current_threshold;

                    return (
                      <tr
                        key={dev.device_id}
                        role="button"
                        tabIndex={0}
                        aria-pressed={isSelected}
                        data-monitor-device-item={dev.device_id}
                        data-monitor-row-density="table"
                        data-selected={isSelected ? "true" : undefined}
                        onClick={() => setSelectedDeviceId(dev.device_id)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" || e.key === " ") {
                            e.preventDefault();
                            setSelectedDeviceId(dev.device_id);
                          }
                        }}
                        className={cn(
                          "transition-colors cursor-pointer focus-visible:outline-none focus-visible:bg-[var(--accent-soft)]",
                          isSelected
                            ? "bg-[var(--accent-soft)]"
                            : "hover:bg-[var(--surface-hover)]",
                        )}
                      >
                        <td
                          className={cn(
                            "max-w-[170px] sm:max-w-[205px]",
                            isSelected && "shadow-[inset_3px_0_0_var(--accent)]",
                          )}
                        >
                          <div className="flex items-center gap-2 min-w-0">
                            <span
                              title={st.label}
                              className={cn("h-2 w-2 shrink-0 rounded-full", st.dot)}
                            />
                            <div className="min-w-0 flex-1">
                              <div className="truncate text-[13px] font-medium leading-tight text-[var(--text)]">
                                {dev.name}
                              </div>
                              <div className="mt-0.5 flex items-center gap-1 truncate font-mono text-[10.5px] leading-tight text-[var(--text-muted)]">
                                <span className="shrink-0">{dev.device_id}</span>
                                <span className="opacity-45">·</span>
                                <span className="shrink-0">{dev.line_id}</span>
                                {topDevAlert && (
                                  <span
                                    className={cn(
                                      "truncate font-sans font-medium",
                                      topDevAlert.severity === "critical"
                                        ? "text-[var(--fault)]"
                                        : "text-[var(--warn)]",
                                    )}
                                  >
                                    · {formatAlertCategory(topDevAlert.category)}
                                  </span>
                                )}
                              </div>
                            </div>
                          </div>
                        </td>

                        <td
                          className={cn(
                            "whitespace-nowrap text-right font-mono text-[12px] tabular-nums",
                            tempExceeded
                              ? "font-medium text-[var(--fault)]"
                              : "text-[var(--text)]",
                          )}
                        >
                          {latestPoint ? `${latestPoint.temperature.toFixed(1)}°C` : "—"}
                        </td>

                        <td
                          className={cn(
                            "hidden sm:table-cell whitespace-nowrap text-right font-mono text-[12px] tabular-nums",
                            vibExceeded
                              ? "font-medium text-[var(--fault)]"
                              : "text-[var(--text-secondary)]",
                          )}
                        >
                          {latestPoint ? latestPoint.vibration.toFixed(1) : "—"}
                        </td>

                        <td
                          className={cn(
                            "hidden sm:table-cell whitespace-nowrap text-right font-mono text-[12px] tabular-nums",
                            curExceeded
                              ? "font-medium text-[var(--fault)]"
                              : "text-[var(--text-secondary)]",
                          )}
                        >
                          {latestPoint ? `${latestPoint.current.toFixed(1)}A` : "—"}
                        </td>

                        <td className="whitespace-nowrap text-right">
                          <div className="inline-flex items-center justify-end gap-2">
                            <span
                              className={cn(
                                "w-[30px] text-right font-mono text-[13px] font-medium tabular-nums",
                                scoreClass,
                              )}
                            >
                              {score !== null && Number.isFinite(score)
                                ? score.toFixed(0)
                                : "—"}
                            </span>
                            <span className="hidden sm:inline-flex items-center">
                              <MiniSparkline
                                points={sparkPoints}
                                threshold={dev.temp_threshold}
                                status={dev.status}
                                theme={theme}
                                width={54}
                                height={18}
                              />
                            </span>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            ) : (
              <div
                data-monitor-device-list="true"
                data-density={viewMode}
                className="grid grid-cols-1 gap-2.5 p-3 sm:grid-cols-2"
              >
                {paginatedDevices.items.map((dev) => {
                  const isSelected = dev.device_id === selectedDeviceId;
                  const st = getOwn(STATUS_DOT, dev.status) ?? STATUS_DOT.running;
                  const score = dev.latest_health_score;
                  const scoreClass = getHealthScoreColorClass(dev.status, score);
                  const sparkPoints = getOwn(sparklinesByDevice, dev.device_id) ?? [];
                  const latestPoint =
                    sparkPoints.length > 0 ? sparkPoints[sparkPoints.length - 1] : null;
                  const topDevAlert = getOwn(activeAlertByDevice, dev.device_id);
                  const devAlertCount = getOwn(activeAlertCountByDevice, dev.device_id) ?? 0;

                  const statusSummary = topDevAlert
                    ? `${st.label} · ${formatAlertCategory(topDevAlert.category)}`
                    : `${st.label} · ${dev.line_id}`;

                  return (
                    <div
                      key={dev.device_id}
                      role="button"
                      tabIndex={0}
                      data-monitor-device-item={dev.device_id}
                      data-monitor-row-density="cards"
                      data-selected={isSelected ? "true" : undefined}
                      onClick={() => setSelectedDeviceId(dev.device_id)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          setSelectedDeviceId(dev.device_id);
                        }
                      }}
                      className={cn(
                        "flex flex-col justify-between rounded-[12px] border bg-[var(--surface)] p-3 text-left transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60",
                        isSelected
                          ? "border-[var(--accent)] bg-[var(--accent-soft)]/50"
                          : "border-[var(--border)] hover:border-[var(--border-strong)]",
                      )}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0 flex-1 space-y-0.5">
                          <div className="flex items-center gap-1.5">
                            <span
                              title={st.label}
                              className={cn("h-2 w-2 shrink-0 rounded-full", st.dot)}
                            />
                            <h3 className="m-0 truncate text-[13.5px] font-semibold leading-snug text-[var(--text)]">
                              {dev.name}
                            </h3>
                          </div>
                          <p className="m-0 truncate text-[11.5px] text-[var(--text-muted)]">
                            {statusSummary}
                          </p>
                        </div>

                        <div className="shrink-0 text-right">
                          <div
                            className={cn(
                              "font-mono text-[20px] font-medium leading-none tabular-nums",
                              scoreClass,
                            )}
                          >
                            {score !== null && Number.isFinite(score) ? (
                              <NumberTicker
                                value={score}
                                decimals={0}
                                resetKey={dev.device_id}
                              />
                            ) : (
                              "—"
                            )}
                          </div>
                          <div className="mt-0.5 text-[10px] text-[var(--text-muted)]">
                            {devAlertCount > 0 ? `${devAlertCount} 项告警` : "健康分"}
                          </div>
                        </div>
                      </div>

                      <div className="mt-2.5 flex items-center justify-between gap-2 border-t border-[var(--border)] pt-2">
                        <div className="min-w-0 truncate font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                          {latestPoint ? (
                            <span>
                              {latestPoint.temperature.toFixed(1)}°C ·{" "}
                              {latestPoint.vibration.toFixed(1)} ·{" "}
                              {latestPoint.current.toFixed(1)}A
                            </span>
                          ) : (
                            <span>{dev.device_id}</span>
                          )}
                        </div>

                        <MiniSparkline
                          points={sparkPoints}
                          threshold={dev.temp_threshold}
                          status={dev.status}
                          theme={theme}
                          width={56}
                          height={18}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {/* Left Pane Subtle Footer: Summary / Reset Filters / Pagination (> 12 devices) */}
          <div
            data-monitor-table-footer="true"
            className="flex shrink-0 items-center justify-between gap-2 border-t border-[var(--border)] bg-[var(--surface)] px-3.5 py-2 text-[11.5px] text-[var(--text-muted)]"
          >
            <span className="font-mono tabular-nums">
              {paginatedDevices.hasPagination
                ? `${paginatedDevices.startIndex + 1}–${paginatedDevices.endIndex} / ${paginatedDevices.totalItems} · 第 ${paginatedDevices.page}/${paginatedDevices.totalPages} 页`
                : `共 ${filteredDevices.length} 台设备`}
            </span>

            <div className="flex items-center gap-2">
              {hasActiveFilters && (
                <button
                  type="button"
                  onClick={() => {
                    setLineFilter("all");
                    setSearchQuery("");
                    setStatusFilter("all");
                    setCurrentPage(1);
                  }}
                  className="text-[11.5px] text-[var(--accent)] hover:underline cursor-pointer"
                >
                  重置筛选
                </button>
              )}

              {paginatedDevices.hasPagination ? (
                <div
                  data-monitor-pagination="true"
                  className="flex items-center gap-1"
                >
                  <button
                    type="button"
                    aria-label="上一页设备"
                    data-monitor-page-prev="true"
                    disabled={paginatedDevices.page <= 1}
                    onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
                    className="inline-flex h-6 w-6 items-center justify-center rounded-full border border-[var(--border)] bg-[var(--surface)] text-[var(--text-secondary)] transition-colors hover:border-[var(--border-strong)] hover:text-[var(--text)] cursor-pointer disabled:pointer-events-none disabled:opacity-35 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60"
                  >
                    <ChevronLeft className="h-3.5 w-3.5" />
                  </button>
                  <button
                    type="button"
                    aria-label="下一页设备"
                    data-monitor-page-next="true"
                    disabled={paginatedDevices.page >= paginatedDevices.totalPages}
                    onClick={() =>
                      setCurrentPage((p) =>
                        Math.min(paginatedDevices.totalPages, p + 1),
                      )
                    }
                    className="inline-flex h-6 w-6 items-center justify-center rounded-full border border-[var(--border)] bg-[var(--surface)] text-[var(--text-secondary)] transition-colors hover:border-[var(--border-strong)] hover:text-[var(--text)] cursor-pointer disabled:pointer-events-none disabled:opacity-35 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60"
                  >
                    <ChevronRight className="h-3.5 w-3.5" />
                  </button>
                </div>
              ) : (
                !hasActiveFilters && (
                  <span className="hidden sm:inline text-[11px] text-[var(--text-muted)]/85">
                    点击行联动右侧遥测与告警
                  </span>
                )
              )}
            </div>
          </div>
        </div>

        {/* RIGHT PANE: Selected Device Detail + Real-Time Telemetry Chart + Active Alerts */}
        <div data-monitor-detail-pane="true" className="min-w-0 flex flex-col">
          {selectedDevice ? (
            <AppleSurface
              spotlight={false}
              data-monitor-stage-card="true"
              className="claude-card relative flex flex-col overflow-hidden p-4 space-y-3"
            >
              {/* Compact Editorial Device Header */}
              <div className="flex flex-wrap sm:flex-nowrap items-center justify-between gap-2.5 border-b border-[var(--border)] pb-2.5">
                <div className="min-w-0 flex-1 space-y-0.5">
                  <div className="no-scrollbar flex flex-nowrap items-center gap-1.5 overflow-x-auto whitespace-nowrap text-[11.5px] leading-[18px] text-[var(--text-muted)]">
                    <span
                      className={cn("h-2 w-2 shrink-0 rounded-full", selectedStatus.dot)}
                    />
                    <span className={cn("shrink-0 font-medium", selectedStatus.text)}>
                      {selectedStatus.label}
                    </span>
                    <span className="shrink-0 opacity-45">·</span>
                    <span className="shrink-0 font-mono">{selectedDevice.line_id}</span>
                    <span className="shrink-0 opacity-45">·</span>
                    <span className="min-w-0 truncate font-mono">{selectedDevice.device_id}</span>
                    <span className="shrink-0 opacity-45">·</span>
                    <span className="shrink-0 font-mono uppercase">
                      {selectedDevice.protocol === "http_pull"
                        ? "HTTP PULL"
                        : selectedDevice.protocol === "http"
                          ? "HTTP PUSH"
                          : "MQTT"}
                    </span>
                    {!selectedDevice.simulator_enabled && (
                      <>
                        <span className="shrink-0 opacity-45">·</span>
                        <span className="shrink-0">外部接入</span>
                      </>
                    )}
                  </div>
                  <h2 className="m-0 truncate font-serif-display text-[19px] sm:text-[21px] leading-[28px] text-[var(--text)]">
                    {selectedDevice.name}
                  </h2>
                </div>

                <div className="flex flex-col items-end gap-1 shrink-0">
                  <div className="flex items-center gap-1.5">
                    <RippleButton
                      variant="apple"
                      size="sm"
                      disabled={!canDiagnose}
                      data-monitor-diagnose-btn="true"
                      title={!canDiagnose ? "只读巡检视角无发起协同诊断权限" : undefined}
                      onClick={() => {
                        if (!canDiagnose) return;
                        onJumpToCollaborate(
                          selectedDevice.device_id,
                          `${selectedDevice.device_id}（${selectedDevice.name}）实时状态与遥测异常排查，请检索 SOP 规程并给出处置或工单建议`,
                        );
                      }}
                    >
                      <span>诊断此设备</span>
                      <ArrowRight className="h-3.5 w-3.5" />
                    </RippleButton>

                    <button
                      ref={moreTriggerRef}
                      type="button"
                      aria-label="更多设备操作"
                      aria-haspopup="menu"
                      aria-expanded={moreMenuOpen}
                      aria-controls={moreMenuOpen ? moreMenuId : undefined}
                      data-monitor-more-btn="true"
                      onClick={() => {
                        if (moreMenuOpen) {
                          closeMoreMenu(false);
                        } else {
                          const rect = moreTriggerRef.current?.getBoundingClientRect();
                          if (rect && !isTriggerOutsideViewport(rect)) {
                            setMoreMenuCoords(
                              computeFloatingCoords({
                                triggerRect: rect,
                                menuWidth: 236,
                                menuHeight: 168,
                                align: "right",
                                gap: 8,
                                viewportPadding: 12,
                                maxMenuHeight: 280,
                                minMenuWidth: 224,
                              }),
                            );
                          }
                          setMoreMenuOpen(true);
                        }
                      }}
                      className={cn(
                        "relative flex h-8 w-8 items-center justify-center rounded-full border border-[var(--border)] bg-transparent text-[var(--text-secondary)] transition-colors hover:border-[var(--border-strong)] hover:bg-[var(--surface-hover)] hover:text-[var(--text)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60",
                        moreMenuOpen && "border-[var(--border-strong)] text-[var(--text)]",
                      )}
                    >
                      <MoreHorizontal className="h-4 w-4" />
                      {otherDeviceAlerts.length > 0 && !otherAlertsOpen && (
                        <span
                          aria-hidden="true"
                          className="absolute right-1.5 top-1.5 h-1.5 w-1.5 rounded-full bg-[var(--fault)]"
                        />
                      )}
                    </button>
                  </div>

                  {!canDiagnose && (
                    <span
                      data-monitor-viewer-hint="true"
                      className="inline-flex items-center gap-1 text-[11px] text-[var(--text-muted)]"
                    >
                      <Lock className="h-3 w-3 shrink-0" />
                      <span>只读视角 · 需运维或管理员发起诊断</span>
                    </span>
                  )}
                </div>
              </div>

              {/* Hero Reading + Metric Switch + Adaptive Warm AreaChart */}
              <div>
                <TelemetryChart
                  device={selectedDevice}
                  records={telemetry}
                  metrics={deviceMetrics}
                  metricsLoadedForDevice={metricsLoadedForDevice}
                  loading={loadingTelemetry}
                  liveEnabled={liveEnabled}
                  userRole={userRole}
                  onJumpToAssets={onJumpToAssets}
                  onOpenThingModel={
                    onJumpToDeviceMetrics
                      ? () => onJumpToDeviceMetrics(selectedDevice.device_id)
                      : onJumpToAssets
                  }
                />
              </div>

              {/* Compact Active Alerts Panel (Content-hugging with bounded scroll for 3+ alerts) */}
              <div
                data-monitor-alerts-panel="true"
                className="border-t border-[var(--border)] pt-2.5 space-y-1.5"
              >
                <div className="flex h-5 items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-[12.5px] font-medium text-[var(--text)]">
                    <span>活跃告警</span>
                    <span
                      className={cn(
                        "font-mono text-[11.5px] tabular-nums",
                        selectedDeviceAlerts.length > 0
                          ? "text-[var(--fault)]"
                          : "text-[var(--text-muted)]",
                      )}
                    >
                      {selectedDeviceAlerts.length}
                    </span>
                  </div>

                  <div className="flex items-center gap-2.5 text-[11.5px]">
                    {selectedDeviceAlerts.length > 3 && (
                      <span className="hidden lg:inline text-[11px] text-[var(--text-muted)]">
                        可滚动查看全部 {selectedDeviceAlerts.length} 条
                      </span>
                    )}

                    {otherDeviceAlerts.length > 0 && (
                      <button
                        type="button"
                        onClick={() => setOtherAlertsOpen((v) => !v)}
                        className="text-[var(--text-muted)] hover:text-[var(--text)] cursor-pointer"
                      >
                        {otherAlertsOpen
                          ? "收起其他告警"
                          : `其他设备 (${otherDeviceAlerts.length})`}
                      </button>
                    )}
                  </div>
                </div>

                <div
                  data-monitor-alerts-box="true"
                  className="monitor-alerts-box"
                >
                  {selectedDeviceAlerts.length === 0 ? (
                    <div
                      data-monitor-alerts-empty="true"
                      className="flex items-center gap-2 rounded-xl bg-[var(--surface-subtle)]/45 px-3 py-2.5 text-[12px] leading-snug text-[var(--text-muted)]"
                    >
                      <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--ok)]" />
                      <span className="truncate">
                        当前无活跃告警 · {selectedDevice.name} 各项传感指标运行平稳
                      </span>
                    </div>
                  ) : (
                    <div className="divide-y divide-[var(--border)] pr-1">
                      {selectedDeviceAlerts.map((alert) => {
                        const categoryLabel = formatAlertCategory(
                          alert.category,
                          metricLabelMap,
                        );
                        return (
                          <div
                            key={alert.alert_id}
                            data-monitor-alert-row={alert.alert_id}
                            className="group flex items-center justify-between gap-2.5 py-1.5 first:pt-0.5 last:pb-0 text-[12px]"
                          >
                            <div className="flex min-w-0 flex-1 items-start gap-2">
                              <span
                                className={cn(
                                  "mt-[6px] h-1.5 w-1.5 shrink-0 rounded-full",
                                  alert.severity === "critical"
                                    ? "bg-[var(--fault)]"
                                    : alert.severity === "warning"
                                      ? "bg-[var(--warn)]"
                                      : "bg-[var(--text-muted)]",
                                )}
                              />
                              <div className="min-w-0 flex-1">
                                <div className="flex items-baseline gap-2">
                                  <span className="shrink-0 font-medium text-[var(--text)]">
                                    {categoryLabel}
                                  </span>
                                  <span className="shrink-0 font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
                                    {formatShortTime(alert.created_at)}
                                  </span>
                                </div>
                                <p
                                  title={alert.message}
                                  className="m-0 line-clamp-1 text-[12px] leading-snug text-[var(--text-muted)]"
                                >
                                  {alert.message}
                                </p>
                              </div>
                            </div>

                            <button
                              type="button"
                              disabled={!canDiagnose}
                              data-alert-diagnose-btn={alert.alert_id}
                              title={
                                !canDiagnose
                                  ? "只读巡检视角无发起协同诊断权限"
                                  : undefined
                              }
                              onClick={() => {
                                if (!canDiagnose) return;
                                onJumpToCollaborate(
                                  alert.device_id,
                                  `${alert.device_id} 触发${categoryLabel}告警（${alert.message}），请多智能体协同诊断根因、检索 SOP 并起草维修工单`,
                                );
                              }}
                              className="monitor-alert-action-btn h-6.5 shrink-0 px-2.5 text-[11.5px] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60"
                            >
                              <span>排查</span>
                              <ArrowRight className="h-3 w-3" />
                            </button>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>

                {/* Secondary Drawer: Other Factory Device Alerts */}
                <AnimatePresence initial={false}>
                  {otherAlertsOpen && otherDeviceAlerts.length > 0 && (
                    <motion.div
                      data-other-alerts-drawer="true"
                      initial={prefersReduced ? false : { opacity: 0, height: 0 }}
                      animate={{ opacity: 1, height: "auto" }}
                      exit={
                        prefersReduced ? { opacity: 0 } : { opacity: 0, height: 0 }
                      }
                      transition={{ duration: 0.2, ease: APPLE_EASE }}
                      className="overflow-hidden"
                    >
                      <div className="mt-2 border-t border-[var(--border)] pt-2 space-y-1">
                        <div className="flex items-center justify-between text-[11.5px]">
                          <span className="font-medium text-[var(--text)]">
                            全厂其他设备告警 ({otherDeviceAlerts.length})
                          </span>
                          <button
                            type="button"
                            onClick={() => setOtherAlertsOpen(false)}
                            className="inline-flex items-center gap-1 text-[var(--text-muted)] hover:text-[var(--text)] cursor-pointer"
                          >
                            <span>收起</span>
                            <X className="h-3 w-3" />
                          </button>
                        </div>
                        <div className="max-h-[120px] space-y-0.5 overflow-y-auto">
                          {otherDeviceAlerts.map((alert) => (
                            <button
                              key={alert.alert_id}
                              type="button"
                              onClick={() => {
                                navigateToMonitorDevice(alert.device_id);
                                setOtherAlertsOpen(false);
                              }}
                              className="flex w-full items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-left text-[11.5px] text-[var(--text-secondary)] transition-colors hover:bg-[var(--surface-hover)] cursor-pointer"
                            >
                              <span className="flex min-w-0 items-center gap-1.5 truncate">
                                <span
                                  className={cn(
                                    "h-1.5 w-1.5 shrink-0 rounded-full",
                                    alert.severity === "critical"
                                      ? "bg-[var(--fault)]"
                                      : "bg-[var(--warn)]",
                                  )}
                                />
                                <span className="shrink-0 font-medium text-[var(--text)]">
                                  {getOwn(deviceNameById, alert.device_id) ??
                                    alert.device_id}
                                </span>
                                <span className="shrink-0 text-[var(--text-muted)]">
                                  {formatAlertCategory(alert.category)}
                                </span>
                                <span className="truncate text-[var(--text-muted)]">
                                  · {alert.message}
                                </span>
                              </span>
                              <span className="shrink-0 text-[11px] text-[var(--text-muted)]">
                                切换 →
                              </span>
                            </button>
                          ))}
                        </div>
                      </div>
                    </motion.div>
                  )}
                </AnimatePresence>
              </div>
            </AppleSurface>
          ) : (
            <div className="claude-card flex flex-1 min-h-[320px] items-center justify-center text-[13px] text-[var(--text-muted)]">
              请选择左侧设备查看实时遥测趋势与活跃告警。
            </div>
          )}
        </div>
      </section>

      {/* Portal Secondary More Menu (Zero Layout Shift) */}
      {typeof document !== "undefined" &&
        createPortal(
          <AnimatePresence>
            {moreMenuOpen && moreMenuCoords && selectedDevice && (
              <motion.div
                ref={moreMenuRef}
                id={moreMenuId}
                role="menu"
                aria-label="设备更多操作菜单"
                data-monitor-more-menu="true"
                initial={
                  prefersReduced
                    ? { opacity: 0 }
                    : {
                        opacity: 0,
                        y: moreMenuCoords.side === "bottom" ? -4 : 4,
                        scale: 0.97,
                      }
                }
                animate={{
                  opacity: 1,
                  y: 0,
                  scale: 1,
                  transition: prefersReduced
                    ? { duration: 0.1 }
                    : APPLE_POPOVER_TRANSITION.enter,
                }}
                exit={
                  prefersReduced
                    ? { opacity: 0, transition: { duration: 0.08 } }
                    : {
                        opacity: 0,
                        y: moreMenuCoords.side === "bottom" ? -3 : 3,
                        scale: 0.97,
                        transition: APPLE_POPOVER_TRANSITION.exit,
                      }
                }
                style={{
                  position: "fixed",
                  left: moreMenuCoords.left,
                  top: moreMenuCoords.top,
                  bottom: moreMenuCoords.bottom,
                  width: 236,
                  maxHeight: moreMenuCoords.maxHeight,
                  transformOrigin: "top right",
                }}
                className="liquid-popover fixed z-50 rounded-2xl p-1.5"
              >
                <button
                  type="button"
                  role="menuitem"
                  disabled={otherDeviceAlerts.length === 0}
                  onClick={() => {
                    closeMoreMenu(false);
                    setOtherAlertsOpen((v) => !v);
                  }}
                  className="flex w-full items-center justify-between gap-2 rounded-xl px-2.5 py-2 text-xs text-[var(--text-primary)] transition-colors hover:bg-[var(--surface-hover)] cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed"
                >
                  <span className="inline-flex items-center gap-2">
                    <Bell className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                    <span>
                      {otherAlertsOpen ? "收起全厂其他告警" : "查看全厂其他告警"}
                    </span>
                  </span>
                  <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                    {otherDeviceAlerts.length}
                  </span>
                </button>

                {onJumpToDeviceMetrics && (
                  <button
                    type="button"
                    role="menuitem"
                    data-monitor-more-metrics="true"
                    onClick={() => {
                      closeMoreMenu(false);
                      onJumpToDeviceMetrics(selectedDevice.device_id);
                    }}
                    className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-xs text-[var(--text-primary)] transition-colors hover:bg-[var(--surface-hover)] cursor-pointer"
                  >
                    <SlidersHorizontal className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                    <span>{userRole === "admin" ? "物模型指标配置" : "查看物模型指标"}</span>
                  </button>
                )}

                {onJumpToKnowledge && (
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      closeMoreMenu(false);
                      onJumpToKnowledge(selectedDevice.device_id);
                    }}
                    className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-xs text-[var(--text-primary)] transition-colors hover:bg-[var(--surface-hover)] cursor-pointer"
                  >
                    <BookOpen className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                    <span>查阅本机 SOP 手册</span>
                  </button>
                )}

                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    closeMoreMenu(false);
                    onJumpToAssets();
                  }}
                  className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-xs text-[var(--text-primary)] transition-colors hover:bg-[var(--surface-hover)] cursor-pointer"
                >
                  <Cpu className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                  <span>设备协议与阈值配置</span>
                </button>
              </motion.div>
            )}
          </AnimatePresence>,
          document.body,
        )}
    </div>
  );
}
