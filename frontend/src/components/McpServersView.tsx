import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "motion/react";
import {
  Activity,
  AlertCircle,
  BookOpen,
  ClipboardCheck,
  Clock,
  Lock,
  RefreshCw,
  ShieldCheck,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient, isAbortError } from "../api/client";
import {
  computeFloatingCoords,
  isTriggerOutsideViewport,
  type FloatingCoords,
} from "../lib/floating";
import { cn } from "../lib/utils";
import type { McpServerName, McpServerStatusItem, UserRole } from "../types/api";
import { RippleButton } from "./fx/RippleButton";
import { Skeleton } from "./ui/skeleton";
import { Switch } from "./ui/switch";

interface McpServersViewProps {
  userRole: UserRole;
  onStatusChanged: () => void;
}

interface ToolParamSpec {
  name: string;
  type: string;
  required: boolean;
  note: string;
}

interface ToolContractMeta {
  server: McpServerName;
  accessMode: "read_only" | "write_requires_approval";
  summary: string;
  hitlPolicy: string;
  params: ToolParamSpec[];
}

interface InvocationStats {
  calls: number;
  totalLatencyMs: number;
}

interface ActiveToolPopover {
  serverName: McpServerName;
  toolName: string;
  triggerEl: HTMLButtonElement;
}

const POPOVER_WIDTH = 324;
const POPOVER_MAX_HEIGHT = 440;
const RUN_STATS_LIMIT = 15;

const SERVER_META: Record<
  McpServerName,
  {
    title: string;
    icon: typeof Activity;
    offlineImpact: string;
  }
> = {
  "telemetry-mcp": {
    title: "设备遥测与告警",
    icon: Activity,
    offlineImpact: "已离线：实时监控与诊断智能体将暂停采集遥测及活跃告警（503 拦截）",
  },
  "knowledge-mcp": {
    title: "工业 SOP 知识库",
    icon: BookOpen,
    offlineImpact: "已离线：诊断智能体将暂停检索 SOP 知识库与规程出处",
  },
  "workorder-mcp": {
    title: "受控工单与审批",
    icon: ClipboardCheck,
    offlineImpact: "已离线：运维执行智能体将暂停工单查询、草稿起草与停机建议",
  },
};

/**
 * Frozen tool contract specs aligned 1:1 with `src/ind_ops_mas/contracts/mcp_tools.py`.
 */
