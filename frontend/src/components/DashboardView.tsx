import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  ChevronDown,
  RefreshCw,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient, isAbortError } from "../api/client";
import { cn, formatShortTime } from "../lib/utils";
import type {
  AlertItem,
  AlertSeverity,
  DeviceItem,
  DeviceStatus,
  TelemetryPoint,
} from "../types/api";
import { TelemetryChart } from "./TelemetryChart";
import { RippleButton } from "./fx/RippleButton";
import { Skeleton } from "./ui/skeleton";

interface DashboardViewProps {
  onJumpToCollaborate: (deviceId: string, presetQuery: string) => void;
  onJumpToMcp: () => void;
}

const LIVE_POLL_INTERVAL_MS = 2500;
const TELEMETRY_WINDOW_LIMIT = 30;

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

export function DashboardView({
  onJumpToCollaborate,
  onJumpToMcp,
}: DashboardViewProps) {
  const [devices, setDevices] = useState<DeviceItem[]>([]);
  const [alerts, setAlerts] = useState<AlertItem[]>([]);
  const [lineFilter, setLineFilter] = useState<string>("all");
  const [selectedDeviceId, setSelectedDeviceId] = useState<string | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetryPoint[]>([]);
  const [otherAlertsOpen, setOtherAlertsOpen] = useState<boolean>(false);
  const [loadingDevices, setLoadingDevices] = useState<boolean>(true);
  const [loadingTelemetry, setLoadingTelemetry] = useState<boolean>(false);
  const [manualRefreshing, setManualRefreshing] = useState<boolean>(false);
  const [liveEnabled, setLiveEnabled] = useState<boolean>(true);
  const [errorBanner, setErrorBanner] = useState<{ code: string; message: string } | null>(
    null,
  );

  const selectedDeviceIdRef = useRef<string | null>(null);
  const silentInFlightRef = useRef<boolean>(false);
  const silentAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    selectedDeviceIdRef.current = selectedDeviceId;
  }, [selectedDeviceId]);

  const fetchOverview = useCallback(async (manual = false, signal?: AbortSignal) => {
    if (manual) {
      setManualRefreshing(true);
    } else {
      setLoadingDevices(true);
    }
    setErrorBanner(null);
    try {
      const targetDeviceId = selectedDeviceIdRef.current;
      const [devRes, alertRes, telRes] = await Promise.all([
        apiClient.listDevices({ signal }),
        apiClient.listAlerts({ signal }),
        manual && targetDeviceId
          ? apiClient.getDeviceTelemetry(targetDeviceId, {
              limit: TELEMETRY_WINDOW_LIMIT,
              signal,
            })
          : Promise.resolve(null),
      ]);
      if (signal?.aborted) return;

      setDevices(devRes.devices);
      setAlerts(alertRes.alerts);
      if (telRes && targetDeviceId === selectedDeviceIdRef.current) {
        setTelemetry(telRes.records);
      }
      setSelectedDeviceId((prev) => {
        if (prev && devRes.devices.some((d) => d.device_id === prev)) return prev;
        const prioritized =
          devRes.devices.find((d) => d.status === "fault" || d.status === "warning") ??
          devRes.devices[0];
        return prioritized ? prioritized.device_id : null;
      });
      if (manual) {
        toast.success(`已同步 ${devRes.devices.length} 台设备台账与实时遥测`);
      }
    } catch (err) {
      if (isAbortError(err)) return;
      const code = err instanceof ApiClientError ? err.errorCode : "NETWORK_ERROR";
      const message = err instanceof Error ? err.message : "加载监控数据失败";
      setErrorBanner({ code, message });
      if (manual) toast.error(`[${code}] ${message}`);
    } finally {
      if (!signal?.aborted) {
        if (manual) {
          setManualRefreshing(false);
        } else {
          setLoadingDevices(false);
        }
      }
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void fetchOverview(false, controller.signal);
    return () => {
      controller.abort();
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

  // Silent background polling (2.5s cadence, concurrency-guarded, pauses when tab hidden)
  useEffect(() => {
    if (!liveEnabled) {
      silentAbortRef.current?.abort();
      silentAbortRef.current = null;
      silentInFlightRef.current = false;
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
      const controller = new AbortController();
      silentAbortRef.current = controller;
      const targetDeviceId = selectedDeviceIdRef.current;

      try {
        const [devRes, alertRes, telRes] = await Promise.all([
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

        setDevices(devRes.devices);
        setAlerts(alertRes.alerts);
        if (telRes && targetDeviceId === selectedDeviceIdRef.current) {
          setTelemetry(telRes.records);
        }
        setSelectedDeviceId((prev) => {
          if (prev && devRes.devices.some((d) => d.device_id === prev)) return prev;
          const prioritized =
            devRes.devices.find((d) => d.status === "fault" || d.status === "warning") ??
            devRes.devices[0];
          return prioritized ? prioritized.device_id : null;
        });
        setErrorBanner(null);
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
    };
  }, [liveEnabled]);

  const lines = useMemo(
    () => Array.from(new Set(devices.map((d) => d.line_id))).sort(),
    [devices],
  );

  const filteredDevices = useMemo(() => {
    if (lineFilter === "all") return devices;
    return devices.filter((d) => d.line_id === lineFilter);
  }, [devices, lineFilter]);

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
            <RippleButton variant="glass" size="xs" onClick={() => void fetchOverview(true)}>
              重试
            </RippleButton>
          </div>
        </div>
      )}

      {/* Linear / Apple Settings Master-Detail Layout */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12 items-start">
        {/* LEFT MASTER SIDEBAR (4 Cols): Soft Surface, Neutral Tabular Scores, Crisp 6px Dot */}
        <aside className="lg:col-span-4 space-y-3">
          <div className="flex items-center justify-between gap-2 px-1">
            <div className="inline-flex items-center gap-0.5 rounded-full bg-[var(--glass-pill-bg)] p-0.5">
              {(["all", ...lines] as const).map((line) => {
                const active = lineFilter === line;
                return (
                  <button
                    key={line}
                    type="button"
                    onClick={() => setLineFilter(line)}
                    className={cn(
                      "rounded-full px-2.5 py-1 text-[11px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                      line !== "all" && "font-mono",
                      active
                        ? "liquid-pill-active text-[var(--text-primary)]"
                        : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                    )}
                  >
                    {line === "all" ? "全部" : line}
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
                  <Skeleton key={i} className="h-[54px] rounded-xl" />
                ))}
              </div>
            ) : filteredDevices.length === 0 ? (
              <div className="py-10 text-center text-xs text-[var(--text-muted)]">
                当前筛选下无设备。
              </div>
            ) : (
              <div className="space-y-0.5">
                {filteredDevices.map((dev) => {
                  const isSelected = dev.device_id === selectedDeviceId;
                  const st = STATUS_DOT[dev.status];
                  const score = dev.latest_health_score;
                  return (
                    <div
                      key={dev.device_id}
                      role="button"
                      tabIndex={0}
                      onClick={() => setSelectedDeviceId(dev.device_id)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          setSelectedDeviceId(dev.device_id);
                        }
                      }}
                      className={cn(
                        "flex items-center justify-between gap-3 rounded-xl px-3.5 py-3 text-left transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                        isSelected
                          ? "bg-black/[0.045] dark:bg-white/[0.06]"
                          : "hover:bg-black/[0.025] dark:hover:bg-white/[0.03]",
                      )}
                    >
                      <div className="flex min-w-0 items-center gap-2.5">
                        <span
                          title={st.label}
                          className={cn("h-1.5 w-1.5 shrink-0 rounded-full", st.dot)}
                        />
                        <div className="min-w-0">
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
                          <div className="mt-0.5 font-mono text-[10.5px] text-[var(--text-muted)]">
                            {dev.device_id}
                          </div>
                        </div>
                      </div>

                      <div
                        className={cn(
                          "shrink-0 font-mono text-xs tabular-nums transition-colors",
                          isSelected
                            ? "font-medium text-zinc-900 dark:text-zinc-50"
                            : "font-normal text-zinc-600 dark:text-zinc-400",
                        )}
                      >
                        {score !== null && Number.isFinite(score)
                          ? score.toFixed(1)
                          : "—"}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </aside>

        {/* RIGHT IMMERSIVE SINGLE-DEVICE STAGE (8 Cols) */}
        <section className="lg:col-span-8">
          {selectedDevice ? (
            <div className="liquid-glass-elevated rounded-2xl p-5 sm:p-7 space-y-6">
              {/* Device Editorial Header + High-Contrast Diagnose CTA */}
              <div className="flex flex-wrap items-start justify-between gap-4">
                <div className="min-w-0">
                  <div className="flex items-center gap-2 font-mono text-[11px] text-[var(--text-muted)]">
                    <span
                      className={cn(
                        "h-1.5 w-1.5 rounded-full",
                        STATUS_DOT[selectedDevice.status].dot,
                      )}
                    />
                    <span>{STATUS_DOT[selectedDevice.status].label}</span>
                    <span>·</span>
                    <span>{selectedDevice.device_id}</span>
                    <span>·</span>
                    <span>{selectedDevice.line_id}</span>
                  </div>
                  <h2 className="mt-1 text-xl sm:text-2xl font-semibold tracking-tight text-[var(--text-primary)]">
                    {selectedDevice.name}
                  </h2>
                </div>

                <RippleButton
                  variant="apple"
                  size="sm"
                  onClick={() =>
                    onJumpToCollaborate(
                      selectedDevice.device_id,
                      `${selectedDevice.device_id}（${selectedDevice.name}）实时状态与遥测异常排查，请检索 SOP 规程并给出处置或工单建议`,
                    )
                  }
                >
                  <span>诊断此设备</span>
                  <ArrowRight className="h-3.5 w-3.5" />
                </RippleButton>
              </div>

              {/* Magazine-Grade KPI Strip + Clean Recharts Curve */}
              <TelemetryChart
                device={selectedDevice}
                records={telemetry}
                loading={loadingTelemetry}
              />

              {/* Flattened Current Device Alerts (No Box-in-Box Nesting) */}
              <div className="border-t border-[var(--glass-hairline)] pt-5 space-y-3">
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
                          className="shrink-0 text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                          onClick={() =>
                            onJumpToCollaborate(
                              alert.device_id,
                              `${alert.device_id} 触发 ${alert.category} 告警（${alert.message}），请多智能体协同诊断根因、检索 SOP 并起草维修工单`,
                            )
                          }
                        >
                          <span>排查</span>
                          <ArrowRight className="h-3 w-3" />
                        </RippleButton>
                      </div>
                    ))}
                  </div>
                )}

                {otherAlertsOpen && otherDeviceAlerts.length > 0 && (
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
                )}
              </div>
            </div>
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
