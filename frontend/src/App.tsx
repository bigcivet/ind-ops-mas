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
  icon: typeof Activity;
}> = [
  { id: "dashboard", label: "监控态势", icon: Activity },
  { id: "collaborate", label: "多智能体协同", icon: GitBranch },
  { id: "approvals", label: "人工审批", icon: ShieldCheck },
  { id: "mcp", label: "MCP 模块", icon: Blocks },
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
    <div className="relative min-h-screen flex flex-col">
      <AmbientMeshBackground />

      <Toaster
        theme={theme}
        richColors
        position="top-right"
        offset={{ top: 86, right: 24 }}
        closeButton
        toastOptions={{
          classNames: {
            toast:
              "rounded-2xl font-sans text-xs backdrop-blur-2xl border border-[var(--glass-border)] shadow-2xl",
          },
        }}
      />

      {/* Apple visionOS / macOS Floating Liquid Glass Navigation Island */}
      <div className="sticky top-3 z-40 mx-auto w-full max-w-[1400px] px-3 sm:px-5 pt-2">
        <header className="liquid-glass-island liquid-glass-rim rounded-[26px] px-3.5 py-2.5 sm:px-4">
          <div className="relative z-10 flex flex-wrap items-center justify-between gap-3">
            {/* Left: Liquid Glass Brand Emblem + Concise Title */}
            <div className="flex items-center gap-3 min-w-0">
              <div className="relative flex h-10 w-10 shrink-0 items-center justify-center rounded-[14px] bg-gradient-to-br from-sky-400 via-blue-600 to-indigo-700 text-white shadow-[inset_0_1.5px_1px_rgba(255,255,255,0.6),0_8px_22px_-6px_rgba(37,99,235,0.7)] ring-1 ring-white/25">
                <Cpu className="h-5 w-5 drop-shadow-sm" strokeWidth={2} />
              </div>
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <h1 className="truncate text-sm sm:text-[15px] font-semibold tracking-tight text-[var(--text-primary)]">
                    工业设备运维 · 多智能体协同
                  </h1>
                  <span className="hidden xl:inline-flex items-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-2 py-0.5 font-mono text-[10px] font-medium tabular-nums text-[var(--text-muted)]">
                    v{health?.version ?? "0.1.0"}
                  </span>
                </div>
                <p className="hidden sm:block truncate text-[11px] text-[var(--text-muted)]">
                  IndOps-MAS Spatial Control Console
                </p>
              </div>
            </div>

            {/* Center: Unified Jelly-Spring Liquid Capsule Tab Bar */}
            <nav
              aria-label="主导航"
              role="tablist"
              className="order-3 lg:order-2 flex w-full lg:w-auto items-center justify-center gap-1 overflow-x-auto rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] p-1 shadow-[inset_0_1px_3px_rgba(0,0,0,0.16)]"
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
                      "relative flex items-center gap-1.5 whitespace-nowrap rounded-full px-3.5 py-1.5 text-xs font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-400/75",
                      isActive
                        ? "text-[var(--text-primary)]"
                        : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]",
                    )}
                  >
                    {isActive && (
                      <motion.span
                        layoutId="liquid-nav-capsule"
                        transition={{
                          type: "spring",
                          stiffness: 380,
                          damping: 28,
                        }}
                        className="liquid-pill-active absolute inset-0 rounded-full"
                      />
                    )}
                    <span className="relative z-10 inline-flex items-center gap-1.5">
                      <Icon
                        className={cn(
                          "h-3.5 w-3.5 transition-colors",
                          isActive
                            ? "text-sky-600 dark:text-sky-400"
                            : "text-[var(--text-muted)]",
                        )}
                      />
                      <span>{item.label}</span>
                      {item.id === "approvals" && pendingApprovals > 0 && (
                        <span className="inline-flex h-4 min-w-4 items-center justify-center rounded-full bg-gradient-to-b from-rose-400 to-rose-600 px-1.5 font-mono text-[10px] font-bold tabular-nums text-white shadow-sm">
                          {pendingApprovals}
                        </span>
                      )}
                    </span>
                  </button>
                );
              })}
            </nav>

            {/* Right: Compact Dynamic Status Island + Rotating Theme Orb */}
            <div className="order-2 lg:order-3 flex items-center gap-1.5">
              {/* SQLite Live Breath Pill */}
              <Tooltip>
                <TooltipTrigger asChild>
                  <div
                    className={cn(
                      "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium tabular-nums backdrop-blur-md",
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
                    <Database className="h-3 w-3 opacity-80" />
                    <span className="hidden sm:inline">
                      {dbStatusState === "loading"
                        ? "连接中"
                        : dbStatusState === "offline"
                          ? "后端离线"
                          : dbStatusState === "ok"
                            ? "SQLite"
                            : dbStatusState === "degraded"
                              ? "降级"
                              : "库异常"}
                    </span>
                  </div>
                </TooltipTrigger>
                <TooltipContent>
                  {dbStatusState === "offline"
                    ? "无法连接后端 /api/health，请检查 FastAPI 服务是否运行"
                    : "后端探针 /api/health：SQLite 数据层运行状态"}
                </TooltipContent>
              </Tooltip>

              {/* MCP Online Pill */}
              <Tooltip>
                <TooltipTrigger asChild>
                  <button
                    type="button"
                    onClick={() => setActiveTab("mcp")}
                    className={cn(
                      "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium tabular-nums backdrop-blur-md transition-all cursor-pointer hover:border-[var(--glass-border-strong)]",
                      health !== null && !healthError && enabledMcpCount < totalMcpCount
                        ? "border-[var(--semantic-warn-border)] bg-[var(--semantic-warn-soft)] text-amber-700 dark:text-amber-300"
                        : "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-primary)]",
                    )}
                  >
                    <Blocks className="h-3 w-3 text-sky-500 dark:text-sky-400" />
                    <span className="font-mono">
                      {health === null && !healthError
                        ? "MCP"
                        : `MCP ${enabledMcpCount}/${totalMcpCount}`}
                    </span>
                  </button>
                </TooltipTrigger>
                <TooltipContent>
                  点击前往 MCP 模块中心热插拔控制 3 个标准工具服务
                </TooltipContent>
              </Tooltip>

              {/* LLM Runtime 3-State Pill */}
              <Tooltip>
                <TooltipTrigger asChild>
                  <div
                    className={cn(
                      "hidden md:inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium backdrop-blur-md",
                      llmRuntimeState === "online" &&
                        "border-[var(--accent-blue-border)] bg-[var(--accent-blue-soft)] text-sky-700 dark:text-sky-300",
                      llmRuntimeState === "offline_fallback" &&
                        "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-secondary)]",
                      llmRuntimeState === "degraded" &&
                        "border-[var(--semantic-warn-border)] bg-[var(--semantic-warn-soft)] text-amber-700 dark:text-amber-300",
                      (llmRuntimeState === "loading" || llmRuntimeState === "offline_err") &&
                        "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-muted)]",
                    )}
                  >
                    {llmRuntimeState === "online" && <Sparkles className="h-3 w-3" />}
                    {llmRuntimeState === "offline_fallback" && <WifiOff className="h-3 w-3" />}
                    {llmRuntimeState === "degraded" && <AlertTriangle className="h-3 w-3" />}
                    <span>
                      {llmRuntimeState === "loading"
                        ? "推理态"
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
                      ? "未配置在线 API Key，当前运行确定性离线规则兜底"
                      : llmRuntimeState === "degraded"
                        ? "推理服务当前处于降级不可用状态"
                        : "正在检测后端推理引擎状态"}
                </TooltipContent>
              </Tooltip>

              {/* Rotating Liquid Glass Theme Orb Toggle */}
              <Tooltip>
                <TooltipTrigger asChild>
                  <motion.button
                    type="button"
                    whileTap={{ scale: 0.92 }}
                    onClick={toggleTheme}
                    aria-label={
                      theme === "dark" ? "切换至浅色液态玻璃模式" : "切换至深色液态玻璃模式"
                    }
                    className="flex h-8 w-8 items-center justify-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-primary)] shadow-[inset_0_1px_0.5px_rgba(255,255,255,0.3)] backdrop-blur-md transition-colors hover:border-[var(--glass-border-strong)] hover:bg-white/15 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-400"
                  >
                    <motion.span
                      key={theme}
                      initial={{ rotate: -90, opacity: 0, scale: 0.7 }}
                      animate={{ rotate: 0, opacity: 1, scale: 1 }}
                      transition={{ type: "spring", stiffness: 360, damping: 22 }}
                      className="flex items-center justify-center"
                    >
                      {theme === "dark" ? (
                        <Sun className="h-4 w-4 text-amber-300" />
                      ) : (
                        <Moon className="h-4 w-4 text-indigo-600" />
                      )}
                    </motion.span>
                  </motion.button>
                </TooltipTrigger>
                <TooltipContent>
                  {theme === "dark"
                    ? "切换为 Apple 冰川浅色液态玻璃（答辩/论文截图模式）"
                    : "切换为深邃极光深色液态玻璃中控台"}
                </TooltipContent>
              </Tooltip>
            </div>
          </div>
        </header>
      </div>

      <main className="mx-auto w-full max-w-[1400px] flex-1 px-3 py-5 sm:px-5 sm:py-6">
        <AnimatePresence mode="wait">
          <motion.div
            key={activeTab}
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -6 }}
            transition={{ duration: 0.22, ease: VIEW_EASE }}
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
    </div>
  );
}

export default App;