const TOOL_CONTRACTS: Record<string, ToolContractMeta> = {
  list_devices: {
    server: "telemetry-mcp",
    accessMode: "read_only",
    summary: "按产线或运行状态检索已注册工业设备台账及额定阈值配置。",
    hitlPolicy: "只读隔离 · 无副作用，直接返回台账快照",
    params: [
      { name: "line_id", type: "string", required: false, note: "产线编号筛选（如 line-a）" },
      { name: "status", type: "DeviceStatus", required: false, note: "running / warning / fault / idle" },
      { name: "limit", type: "int (1..50)", required: false, note: "返回上限，默认 50" },
    ],
  },
  get_device_telemetry: {
    server: "telemetry-mcp",
    accessMode: "read_only",
    summary: "拉取单台设备的时序遥测采样（温度、振动、电流、转速与健康分）。",
    hitlPolicy: "只读隔离 · 受限于最大 50 条窗口查询",
    params: [
      { name: "device_id", type: "string", required: true, note: "目标设备编号（如 cnc-01）" },
      { name: "limit", type: "int (1..50)", required: false, note: "采样条数，默认 20" },
      { name: "only_anomalies", type: "boolean", required: false, note: "仅返回越限异常记录" },
    ],
  },
  detect_device_anomaly: {
    server: "telemetry-mcp",
    accessMode: "read_only",
    summary: "对照设备温度/振动/电流额定阈值评估近期窗口异常等级与健康分。",
    hitlPolicy: "只读隔离 · 供诊断智能体聚合根因证据",
    params: [
      { name: "device_id", type: "string", required: true, note: "目标设备编号" },
      { name: "window_size", type: "int (1..50)", required: false, note: "分析采样窗口，默认 10" },
    ],
  },
  list_active_alerts: {
    server: "telemetry-mcp",
    accessMode: "read_only",
    summary: "检索当前未闭环（open / acknowledged）的工业设备告警清单。",
    hitlPolicy: "只读隔离 · 无写库行为，直接返回告警列表",
    params: [
      { name: "device_id", type: "string", required: false, note: "按设备过滤" },
      { name: "line_id", type: "string", required: false, note: "按产线过滤" },
      { name: "severity", type: "AlertSeverity", required: false, note: "info / warning / critical" },
      { name: "limit", type: "int (1..50)", required: false, note: "返回上限，默认 50" },
    ],
  },
  search_sop_docs: {
    server: "knowledge-mcp",
    accessMode: "read_only",
    summary: "检索工业运维 SOP 与故障处置规程片段，强制附带文档名、章节与置信度出处。",
    hitlPolicy: "只读隔离 · 知识库只读 RAG 检索，零写操作",
    params: [
      { name: "query", type: "string (1..500)", required: true, note: "故障现象或排查关键词" },
      { name: "top_k", type: "int (1..10)", required: false, note: "召回片段数，默认 3" },
      { name: "device_type", type: "string", required: false, note: "设备类型加权过滤" },
    ],
  },
  list_workorders: {
    server: "workorder-mcp",
    accessMode: "read_only",
    summary: "按设备、工单状态或优先级检索维护工单台账。",
    hitlPolicy: "只读隔离 · 查询类工具免拦截，直接返回",
    params: [
      { name: "device_id", type: "string", required: false, note: "按目标设备过滤" },
      { name: "status", type: "WorkorderStatus", required: false, note: "工单状态筛选" },
      { name: "priority", type: "WorkorderPriority", required: false, note: "low / medium / high / urgent" },
      { name: "limit", type: "int (1..50)", required: false, note: "返回上限，默认 50" },
    ],
  },
  get_workorder_detail: {
    server: "workorder-mcp",
    accessMode: "read_only",
    summary: "读取单条维修工单的完整处置描述、创建智能体及状态轨迹。",
    hitlPolicy: "只读隔离 · 仅读取工单详情，无状态变更",
    params: [
      { name: "workorder_id", type: "string", required: true, note: "目标工单编号（如 wo-demo-001）" },
    ],
  },
  draft_workorder: {
    server: "workorder-mcp",
    accessMode: "write_requires_approval",
    summary: "起草维修工单草稿并投递至人工审批队列，批准后方正式签发入库。",
    hitlPolicy: "HITL 强制拦截 · 锁定返回 pending_approval，人工二次确认后写入 workorders 与审计日志",
    params: [
      { name: "device_id", type: "string", required: true, note: "目标设备编号" },
      { name: "title", type: "string (3..200)", required: true, note: "维修工单标题" },
      { name: "description", type: "string (5..4000)", required: true, note: "根因与处置方案说明" },
      { name: "priority", type: "WorkorderPriority", required: false, note: "默认 medium" },
      { name: "alert_id", type: "string", required: false, note: "关联活跃告警编号" },
    ],
  },
  request_status_change: {
    server: "workorder-mcp",
    accessMode: "write_requires_approval",
    summary: "申请将既有维护工单流转至目标状态，防止越权直接修改业务终态。",
    hitlPolicy: "HITL 强制拦截 · 锁定返回 pending_approval，批准后更新 workorders 状态并留痕",
    params: [
      { name: "workorder_id", type: "string", required: true, note: "目标工单编号" },
      { name: "target_status", type: "WorkorderStatus", required: true, note: "目标工单状态" },
      { name: "reason", type: "string (3..1000)", required: true, note: "状态变更原因说明" },
    ],
  },
  request_shutdown_advice: {
    server: "workorder-mcp",
    accessMode: "write_requires_approval",
    summary: "提交高风险设备计划停机检修建议，人工审批通过后方将设备切换为维护中。",
    hitlPolicy: "HITL 高风险拦截 · 禁止自动停机，须人工核实工艺安全并批准后切换 maintenance",
    params: [
      { name: "device_id", type: "string", required: true, note: "拟停机设备编号" },
      { name: "reason", type: "string (3..1000)", required: true, note: "停机必要性与风险依据" },
      { name: "severity", type: "AlertSeverity", required: false, note: "默认 critical" },
      { name: "estimated_downtime_minutes", type: "int (1..1440)", required: false, note: "预计停机时长（分钟）" },
    ],
  },
};

