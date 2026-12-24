import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import {
  AlertTriangle,
  ArrowRight,
  ChevronDown,
  Lock,
  RefreshCw,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient, isAbortError } from "../api/client";
import { useTheme } from "../context/ThemeContext";
import { APPLE_EASE, APPLE_SPRING, appleStaggerDelay } from "../lib/motion";
import { cn, formatShortTime } from "../lib/utils";
import type {
  AlertItem,
  AlertSeverity,
  DeviceItem,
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

interface DashboardViewProps {
  userRole: UserRole;
  initialLineFilter?: string | null;
  initialDeviceId?: string | null;
  initialSelectSeq?: number;
  onJumpToCollaborate: (deviceId: string, presetQuery: string) => void;
  onJumpToMcp: () => void;
  onJumpToAssets: () => void;
}

const LIVE_POLL_INTERVAL_MS = 2500;
const TELEMETRY_WINDOW_LIMIT = 30;
const SPARKLINE_LIMIT = 16;

const STATUS_DOT: Record<DeviceStatus, { label: string; dot: string }> = {
  running: { label: "运行中", dot: "bg-emerald-500/90" },
  idle: { label: "待机", dot: "bg-zinc-400/75" },
  warning: { label: "预警", dot: "bg-amber-400/90" },
  fault: { label: "故障", dot: "bg-rose-400/95" },
  maintenance: { label: "维护中", dot: "bg-sky-400/90" },
  offline: { label: "离线", dot: "bg-zinc-500/75" },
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

function sortTelemetryAsc(records: TelemetryPoint[]): TelemetryPoint[] {
  return [...records].sort((a, b) => {
    const diff = new Date(a.ts).getTime() - new Date(b.ts).getTime();
    if (diff !== 0) return diff;
    return (a.id ?? 0) - (b.id ?? 0);
  });
}

function getHeaderAmbientGlow(status: DeviceStatus, theme: "dark" | "light"): string {
  if (status === "fault") {
    return theme === "dark"
      ? "radial-gradient(64% 110% at 18% 0%, rgba(244,63,94,0.14) 0%, rgba(244,63,94,0.03) 52%, transparent 100%)"
      : "radial-gradient(64% 110% at 18% 0%, rgba(225,29,72,0.065) 0%, rgba(225,29,72,0.015) 52%, transparent 100%)";
  }
  if (status === "warning") {
    return theme === "dark"
      ? "radial-gradient(64% 110% at 18% 0%, rgba(245,158,11,0.125) 0%, rgba(245,158,11,0.025) 52%, transparent 100%)"
      : "radial-gradient(64% 110% at 18% 0%, rgba(217,119,6,0.06) 0%, rgba(217,119,6,0.014) 52%, transparent 100%)";
  }
  if (status === "idle" || status === "offline") {
    return theme === "dark"
      ? "radial-gradient(64% 110% at 18% 0%, rgba(161,161,170,0.08) 0%, rgba(161,161,170,0.015) 52%, transparent 100%)"
      : "radial-gradient(64% 110% at 18% 0%, rgba(113,113,122,0.045) 0%, rgba(113,113,122,0.01) 52%, transparent 100%)";
  }
  return theme === "dark"
    ? "radial-gradient(64% 110% at 18% 0%, rgba(56,189,248,0.115) 0%, rgba(56,189,248,0.025) 52%, transparent 100%)"
    : "radial-gradient(64% 110% at 18% 0%, rgba(2,132,199,0.055) 0%, rgba(2,132,199,0.012) 52%, transparent 100%)";
}

function getHeaderRimHighlight(status: DeviceStatus, theme: "dark" | "light"): string {
  if (status === "fault") {
    return theme === "dark"
      ? "linear-gradient(90deg, transparent 0%, rgba(248,113,113,0.42) 28%, rgba(248,113,113,0.08) 72%, transparent 100%)"
      : "linear-gradient(90deg, transparent 0%, rgba(225,29,72,0.24) 28%, rgba(225,29,72,0.04) 72%, transparent 100%)";
  }
  if (status === "warning") {
    return theme === "dark"
      ? "linear-gradient(90deg, transparent 0%, rgba(251,191,36,0.38) 28%, rgba(251,191,36,0.07) 72%, transparent 100%)"
      : "linear-gradient(90deg, transparent 0%, rgba(217,119,6,0.22) 28%, rgba(217,119,6,0.04) 72%, transparent 100%)";
  }
  if (status === "idle" || status === "offline") {
    return theme === "dark"
      ? "linear-gradient(90deg, transparent 0%, rgba(255,255,255,0.16) 28%, rgba(255,255,255,0.04) 72%, transparent 100%)"
      : "linear-gradient(90deg, transparent 0%, rgba(0,0,0,0.08) 28%, rgba(0,0,0,0.02) 72%, transparent 100%)";
  }
  return theme === "dark"
    ? "linear-gradient(90deg, transparent 0%, rgba(56,189,248,0.36) 28%, rgba(56,189,248,0.06) 72%, transparent 100%)"
    : "linear-gradient(90deg, transparent 0%, rgba(2,132,199,0.2) 28%, rgba(2,132,199,0.03) 72%, transparent 100%)";
}

interface MiniSparklineProps {
  points: TelemetryPoint[];
  threshold: number;
  status: DeviceStatus;
  theme: "dark" | "light";
}

function MiniSparkline({ points, threshold, status, theme }: MiniSparklineProps) {
  const width = 48;
  const height = 18;
  const padX = 2;
  const padY = 3;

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
          strokeWidth={1.1}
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

  const isOver = latest > threshold || status === "fault";
  const isWarn = !isOver && status === "warning";
  const isIdle = !isOver && !isWarn && (status === "idle" || status === "offline");

  const stroke = isOver
    ? theme === "dark"
      ? "#f87171"
      : "#e11d48"
    : isWarn
      ? theme === "dark"
        ? "#fbbf24"
        : "#d97706"
      : isIdle
        ? theme === "dark"
          ? "#71717a"
          : "#a1a1aa"
        : theme === "dark"
          ? "#38bdf8"
          : "#0284c7";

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
        strokeWidth={1.35}
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeOpacity={0.85}
        points={polylinePoints}
      />
      <circle cx={lastCoord.x} cy={lastCoord.y} r={1.65} fill={stroke} />
    </svg>
  );
}

export function DashboardView({
  userRole,
  initialLineFilter,
  initialDeviceId,
  initialSelectSeq,
  onJumpToCollaborate,
  onJumpToMcp,
  onJumpToAssets,
}: DashboardViewProps) {
  const prefersReduced = useReducedMotion();
  const canDiagnose = userRole === "admin" || userRole === "operator";
  const { theme } = useTheme();
  const [productionLines, setProductionLines] = useState<ProductionLineItem[]>([]);
  const [devices, setDevices] = useState<DeviceItem[]>([]);
  const [alerts, setAlerts] = useState<AlertItem[]>([]);
  const [lineFilter, setLineFilter] = useState<string>(initialLineFilter || "all");
  const [selectedDeviceId, setSelectedDeviceId] = useState<string | null>(
    initialDeviceId ?? null,
  );
  const [telemetry, setTelemetry] = useState<TelemetryPoint[]>([]);
  const [sparklinesByDevice, setSparklinesByDevice] = useState<
    Record<string, TelemetryPoint[]>
  >({});
  const [otherAlertsOpen, setOtherAlertsOpen] = useState<boolean>(false);
  const [loadingDevices, setLoadingDevices] = useState<boolean>(true);
  const [loadingTelemetry, setLoadingTelemetry] = useState<boolean>(false);
  const [manualRefreshing, setManualRefreshing] = useState<boolean>(false);
  const [liveEnabled, setLiveEnabled] = useState<boolean>(true);
  const [errorBanner, setErrorBanner] = useState<{ code: string; message: string } | null>(
    null,
  );

  const selectedDeviceIdRef = useRef<string | null>(null);
  const overviewAbortRef = useRef<AbortController | null>(null);
  const sparklinesAbortRef = useRef<AbortController | null>(null);
  const silentInFlightRef = useRef<boolean>(false);
  const silentAbortRef = useRef<AbortController | null>(null);
  const silentTickRef = useRef<number>(0);

  useEffect(() => {
    selectedDeviceIdRef.current = selectedDeviceId;
  }, [selectedDeviceId]);

  useEffect(() => {
    if (initialLineFilter) {
      setLineFilter(initialLineFilter);
    }
    if (initialDeviceId) {
      setSelectedDeviceId(initialDeviceId);
    }
  }, [initialDeviceId, initialLineFilter, initialSelectSeq]);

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

        const patch: Record<string, TelemetryPoint[]> = {};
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
          setSparklinesByDevice((prev) => ({ ...prev, ...patch }));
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
        const [linesRes, devRes, alertRes, telRes] = await Promise.all([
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
        ]);
        if (signal.aborted) return;

        if (linesRes) setProductionLines(linesRes.lines);
        setDevices(devRes.devices);
        setAlerts(alertRes.alerts);
        if (telRes && targetDeviceId && targetDeviceId === selectedDeviceIdRef.current) {
          setTelemetry(telRes.records);
          setSparklinesByDevice((prev) => ({
            ...prev,
            [targetDeviceId]: sortTelemetryAsc(telRes.records).slice(-SPARKLINE_LIMIT),
          }));
        }
        setSelectedDeviceId((prev) => {
          if (prev && devRes.devices.some((d) => d.device_id === prev)) return prev;
          const prioritized =
            devRes.devices.find((d) => d.status === "fault" || d.status === "warning") ??
            devRes.devices[0];
          return prioritized ? prioritized.device_id : null;
        });

        // Populate sparklines for all devices without blocking the primary stage render
        void fetchSparklinesForDevices(
          devRes.devices,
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
      return;
    }
    const controller = new AbortController();
    setLoadingTelemetry(true);
    apiClient
      .getDeviceTelemetry(selectedDeviceId, {
        limit: TELEMETRY_WINDOW_LIMIT,
        signal: controller.signal,
      })
      .then((res) => {
        if (!controller.signal.aborted) {
          setTelemetry(res.records);
          setSparklinesByDevice((prev) => ({
            ...prev,
            [selectedDeviceId]: sortTelemetryAsc(res.records).slice(-SPARKLINE_LIMIT),
          }));
        }
      })
      .catch((err) => {
        if (controller.signal.aborted || isAbortError(err)) return;
        setTelemetry([]);
        const code = err instanceof ApiClientError ? err.errorCode : "NETWORK_ERROR";
        const message = err instanceof Error ? err.message : "加载设备遥测数据失败";
        setErrorBanner({ code, message });
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingTelemetry(false);
      });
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
        const [linesRes, devRes, alertRes, telRes] = await Promise.all([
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
        ]);

        if (disposed || controller.signal.aborted) return;

        if (linesRes) setProductionLines(linesRes.lines);
        setDevices(devRes.devices);
        setAlerts(alertRes.alerts);
        if (telRes && targetDeviceId && targetDeviceId === selectedDeviceIdRef.current) {
          setTelemetry(telRes.records);
          setSparklinesByDevice((prev) => ({
            ...prev,
            [targetDeviceId]: sortTelemetryAsc(telRes.records).slice(-SPARKLINE_LIMIT),
          }));
        }
        setSelectedDeviceId((prev) => {
          if (prev && devRes.devices.some((d) => d.device_id === prev)) return prev;
          const prioritized =
            devRes.devices.find((d) => d.status === "fault" || d.status === "warning") ??
            devRes.devices[0];
          return prioritized ? prioritized.device_id : null;
        });

        if (shouldSyncAllSparklines) {
          await fetchSparklinesForDevices(
            devRes.devices,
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

  const lineOptions = useMemo(() => {
    const map = new Map<string, string>();
    for (const line of productionLines) {
      map.set(line.line_id, line.name);
    }
    for (const dev of devices) {
      if (!map.has(dev.line_id)) {
        map.set(dev.line_id, dev.line_id);
      }
    }
    return Array.from(map.entries())
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([lineId, name]) => ({ lineId, name }));
  }, [devices, productionLines]);

  const filteredDevices = useMemo(() => {
    if (lineFilter === "all") return devices;
    return devices.filter((d) => d.line_id === lineFilter);
  }, [devices, lineFilter]);

  useEffect(() => {
    if (filteredDevices.length === 0) return;
    if (!selectedDeviceId || !filteredDevices.some((d) => d.device_id === selectedDeviceId)) {
      setSelectedDeviceId(filteredDevices[0].device_id);
    }
  }, [filteredDevices, selectedDeviceId]);

  const selectedDevice = useMemo(
    () => devices.find((d) => d.device_id === selectedDeviceId) ?? null,
    [devices, selectedDeviceId],
  );

  const activeAlerts = useMemo(() => {
    return alerts
      .filter((a) => a.status !== "resolved")
      .sort((a, b) => {
        const diff = SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity];
        if (diff !== 0) return diff;
        return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
      });
  }, [alerts]);

  const selectedDeviceAlerts = useMemo(
    () => activeAlerts.filter((a) => a.device_id === selectedDeviceId),
    [activeAlerts, selectedDeviceId],
  );

  const otherDeviceAlerts = useMemo(
    () => activeAlerts.filter((a) => a.device_id !== selectedDeviceId),
    [activeAlerts, selectedDeviceId],
  );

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

      {/* Linear / Apple Settings Master-Detail Layout */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12 items-start">
        {/* LEFT MASTER SIDEBAR (4 Cols): Sparklines + Live Primary Reading + Smooth Health Score */}
        <aside className="lg:col-span-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2 px-1">
            <div className="inline-flex flex-wrap items-center gap-0.5 rounded-2xl bg-[var(--glass-pill-bg)] p-0.5">
              <button
                type="button"
                data-monitor-line-tab="all"
                onClick={() => setLineFilter("all")}
                className={cn(
                  "relative rounded-full px-2.5 py-1 text-[11px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                  lineFilter === "all"
                    ? "text-[var(--text-primary)]"
                    : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                )}
              >
                {lineFilter === "all" && (
                  <motion.span
                    layoutId="monitor-line-filter-pill"
                    transition={APPLE_SPRING}
                    aria-hidden="true"
                    className="liquid-pill-active pointer-events-none absolute inset-0 rounded-full"
                  />
                )}
                <span className="relative z-10">全部</span>
              </button>
              {lineOptions.map((line) => {
                const active = lineFilter === line.lineId;
                return (
                  <button
                    key={line.lineId}
                    type="button"
                    title={line.name}
                    data-monitor-line-tab={line.lineId}
                    onClick={() => setLineFilter(line.lineId)}
                    className={cn(
                      "relative rounded-full px-2.5 py-1 font-mono text-[11px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                      active
                        ? "text-[var(--text-primary)]"
                        : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                    )}
                  >
                    {active && (
                      <motion.span
                        layoutId="monitor-line-filter-pill"
                        transition={APPLE_SPRING}
                        aria-hidden="true"
                        className="liquid-pill-active pointer-events-none absolute inset-0 rounded-full"
                      />
                    )}
                    <span className="relative z-10">{line.lineId}</span>
                  </button>
                );
              })}
            </div>

            <div className="flex shrink-0 items-center gap-1">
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
                  "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-[11px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                  liveEnabled
                    ? "border-[var(--glass-hairline)] bg-[var(--glass-pill-bg)] text-[var(--text-primary)] hover:border-[var(--glass-border-strong)]"
                    : "border-transparent bg-transparent text-[var(--text-muted)] hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)]",
                )}
              >
                <span className="relative flex h-1.5 w-1.5">
                  {liveEnabled && (
                    <span className="animate-pulse-ring absolute inline-flex h-full w-full rounded-full bg-emerald-400" />
                  )}
                  <span
                    className={cn(
                      "relative inline-flex h-1.5 w-1.5 rounded-full transition-colors",
                      liveEnabled ? "bg-emerald-500" : "bg-zinc-400/75",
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

          <div className="rounded-2xl border border-[var(--glass-hairline)] bg-white/75 dark:bg-white/[0.02] p-1.5 backdrop-blur-md">
            {loadingDevices && devices.length === 0 ? (
              <div className="space-y-1.5 p-1.5">
                {[0, 1, 2, 3, 4, 5].map((i) => (
                  <Skeleton key={i} className="h-[58px] rounded-xl" />
                ))}
              </div>
            ) : filteredDevices.length === 0 ? (
              <div className="py-10 text-center text-xs text-[var(--text-muted)]">
                当前筛选下无设备。
              </div>
            ) : (
              <div className="space-y-0.5">
                {filteredDevices.map((dev, idx) => {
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
                  const tempOver =
                    latestTemp !== null && latestTemp > dev.temp_threshold;

                  return (
                    <motion.div
                      key={dev.device_id}
                      role="button"
                      tabIndex={0}
                      initial={prefersReduced ? false : { opacity: 0, y: 6 }}
                      animate={{ opacity: 1, y: 0 }}
                      transition={{
                        duration: 0.24,
                        delay: appleStaggerDelay(idx, 0.028),
                        ease: APPLE_EASE,
                      }}
                      data-monitor-device-item={dev.device_id}
                      data-selected={isSelected ? "true" : undefined}
                      onClick={() => setSelectedDeviceId(dev.device_id)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          setSelectedDeviceId(dev.device_id);
                        }
                      }}
                      className={cn(
                        "relative flex items-center justify-between gap-2.5 rounded-xl px-3 py-2.5 text-left transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                        !isSelected &&
                          "hover:bg-black/[0.025] dark:hover:bg-white/[0.03]",
                      )}
                    >
                      {isSelected && (
                        <motion.div
                          layoutId="monitor-device-active"
                          transition={APPLE_SPRING}
                          aria-hidden="true"
                          className="pointer-events-none absolute inset-0 rounded-xl bg-black/[0.052] dark:bg-white/[0.075] ring-1 ring-inset ring-black/[0.045] dark:ring-white/[0.08]"
                        />
                      )}
                      <div className="relative z-10 flex min-w-0 flex-1 items-center gap-2.5">
                        <span
                          title={st.label}
                          className={cn("h-1.5 w-1.5 shrink-0 rounded-full", st.dot)}
                        />
                        <div className="min-w-0 flex-1">
                          <div
                            className={cn(
                              "truncate text-[13px] transition-colors",
                              isSelected
                                ? "font-medium text-[var(--text-primary)]"
                                : "font-normal text-[var(--text-primary)]/90",
                            )}
                          >
                            {dev.name}
                          </div>
                          <div className="mt-0.5 flex items-center gap-1.5 font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
                            <span className="truncate">{dev.device_id}</span>
                            <span
                              className={cn(
                                "shrink-0 rounded px-1 py-[1px] text-[9px] font-medium uppercase leading-none",
                                dev.protocol === "http"
                                  ? "bg-violet-500/12 text-violet-600 dark:text-violet-300"
                                  : "bg-sky-500/12 text-sky-600 dark:text-sky-300",
                              )}
                            >
                              {dev.protocol}
                            </span>
                            {latestTemp !== null && (
                              <>
                                <span className="opacity-50">·</span>
                                <span
                                  className={cn(
                                    "shrink-0",
                                    tempOver
                                      ? "font-medium text-rose-600 dark:text-rose-400"
                                      : "text-[var(--text-secondary)]",
                                  )}
                                >
                                  {latestTemp.toFixed(1)}°C
                                </span>
                              </>
                            )}
                          </div>
                        </div>
                      </div>

                      <div className="relative z-10 flex shrink-0 items-center gap-2.5">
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
                              ? "font-medium text-zinc-900 dark:text-zinc-50"
                              : "font-normal text-zinc-600 dark:text-zinc-400",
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
                    </motion.div>
                  );
                })}
              </div>
            )}
          </div>
        </aside>

        {/* RIGHT IMMERSIVE SINGLE-DEVICE STAGE (8 Cols) */}
        <section className="lg:col-span-8">
          {selectedDevice ? (
            <AppleSurface
              data-monitor-stage-card="true"
              className="liquid-glass-elevated relative overflow-hidden rounded-2xl p-5 sm:p-7 space-y-6"
            >
              {/* Restrained Semantic Top Ambient Wash + Whisper-Thin Top Edge Sheen */}
              <div
                aria-hidden="true"
                data-device-ambient-glow={selectedDevice.status}
                className="pointer-events-none absolute inset-x-0 top-0 h-44 transition-opacity duration-500"
                style={{
                  background: getHeaderAmbientGlow(selectedDevice.status, theme),
                }}
              />
              <div
                aria-hidden="true"
                className="pointer-events-none absolute inset-x-6 top-0 h-px"
                style={{
                  background: getHeaderRimHighlight(selectedDevice.status, theme),
                }}
              />

              {/* Device Editorial Header + High-Contrast Diagnose CTA */}
              <div className="relative z-10 flex flex-wrap items-start justify-between gap-4">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2 font-mono text-[11px] text-[var(--text-muted)]">
                    <span
                      className={cn(
                        "h-1.5 w-1.5 rounded-full",
                        (getOwn(STATUS_DOT, selectedDevice.status) ?? STATUS_DOT.running).dot,
                      )}
                    />
                    <span>
                      {(getOwn(STATUS_DOT, selectedDevice.status) ?? STATUS_DOT.running).label}
                    </span>
                    <span>·</span>
                    <span>{selectedDevice.device_id}</span>
                    <span>·</span>
                    <span>{selectedDevice.line_id}</span>
                    <span
                      className={cn(
                        "inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-medium uppercase leading-none",
                        selectedDevice.protocol === "http"
                          ? "border-violet-500/25 bg-violet-500/10 text-violet-700 dark:text-violet-300"
                          : "border-sky-500/25 bg-sky-500/10 text-sky-700 dark:text-sky-300",
                      )}
                    >
                      {selectedDevice.protocol}
                    </span>
                    {!selectedDevice.simulator_enabled && (
                      <span className="inline-flex items-center rounded-full border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 font-sans text-[10px] font-medium leading-none text-emerald-700 dark:text-emerald-300">
                        外部接入
                      </span>
                    )}
                  </div>
                  <h2 className="mt-1 text-xl sm:text-2xl font-semibold tracking-tight text-[var(--text-primary)]">
                    {selectedDevice.name}
                  </h2>
                </div>

                <div className="flex flex-col items-end gap-1.5">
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
                  {!canDiagnose && (
                    <span
                      data-monitor-viewer-hint="true"
                      className="inline-flex items-center gap-1 whitespace-nowrap rounded-full border border-[var(--glass-hairline)] bg-[var(--glass-pill-bg)] px-2.5 py-0.5 text-[10.5px] font-medium text-[var(--text-muted)]"
                    >
                      <Lock className="h-2.5 w-2.5 shrink-0" />
                      <span>只读巡检视角 · 需运维/管理员发起诊断</span>
                    </span>
                  )}
                </div>
              </div>

              {/* Magazine-Grade KPI Strip + Clean Recharts Curve */}
              <div className="relative z-10">
                <TelemetryChart
                  device={selectedDevice}
                  records={telemetry}
                  loading={loadingTelemetry}
                  liveEnabled={liveEnabled}
                  onJumpToAssets={onJumpToAssets}
                />
              </div>

              {/* Flattened Current Device Alerts (No Box-in-Box Nesting) */}
              <div className="relative z-10 border-t border-[var(--glass-hairline)] pt-5 space-y-3">
                <div className="flex items-center justify-between text-xs">
                  <span className="font-medium text-[var(--text-secondary)]">
                    当前设备告警 ({selectedDeviceAlerts.length})
                  </span>
                  {otherDeviceAlerts.length > 0 && (
                    <button
                      type="button"
                      onClick={() => setOtherAlertsOpen((v) => !v)}
                      className="inline-flex items-center gap-1 text-[11px] text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
                    >
                      <span>其他设备 ({otherDeviceAlerts.length})</span>
                      <ChevronDown
                        className={cn(
                          "h-3 w-3 transition-transform",
                          otherAlertsOpen && "rotate-180",
                        )}
                      />
                    </button>
                  )}
                </div>

                {selectedDeviceAlerts.length === 0 ? (
                  <p className="m-0 text-xs text-[var(--text-muted)]">
                    {selectedDevice.name} 当前无未闭环告警，各项指标处于监控区间。
                  </p>
                ) : (
                  <div className="divide-y divide-[var(--glass-hairline)]">
                    {selectedDeviceAlerts.map((alert) => (
                      <div
                        key={alert.alert_id}
                        className="flex flex-wrap items-center justify-between gap-3 py-2.5 first:pt-1 last:pb-0 text-xs"
                      >
                        <div className="flex min-w-0 flex-1 items-start gap-2.5">
                          <span
                            className={cn(
                              "mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full",
                              alert.severity === "critical"
                                ? "bg-rose-400"
                                : alert.severity === "warning"
                                  ? "bg-amber-400"
                                  : "bg-sky-400",
                            )}
                          />
                          <div className="min-w-0 flex-1">
                            <p className="m-0 leading-relaxed text-[var(--text-primary)]">
                              {alert.message}
                            </p>
                            <div className="mt-0.5 font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                              {alert.category} · {formatShortTime(alert.created_at)}
                            </div>
                          </div>
                        </div>

                        <RippleButton
                          variant="ghost"
                          size="xs"
                          disabled={!canDiagnose}
                          data-alert-diagnose-btn={alert.alert_id}
                          title={!canDiagnose ? "只读巡检视角无发起协同诊断权限" : undefined}
                          className="shrink-0 text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                          onClick={() => {
                            if (!canDiagnose) return;
                            onJumpToCollaborate(
                              alert.device_id,
                              `${alert.device_id} 触发 ${alert.category} 告警（${alert.message}），请多智能体协同诊断根因、检索 SOP 并起草维修工单`,
                            );
                          }}
                        >
                          <span>排查</span>
                          <ArrowRight className="h-3 w-3" />
                        </RippleButton>
                      </div>
                    ))}
                  </div>
                )}

                <AnimatePresence initial={false}>
                  {otherAlertsOpen && otherDeviceAlerts.length > 0 && (
                    <motion.div
                      initial={prefersReduced ? false : { opacity: 0, height: 0 }}
                      animate={{ opacity: 1, height: "auto" }}
                      exit={prefersReduced ? { opacity: 0 } : { opacity: 0, height: 0 }}
                      transition={{ duration: 0.2, ease: APPLE_EASE }}
                      className="overflow-hidden"
                    >
                      <div className="space-y-1 pt-3 border-t border-[var(--glass-hairline)]">
                        {otherDeviceAlerts.map((alert) => (
                          <button
                            key={alert.alert_id}
                            type="button"
                            onClick={() => setSelectedDeviceId(alert.device_id)}
                            className="flex w-full items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-left text-xs text-[var(--text-secondary)] hover:bg-[var(--surface-hover)] cursor-pointer"
                          >
                            <span className="truncate">
                              <strong className="font-mono font-medium text-[var(--text-primary)]">
                                {alert.device_id}
                              </strong>{" "}
                              · {alert.message}
                            </span>
                            <span className="shrink-0 text-[11px] text-[var(--text-muted)]">
                              查看 →
                            </span>
                          </button>
                        ))}
                      </div>
                    </motion.div>
                  )}
                </AnimatePresence>
              </div>
            </AppleSurface>
          ) : (
            <div className="liquid-glass flex h-[420px] items-center justify-center rounded-2xl text-xs text-[var(--text-muted)]">
              请选择左侧设备查看实时遥测趋势。
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
