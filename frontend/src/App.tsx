import { useCallback, useEffect, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import {
  Activity,
  Blocks,
  Cpu,
  Database,
  GitBranch,
  Moon,
  ShieldCheck,
  Sparkles,
  Sun,
  AlertTriangle,
  WifiOff,
} from "lucide-react";
import { Toaster } from "sonner";
import { apiClient } from "./api/client";
import { ApprovalsView } from "./components/ApprovalsView";
import { CollaborationView } from "./components/CollaborationView";
import { DashboardView } from "./components/DashboardView";
import { McpServersView } from "./components/McpServersView";
import { Button } from "./components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "./components/ui/tooltip";
import { useTheme } from "./context/ThemeContext";
import { cn } from "./lib/utils";
import type { HealthResponse } from "./types/api";

type TabId = "dashboard" | "collaborate" | "approvals" | "mcp";

const NAV_ITEMS: Array<{
  id: TabId;
  label: string;
  shortLabel: string;
  icon: typeof Activity;
}> = [
  { id: "dashboard", label: "实时监控大屏", shortLabel: "监控大屏", icon: Activity },
  { id: "collaborate", label: "多智能体协同诊断", shortLabel: "协同诊断", icon: GitBranch },
  { id: "approvals", label: "人工审批工作台", shortLabel: "人工审批", icon: ShieldCheck },
  { id: "mcp", label: "MCP 热插拔状态", shortLabel: "MCP 状态", icon: Blocks },
];

const VIEW_EASE = [0.22, 1, 0.36, 1] as const;

export function App() {
  const { theme, toggleTheme } = useTheme();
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

  const dbStatusState: "loading" | "ok" | "degraded" | "error" =
    health === null
      ? "loading"
      : health.status === "ok"
        ? "ok"
        : health.db_ok
          ? "degraded"
          : "error";

  const llmRuntimeState: "loading" | "online" | "offline_fallback" | "degraded" =
    health === null
      ? "loading"
      : health.status === "degraded"
        ? "degraded"
        : health.offline_fallback
          ? "offline_fallback"
          : "online";

  return (
    <div className="min-h-screen flex flex-col">
      <Toaster
        theme={theme}
        richColors
        position="top-right"
        offset={{ top: 72, right: 20 }}
        closeButton
        toastOptions={{
          classNames: {
            toast:
              "font-sans text-xs border border-[var(--border-default)] shadow-xl",
          },
        }}
      />

      <header className="sticky top-0 z-40 border-b border-[var(--border-subtle)] bg-[var(--surface-header)] backdrop-blur-md">
        {/* Top Row: Brand + Global Status Pills + Theme Switcher */}
        <div className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <div className="flex items-center gap-3 min-w-0">
            <div className="relative flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-blue-600 to-indigo-700 text-white shadow-md shadow-blue-950/30 ring-1 ring-white/15">
              <Cpu className="h-5 w-5" strokeWidth={2} />
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <h1 className="truncate text-[15px] sm:text-base font-semibold tracking-tight text-[var(--text-primary)]">
                  用于工业设备运维的多智能体协同系统
                </h1>
                <span className="hidden md:inline-flex items-center rounded border border-[var(--border-subtle)] bg-[var(--surface-subtle)] px-1.5 py-0.5 font-mono text-[10px] font-medium tabular-nums text-[var(--text-secondary)]">
                  v{health?.version ?? "0.1.0"}
                </span>
              </div>
              <p className="truncate text-[11px] text-[var(--text-muted)]">
                Industrial Equipment O&amp;M Multi-Agent Collaboration Console
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {/* SQLite Health Pill */}
            <Tooltip>
              <TooltipTrigger asChild>
                <div
                  className={cn(
                    "inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium tabular-nums transition-colors",
                    dbStatusState === "ok" &&
                      "border-[var(--semantic-ok-border)] bg-[var(--semantic-ok-soft)] text-emerald-700 dark:text-emerald-300",
                    dbStatusState === "loading" &&
                      "border-[var(--border-subtle)] bg-[var(--surface-subtle)] text-[var(--text-secondary)]",
                    (dbStatusState === "degraded" || dbStatusState === "error") &&
                      "border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] text-red-700 dark:text-red-300",
                  )}
                >
                  <span className="relative flex h-2 w-2">
                    {dbStatusState === "ok" && (
                      <span className="animate-pulse-ring absolute inline-flex h-full w-full rounded-full bg-emerald-400" />
                    )}
                    <span
                      className={cn(
                        "relative inline-flex h-2 w-2 rounded-full",
                        dbStatusState === "ok" && "bg-emerald-500",
                        dbStatusState === "loading" && "bg-slate-400",
                        (dbStatusState === "degraded" || dbStatusState === "error") &&
                          "bg-red-500",
                      )}
                    />
                  </span>
                  <Database className="h-3.5 w-3.5 opacity-80" />
                  <span>
                    {dbStatusState === "loading"
                      ? "SQLite 连接中"
                      : dbStatusState === "ok"
                        ? "SQLite 正常"
                        : dbStatusState === "degraded"
                          ? "系统降级"
                          : "数据库异常"}
                  </span>
                </div>
              </TooltipTrigger>
              <TooltipContent>
                后端实时探针 `/api/health`：SQLite 状态与服务可用性监控
              </TooltipContent>
            </Tooltip>

            {/* MCP Online Count Pill */}
            <Tooltip>
              <TooltipTrigger asChild>
                <button
                  type="button"
                  onClick={() => setActiveTab("mcp")}
                  className={cn(
                    "inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium tabular-nums transition-colors cursor-pointer",
                    health !== null && enabledMcpCount === totalMcpCount
                      ? "border-[var(--border-default)] bg-[var(--surface-subtle)] text-[var(--text-primary)] hover:border-[var(--border-strong)]"
                      : health !== null && enabledMcpCount < totalMcpCount
                        ? "border-[var(--semantic-warn-border)] bg-[var(--semantic-warn-soft)] text-amber-700 dark:text-amber-300"
                        : "border-[var(--border-subtle)] bg-[var(--surface-subtle)] text-[var(--text-secondary)]",
                  )}
                >
                  <Blocks className="h-3.5 w-3.5 opacity-80" />
                  <span>
                    {health === null
                      ? "MCP 检测中"
                      : `MCP ${enabledMcpCount}/${totalMcpCount} 在线`}
                  </span>
                </button>
              </TooltipTrigger>
              <TooltipContent>
                点击前往 MCP 工具服务热插拔状态页管理 3 个标准 MCP Server
              </TooltipContent>
            </Tooltip>

            {/* LLM Runtime 3-State Pill */}
            <Tooltip>
              <TooltipTrigger asChild>
                <div
                  className={cn(
                    "inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium transition-colors",
                    llmRuntimeState === "online" &&
                      "border-[var(--accent-blue-border)] bg-[var(--accent-blue-soft)] text-blue-700 dark:text-blue-300",
                    llmRuntimeState === "offline_fallback" &&
                      "border-[var(--border-default)] bg-[var(--surface-subtle)] text-[var(--text-secondary)]",
                    llmRuntimeState === "degraded" &&
                      "border-[var(--semantic-warn-border)] bg-[var(--semantic-warn-soft)] text-amber-700 dark:text-amber-300",
                    llmRuntimeState === "loading" &&
                      "border-[var(--border-subtle)] bg-[var(--surface-subtle)] text-[var(--text-muted)]",
                  )}
                >
                  {llmRuntimeState === "online" && <Sparkles className="h-3.5 w-3.5" />}
                  {llmRuntimeState === "offline_fallback" && (
                    <WifiOff className="h-3.5 w-3.5" />
                  )}
                  {llmRuntimeState === "degraded" && (
                    <AlertTriangle className="h-3.5 w-3.5" />
                  )}
                  <span>
                    {llmRuntimeState === "loading"
                      ? "推理态 检测中"
                      : llmRuntimeState === "online"
                        ? "在线 LLM 模式"
                        : llmRuntimeState === "offline_fallback"
                          ? "离线规则兜底"
                          : "推理降级异常"}
                  </span>
                </div>
              </TooltipTrigger>
              <TooltipContent>
                {llmRuntimeState === "online"
                  ? "已连接在线大语言模型推理引擎"
                  : llmRuntimeState === "offline_fallback"
                    ? "未配置在线 API Key，当前运行确定性离线规则协同兜底"
                    : llmRuntimeState === "degraded"
                      ? "推理服务当前处于降级不可用状态"
                      : "正在检测后端推理引擎状态"}
              </TooltipContent>
            </Tooltip>

            {/* Dark / Light Theme Toggle */}
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={toggleTheme}
                  aria-label={
                    theme === "dark" ? "切换至浅色答辩截图模式" : "切换至深色工业中控台"
                  }
                  className="rounded-full h-7 px-2.5 gap-1.5 text-xs"
                >
                  {theme === "dark" ? (
                    <>
                      <Sun className="h-3.5 w-3.5 text-amber-400" />
                      <span className="hidden sm:inline">浅色模式</span>
                    </>
                  ) : (
                    <>
                      <Moon className="h-3.5 w-3.5 text-indigo-600" />
                      <span className="hidden sm:inline">深色模式</span>
                    </>
                  )}
                </Button>
              </TooltipTrigger>
              <TooltipContent>
                {theme === "dark"
                  ? "切换为高对比度浅色答辩/论文截图模式"
                  : "切换为深色工业精密中控台模式"}
              </TooltipContent>
            </Tooltip>
          </div>
        </div>

        {/* Navigation Tab Bar with Motion shared layoutId indicator */}
        <div className="mx-auto max-w-[1440px] px-4 sm:px-6">
          <nav
            className="flex items-center gap-1 overflow-x-auto"
            aria-label="主导航"
            role="tablist"
          >
            {NAV_ITEMS.map((item) => {
              const Icon = item.icon;
              const isActive = activeTab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  data-tab-id={item.id}
                  onClick={() => setActiveTab(item.id)}
                  className={cn(
                    "relative flex items-center gap-2 whitespace-nowrap px-3.5 py-2.5 text-[13px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500/70 rounded-t-md",
                    isActive
                      ? "text-[var(--text-primary)]"
                      : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]",
                  )}
                >
                  <Icon
                    className={cn(
                      "h-4 w-4 transition-colors",
                      isActive
                        ? "text-blue-500 dark:text-blue-400"
                        : "text-[var(--text-muted)]",
                    )}
                  />
                  <span>{item.label}</span>
                  {item.id === "approvals" && pendingApprovals > 0 && (
                    <span className="inline-flex h-5 min-w-5 items-center justify-center rounded-full bg-red-500/90 px-1.5 font-mono text-[11px] font-semibold tabular-nums text-white shadow-sm">
                      {pendingApprovals}
                    </span>
                  )}
                  {isActive && (
                    <motion.span
                      layoutId="topbar-tab-indicator"
                      transition={{ duration: 0.22, ease: VIEW_EASE }}
                      className="absolute inset-x-1.5 bottom-0 h-[2px] rounded-full bg-blue-500 dark:bg-blue-400"
                    />
                  )}
                </button>
              );
            })}
          </nav>
        </div>
      </header>

      <main className="mx-auto w-full max-w-[1440px] flex-1 px-4 py-5 sm:px-6 sm:py-6">
        <AnimatePresence mode="wait">
          <motion.div
            key={activeTab}
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4 }}
            transition={{ duration: 0.2, ease: VIEW_EASE }}
          >
            {activeTab === "dashboard" && (
              <DashboardView
                pendingApprovalCount={pendingApprovals}
                onJumpToCollaborate={handleJumpToCollaborate}
                onJumpToApprovals={() => setActiveTab("approvals")}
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
          </motion.div>
        </AnimatePresence>
      </main>
    </div>
  );
}

export default App;