function getToolContract(serverName: McpServerName, toolName: string): ToolContractMeta {
  if (Object.prototype.hasOwnProperty.call(TOOL_CONTRACTS, toolName)) {
    return TOOL_CONTRACTS[toolName];
  }
  return {
    server: serverName,
    accessMode: serverName === "workorder-mcp" ? "write_requires_approval" : "read_only",
    summary: `由 ${serverName} 暴露的标准化 MCP 协议工具。`,
    hitlPolicy:
      serverName === "workorder-mcp"
        ? "受控读写网关 · 写操作受 HITL 审批策略保护"
        : "只读隔离 · 无写库副作用",
    params: [],
  };
}

function formatStatSummary(stat?: InvocationStats): string {
  if (!stat || stat.calls === 0) return "0 次调用 · 待命";
  const avg = stat.totalLatencyMs / stat.calls;
  return `${stat.calls} 次调用 · 均值 ${avg.toFixed(1)} ms`;
}

export function McpServersView({ userRole, onStatusChanged }: McpServersViewProps) {
  const canToggle = userRole === "admin";
  const [servers, setServers] = useState<McpServerStatusItem[]>([]);
  const [serverStats, setServerStats] = useState<Record<string, InvocationStats>>({});
  const [toolStats, setToolStats] = useState<Record<string, InvocationStats>>({});
  const [loading, setLoading] = useState<boolean>(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [togglingServers, setTogglingServers] = useState<Record<string, boolean>>({});
  const [activePopover, setActivePopover] = useState<ActiveToolPopover | null>(null);
  const [popoverCoords, setPopoverCoords] = useState<FloatingCoords | null>(null);

  const loadAbortRef = useRef<AbortController | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const activeTriggerRef = useRef<HTMLButtonElement | null>(null);
  const focusRafRef = useRef<number | null>(null);
  const popoverId = useId();

  useEffect(() => {
    activeTriggerRef.current = activePopover?.triggerEl ?? null;
  }, [activePopover]);

  useEffect(() => {
    return () => {
      loadAbortRef.current?.abort();
      if (focusRafRef.current !== null) {
        cancelAnimationFrame(focusRafRef.current);
        focusRafRef.current = null;
      }
    };
  }, []);

  const loadServersAndStats = useCallback(async (manual = false) => {
    loadAbortRef.current?.abort();
    const controller = new AbortController();
    loadAbortRef.current = controller;

    setLoading(true);
    setErrorMsg(null);
    try {
      const [srvRes, runsRes] = await Promise.all([
        apiClient.listMcpServers({ signal: controller.signal }),
        apiClient
          .listAgentRuns(RUN_STATS_LIMIT, { signal: controller.signal })
          .catch((err) => {
            if (isAbortError(err)) throw err;
            return null;
          }),
      ]);
      if (controller.signal.aborted) return;

      setServers(srvRes.servers);

      // Aggregate genuine invocation counts & average latencies from persisted agent run traces
      const nextServerStats: Record<string, InvocationStats> = {};
      const nextToolStats: Record<string, InvocationStats> = {};

      if (runsRes && runsRes.runs.length > 0) {
        const detailResults = await Promise.allSettled(
          runsRes.runs.map((run) =>
            apiClient.getAgentRun(run.run_id, { signal: controller.signal }),
          ),
        );
        if (controller.signal.aborted) return;

        for (const res of detailResults) {
          if (res.status !== "fulfilled") continue;
          for (const step of res.value.route) {
            for (const tc of step.tool_calls) {
              const latency = Number.isFinite(tc.latency_ms) ? tc.latency_ms : 0;

              const srvEntry = nextServerStats[tc.server_name] ?? {
                calls: 0,
                totalLatencyMs: 0,
              };
              srvEntry.calls += 1;
              srvEntry.totalLatencyMs += latency;
              nextServerStats[tc.server_name] = srvEntry;

              const toolKey = `${tc.server_name}:${tc.tool_name}`;
              const toolEntry = nextToolStats[toolKey] ?? {
                calls: 0,
                totalLatencyMs: 0,
              };
              toolEntry.calls += 1;
              toolEntry.totalLatencyMs += latency;
              nextToolStats[toolKey] = toolEntry;
            }
          }
        }
      }

      if (!controller.signal.aborted) {
        setServerStats(nextServerStats);
        setToolStats(nextToolStats);
      }

      if (manual) {
        const online = srvRes.servers.filter((s) => s.enabled).length;
        toast.success(`MCP 状态已同步：${online}/${srvRes.servers.length} 在线`);
      }
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "加载 MCP 服务状态失败";
      setErrorMsg(msg);
      toast.error(msg);
    } finally {
      if (loadAbortRef.current === controller) {
        loadAbortRef.current = null;
      }
      if (!controller.signal.aborted) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    void loadServersAndStats(false);
  }, [loadServersAndStats]);

  const closePopover = useCallback((restoreFocus = false) => {
    const triggerEl = activeTriggerRef.current;
    activeTriggerRef.current = null;
    setActivePopover(null);
    if (focusRafRef.current !== null) {
      cancelAnimationFrame(focusRafRef.current);
      focusRafRef.current = null;
    }
    if (restoreFocus && triggerEl) {
      focusRafRef.current = requestAnimationFrame(() => {
        focusRafRef.current = null;
        if (triggerEl.isConnected) {
          triggerEl.focus();
        }
      });
    }
  }, []);

  const updatePopoverPosition = useCallback(() => {
    if (!activePopover) return;
    const triggerEl = activePopover.triggerEl;
    if (!triggerEl.isConnected) {
      setActivePopover(null);
      return;
    }
    const rect = triggerEl.getBoundingClientRect();
    if (isTriggerOutsideViewport(rect)) {
      setActivePopover(null);
      return;
    }
    const measuredWidth = popoverRef.current?.offsetWidth || POPOVER_WIDTH;
    const measuredHeight = popoverRef.current?.offsetHeight || 256;
    setPopoverCoords(
      computeFloatingCoords({
        triggerRect: rect,
        menuWidth: measuredWidth,
        menuHeight: measuredHeight,
        align: "left",
        gap: 8,
        viewportPadding: 12,
        maxMenuHeight: POPOVER_MAX_HEIGHT,
        minMenuWidth: POPOVER_WIDTH,
      }),
    );
  }, [activePopover]);

  useLayoutEffect(() => {
    if (!activePopover) {
      setPopoverCoords(null);
      return;
    }
    updatePopoverPosition();
    const rafId = requestAnimationFrame(updatePopoverPosition);
    window.addEventListener("resize", updatePopoverPosition);
    window.addEventListener("scroll", updatePopoverPosition, true);
    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener("resize", updatePopoverPosition);
      window.removeEventListener("scroll", updatePopoverPosition, true);
    };
  }, [activePopover, updatePopoverPosition]);

  useEffect(() => {
    if (!activePopover) return;

    const handlePointerDown = (e: MouseEvent) => {
      const target = e.target as Node | null;
      if (!target) return;
      if (
        popoverRef.current?.contains(target) ||
        activePopover.triggerEl.contains(target)
      ) {
        return;
      }
      closePopover(false);
    };

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        closePopover(true);
      }
    };

    document.addEventListener("mousedown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [activePopover, closePopover]);

  const handleChipClick = (
    serverName: McpServerName,
    toolName: string,
    triggerEl: HTMLButtonElement,
  ) => {
    if (
      activePopover &&
      activePopover.serverName === serverName &&
      activePopover.toolName === toolName
    ) {
      closePopover(false);
      return;
    }
    const rect = triggerEl.getBoundingClientRect();
    if (!isTriggerOutsideViewport(rect)) {
      setPopoverCoords(
        computeFloatingCoords({
          triggerRect: rect,
          menuWidth: POPOVER_WIDTH,
          menuHeight: 256,
          align: "left",
          gap: 8,
          viewportPadding: 12,
          maxMenuHeight: POPOVER_MAX_HEIGHT,
          minMenuWidth: POPOVER_WIDTH,
        }),
      );
    }
    setActivePopover({ serverName, toolName, triggerEl });
  };

  const handleToggle = async (server: McpServerStatusItem, nextEnabled: boolean) => {
    if (!canToggle) {
      toast.warning("需管理员权限操作 MCP 热插拔。");
      return;
    }
    const name = server.server_name;
    if (togglingServers[name]) return;

    setTogglingServers((prev) => ({ ...prev, [name]: true }));
    try {
      const res = await apiClient.toggleMcpServer(name, nextEnabled);
      toast.success(
        `${res.server_name} 已${res.enabled ? "启用" : "停用"}`,
        {
          description: res.enabled
            ? "权限网关已恢复工具调度。"
            : "依赖调用将返回 503 MCP_SERVER_DISABLED。",
        },
      );
      await loadServersAndStats(false);
      onStatusChanged();
    } catch (err) {
      if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error("切换 MCP 服务状态失败");
      }
    } finally {
      setTogglingServers((prev) => {
        const next = { ...prev };
        delete next[name];
        return next;
      });
    }
  };

  const onlineCount = servers.filter((s) => s.enabled).length;
  const activeContract = activePopover
    ? getToolContract(activePopover.serverName, activePopover.toolName)
    : null;
  const activeToolStat = activePopover
    ? toolStats[`${activePopover.serverName}:${activePopover.toolName}`]
    : undefined;

  const portalPopover =
    typeof document !== "undefined"
      ? createPortal(
          <AnimatePresence>
            {activePopover && activeContract && popoverCoords && (
              <motion.div
                ref={popoverRef}
                id={popoverId}
                role="dialog"
                aria-label={`${activePopover.toolName} 工具契约详情`}
                data-mcp-tool-popover="true"
                data-side={popoverCoords.side}
                initial={{
                  opacity: 0,
                  y: popoverCoords.side === "bottom" ? -4 : 4,
                  scale: 0.98,
                }}
                animate={{ opacity: 1, y: 0, scale: 1 }}
                exit={{
                  opacity: 0,
                  y: popoverCoords.side === "bottom" ? -4 : 4,
                  scale: 0.98,
                }}
                transition={{ duration: 0.14, ease: [0.22, 1, 0.36, 1] }}
                style={{
                  position: "fixed",
                  left: popoverCoords.left,
                  top: popoverCoords.top,
                  bottom: popoverCoords.bottom,
                  width: Math.min(POPOVER_WIDTH, window.innerWidth - 24),
                  maxHeight: popoverCoords.maxHeight,
                  transformOrigin:
                    popoverCoords.side === "bottom" ? "top left" : "bottom left",
                }}
                className="liquid-popover fixed z-50 overflow-y-auto rounded-2xl p-4"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="truncate font-mono text-[13px] font-semibold text-[var(--text-primary)]">
                      {activePopover.toolName}
                    </div>
                    <div className="mt-0.5 font-mono text-[10.5px] text-[var(--text-muted)]">
                      {activePopover.serverName}
                    </div>
                  </div>
                  <button
                    type="button"
                    aria-label="关闭工具契约浮层"
                    onClick={() => closePopover(true)}
                    className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-[var(--text-muted)] transition-colors hover:bg-[var(--surface-hover)] hover:text-[var(--text-primary)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>

                {/* Permission & HITL Policy Pill */}
                <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                  {activeContract.accessMode === "write_requires_approval" ? (
                    <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/25 bg-amber-500/10 px-2 py-0.5 text-[10.5px] font-medium text-amber-700 dark:text-amber-300">
                      <ShieldCheck className="h-3 w-3" />
                      HITL 受控写
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1 rounded-full border border-sky-500/20 bg-sky-500/10 px-2 py-0.5 text-[10.5px] font-medium text-sky-700 dark:text-sky-300">
                      <Lock className="h-3 w-3" />
                      只读隔离
                    </span>
                  )}
                </div>

                <p className="mt-2.5 mb-0 text-xs leading-relaxed text-[var(--text-primary)]/90">
                  {activeContract.summary}
                </p>

                <div className="mt-2.5 rounded-xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-2.5 py-2 text-[11px] leading-relaxed text-[var(--text-secondary)]">
                  {activeContract.hitlPolicy}
                </div>

                {/* Core Input Schema Summary */}
                <div className="mt-3 border-t border-[var(--glass-hairline)] pt-2.5">
                  <div className="mb-1.5 text-[10.5px] font-medium text-[var(--text-muted)]">
                    核心入参 Schema
                  </div>
                  {activeContract.params.length === 0 ? (
                    <div className="text-[11px] text-[var(--text-muted)]">无额外必填入参</div>
                  ) : (
                    <div className="space-y-1">
                      {activeContract.params.map((p) => (
                        <div
                          key={p.name}
                          className="rounded-lg border border-[var(--glass-hairline)] bg-[var(--glass-code-bg)] px-2.5 py-1.5"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-1.5">
                            <span className="font-mono text-[11px] font-medium text-[var(--text-primary)]">
                              {p.name}
                              {p.required && (
                                <span className="ml-0.5 text-rose-500">*</span>
                              )}
                            </span>
                            <span className="font-mono text-[10px] text-[var(--text-muted)]">
                              {p.type}
                            </span>
                          </div>
                          <div className="text-[10.5px] leading-snug text-[var(--text-secondary)]">
                            {p.note}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                <div className="mt-3 flex items-center justify-between border-t border-[var(--glass-hairline)] pt-2.5 font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
                  <span className="inline-flex items-center gap-1">
                    <Clock className="h-3 w-3 opacity-75" />
                    运行轨迹统计
                  </span>
                  <span>{formatStatSummary(activeToolStat)}</span>
                </div>
              </motion.div>
            )}
          </AnimatePresence>,
          document.body,
        )
      : null;

  return (
    <div className="mx-auto max-w-5xl space-y-6">
      {/* Minimal Editorial Header */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="text-[10.5px] font-medium uppercase tracking-[0.2em] text-[var(--text-muted)]">
            MODEL CONTEXT PROTOCOL
          </div>
          <h2 className="mt-1 text-2xl font-semibold tracking-tight text-[var(--text-primary)]">
            MCP 热插拔模块
          </h2>
        </div>

        <div className="flex items-center gap-3">
          <span className="inline-flex items-center gap-1.5 rounded-full border border-[var(--glass-hairline)] bg-[var(--glass-pill-bg)] px-2.5 py-1 font-mono text-[11px] tabular-nums text-[var(--text-secondary)]">
            <span
              className={cn(
                "h-1.5 w-1.5 rounded-full",
                onlineCount === (servers.length || 3)
                  ? "bg-emerald-500"
                  : onlineCount === 0
                    ? "bg-rose-500"
                    : "bg-amber-400",
              )}
            />
            {onlineCount}/{servers.length || 3} 在线
          </span>
          <button
            type="button"
            aria-label="刷新 MCP 模块状态"
            onClick={() => void loadServersAndStats(true)}
            disabled={loading}
            className="flex h-7 w-7 items-center justify-center rounded-full text-[var(--text-muted)] hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
          </button>
        </div>
      </div>

      {!canToggle && (
        <div
          data-mcp-readonly-notice="true"
          className="flex items-center gap-2 rounded-2xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-4 py-2.5 text-xs text-[var(--text-secondary)]"
        >
          <Lock className="h-3.5 w-3.5 shrink-0 text-[var(--text-muted)]" />
          <span>需管理员权限操作 MCP 热插拔；当前角色可查阅全部 MCP 工具契约与真实调用统计。</span>
        </div>
      )}

      {errorMsg && (
        <div className="flex items-center justify-between gap-3 rounded-2xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-4 py-3 text-xs text-rose-700 dark:text-rose-200">
          <span>{errorMsg}</span>
          <RippleButton variant="glass" size="xs" onClick={() => void loadServersAndStats(true)}>
            重试
          </RippleButton>
        </div>
      )}

      {/* 3 Equal-Height Living Protocol Gateway Modules */}
      {loading && servers.length === 0 ? (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-[312px] rounded-2xl" />
          ))}
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3 items-stretch">
          {servers.map((srv) => {
            const meta = SERVER_META[srv.server_name];
            const ServerIcon = meta.icon;
            const isBusy = Boolean(togglingServers[srv.server_name]);
            const isReadOnly = srv.access_level === "read_only";
            const stat = serverStats[srv.server_name];

            return (
              <div
                key={srv.server_name}
                data-mcp-server-card={srv.server_name}
                data-enabled={srv.enabled ? "true" : "false"}
                className={cn(
                  "liquid-glass-elevated relative flex h-full flex-col overflow-hidden rounded-2xl p-6 shadow-[inset_0_1px_0_rgba(255,255,255,0.06)] transition-all duration-300",
                  !srv.enabled && "opacity-70 saturate-[0.65]",
                )}
              >
                {/* Top Gateway Connection Pulse Rail */}
                <div
                  aria-hidden="true"
                  className="pointer-events-none absolute inset-x-0 top-0 h-[2px] overflow-hidden bg-transparent"
                >
                  {srv.enabled ? (
                    <>
                      <div
                        className={cn(
                          "absolute inset-0 opacity-25",
                          isReadOnly ? "bg-sky-400" : "bg-amber-400",
                        )}
                      />
                      <div
                        className="gateway-rail-shimmer absolute inset-y-0 left-0 w-1/3"
                        style={{
                          background: isReadOnly
                            ? "linear-gradient(90deg, transparent 0%, rgba(56,189,248,0.85) 50%, transparent 100%)"
                            : "linear-gradient(90deg, transparent 0%, rgba(251,191,36,0.85) 50%, transparent 100%)",
                        }}
                      />
                    </>
                  ) : (
                    <div className="h-full w-full border-t border-dashed border-[var(--glass-border-strong)] opacity-60" />
                  )}
                </div>

                {/* Module Header + Hot-Plug Toggle */}
                <div className="flex items-start justify-between gap-3">
                  <div className="flex items-center gap-3 min-w-0">
                    <div
                      className={cn(
                        "flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] transition-colors",
                        srv.enabled
                          ? "text-[var(--text-primary)]"
                          : "text-[var(--text-muted)]",
                      )}
                    >
                      <ServerIcon className="h-4 w-4" />
                    </div>
                    <div className="min-w-0">
                      <div className="truncate font-mono text-sm font-semibold text-[var(--text-primary)]">
                        {srv.server_name}
                      </div>
                      <div className="text-xs text-[var(--text-muted)]">
                        {meta.title}
                      </div>
                    </div>
                  </div>

                  <Switch
                    checked={srv.enabled}
                    disabled={isBusy || !canToggle}
                    data-mcp-switch={srv.server_name}
                    aria-label={`切换 ${srv.server_name} 热插拔状态`}
                    onCheckedChange={(checked) => void handleToggle(srv, checked)}
                  />
                </div>

                {/* Living Connection Status + Permission Tier Micro-Badge */}
                <div className="mt-4 flex flex-wrap items-center justify-between gap-2 text-xs">
                  <div className="inline-flex items-center gap-2 text-[var(--text-secondary)]">
                    <span className="relative flex h-2 w-2">
                      {srv.enabled && (
                        <span className="animate-pulse-ring absolute inline-flex h-full w-full rounded-full bg-emerald-400" />
                      )}
                      <span
                        className={cn(
                          "relative inline-flex h-2 w-2 rounded-full",
                          srv.enabled ? "bg-emerald-500/95" : "bg-zinc-500/80",
                        )}
                      />
                    </span>
                    <span className="font-medium text-[var(--text-primary)]">
                      {srv.enabled ? "在线连通" : "已离线"}
                    </span>
                  </div>

                  {isReadOnly ? (
                    <span className="inline-flex items-center gap-1 rounded-full border border-sky-500/20 bg-sky-500/10 px-2 py-0.5 text-[10.5px] font-medium text-sky-700 dark:text-sky-300">
                      <Lock className="h-2.5 w-2.5" />
                      只读隔离
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/25 bg-amber-500/10 px-2 py-0.5 text-[10.5px] font-medium text-amber-700 dark:text-amber-300">
                      <ShieldCheck className="h-2.5 w-2.5" />
                      HITL 受控写
                    </span>
                  )}
                </div>

                {/* Real Historical Invocation Metric Strip (from /api/agents/runs) */}
                <div
                  data-mcp-invocation-stat={srv.server_name}
                  className="mt-2.5 flex items-center justify-between rounded-xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-3 py-2 text-[11px]"
                >
                  <span className="text-[var(--text-muted)]">真实调用统计</span>
                  <span className="font-mono tabular-nums text-[var(--text-secondary)]">
                    {formatStatSummary(stat)}
                  </span>
                </div>

                <p className="mt-3 mb-4 min-h-[42px] text-xs leading-relaxed text-[var(--text-secondary)]">
                  {srv.description}
                </p>

                {/* Explicit Offline Impact Callout When Disabled */}
                {!srv.enabled && (
                  <div
                    data-mcp-offline-notice={srv.server_name}
                    className="mb-4 flex items-start gap-2 rounded-xl border border-[var(--semantic-warn-border)] bg-[var(--semantic-warn-soft)] px-3 py-2 text-[11px] leading-relaxed text-amber-800 dark:text-amber-200"
                  >
                    <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                    <span>{meta.offlineImpact}</span>
                  </div>
                )}

                {/* Aligned Interactive Tools Matrix (Click/Enter Opens Portal Contract Popover) */}
                <div className="border-t border-[var(--glass-hairline)] pt-4">
                  <div className="mb-2.5 flex items-center justify-between text-[11px] text-[var(--text-muted)]">
                    <span>暴露工具（点击查看契约）</span>
                    <span className="font-mono tabular-nums">{srv.tools.length} 项</span>
                  </div>
                  <div className="flex min-h-[68px] flex-wrap content-start gap-1.5">
                    {srv.tools.map((tool) => {
                      const contract = getToolContract(srv.server_name, tool);
                      const isWrite =
                        contract.accessMode === "write_requires_approval";
                      const isOpen =
                        activePopover?.serverName === srv.server_name &&
                        activePopover?.toolName === tool;

                      return (
                        <button
                          key={tool}
                          type="button"
                          data-mcp-tool-chip={tool}
                          aria-haspopup="dialog"
                          aria-expanded={isOpen}
                          aria-controls={isOpen ? popoverId : undefined}
                          onClick={(e) =>
                            handleChipClick(srv.server_name, tool, e.currentTarget)
                          }
                          className={cn(
                            "inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 font-mono text-[11px] transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                            isOpen
                              ? "border-[var(--glass-border-strong)] bg-[var(--surface-hover)] text-[var(--text-primary)]"
                              : "border-[var(--glass-hairline)] bg-[var(--glass-code-bg)] text-[var(--text-secondary)] hover:border-[var(--glass-border-strong)] hover:text-[var(--text-primary)]",
                          )}
                        >
                          <span
                            className={cn(
                              "h-1.5 w-1.5 shrink-0 rounded-full",
                              isWrite
                                ? "bg-amber-400/90"
                                : "bg-sky-400/80",
                            )}
                          />
                          <span>{tool}</span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {portalPopover}
    </div>
  );
}
