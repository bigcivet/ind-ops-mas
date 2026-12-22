import { useCallback, useEffect, useState } from "react";
import { ApiClientError, apiClient } from "../api/client";
import type { McpServerName, McpServerStatusItem } from "../types/api";

interface McpServersViewProps {
  onStatusChanged: () => void;
}

export function McpServersView({ onStatusChanged }: McpServersViewProps) {
  const [servers, setServers] = useState<McpServerStatusItem[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [togglingName, setTogglingName] = useState<McpServerName | null>(null);
  const [notice, setNotice] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

  const loadServers = useCallback(async () => {
    setLoading(true);
    try {
      const res = await apiClient.listMcpServers();
      setServers(res.servers);
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "加载 MCP 服务状态失败",
      });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadServers();
  }, [loadServers]);

  const handleToggle = async (server: McpServerStatusItem) => {
    const nextEnabled = !server.enabled;
    setTogglingName(server.server_name);
    setNotice(null);
    try {
      const res = await apiClient.toggleMcpServer(server.server_name, nextEnabled);
      setNotice({
        kind: "ok",
        text: `MCP 服务 ${res.server_name} 已热插拔切换为「${res.enabled ? "已启用" : "已停用"}」，系统健康探针与权限网关已即时同步。`,
      });
      await loadServers();
      onStatusChanged();
    } catch (err) {
      if (err instanceof ApiClientError) {
        setNotice({ kind: "error", text: `[${err.errorCode}] ${err.message}` });
      } else {
        setNotice({ kind: "error", text: "切换 MCP 服务状态失败" });
      }
    } finally {
      setTogglingName(null);
    }
  };

  return (
    <div className="view-stack">
      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">MCP 工具服务热插拔管理（Model Context Protocol）</h2>
            <p className="panel-subtitle">
              实时控制 3 个标准 MCP Server 的启用/停用状态。停用服务后，依赖它的 REST 接口将返回 503 MCP_SERVER_DISABLED，多智能体调用链也将记录工具拦截审计。
            </p>
          </div>
          <button type="button" className="btn btn-sm" onClick={() => void loadServers()}>
            刷新状态
          </button>
        </div>

        {notice && (
          <div
            className={`alert-banner ${
              notice.kind === "ok" ? "alert-banner-ok" : "alert-banner-error"
            }`}
          >
            {notice.text}
          </div>
        )}

        {loading && servers.length === 0 ? (
          <div className="empty-box">正在加载 MCP 服务列表...</div>
        ) : (
          <div className="mcp-grid">
            {servers.map((srv) => {
              const isBusy = togglingName === srv.server_name;
              return (
                <div
                  key={srv.server_name}
                  className={`mcp-card ${srv.enabled ? "mcp-enabled" : "mcp-disabled"}`}
                >
                  <div className="mcp-card-head">
                    <div>
                      <div className="mcp-name mono">{srv.server_name}</div>
                      <span
                        className={`badge ${
                          srv.access_level === "read_only" ? "badge-info" : "badge-warn"
                        }`}
                      >
                        {srv.access_level === "read_only"
                          ? "只读隔离 (read_only)"
                          : "受控读写+人工审批 (read_write_guarded)"}
                      </span>
                    </div>

                    <button
                      type="button"
                      role="switch"
                      aria-checked={srv.enabled}
                      disabled={isBusy}
                      className={`toggle-switch ${srv.enabled ? "toggle-on" : "toggle-off"}`}
                      onClick={() => void handleToggle(srv)}
                    >
                      <span className="toggle-knob" />
                      <span className="toggle-label">
                        {isBusy ? "切换中" : srv.enabled ? "运行中" : "已停用"}
                      </span>
                    </button>
                  </div>

                  <p className="mcp-desc">{srv.description}</p>

                  <div className="mcp-tools-section">
                    <div className="muted-xs" style={{ marginBottom: 6 }}>
                      暴露工具清单 ({srv.tools.length})：
                    </div>
                    <div className="tool-chip-list">
                      {srv.tools.map((tool) => (
                        <span key={tool} className="mono-tag">
                          {tool}
                        </span>
                      ))}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
