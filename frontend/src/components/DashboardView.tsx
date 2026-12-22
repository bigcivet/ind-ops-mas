import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiClientError, apiClient } from "../api/client";
import type { AlertItem, DeviceItem, DeviceStatus, TelemetryPoint } from "../types/api";
import { TelemetryChart } from "./TelemetryChart";

interface DashboardViewProps {
  pendingApprovalCount: number;
  onJumpToCollaborate: (deviceId: string, presetQuery: string) => void;
  onJumpToMcp: () => void;
}

const STATUS_LABELS: Record<DeviceStatus, string> = {
  running: "运行中",
  idle: "待机",
  warning: "预警",
  fault: "故障",
  maintenance: "维护中",
  offline: "离线",
};

export function DashboardView({
  pendingApprovalCount,
  onJumpToCollaborate,
  onJumpToMcp,
}: DashboardViewProps) {
  const [devices, setDevices] = useState<DeviceItem[]>([]);
  const [alerts, setAlerts] = useState<AlertItem[]>([]);
  const [lineFilter, setLineFilter] = useState<string>("all");
  const [selectedDeviceId, setSelectedDeviceId] = useState<string | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetryPoint[]>([]);
  const [loadingDevices, setLoadingDevices] = useState<boolean>(true);
  const [loadingTelemetry, setLoadingTelemetry] = useState<boolean>(false);
  const [errorBanner, setErrorBanner] = useState<{ code: string; message: string } | null>(null);

  const fetchOverview = useCallback(async () => {
    setLoadingDevices(true);
    setErrorBanner(null);
    try {
      const [devRes, alertRes] = await Promise.all([
        apiClient.listDevices(),
        apiClient.listAlerts(),
      ]);
      setDevices(devRes.devices);
      setAlerts(alertRes.alerts);
      setSelectedDeviceId((prev) => {
        if (prev && devRes.devices.some((d) => d.device_id === prev)) return prev;
        const prioritized =
          devRes.devices.find((d) => d.status === "fault" || d.status === "warning") ??
          devRes.devices[0];
        return prioritized ? prioritized.device_id : null;
      });
    } catch (err) {
      if (err instanceof ApiClientError) {
        setErrorBanner({ code: err.errorCode, message: err.message });
      } else {
        setErrorBanner({
          code: "NETWORK_ERROR",
          message: err instanceof Error ? err.message : "加载监控数据失败",
        });
      }
    } finally {
      setLoadingDevices(false);
    }
  }, []);

  useEffect(() => {
    void fetchOverview();
  }, [fetchOverview]);

  useEffect(() => {
    if (!selectedDeviceId) {
      setTelemetry([]);
      return;
    }
    let cancelled = false;
    setLoadingTelemetry(true);
    apiClient
      .getDeviceTelemetry(selectedDeviceId, { limit: 30 })
      .then((res) => {
        if (!cancelled) setTelemetry(res.records);
      })
      .catch((err) => {
        if (!cancelled) {
          setTelemetry([]);
          if (err instanceof ApiClientError) {
            setErrorBanner({ code: err.errorCode, message: err.message });
          } else {
            setErrorBanner({
              code: "NETWORK_ERROR",
              message: err instanceof Error ? err.message : "加载设备遥测数据失败",
            });
          }
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingTelemetry(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedDeviceId]);

  const lines = useMemo(() => {
    const unique = Array.from(new Set(devices.map((d) => d.line_id))).sort();
    return unique;
  }, [devices]);

  const filteredDevices = useMemo(() => {
    if (lineFilter === "all") return devices;
    return devices.filter((d) => d.line_id === lineFilter);
  }, [devices, lineFilter]);

  const selectedDevice = useMemo(
    () => devices.find((d) => d.device_id === selectedDeviceId) ?? null,
    [devices, selectedDeviceId],
  );

  const activeAlerts = useMemo(
    () => alerts.filter((a) => a.status !== "resolved"),
    [alerts],
  );

  const warningOrFaultCount = useMemo(
    () => devices.filter((d) => d.status === "warning" || d.status === "fault").length,
    [devices],
  );

  return (
    <div className="view-stack">
      {errorBanner && (
        <div className="alert-banner alert-banner-error">
          <div>
            <strong>[{errorBanner.code}]</strong> {errorBanner.message}
          </div>
          <div className="banner-actions">
            {errorBanner.code === "MCP_SERVER_DISABLED" && (
              <button type="button" className="btn btn-sm btn-primary" onClick={onJumpToMcp}>
                前往 MCP 状态页重新启用
              </button>
            )}
            <button type="button" className="btn btn-sm" onClick={() => void fetchOverview()}>
              重试刷新
            </button>
          </div>
        </div>
      )}

      {/* KPI summary cards */}
      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">接入工业设备总数</div>
          <div className="kpi-value mono">{devices.length}</div>
          <div className="kpi-meta">覆盖产线：{lines.join(" / ") || "—"}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">预警 / 故障设备</div>
          <div className={`kpi-value mono ${warningOrFaultCount > 0 ? "text-danger" : "text-ok"}`}>
            {warningOrFaultCount}
          </div>
          <div className="kpi-meta">需重点关注温升与振动越限</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">活跃未关闭告警</div>
          <div className={`kpi-value mono ${activeAlerts.length > 0 ? "text-warn" : "text-ok"}`}>
            {activeAlerts.length}
          </div>
          <div className="kpi-meta">支持一键发起多智能体根因协同</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">待人工审批请求</div>
          <div className={`kpi-value mono ${pendingApprovalCount > 0 ? "text-accent" : ""}`}>
            {pendingApprovalCount}
          </div>
          <div className="kpi-meta">Human-in-the-Loop 受控写隔离</div>
        </div>
      </div>

      {/* Device Registry Grid */}
      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">产线设备台账概览</h2>
            <p className="panel-subtitle">点击任意设备卡片查看实时温度/振动/电流/转速遥测趋势</p>
          </div>
          <div className="toolbar-row">
            <div className="filter-group">
              <button
                type="button"
                className={`pill-btn ${lineFilter === "all" ? "pill-btn-active" : ""}`}
                onClick={() => setLineFilter("all")}
              >
                全部产线 ({devices.length})
              </button>
              {lines.map((line) => (
                <button
                  key={line}
                  type="button"
                  className={`pill-btn ${lineFilter === line ? "pill-btn-active" : ""}`}
                  onClick={() => setLineFilter(line)}
                >
                  {line}
                </button>
              ))}
            </div>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => void fetchOverview()}
              disabled={loadingDevices}
            >
              刷新台账
            </button>
          </div>
        </div>

        {loadingDevices && devices.length === 0 ? (
          <div className="empty-box">正在获取设备台账...</div>
        ) : filteredDevices.length === 0 ? (
          <div className="empty-box">当前筛选条件下无设备记录。</div>
        ) : (
          <div className="device-grid">
            {filteredDevices.map((dev) => {
              const score = dev.latest_health_score;
              const scoreClass =
                score === null
                  ? "bar-neutral"
                  : score >= 80
                    ? "bar-good"
                    : score >= 60
                      ? "bar-warn"
                      : "bar-bad";
              const isSelected = dev.device_id === selectedDeviceId;

              return (
                <div
                  key={dev.device_id}
                  role="button"
                  tabIndex={0}
                  className={`device-card ${isSelected ? "device-card-selected" : ""}`}
                  onClick={() => setSelectedDeviceId(dev.device_id)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      setSelectedDeviceId(dev.device_id);
                    }
                  }}
                >
                  <div className="device-card-top">
                    <div>
                      <div className="device-name">{dev.name}</div>
                      <div className="device-meta mono">
                        {dev.device_id} · {dev.line_id}
                      </div>
                    </div>
                    <span className={`badge badge-status-${dev.status}`}>
                      {STATUS_LABELS[dev.status]}
                    </span>
                  </div>

                  <div className="health-row">
                    <span className="health-label">健康度评分</span>
                    <span className="health-val mono">
                      {score !== null ? `${score.toFixed(1)} / 100` : "暂无采样"}
                    </span>
                  </div>
                  <div className="health-bar-track">
                    <div
                      className={`health-bar-fill ${scoreClass}`}
                      style={{ width: `${score !== null ? Math.min(100, Math.max(4, score)) : 0}%` }}
                    />
                  </div>

                  <div className="device-thresholds mono">
                    <span>T≤{dev.temp_threshold}°C</span>
                    <span>V≤{dev.vibration_threshold}mm/s</span>
                    <span>I≤{dev.current_threshold}A</span>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Telemetry Trend Chart + Active Alerts side-by-side / stacked */}
      <div className="dashboard-bottom-grid">
        <div>
          {selectedDevice ? (
            <TelemetryChart
              device={selectedDevice}
              records={telemetry}
              loading={loadingTelemetry}
            />
          ) : (
            <div className="panel">
              <div className="empty-box">请选择一台设备查看遥测趋势图。</div>
            </div>
          )}
        </div>

        <div className="panel">
          <div className="panel-header">
            <div>
              <h3 className="panel-title">活跃设备告警列表</h3>
              <p className="panel-subtitle">共 {activeAlerts.length} 条未关闭告警</p>
            </div>
          </div>

          {activeAlerts.length === 0 ? (
            <div className="empty-box">当前产线无活跃告警，设备运行平稳。</div>
          ) : (
            <div className="alert-list">
              {activeAlerts.map((alert) => (
                <div key={alert.alert_id} className={`alert-item alert-sev-${alert.severity}`}>
                  <div className="alert-item-head">
                    <div className="alert-item-badges">
                      <span className={`badge badge-sev-${alert.severity}`}>
                        {alert.severity.toUpperCase()}
                      </span>
                      <span className="mono-tag">{alert.device_id}</span>
                      <span className="muted-sm">{alert.category}</span>
                    </div>
                    <span className="muted-xs mono">
                      {new Date(alert.created_at).toLocaleTimeString("zh-CN", {
                        hour12: false,
                      })}
                    </span>
                  </div>
                  <p className="alert-message">{alert.message}</p>
                  <div className="alert-actions">
                    <button
                      type="button"
                      className="btn btn-sm btn-primary"
                      onClick={() =>
                        onJumpToCollaborate(
                          alert.device_id,
                          `${alert.device_id} 触发 ${alert.category} 告警（${alert.message}），请多智能体协同诊断根因、检索 SOP 并起草维修工单`,
                        )
                      }
                    >
                      一键跳转协同诊断 →
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
