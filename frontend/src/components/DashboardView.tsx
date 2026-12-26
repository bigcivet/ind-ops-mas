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
  type MonitorDensity,
} from "../lib/lineDeviceLayout";
import {
  APPLE_EASE,
  APPLE_POPOVER_TRANSITION,
  APPLE_SPRING,
} from "../lib/motion";
import {
  readEnumParam,
  readSafeLineParam,
  syncScopedUrlParams,
} from "../lib/urlState";
import { cn, formatShortTime } from "../lib/utils";
import type {
  AlertItem,
  AlertSeverity,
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
  onJumpToCollaborate: (deviceId: string, presetQuery: string) => void;
  onJumpToMcp: () => void;
  onJumpToAssets: () => void;
  onJumpToKnowledge?: (deviceId?: string) => void;
  onJumpToDeviceMetrics?: (deviceId: string) => void;
}

const LIVE_POLL_INTERVAL_MS = 2500;
const TELEMETRY_WINDOW_LIMIT = 30;
const SPARKLINE_LIMIT = 16;

const STATUS_DOT: Record<DeviceStatus, { label: string; dot: string }> = {
  running: { label: "运行中", dot: "bg-emerald-500/85" },
  idle: { label: "待机", dot: "bg-zinc-400/70" },
  warning: { label: "预警", dot: "bg-amber-400/90" },
  fault: { label: "故障", dot: "bg-rose-500/90 dark:bg-rose-400/90" },
  maintenance: { label: "维护中", dot: "bg-zinc-400/80" },
  offline: { label: "离线", dot: "bg-zinc-500/65" },
};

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
}

const MiniSparkline = memo(function MiniSparkline({ points, threshold, status, theme }: MiniSparklineProps) {
  const width = 46;
  const height = 16;
  const padX = 2;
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
        className="shrink-0 opacity-30"
      >
        <line
          x1={padX}
          y1={height / 2}
          x2={width - padX}
          y2={height / 2}
          stroke="currentColor"
          strokeWidth={1}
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

  // Unified monochrome silver/slate by default; soft warm coral ONLY when genuinely breaching or faulted
  const isOver = latest > threshold || status === "fault";
  const stroke = isOver
    ? theme === "dark"
      ? "#fb7185"
      : "#e11d48"
    : theme === "dark"
      ? "#a1a1aa"
      : "#71717a";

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
        strokeWidth={1.25}
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeOpacity={isOver ? 0.9 : 0.72}
        points={polylinePoints}
      />
      <circle
        cx={lastCoord.x}
        cy={lastCoord.y}
        r={1.5}
        fill={stroke}
        fillOpacity={isOver ? 0.95 : 0.8}
      />
    </svg>
  );
});

