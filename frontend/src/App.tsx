import { useCallback, useEffect, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import {
  Activity,
  AlertTriangle,
  Blocks,
  Cpu,
  Database,
  GitBranch,
  Moon,
  ShieldCheck,
  Sparkles,
  Sun,
  WifiOff,
} from "lucide-react";
import { Toaster } from "sonner";
import { apiClient } from "./api/client";
import { ApprovalsView } from "./components/ApprovalsView";
import { CollaborationView } from "./components/CollaborationView";
import { DashboardView } from "./components/DashboardView";
import { McpServersView } from "./components/McpServersView";
import { AmbientMeshBackground } from "./components/fx/AmbientMeshBackground";
import { Tooltip, TooltipContent, TooltipTrigger } from "./components/ui/tooltip";
import { useTheme } from "./context/ThemeContext";
import { cn } from "./lib/utils";
import type { HealthResponse } from "./types/api";

type TabId = "dashboard" | "collaborate" | "approvals" | "mcp";

const NAV_ITEMS: Array<{
  id: TabId;
  label: string;
  mobileLabel: string;
  icon: typeof Activity;
}> = [
  { id: "dashboard", label: "监控态势", mobileLabel: "监控", icon: Activity },
  { id: "collaborate", label: "多智能体协同", mobileLabel: "协同", icon: GitBranch },
  { id: "approvals", label: "人工审批", mobileLabel: "审批", icon: ShieldCheck },
  { id: "mcp", label: "MCP 模块", mobileLabel: "MCP", icon: Blocks },
];

const VIEW_EASE = [0.22, 1, 0.36, 1] as const;

export function App() {
  const { theme, toggleTheme } = useTheme();
  const [activeTab, setActiveTab] = useState<TabId>("dashboard");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState<boolean>(false);
  const [pendingApprovals, setPendingApprovals] = useState<number>(0);
  const [collabDraft, setCollabDraft] = useState<{
    deviceId: string | null;
    query: string;
  }>({ deviceId: "cnc-01", query: "" });

  const refreshGlobalStatus = useCallback(async () => {
    const [healthRes, approvalsRes] = await Promise.allSettled([
      apiClient.getHealth(),
      apiClient.listApprovals("pending"),
    ]);

    if (healthRes.status === "fulfilled") {
      setHealth(healthRes.value);
      setHealthError(false);
    } else {
      setHealthError(true);
    }

    if (approvalsRes.status === "fulfilled") {
      setPendingApprovals(approvalsRes.value.total);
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

  const dbStatusState: "loading" | "offline" | "ok" | "degraded" | "error" = healthError
    ? "offline"
    : health === null
      ? "loading"
      : health.status === "ok"
        ? "ok"
        : health.db_ok
          ? "degraded"
          : "error";

  const llmRuntimeState: "loading" | "offline_err" | "online" | "offline_fallback" | "degraded" =
    healthError
      ? "offline_err"
      : health === null
        ? "loading"
        : health.status === "degraded" && health.db_ok
          ? "degraded"
          : health.offline_fallback
            ? "offline_fallback"
            : "online";

  return (
    <div className="relative flex min-h-screen flex-col">
      <AmbientMeshBackground />

      <Toaster
        theme={theme}
        richColors
        position="top-right"
        offset={{ top: 78, right: 20 }}
        closeButton
        toastOptions={{
          classNames: {
            toast:
              "rounded-xl font-sans text-xs backdrop-blur-xl border border-[var(--glass-border)] shadow-xl",
          },
        }}
      />

      {/* Responsive Floating Liquid Glass Header (Desktop / Tablet / Compact Mobile) */}
      <div className="sticky top-2.5 z-40 mx-auto w-full max-w-[1380px] px-3 sm:px-5 pt-1.5">
        <header className="liquid-glass-island liquid-glass-rim rounded-2xl px-3 py-2 sm:px-4">
          <div className="relative z-10 flex items-center justify-between gap-2 sm:gap-3">
            {/* Brand */}
            <div className="flex min-w-0 items-center gap-2.5">
              <div className="flex h-8 w-8 sm:h-9 sm:w-9 shrink-0 items-center justify-center rounded-xl bg-gradient-to-b from-[#0a84ff] to-[#005ecb] text-white shadow-[inset_0_1px_0_rgba(255,255,255,0.35),0_4px_12px_-3px_rgba(0,113,227,0.45)]">
                <Cpu className="h-4 w-4 sm:h-[18px] sm:w-[18px]" strokeWidth={2} />
              </div>
              <div className="min-w-0 md:hidden lg:block">
                <div className="flex items-center gap-1.5">
                  <h1 className="truncate text-[13px] sm:text-sm font-semibold tracking-tight text-[var(--text-primary)]">
                    <span className="sm:hidden">工业多智能体运维</span>
                    <span className="hidden sm:inline">工业设备运维 · 多智能体协同</span>
                  </h1>
                  <span className="hidden xl:inline-flex items-center rounded-md border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-1.5 py-0.5 font-mono text-[10px] font-medium tabular-nums text-[var(--text-muted)]">
                    v{health?.version ?? "0.1.0"}
                  </span>
                </div>
                <p className="hidden lg:block truncate text-[11px] text-[var(--text-muted)]">
                  IndOps-MAS Spatial Operations Console
                </p>
              </div>
            </div>

            {/* Center Capsule Navigation (Tablet & Desktop; Mobile uses fixed Bottom Dock) */}
            <nav
              aria-label="主导航"
              role="tablist"
              className="hidden md:flex items-center gap-0.5 rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] p-1"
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
                      "relative flex items-center gap-1.5 whitespace-nowrap rounded-full px-3 py-1.5 text-xs font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500/80",
                      isActive
                        ? "text-[var(--text-primary)]"
                        : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]",
                    )}
                  >
                    {isActive && (
                      <motion.span
                        layoutId="liquid-nav-capsule"
                        transition={{ type: "spring", stiffness: 420, damping: 32 }}
                        className="liquid-pill-active absolute inset-0 rounded-full"
                      />
                    )}
                    <span className="relative z-10 inline-flex items-center gap-1.5">
                      <Icon
                        className={cn(
                          "h-3.5 w-3.5",
                          isActive
                            ? "text-[#0071e3] dark:text-[#38bdf8]"
                            : "text-[var(--text-muted)]",
                        )}
                      />
                      <span>{item.label}</span>
                      {item.id === "approvals" && pendingApprovals > 0 && (
                        <span className="inline-flex h-4 min-w-4 items-center justify-center rounded-full bg-rose-600 px-1 font-mono text-[10px] font-semibold tabular-nums text-white">
                          {pendingApprovals}
                        </span>
                      )}
                    </span>
                  </button>
                );
              })}
            </nav>

            {/* Right Status Strip + Theme Switcher */}
            <div className="flex shrink-0 items-center gap-1.5">
              {/* SQLite Status */}
              <Tooltip>
                <TooltipTrigger asChild>
                  <div
                    aria-label="SQLite 后端健康状态"
                    className={cn(
                      "inline-flex items-center gap-1.5 rounded-full border px-2 sm:px-2.5 py-1 text-[11px] font-medium tabular-nums",
                      dbStatusState === "ok" &&
                        "border-[var(--semantic-ok-border)] bg-[var(--semantic-ok-soft)] text-emerald-700 dark:text-emerald-300",
                      dbStatusState === "loading" &&
                        "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-secondary)]",
                      (dbStatusState === "offline" ||
                        dbStatusState === "degraded" ||
                        dbStatusState === "error") &&
                        "border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] text-rose-700 dark:text-rose-300",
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
                          (dbStatusState === "offline" ||
                            dbStatusState === "degraded" ||
                            dbStatusState === "error") &&
                            "bg-rose-500",
                        )}
                      />
                    </span>
                    <Database className="hidden lg:inline h-3 w-3 opacity-80" />
                    <span className="text-[11px]">
                      {dbStatusState === "loading"
                        ? "连接中"
                        : dbStatusState === "offline"
                          ? "离线"
                          : dbStatusState === "ok"
                            ? "SQLite"
                            : dbStatusState === "degraded"
                              ? "降级"
                              : "异常"}
                    </span>
                  </div>
                </TooltipTrigger>
                <TooltipContent>
                  {dbStatusState === "offline"
                    ? "无法连接后端 /api/health，请检查 FastAPI 服务是否运行"
                    : "后端探针 /api/health：SQLite 运行正常"}
                </TooltipContent>
              </Tooltip>

              {/* MCP Count (Hidden on narrow mobile, visible sm+) */}
              <Tooltip>
                <TooltipTrigger asChild>
                  <button
                    type="button"
                    aria-label="查看 MCP 热插拔模块状态"
                    onClick={() => setActiveTab("mcp")}
                    className={cn(
                      "hidden sm:inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium tabular-nums transition-colors cursor-pointer hover:border-[var(--glass-border-strong)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500",
                      health !== null && !healthError && enabledMcpCount < totalMcpCount
                        ? "border-[var(--semantic-warn-border)] bg-[var(--semantic-warn-soft)] text-amber-800 dark:text-amber-300"
                        : "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-primary)]",
                    )}
                  >
                    <Blocks className="h-3 w-3 text-[#0071e3] dark:text-sky-400" />
                    <span className="font-mono">
                      {health === null && !healthError
                        ? "MCP"
                        : `MCP ${enabledMcpCount}/${totalMcpCount}`}
                    </span>
                  </button>
                </TooltipTrigger>
                <TooltipContent>点击前往 MCP 模块热插拔管理</TooltipContent>
              </Tooltip>

              {/* LLM Runtime 3-State (Desktop lg+) */}
              <Tooltip>
                <TooltipTrigger asChild>
                  <div
                    className={cn(
                      "hidden xl:inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium",
                      llmRuntimeState === "online" &&
                        "border-[var(--accent-blue-border)] bg-[var(--accent-blue-soft)] text-sky-700 dark:text-sky-300",
                      llmRuntimeState === "offline_fallback" &&
                        "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-secondary)]",
                      llmRuntimeState === "degraded" &&
                        "border-[var(--semantic-warn-border)] bg-[var(--semantic-warn-soft)] text-amber-800 dark:text-amber-300",
                      (llmRuntimeState === "loading" || llmRuntimeState === "offline_err") &&
                        "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-muted)]",
                    )}
                  >
                    {llmRuntimeState === "online" && <Sparkles className="h-3 w-3" />}
                    {llmRuntimeState === "offline_fallback" && <WifiOff className="h-3 w-3" />}
                    {llmRuntimeState === "degraded" && <AlertTriangle className="h-3 w-3" />}
                    <span>
                      {llmRuntimeState === "loading"
                        ? "检测中"
                        : llmRuntimeState === "offline_err"
                          ? "未连接"
                          : llmRuntimeState === "online"
                            ? "在线 LLM"
                            : llmRuntimeState === "offline_fallback"
                              ? "离线兜底"
                              : "推理降级"}
                    </span>
                  </div>
                </TooltipTrigger>
                <TooltipContent>
                  {llmRuntimeState === "online"
                    ? "已连接在线大语言模型推理引擎"
                    : llmRuntimeState === "offline_fallback"
                      ? "未配置在线 API Key，运行确定性离线规则兜底"
                      : llmRuntimeState === "degraded"
                        ? "推理服务降级不可用"
                        : "正在检测后端推理引擎状态"}
                </TooltipContent>
              </Tooltip>

              {/* Theme Toggle Orb */}
              <Tooltip>
                <TooltipTrigger asChild>
                  <motion.button
                    type="button"
                    whileTap={{ scale: 0.94 }}
                    onClick={toggleTheme}
                    aria-label={
                      theme === "dark" ? "切换至浅色液态玻璃模式" : "切换至深色液态玻璃模式"
                    }
                    className="flex h-8 w-8 items-center justify-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-primary)] transition-colors hover:border-[var(--glass-border-strong)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500"
                  >
                    <motion.span
                      key={theme}
                      initial={{ rotate: -60, opacity: 0, scale: 0.8 }}
                      animate={{ rotate: 0, opacity: 1, scale: 1 }}
                      transition={{ duration: 0.18, ease: VIEW_EASE }}
                      className="flex items-center justify-center"
                    >
                      {theme === "dark" ? (
                        <Sun className="h-4 w-4 text-amber-300" />
                      ) : (
                        <Moon className="h-4 w-4 text-slate-700" />
                      )}
                    </motion.span>
                  </motion.button>
                </TooltipTrigger>
                <TooltipContent>
                  {theme === "dark"
                    ? "切换浅色答辩/论文截图模式"
                    : "切换深色工业液态玻璃中控台"}
                </TooltipContent>
              </Tooltip>
            </div>
          </div>
        </header>
      </div>

      {/* Main Content Area (with safe bottom padding on mobile for floating Dock) */}
      <main className="mx-auto w-full max-w-[1380px] flex-1 px-3 pt-4 pb-24 sm:px-5 sm:pt-5 md:pb-8">
        <AnimatePresence mode="wait">
          <motion.div
            key={activeTab}
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4 }}
            transition={{ duration: 0.18, ease: VIEW_EASE }}
          >
            {activeTab === "dashboard" && (
              <DashboardView
                health={health}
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
                onJumpToMcp={() => setActiveTab("mcp")}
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

      {/* Mobile Fixed Bottom Apple iOS Floating Liquid Glass Tab Dock (< 768px) */}
      <nav
        aria-label="移动端底部导航"
        role="tablist"
        className="md:hidden fixed bottom-3 inset-x-3 z-40"
      >
        <div className="liquid-glass-rim grid grid-cols-4 gap-1 rounded-2xl border border-[var(--glass-border)] bg-white/90 dark:bg-[#0b1120]/90 p-1.5 shadow-[0_18px_40px_-14px_rgba(0,0,0,0.65)] backdrop-blur-2xl">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const isActive = activeTab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                role="tab"
                aria-selected={isActive}
                data-mobile-tab-id={item.id}
                onClick={() => setActiveTab(item.id)}
                className={cn(
                  "relative flex flex-col items-center justify-center gap-0.5 rounded-xl py-1.5 text-[10px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500",
                  isActive
                    ? "text-[var(--text-primary)]"
                    : "text-[var(--text-muted)]",
                )}
              >
                {isActive && (
                  <motion.span
                    layoutId="mobile-dock-pill"
                    transition={{ type: "spring", stiffness: 420, damping: 32 }}
                    className="liquid-pill-active absolute inset-0 rounded-xl"
                  />
                )}
                <span className="relative z-10 flex items-center justify-center">
                  <Icon
                    className={cn(
                      "h-4 w-4",
                      isActive ? "text-[#0071e3] dark:text-[#38bdf8]" : "",
                    )}
                  />
                  {item.id === "approvals" && pendingApprovals > 0 && (
                    <span className="absolute -right-2.5 -top-1 inline-flex h-3.5 min-w-3.5 items-center justify-center rounded-full bg-rose-600 px-1 font-mono text-[9px] font-bold tabular-nums text-white">
                      {pendingApprovals}
                    </span>
                  )}
                </span>
                <span className="relative z-10">{item.mobileLabel}</span>
              </button>
            );
          })}
        </div>
      </nav>
    </div>
  );
}

export default App;
