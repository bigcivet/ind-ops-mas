import { useCallback, useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import {
  Activity,
  Blocks,
  Moon,
  ShieldCheck,
  Sparkles,
  Sun,
} from "lucide-react";
import { Toaster } from "sonner";
import { apiClient, isAbortError } from "./api/client";
import { ApprovalsView } from "./components/ApprovalsView";
import { CollaborationView } from "./components/CollaborationView";
import { DashboardView } from "./components/DashboardView";
import { McpServersView } from "./components/McpServersView";
import { AmbientMeshBackground } from "./components/fx/AmbientMeshBackground";
import { Tooltip, TooltipContent, TooltipTrigger } from "./components/ui/tooltip";
import { useTheme } from "./context/ThemeContext";
import { cn } from "./lib/utils";
import type { HealthResponse } from "./types/api";

type TabId = "home" | "monitor" | "approvals" | "mcp";

const NAV_ITEMS: Array<{
  id: TabId;
  label: string;
  mobileLabel: string;
  icon: typeof Sparkles;
}> = [
  { id: "home", label: "工作台", mobileLabel: "工作台", icon: Sparkles },
  { id: "monitor", label: "设备监控", mobileLabel: "监控", icon: Activity },
  { id: "approvals", label: "人工审批", mobileLabel: "审批", icon: ShieldCheck },
  { id: "mcp", label: "MCP", mobileLabel: "MCP", icon: Blocks },
];

const VIEW_EASE = [0.22, 1, 0.36, 1] as const;

export function App() {
  const { theme, toggleTheme } = useTheme();
  const [activeTab, setActiveTab] = useState<TabId>("home");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState<boolean>(false);
  const [pendingApprovals, setPendingApprovals] = useState<number>(0);
  const [statusOpen, setStatusOpen] = useState<boolean>(false);
  const [collabDraft, setCollabDraft] = useState<{
    deviceId: string | null;
    query: string;
  }>({ deviceId: "cnc-01", query: "" });

  const globalSyncInFlightRef = useRef<boolean>(false);
  const globalAbortRef = useRef<AbortController | null>(null);

  const abortGlobalSync = useCallback((targetController?: AbortController | null) => {
    const current = globalAbortRef.current;
    if (!current) return;
    if (targetController && current !== targetController) return;
    globalAbortRef.current = null;
    globalSyncInFlightRef.current = false;
    current.abort();
  }, []);

  const refreshGlobalStatus = useCallback(
    async (options?: { force?: boolean }) => {
      const force = Boolean(options?.force);
      if (force) {
        abortGlobalSync();
      } else if (globalSyncInFlightRef.current) {
        return;
      }

      const controller = new AbortController();
      globalAbortRef.current = controller;
      globalSyncInFlightRef.current = true;
      try {
        const [healthRes, approvalsRes] = await Promise.allSettled([
          apiClient.getHealth({ signal: controller.signal }),
          apiClient.listApprovals("pending", { signal: controller.signal }),
        ]);

        if (controller.signal.aborted || globalAbortRef.current !== controller) return;

        if (healthRes.status === "fulfilled") {
          setHealth(healthRes.value);
          setHealthError(false);
        } else if (!isAbortError(healthRes.reason)) {
          setHealthError(true);
        }

        if (approvalsRes.status === "fulfilled") {
          setPendingApprovals(approvalsRes.value.total);
        }
      } finally {
        if (globalAbortRef.current === controller) {
          globalAbortRef.current = null;
          globalSyncInFlightRef.current = false;
        }
      }
    },
    [abortGlobalSync],
  );

  useEffect(() => {
    let disposed = false;

    const triggerSync = () => {
      if (
        disposed ||
        globalSyncInFlightRef.current ||
        (typeof document !== "undefined" && document.visibilityState !== "visible")
      ) {
        return;
      }
      void refreshGlobalStatus({ force: false });
    };

    // Initial mount fetch (force=true prevents StrictMode double-mount drops)
    void refreshGlobalStatus({ force: true });

    const timerId = window.setInterval(triggerSync, 4500);
    const handleVisibilityChange = () => {
      if (document.visibilityState === "hidden") {
        abortGlobalSync();
      } else if (document.visibilityState === "visible") {
        triggerSync();
      }
    };
    document.addEventListener("visibilitychange", handleVisibilityChange);

    return () => {
      disposed = true;
      window.clearInterval(timerId);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      abortGlobalSync();
    };
  }, [abortGlobalSync, refreshGlobalStatus]);

  const handleJumpToDiagnose = (deviceId: string, presetQuery: string) => {
    setCollabDraft({ deviceId, query: presetQuery });
    setActiveTab("home");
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

  const overallHealthy =
    dbStatusState === "ok" && (health === null || enabledMcpCount === totalMcpCount);

  const statusPillLabel =
    dbStatusState === "loading"
      ? "检测中"
      : dbStatusState === "offline"
        ? "离线"
        : dbStatusState === "error"
          ? "异常"
          : dbStatusState === "degraded"
            ? "降级"
            : enabledMcpCount < totalMcpCount
              ? `MCP ${enabledMcpCount}/${totalMcpCount}`
              : "在线";

  return (
    <div className="relative flex min-h-screen flex-col">
      <AmbientMeshBackground />

      <Toaster
        theme={theme}
        richColors
        position="top-right"
        offset={{ top: 68, right: 20 }}
        closeButton
        toastOptions={{
          classNames: {
            toast:
              "rounded-2xl font-sans text-xs backdrop-blur-xl border border-[var(--glass-border)] shadow-xl",
          },
        }}
      />

      {/* Frameless Editorial Single-Line Top Bar (spaceedu / Apple Minimalism) */}
      <header className="sticky top-0 z-40 w-full bg-[var(--surface-canvas)]/75 backdrop-blur-xl">
        <div className="mx-auto flex h-14 max-w-[1160px] items-center justify-between gap-4 px-4 sm:px-6">
          {/* Left: Clean Editorial Brand */}
          <button
            type="button"
            onClick={() => setActiveTab("home")}
            aria-label="返回工业运维协同工作台首页"
            className="flex min-w-0 items-center gap-2 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400 rounded-md"
          >
            <span className="liquid-metal-text font-mono text-sm font-bold tracking-wider">
              MAS
            </span>
            <span className="h-3 w-[1px] bg-[var(--glass-border-strong)]" />
            <span className="truncate text-[13px] font-medium tracking-tight text-[var(--text-primary)]">
              工业运维协同
            </span>
          </button>

          {/* Center: Frameless Pure Text Navigation Links (Desktop & Tablet) */}
          <nav
            aria-label="主导航"
            role="tablist"
            className="hidden md:flex items-center gap-7"
          >
            {NAV_ITEMS.map((item) => {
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
                    "relative py-1 text-[13px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400 rounded",
                    isActive
                      ? "text-[var(--text-primary)]"
                      : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                  )}
                >
                  <span className="inline-flex items-center gap-1.5">
                    <span>{item.label}</span>
                    {item.id === "approvals" && pendingApprovals > 0 && (
                      <span className="font-mono text-[11px] tabular-nums text-[var(--text-secondary)]">
                        {pendingApprovals}
                      </span>
                    )}
                  </span>
                  {isActive && (
                    <motion.span
                      layoutId="editorial-nav-dot"
                      transition={{ type: "spring", stiffness: 420, damping: 32 }}
                      className="absolute inset-x-0 -bottom-[2px] mx-auto h-[2px] w-4 rounded-full bg-[var(--text-primary)]"
                    />
                  )}
                </button>
              );
            })}
          </nav>

          {/* Right: 1 Quiet Status Trigger + Theme Icon + High-Contrast Quick Action Pill */}
          <div className="flex shrink-0 items-center gap-2">
            <Tooltip open={statusOpen} onOpenChange={setStatusOpen}>
              <TooltipTrigger asChild>
                <button
                  type="button"
                  aria-label="查看系统与 MCP 实时运行状态"
                  onClick={() => setStatusOpen((v) => !v)}
                  className="inline-flex items-center gap-1.5 rounded-full px-2 py-1 text-[11px] font-medium text-[var(--text-muted)] transition-colors hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
                >
                  <span className="relative flex h-1.5 w-1.5">
                    {overallHealthy && (
                      <span className="animate-pulse-ring absolute inline-flex h-full w-full rounded-full bg-emerald-400" />
                    )}
                    <span
                      className={cn(
                        "relative inline-flex h-1.5 w-1.5 rounded-full",
                        overallHealthy
                          ? "bg-emerald-500"
                          : dbStatusState === "offline" || dbStatusState === "error"
                            ? "bg-rose-500"
                            : "bg-amber-500",
                      )}
                    />
                  </span>
                  <span className="tabular-nums">{statusPillLabel}</span>
                </button>
              </TooltipTrigger>
              <TooltipContent side="bottom" align="end" className="w-56 p-3">
                <div className="space-y-2 text-[11px]">
                  <div className="flex items-center justify-between">
                    <span className="text-[var(--text-muted)]">SQLite 数据层</span>
                    <span className="font-mono font-medium text-[var(--text-primary)]">
                      {dbStatusState === "ok"
                        ? "正常"
                        : dbStatusState === "offline"
                          ? "离线"
                          : dbStatusState === "degraded"
                            ? "降级"
                            : dbStatusState === "error"
                              ? "异常"
                              : "检测中"}
                    </span>
                  </div>
                  <div className="flex items-center justify-between">
                    <span className="text-[var(--text-muted)]">MCP 工具网关</span>
                    <span className="font-mono font-medium tabular-nums text-[var(--text-primary)]">
                      {health === null && !healthError
                        ? "检测中"
                        : `${enabledMcpCount}/${totalMcpCount} 在线`}
                    </span>
                  </div>
                  <div className="flex items-center justify-between">
                    <span className="text-[var(--text-muted)]">协同推理引擎</span>
                    <span className="font-medium text-[var(--text-primary)]">
                      {llmRuntimeState === "online"
                        ? "在线 LLM"
                        : llmRuntimeState === "offline_fallback"
                          ? "离线规则兜底"
                          : llmRuntimeState === "degraded"
                            ? "推理降级"
                            : llmRuntimeState === "offline_err"
                              ? "未连接"
                              : "检测中"}
                    </span>
                  </div>
                </div>
              </TooltipContent>
            </Tooltip>

            <motion.button
              type="button"
              whileTap={{ scale: 0.92 }}
              onClick={toggleTheme}
              aria-label={
                theme === "dark" ? "切换至浅色珍珠白模式" : "切换至深色纯黑模式"
              }
              className="flex h-7 w-7 items-center justify-center rounded-full text-[var(--text-muted)] transition-colors hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
            >
              {theme === "dark" ? (
                <Sun className="h-3.5 w-3.5" />
              ) : (
                <Moon className="h-3.5 w-3.5" />
              )}
            </motion.button>

            {/* High-Contrast Editorial Action Pill (spaceedu signature right CTA) */}
            <button
              type="button"
              onClick={() =>
                setActiveTab(pendingApprovals > 0 ? "approvals" : "monitor")
              }
              className="hidden sm:inline-flex h-7 items-center gap-1.5 rounded-full bg-[#1d1d1f] px-3 text-[11px] font-medium text-white transition-colors hover:bg-[#323236] dark:bg-white dark:text-[#09090b] dark:hover:bg-zinc-200 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
            >
              {pendingApprovals > 0 ? (
                <span className="tabular-nums">待审批 · {pendingApprovals}</span>
              ) : (
                <span>实时监控</span>
              )}
            </button>
          </div>
        </div>
      </header>

      {/* Main Content Stage */}
      <main className="mx-auto w-full max-w-[1160px] flex-1 px-4 pt-4 pb-24 sm:px-6 sm:pt-6 md:pb-12">
        <AnimatePresence mode="wait">
          <motion.div
            key={activeTab}
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4 }}
            transition={{ duration: 0.18, ease: VIEW_EASE }}
          >
            {activeTab === "home" && (
              <CollaborationView
                initialDeviceId={collabDraft.deviceId}
                initialQuery={collabDraft.query}
                pendingApprovalCount={pendingApprovals}
                onApprovalsChanged={() => void refreshGlobalStatus({ force: true })}
                onJumpToApprovals={() => setActiveTab("approvals")}
                onJumpToMonitor={() => setActiveTab("monitor")}
                onJumpToMcp={() => setActiveTab("mcp")}
              />
            )}
            {activeTab === "monitor" && (
              <DashboardView
                onJumpToCollaborate={handleJumpToDiagnose}
                onJumpToMcp={() => setActiveTab("mcp")}
              />
            )}
            {activeTab === "approvals" && (
              <ApprovalsView onApprovalsChanged={() => void refreshGlobalStatus({ force: true })} />
            )}
            {activeTab === "mcp" && (
              <McpServersView onStatusChanged={() => void refreshGlobalStatus({ force: true })} />
            )}
          </motion.div>
        </AnimatePresence>
      </main>

      {/* Mobile Fixed Bottom Apple iOS Floating Tab Dock (< 768px) */}
      <nav
        aria-label="移动端底部导航"
        role="tablist"
        className="md:hidden fixed bottom-3 inset-x-3 z-40"
      >
        <div className="grid grid-cols-4 gap-1 rounded-2xl border border-[var(--glass-border)] bg-white/92 dark:bg-[#121215]/92 p-1.5 shadow-[0_18px_40px_-14px_rgba(0,0,0,0.65)] backdrop-blur-2xl">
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
                  "relative flex flex-col items-center justify-center gap-0.5 rounded-xl py-1.5 text-[10px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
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
                  <Icon className="h-4 w-4" />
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
