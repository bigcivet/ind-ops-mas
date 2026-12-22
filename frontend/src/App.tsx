import { useCallback, useEffect, useState } from "react";
import { apiClient } from "./api/client";
import { ApprovalsView } from "./components/ApprovalsView";
import { CollaborationView } from "./components/CollaborationView";
import { DashboardView } from "./components/DashboardView";
import { McpServersView } from "./components/McpServersView";
import type { HealthResponse } from "./types/api";

type TabId = "dashboard" | "collaborate" | "approvals" | "mcp";

export function App() {
  const [activeTab, setActiveTab] = useState<TabId>("dashboard");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [pendingApprovals, setPendingApprovals] = useState<number>(0);
  const [collabDraft, setCollabDraft] = useState<{
    deviceId: string | null;
    query: string;
  }>({ deviceId: "cnc-01", query: "" });

  const refreshGlobalStatus = useCallback(async () => {
    try {
      const [h, apprs] = await Promise.all([
        apiClient.getHealth(),
        apiClient.listApprovals("pending"),
      ]);
      setHealth(h);
      setPendingApprovals(apprs.total);
    } catch {
      // Keep last known health snapshot
    }
  }, []);

  useEffect(() => {
    void refreshGlobalStatus();
  }, [refreshGlobalStatus]);

  const handleJumpToCollaborate = (deviceId: string, presetQuery: string) => {
    setCollabDraft({ deviceId, query: presetQuery });
    setActiveTab("collaborate");
  };

  const enabledMcpCount = health
    ? Object.values(health.mcp_servers_enabled).filter(Boolean).length
    : 0;
  const totalMcpCount = health ? Object.keys(health.mcp_servers_enabled).length : 3;

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-inner">
          <div className="brand">
            <div className="brand-mark">MAS</div>
            <div>
              <h1 className="brand-title">用于工业设备运维的多智能体协同系统</h1>
              <div className="brand-sub">
                Industrial Equipment O&amp;M Multi-Agent Collaboration Console · v
                {health?.version ?? "0.1.0"}
              </div>
            </div>
          </div>

          <div className="status-strip">
            <span
              className={`status-pill ${
                health === null
                  ? "status-pill-neutral"
                  : health.status === "ok"
                    ? "status-pill-ok"
                    : "status-pill-danger"
              }`}
            >
              <span className="status-dot" />
              {health === null
                ? "后端 连接中..."
                : health.status === "ok"
                  ? "后端 SQLite 正常"
                  : health.db_ok
                    ? "系统降级不可用"
                    : "数据库异常"}
            </span>
            <span className="status-pill status-pill-neutral">
              {health === null ? "MCP 检测中" : `MCP ${enabledMcpCount}/${totalMcpCount} 在线`}
            </span>
            <span
              className={`status-pill ${
                health !== null && health.status === "degraded"
                  ? "status-pill-warn"
                  : "status-pill-neutral"
              }`}
            >
              {health === null
                ? "运行模式 检测中"
                : health.status === "degraded"
                  ? "推理服务降级（不可用）"
                  : health.offline_fallback
                    ? "离线规则兜底模式"
                    : "在线 LLM 模式"}
            </span>
          </div>
        </div>

        <nav className="nav-tabs" aria-label="主导航">
          <button
            type="button"
            className={`nav-tab ${activeTab === "dashboard" ? "nav-tab-active" : ""}`}
            onClick={() => setActiveTab("dashboard")}
          >
            实时监控大屏
          </button>
          <button
            type="button"
            className={`nav-tab ${activeTab === "collaborate" ? "nav-tab-active" : ""}`}
            onClick={() => setActiveTab("collaborate")}
          >
            多智能体协同诊断
          </button>
          <button
            type="button"
            className={`nav-tab ${activeTab === "approvals" ? "nav-tab-active" : ""}`}
            onClick={() => setActiveTab("approvals")}
          >
            人工审批工作台
            {pendingApprovals > 0 && <span className="tab-counter">{pendingApprovals}</span>}
          </button>
          <button
            type="button"
            className={`nav-tab ${activeTab === "mcp" ? "nav-tab-active" : ""}`}
            onClick={() => setActiveTab("mcp")}
          >
            MCP 热插拔状态
          </button>
        </nav>
      </header>

      <main className="main-container">
        {activeTab === "dashboard" && (
          <DashboardView
            pendingApprovalCount={pendingApprovals}
            onJumpToCollaborate={handleJumpToCollaborate}
            onJumpToMcp={() => setActiveTab("mcp")}
          />
        )}
        {activeTab === "collaborate" && (
          <CollaborationView
            initialDeviceId={collabDraft.deviceId}
            initialQuery={collabDraft.query}
            onApprovalsChanged={() => void refreshGlobalStatus()}
            onJumpToApprovals={() => setActiveTab("approvals")}
          />
        )}
        {activeTab === "approvals" && (
          <ApprovalsView onApprovalsChanged={() => void refreshGlobalStatus()} />
        )}
        {activeTab === "mcp" && (
          <McpServersView onStatusChanged={() => void refreshGlobalStatus()} />
        )}
      </main>
    </div>
  );
}

export default App;