export function DashboardView({
  userRole,
  initialLineFilter,
  initialDeviceId,
  initialSelectSeq,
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
  const [density, setDensity] = useState<MonitorDensity>(() =>
    readEnumParam<MonitorDensity>("density", ["standard", "compact"], "standard"),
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
      density: density === "standard" ? null : density,
    });
  }, [density, lineFilter, statusFilter]);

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

  const statusCounts = useMemo(() => {
    let alertCount = 0;
    let onlineCount = 0;
    let offlineCount = 0;
    for (const dev of lineScopedDevices) {
      if (dev.status === "offline") offlineCount += 1;
      else onlineCount += 1;
      if (
        dev.status === "warning" ||
        dev.status === "fault" ||
        activeAlertDeviceIds.has(dev.device_id)
      ) {
        alertCount += 1;
      }
    }
    return {
      all: lineScopedDevices.length,
      alert: alertCount,
      online: onlineCount,
      offline: offlineCount,
    };
  }, [activeAlertDeviceIds, lineScopedDevices]);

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

  // Keep visible page devices synced for bounded sparkline fetches
  useEffect(() => {
    visibleDevicesRef.current = paginatedDevices.items;
    if (density !== "standard" || paginatedDevices.items.length === 0) return;
    const missing = paginatedDevices.items.filter(
      (dev) =>
        dev.device_id !== selectedDeviceIdRef.current &&
        !getOwn(sparklinesByDeviceRef.current, dev.device_id),
    );
    if (missing.length > 0) {
      void fetchSparklinesForDevices(missing, undefined, selectedDeviceIdRef.current);
    }
  }, [density, fetchSparklinesForDevices, paginatedDevices.items]);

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

  return (
    <div className="space-y-5">
      {errorBanner && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-4 py-3 text-xs text-rose-700 dark:text-rose-200">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0" />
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

      {/* Apple Stocks / macOS Sonoma Frameless Master-Detail Layout */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12 items-start">
        {/* LEFT FRAMELESS SIDEBAR (4 Cols): Smart Line Filter + Watchlist Toolbar + Paginated List */}
        <aside className="lg:col-span-4 lg:border-r lg:border-[var(--glass-hairline)] lg:pr-5 space-y-2.5 min-w-0">
          {/* Row 1: Watchlist Summary + View Density + Live Controls */}
          <div className="flex items-center justify-between gap-2">
            <div className="flex min-w-0 items-center gap-1.5 text-xs">
              <span className="font-semibold text-[var(--text-primary)]">设备监控</span>
              <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                {filteredDevices.length === devices.length
                  ? `${devices.length}`
                  : `${filteredDevices.length}/${devices.length}`}
              </span>
            </div>

            <div className="flex shrink-0 items-center gap-1">
              {/* View Density Toggle (Standard Card / Compact List) */}
              <div
                role="group"
                aria-label="设备列表视图密度"
                data-monitor-density-toggle="true"
                data-density={density}
                className="inline-flex items-center rounded-full bg-[var(--glass-pill-bg)] p-0.5"
              >
                <button
                  type="button"
                  aria-pressed={density === "standard"}
                  title="标准卡片视图"
                  data-monitor-density-btn="standard"
                  onClick={() => setDensity("standard")}
                  className={cn(
                    "inline-flex h-6 items-center gap-1 rounded-full px-2 text-[10.5px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                    density === "standard"
                      ? "liquid-pill-active text-[var(--text-primary)]"
                      : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                  )}
                >
                  <LayoutGrid className="h-3 w-3" />
                  <span className="hidden sm:inline">标准</span>
                </button>
                <button
                  type="button"
                  aria-pressed={density === "compact"}
                  title="紧凑列表视图"
                  data-monitor-density-btn="compact"
                  onClick={() => setDensity("compact")}
                  className={cn(
                    "inline-flex h-6 items-center gap-1 rounded-full px-2 text-[10.5px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                    density === "compact"
                      ? "liquid-pill-active text-[var(--text-primary)]"
                      : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                  )}
                >
                  <List className="h-3 w-3" />
                  <span className="hidden sm:inline">紧凑</span>
                </button>
              </div>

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
                className={cn(
                  "inline-flex h-7 items-center gap-1.5 rounded-full px-2 text-[11px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                  liveEnabled
                    ? "text-[var(--text-secondary)] hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)]"
                    : "text-[var(--text-muted)] hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)]",
                )}
              >
                <span className="relative flex h-1.5 w-1.5">
                  {liveEnabled && (
                    <span className="animate-pulse-ring absolute inline-flex h-full w-full rounded-full bg-emerald-400/80" />
                  )}
                  <span
                    className={cn(
                      "relative inline-flex h-1.5 w-1.5 rounded-full transition-colors",
                      liveEnabled ? "bg-emerald-500/90" : "bg-zinc-400/70",
                    )}
                  />
                </span>
                <span>{liveEnabled ? "实时" : "已暂停"}</span>
              </button>

              <button
                type="button"
                aria-label="刷新设备列表"
                onClick={() => void fetchOverview(true)}
                disabled={manualRefreshing}
                className="flex h-7 w-7 items-center justify-center rounded-full text-[var(--text-muted)] hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
              >
                <RefreshCw className={cn("h-3.5 w-3.5", manualRefreshing && "animate-spin")} />
              </button>
            </div>
          </div>

          {/* Row 2: Single-Line Smart Production Line Filter (<=4 segmented pills / >4 searchable combobox) */}
          <div data-monitor-line-bar="true" className="min-w-0">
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

          {/* Row 3: Lightweight Device Search & Status Filter Toolbar */}
          <div data-monitor-filter-toolbar="true" className="space-y-2">
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-[var(--text-muted)]" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => {
                  setSearchQuery(e.target.value);
                  setCurrentPage(1);
                }}
                placeholder="搜索设备名 / ID / 类型 / 产线…"
                aria-label="搜索监控设备"
                data-monitor-device-search="true"
                className="h-8 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] pl-8 pr-7 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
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
                  className="absolute right-2 top-2 flex h-4 w-4 items-center justify-center rounded-full text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
                >
                  <X className="h-3 w-3" />
                </button>
              )}
            </div>

            <div
              role="tablist"
              aria-label="设备状态筛选"
              data-monitor-status-filter="true"
              className="grid grid-cols-4 gap-0.5 rounded-full bg-[var(--glass-pill-bg)] p-0.5"
            >
              {(
                [
                  { id: "all", label: "全部", count: statusCounts.all },
                  { id: "alert", label: "告警", count: statusCounts.alert },
                  { id: "online", label: "在线", count: statusCounts.online },
                  { id: "offline", label: "离线", count: statusCounts.offline },
                ] as const
              ).map((opt) => {
                const active = statusFilter === opt.id;
                return (
                  <button
                    key={opt.id}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    data-monitor-status-tab={opt.id}
                    onClick={() => {
                      setStatusFilter(opt.id);
                      setCurrentPage(1);
                    }}
                    className={cn(
                      "relative inline-flex items-center justify-center gap-1 whitespace-nowrap rounded-full px-1.5 py-1 text-[11px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                      active
                        ? "text-[var(--text-primary)]"
                        : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                    )}
                  >
                    {active && (
                      <motion.span
                        layoutId="monitor-status-filter-pill"
                        transition={APPLE_SPRING}
                        aria-hidden="true"
                        className="liquid-pill-active pointer-events-none absolute inset-0 rounded-full"
                      />
                    )}
                    <span className="relative z-10">{opt.label}</span>
                    {opt.id === "alert" && opt.count > 0 && (
                      <span
                        className={cn(
                          "relative z-10 font-mono text-[10px] tabular-nums",
                          active
                            ? "text-amber-600 dark:text-amber-300"
                            : "text-amber-600/90 dark:text-amber-400/90",
                        )}
                      >
                        {opt.count}
                      </span>
                    )}
                    {opt.id === "offline" && opt.count > 0 && (
                      <span
                        data-monitor-offline-count="true"
                        className="relative z-10 font-mono text-[10px] tabular-nums text-[var(--text-muted)]"
                      >
                        {opt.count}
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
          </div>

          {/* Frameless Device Watchlist */}
          <div>
            {loadingDevices && devices.length === 0 ? (
              <div className="space-y-1.5">
                {[0, 1, 2, 3, 4, 5].map((i) => (
                  <Skeleton key={i} className="h-[58px] rounded-2xl" />
                ))}
              </div>
            ) : filteredDevices.length === 0 ? (
              <div
                data-monitor-empty-list="true"
                className="space-y-2.5 rounded-2xl border border-dashed border-[var(--glass-border)] py-10 text-center text-xs text-[var(--text-muted)]"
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
                    className="inline-flex items-center gap-1 rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-3 py-1 text-[11px] font-medium text-[var(--text-primary)] transition-colors hover:border-[var(--glass-border-strong)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
                  >
                    <X className="h-3 w-3" />
                    <span>清除全部筛选</span>
                  </button>
                )}
              </div>
            ) : (
              <div
                data-monitor-device-list="true"
                data-density={density}
                className={cn(density === "compact" ? "space-y-0.5" : "space-y-1")}
              >
                {paginatedDevices.items.map((dev) => {
                  const isSelected = dev.device_id === selectedDeviceId;
                  const st = getOwn(STATUS_DOT, dev.status) ?? STATUS_DOT.running;
                  const score = dev.latest_health_score;
                  const sparkPoints = getOwn(sparklinesByDevice, dev.device_id) ?? [];
                  const latestPoint =
                    sparkPoints.length > 0
                      ? sparkPoints[sparkPoints.length - 1]
                      : null;
                  const latestTemp =
                    latestPoint && Number.isFinite(latestPoint.temperature)
                      ? latestPoint.temperature
                      : null;
                  const devAlertCount = getOwn(activeAlertCountByDevice, dev.device_id) ?? 0;

                  if (density === "compact") {
                    return (
                      <div
                        key={dev.device_id}
                        role="button"
                        tabIndex={0}
                        data-monitor-device-item={dev.device_id}
                        data-monitor-row-density="compact"
                        data-selected={isSelected ? "true" : undefined}
                        onClick={() => setSelectedDeviceId(dev.device_id)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" || e.key === " ") {
                            e.preventDefault();
                            setSelectedDeviceId(dev.device_id);
                          }
                        }}
                        className={cn(
                          "relative flex items-center justify-between gap-2 rounded-xl px-2.5 py-2 text-left transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                          !isSelected &&
                            "hover:bg-black/[0.028] dark:hover:bg-white/[0.032]",
                        )}
                      >
                        {isSelected && (
                          <motion.div
                            layoutId="monitor-device-active"
                            transition={APPLE_SPRING}
                            aria-hidden="true"
                            className="pointer-events-none absolute inset-0 rounded-xl bg-white/92 dark:bg-white/[0.085] shadow-[0_4px_14px_-6px_rgba(0,0,0,0.12),inset_0_1px_0_rgba(255,255,255,0.9)] dark:shadow-[0_6px_18px_-8px_rgba(0,0,0,0.55),inset_0_1px_0_rgba(255,255,255,0.12)] ring-1 ring-inset ring-black/[0.05] dark:ring-white/[0.09]"
                          />
                        )}

                        <div className="relative z-10 flex min-w-0 flex-1 items-center gap-2">
                          <span
                            title={st.label}
                            className={cn("h-[5px] w-[5px] shrink-0 rounded-full", st.dot)}
                          />
                          <span
                            className={cn(
                              "truncate text-xs tracking-tight",
                              isSelected
                                ? "font-medium text-[var(--text-primary)]"
                                : "text-[var(--text-primary)]/90",
                            )}
                          >
                            {dev.name}
                          </span>
                          <span className="hidden sm:inline shrink-0 font-mono text-[10.5px] text-[var(--text-muted)]">
                            {dev.device_id}
                          </span>
                        </div>

                        <div className="relative z-10 flex shrink-0 items-center gap-2">
                          {devAlertCount > 0 && (
                            <span className="inline-flex items-center rounded-full bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] font-medium tabular-nums text-amber-700 dark:text-amber-300">
                              {devAlertCount}
                            </span>
                          )}
                          <span className="font-mono text-[10.5px] text-[var(--text-muted)]">
                            {dev.line_id}
                          </span>
                          <span
                            className={cn(
                              "min-w-[32px] text-right font-mono text-[11.5px] tabular-nums",
                              isSelected
                                ? "font-medium text-[var(--text-primary)]"
                                : "text-[var(--text-muted)]",
                            )}
                          >
                            {score !== null && Number.isFinite(score)
                              ? score.toFixed(1)
                              : "—"}
                          </span>
                        </div>
                      </div>
                    );
                  }

                  return (
                    <div
                      key={dev.device_id}
                      role="button"
                      tabIndex={0}
                      data-monitor-device-item={dev.device_id}
                      data-monitor-row-density="standard"
                      data-selected={isSelected ? "true" : undefined}
                      onClick={() => setSelectedDeviceId(dev.device_id)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          setSelectedDeviceId(dev.device_id);
                        }
                      }}
                      className={cn(
                        "relative flex items-center justify-between gap-3 rounded-2xl px-3.5 py-3 text-left transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                        !isSelected &&
                          "hover:bg-black/[0.028] dark:hover:bg-white/[0.032]",
                      )}
                    >
                      {isSelected && (
                        <motion.div
                          layoutId="monitor-device-active"
                          transition={APPLE_SPRING}
                          aria-hidden="true"
                          className="pointer-events-none absolute inset-0 rounded-2xl bg-white/92 dark:bg-white/[0.085] shadow-[0_6px_18px_-8px_rgba(0,0,0,0.12),inset_0_1px_0_rgba(255,255,255,0.92)] dark:shadow-[0_8px_22px_-10px_rgba(0,0,0,0.6),inset_0_1px_0_rgba(255,255,255,0.12)] ring-1 ring-inset ring-black/[0.05] dark:ring-white/[0.09]"
                        />
                      )}

                      <div className="relative z-10 flex min-w-0 flex-1 items-center gap-2.5">
                        <span
                          title={st.label}
                          className={cn("h-[5px] w-[5px] shrink-0 rounded-full", st.dot)}
                        />
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-1.5">
                            <span
                              className={cn(
                                "truncate text-[13.5px] leading-snug tracking-tight transition-colors",
                                isSelected
                                  ? "font-medium text-[var(--text-primary)]"
                                  : "font-normal text-[var(--text-primary)]/90",
                              )}
                            >
                              {dev.name}
                            </span>
                            {devAlertCount > 0 && (
                              <span
                                title={`${devAlertCount} 条活跃告警`}
                                className="inline-flex shrink-0 items-center rounded-full bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] font-medium leading-none tabular-nums text-amber-700 dark:text-amber-300"
                              >
                                {devAlertCount}
                              </span>
                            )}
                          </div>
                          <div className="mt-0.5 flex items-center gap-1.5 font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                            <span className="truncate">{dev.device_id}</span>
                            {latestTemp !== null && (
                              <>
                                <span className="opacity-45">·</span>
                                <span className="shrink-0">
                                  {latestTemp.toFixed(1)}°C
                                </span>
                              </>
                            )}
                          </div>
                        </div>
                      </div>

                      <div className="relative z-10 flex shrink-0 items-center gap-3">
                        <MiniSparkline
                          points={sparkPoints}
                          threshold={dev.temp_threshold}
                          status={dev.status}
                          theme={theme}
                        />
                        <div
                          className={cn(
                            "min-w-[34px] text-right font-mono text-xs tabular-nums transition-colors",
                            isSelected
                              ? "font-medium text-[var(--text-primary)]"
                              : "font-normal text-[var(--text-muted)]",
                          )}
                        >
                          {score !== null && Number.isFinite(score) ? (
                            <NumberTicker
                              value={score}
                              decimals={1}
                              resetKey={dev.device_id}
                            />
                          ) : (
                            "—"
                          )}
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            {/* Watchlist Pagination Footer (> 12 devices) */}
            {paginatedDevices.hasPagination && (
              <div
                data-monitor-pagination="true"
                className="mt-3 flex items-center justify-between gap-2 border-t border-[var(--glass-hairline)] pt-2.5 text-[11px] text-[var(--text-muted)]"
              >
                <span className="font-mono tabular-nums">
                  {paginatedDevices.startIndex + 1}–{paginatedDevices.endIndex} /{" "}
                  {paginatedDevices.totalItems} · 第 {paginatedDevices.page}/
                  {paginatedDevices.totalPages} 页
                </span>
                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    aria-label="上一页设备"
                    data-monitor-page-prev="true"
                    disabled={paginatedDevices.page <= 1}
                    onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
                    className="inline-flex h-7 w-7 items-center justify-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-secondary)] transition-colors hover:border-[var(--glass-border-strong)] hover:text-[var(--text-primary)] cursor-pointer disabled:pointer-events-none disabled:opacity-35 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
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
                    className="inline-flex h-7 w-7 items-center justify-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-secondary)] transition-colors hover:border-[var(--glass-border-strong)] hover:text-[var(--text-primary)] cursor-pointer disabled:pointer-events-none disabled:opacity-35 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
                  >
                    <ChevronRight className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            )}
          </div>
        </aside>

        {/* RIGHT IMMERSIVE MAIN CANVAS (8 Cols) */}
        <section className="lg:col-span-8 min-w-0">
          {selectedDevice ? (
            <AppleSurface
              data-monitor-stage-card="true"
              className="liquid-glass-elevated liquid-glass-rim relative overflow-hidden rounded-[24px] p-5 sm:p-6 space-y-5"
            >
              {/* Architectural Editorial Device Header */}
              <div className="relative z-10 flex flex-wrap items-start justify-between gap-4">
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-2 text-[11.5px] text-[var(--text-muted)]">
                    <span
                      className={cn(
                        "h-[5px] w-[5px] rounded-full",
                        selectedStatus.dot,
                      )}
                    />
                    <span>{selectedStatus.label}</span>
                    <span className="opacity-45">·</span>
                    <span className="font-mono">{selectedDevice.line_id}</span>
                    <span className="opacity-45">·</span>
                    <span className="font-mono">{selectedDevice.device_id}</span>
                    <span className="opacity-45">·</span>
                    <span className="font-mono uppercase">
                      {selectedDevice.protocol === "http_pull"
                        ? "HTTP PULL"
                        : selectedDevice.protocol === "http"
                          ? "HTTP PUSH"
                          : "MQTT"}
                    </span>
                    {!selectedDevice.simulator_enabled && (
                      <>
                        <span className="opacity-45">·</span>
                        <span>外部接入</span>
                      </>
                    )}
                  </div>
                  <h2 className="m-0 text-[22px] sm:text-[25px] font-semibold leading-tight tracking-[-0.02em] text-[var(--text-primary)]">
                    {selectedDevice.name}
                  </h2>
                </div>

                <div className="flex flex-col items-end gap-1.5">
                  <div className="flex items-center gap-2">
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

                    {/* Secondary Overflow Menu Trigger (Houses Other Alerts, SOP Manual & Protocol Settings) */}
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
                        "relative flex h-8 w-8 items-center justify-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-secondary)] transition-colors hover:border-[var(--glass-border-strong)] hover:text-[var(--text-primary)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                        moreMenuOpen &&
                          "border-[var(--glass-border-strong)] text-[var(--text-primary)]",
                      )}
                    >
                      <MoreHorizontal className="h-4 w-4" />
                      {otherDeviceAlerts.length > 0 && !otherAlertsOpen && (
                        <span
                          aria-hidden="true"
                          className="absolute right-1.5 top-1.5 h-1.5 w-1.5 rounded-full bg-rose-500/85 dark:bg-rose-400"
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
                      <span>只读巡检视角 · 需运维或管理员发起诊断</span>
                    </span>
                  )}
                </div>
              </div>

              {/* Hero Reading + Segmented Metric Switch + Pure AreaChart */}
              <div className="relative z-10">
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

              {/* Quiet Apple Notification-Style Active Alerts (Chinese Categories, Zero Snake_Case) */}
              <div className="relative z-10 border-t border-[var(--glass-hairline)] pt-4 space-y-3">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-medium text-[var(--text-secondary)]">
                    活跃告警
                    <span className="ml-1.5 font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                      {selectedDeviceAlerts.length}
                    </span>
                  </span>
                </div>

                {selectedDeviceAlerts.length === 0 ? (
                  <p className="m-0 text-xs text-[var(--text-muted)]">
                    {selectedDevice.name} 当前无未闭环告警，各项传感指标运行平稳。
                  </p>
                ) : (
                  <div className="divide-y divide-[var(--glass-hairline)]">
                    {selectedDeviceAlerts.map((alert) => {
                      const categoryLabel = formatAlertCategory(alert.category, metricLabelMap);
                      return (
                        <div
                          key={alert.alert_id}
                          data-monitor-alert-row={alert.alert_id}
                          className="group flex flex-wrap items-center justify-between gap-3 py-3 first:pt-1 last:pb-0 text-xs"
                        >
                          <div className="flex min-w-0 flex-1 items-start gap-3">
                            <span
                              className={cn(
                                "mt-[6px] h-[5px] w-[5px] shrink-0 rounded-full",
                                alert.severity === "critical"
                                  ? "bg-rose-500/90 dark:bg-rose-400"
                                  : alert.severity === "warning"
                                    ? "bg-amber-500/90 dark:bg-amber-400"
                                    : "bg-zinc-400",
                              )}
                            />
                            <div className="min-w-0 flex-1 space-y-0.5">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="font-medium text-[var(--text-primary)]">
                                  {categoryLabel}
                                </span>
                                <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                                  {formatShortTime(alert.created_at)}
                                </span>
                              </div>
                              <p className="m-0 leading-relaxed text-[var(--text-secondary)]">
                                {alert.message}
                              </p>
                            </div>
                          </div>

                          <button
                            type="button"
                            disabled={!canDiagnose}
                            data-alert-diagnose-btn={alert.alert_id}
                            title={!canDiagnose ? "只读巡检视角无发起协同诊断权限" : undefined}
                            onClick={() => {
                              if (!canDiagnose) return;
                              onJumpToCollaborate(
                                alert.device_id,
                                `${alert.device_id} 触发${categoryLabel}告警（${alert.message}），请多智能体协同诊断根因、检索 SOP 并起草维修工单`,
                              );
                            }}
                            className="inline-flex shrink-0 items-center gap-1 rounded-full px-2.5 py-1 text-xs font-medium text-[var(--text-muted)] transition-[background-color,color,opacity] duration-150 hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)] sm:opacity-65 sm:group-hover:opacity-100 focus-visible:opacity-100 cursor-pointer disabled:pointer-events-none disabled:opacity-35"
                          >
                            <span>排查</span>
                            <ArrowRight className="h-3 w-3" />
                          </button>
                        </div>
                      );
                    })}
                  </div>
                )}

                {/* Secondary Drawer: Other Factory Device Alerts (Triggered From ··· Menu) */}
                <AnimatePresence initial={false}>
                  {otherAlertsOpen && otherDeviceAlerts.length > 0 && (
                    <motion.div
                      data-other-alerts-drawer="true"
                      initial={prefersReduced ? false : { opacity: 0, height: 0 }}
                      animate={{ opacity: 1, height: "auto" }}
                      exit={prefersReduced ? { opacity: 0 } : { opacity: 0, height: 0 }}
                      transition={{ duration: 0.2, ease: APPLE_EASE }}
                      className="overflow-hidden"
                    >
                      <div className="mt-4 border-t border-[var(--glass-hairline)] pt-4 space-y-2">
                        <div className="flex items-center justify-between text-[11.5px]">
                          <span className="font-medium text-[var(--text-secondary)]">
                            全厂其他设备告警 ({otherDeviceAlerts.length})
                          </span>
                          <button
                            type="button"
                            onClick={() => setOtherAlertsOpen(false)}
                            className="inline-flex items-center gap-1 text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
                          >
                            <span>收起</span>
                            <X className="h-3 w-3" />
                          </button>
                        </div>
                        <div className="space-y-0.5">
                          {otherDeviceAlerts.map((alert) => (
                            <button
                              key={alert.alert_id}
                              type="button"
                              onClick={() => {
                                navigateToMonitorDevice(alert.device_id);
                                setOtherAlertsOpen(false);
                              }}
                              className="flex w-full items-center justify-between gap-3 rounded-xl px-2.5 py-2 text-left text-xs text-[var(--text-secondary)] transition-colors hover:bg-[var(--surface-hover)] cursor-pointer"
                            >
                              <span className="flex min-w-0 items-center gap-2 truncate">
                                <span
                                  className={cn(
                                    "h-[5px] w-[5px] shrink-0 rounded-full",
                                    alert.severity === "critical"
                                      ? "bg-rose-500/90 dark:bg-rose-400"
                                      : "bg-amber-500/90 dark:bg-amber-400",
                                  )}
                                />
                                <span className="shrink-0 font-medium text-[var(--text-primary)]">
                                  {getOwn(deviceNameById, alert.device_id) ?? alert.device_id}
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
            <div className="liquid-glass flex h-[420px] items-center justify-center rounded-[26px] text-xs text-[var(--text-muted)]">
              请选择左侧设备查看实时遥测趋势。
            </div>
          )}
        </section>
      </div>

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
