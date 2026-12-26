import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import {
  Activity,
  AlertCircle,
  Blocks,
  BookOpen,
  CheckCircle2,
  ClipboardCheck,
  Clock,
  Eye,
  EyeOff,
  Globe,
  KeyRound,
  Loader2,
  Lock,
  Pencil,
  Plug,
  Plus,
  RefreshCw,
  ShieldCheck,
  SlidersHorizontal,
  Trash2,
  Wifi,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient, isAbortError } from "../api/client";
import {
  computeFloatingCoords,
  isTriggerOutsideViewport,
  type FloatingCoords,
} from "../lib/floating";
import {
  APPLE_EASE,
  APPLE_POPOVER_TRANSITION,
  appleStaggerDelay,
} from "../lib/motion";
import { cn, formatDateTime } from "../lib/utils";
import type {
  McpDiscoveredToolItem,
  McpHealthStatus,
  McpPermissionMode,
  McpServerName,
  McpServerStatusItem,
  McpTransportType,
  UserRole,
} from "../types/api";
import { useAppleSpotlight } from "./fx/AppleSurface";
import { RippleButton } from "./fx/RippleButton";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "./ui/dialog";
import { Skeleton } from "./ui/skeleton";
import { Switch } from "./ui/switch";

interface McpServersViewProps {
  userRole: UserRole;
  onStatusChanged: () => void;
  onOpenLlmConfig?: () => void;
}

interface ToolParamSpec {
  name: string;
  type: string;
  required: boolean;
  note: string;
}

interface ToolContractMeta {
  server: string;
  accessMode: "read_only" | "write_requires_approval";
  summary: string;
  hitlPolicy: string;
  params: ToolParamSpec[];
  rawSchemaFallback?: string | null;
}

interface InvocationStats {
  calls: number;
  totalLatencyMs: number;
}

interface ActiveToolPopover {
  server: McpServerStatusItem;
  toolName: string;
  triggerEl: HTMLButtonElement;
}

interface ExternalMcpFormState {
  serverName: string;
  displayName: string;
  description: string;
  transport: McpTransportType;
  endpointUrl: string;
  permissionMode: McpPermissionMode;
  authHeaderName: string;
  authToken: string;
  clearAuthToken: boolean;
  enabled: boolean;
}

const POPOVER_WIDTH = 340;
const POPOVER_MAX_HEIGHT = 460;
const RUN_STATS_LIMIT = 15;
const SERVER_NAME_REGEX = /^[a-z0-9][a-z0-9_-]{1,63}$/;

const EMPTY_FORM: ExternalMcpFormState = {
  serverName: "",
  displayName: "",
  description: "",
  transport: "streamable_http",
  endpointUrl: "",
  permissionMode: "read_only",
  authHeaderName: "Authorization",
  authToken: "",
  clearAuthToken: false,
  enabled: true,
};

const BUILTIN_SERVER_META: Record<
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

const TRANSPORT_LABELS: Record<string, string> = {
  builtin: "内置总线",
  streamable_http: "Streamable HTTP",
  http_jsonrpc: "JSON-RPC",
  sse: "SSE",
};

const HEALTH_BADGE_META: Record<
  McpHealthStatus,
  { label: string; dotClass: string; pillClass: string }
> = {
  online: {
    label: "在线",
    dotClass: "bg-emerald-500",
    pillClass:
      "border-emerald-500/25 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
  },
  error: {
    label: "异常",
    dotClass: "bg-rose-500",
    pillClass:
      "border-rose-500/25 bg-rose-500/10 text-rose-700 dark:text-rose-300",
  },
  unknown: {
    label: "未探测",
    dotClass: "bg-zinc-400",
    pillClass:
      "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-muted)]",
  },
};

/**
 * Frozen tool contract specs aligned 1:1 with `src/ind_ops_mas/contracts/mcp_tools.py`.
 */
const BUILTIN_TOOL_CONTRACTS: Record<string, ToolContractMeta> = {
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

function getOwn<T>(
  map: Record<string, T>,
  key: string | null | undefined,
): T | undefined {
  if (!key) return undefined;
  return Object.prototype.hasOwnProperty.call(map, key) ? map[key] : undefined;
}

function isPlainRecord(val: unknown): val is Record<string, unknown> {
  return typeof val === "object" && val !== null && !Array.isArray(val);
}

function maskEndpointUrl(rawUrl: string | null | undefined): string {
  if (!rawUrl) return "—";
  try {
    const parsed = new URL(rawUrl);
    if (parsed.username || parsed.password) {
      parsed.username = "•••";
      parsed.password = "";
    }
    if (parsed.search) {
      parsed.search = "?•••";
    }
    return parsed.toString();
  } catch {
    return rawUrl;
  }
}

function parseJsonSchemaParams(schema: Record<string, unknown>): {
  params: ToolParamSpec[];
  rawFallback: string | null;
} {
  const properties = isPlainRecord(schema.properties) ? schema.properties : null;
  const requiredSet = new Set<string>(
    Array.isArray(schema.required)
      ? schema.required.filter((item): item is string => typeof item === "string")
      : [],
  );

  if (properties && Object.keys(properties).length > 0) {
    const params: ToolParamSpec[] = Object.entries(properties).map(([name, rawProp]) => {
      const prop = isPlainRecord(rawProp) ? rawProp : {};
      const typeVal =
        typeof prop.type === "string"
          ? prop.type
          : Array.isArray(prop.type)
            ? prop.type.join(" | ")
            : Array.isArray(prop.enum)
              ? `enum(${prop.enum.slice(0, 4).join("/")})`
              : "any";
      const desc =
        typeof prop.description === "string" && prop.description.trim()
          ? prop.description.trim()
          : prop.default !== undefined
            ? `默认：${String(prop.default)}`
            : "外部 MCP 工具入参字段";
      return {
        name,
        type: typeVal,
        required: requiredSet.has(name),
        note: desc,
      };
    });
    return { params, rawFallback: null };
  }

  const keys = Object.keys(schema);
  if (keys.length === 0) {
    return { params: [], rawFallback: null };
  }
  return {
    params: [],
    rawFallback: JSON.stringify(schema, null, 2),
  };
}

function getToolContract(
  server: McpServerStatusItem,
  toolName: string,
): ToolContractMeta {
  if (server.is_builtin) {
    const known = getOwn(BUILTIN_TOOL_CONTRACTS, toolName);
    if (known) return known;
  }

  const discovered: McpDiscoveredToolItem | undefined = server.discovered_tools.find(
    (t) => t.name === toolName,
  );
  const isHitlWrite =
    server.permission_mode === "hitl_write" ||
    server.access_level === "read_write_guarded";

  const parsedSchema = discovered
    ? parseJsonSchemaParams(discovered.input_schema)
    : { params: [], rawFallback: null };

  return {
    server: server.server_name,
    accessMode: isHitlWrite ? "write_requires_approval" : "read_only",
    summary:
      discovered?.description?.trim() ||
      `由外部 MCP 服务 ${server.display_name || server.server_name} 动态发现的标准工具。`,
    hitlPolicy: isHitlWrite
      ? "HITL 受控写保护 · 写操作强制拦截进入「人工审批」队列，批准后方通过 SSRF 网关调用外部工具"
      : "只读隔离 · 通过 SSRF 校验网关转发只读外部工具调用，不修改本机核心资产状态",
    params: parsedSchema.params,
    rawSchemaFallback: parsedSchema.rawFallback,
  };
}

function formatStatSummary(stat?: InvocationStats): string {
  if (!stat || stat.calls === 0) return "0 次调用 · 待命";
  const avg = stat.totalLatencyMs / stat.calls;
  return `${stat.calls} 次调用 · 均值 ${avg.toFixed(1)} ms`;
}

export function McpServersView({
  userRole,
  onStatusChanged,
  onOpenLlmConfig,
}: McpServersViewProps) {
  const prefersReduced = useReducedMotion();
  const cardSpotlight = useAppleSpotlight<HTMLDivElement>();
  const isAdmin = userRole === "admin";
  const [servers, setServers] = useState<McpServerStatusItem[]>([]);
  const [serverStats, setServerStats] = useState<Record<string, InvocationStats>>({});
  const [toolStats, setToolStats] = useState<Record<string, InvocationStats>>({});
  const [loading, setLoading] = useState<boolean>(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [togglingServers, setTogglingServers] = useState<Record<string, boolean>>({});
  const [probingServers, setProbingServers] = useState<Record<string, boolean>>({});
  const [probeLatencies, setProbeLatencies] = useState<Record<string, number>>({});
  const [activePopover, setActivePopover] = useState<ActiveToolPopover | null>(null);
  const [popoverCoords, setPopoverCoords] = useState<FloatingCoords | null>(null);

  // Create / Edit External MCP Dialog state
  const [editorOpen, setEditorOpen] = useState<boolean>(false);
  const [editingServer, setEditingServer] = useState<McpServerStatusItem | null>(null);
  const [form, setForm] = useState<ExternalMcpFormState>(EMPTY_FORM);
  const [showAuthToken, setShowAuthToken] = useState<boolean>(false);
  const [submitting, setSubmitting] = useState<boolean>(false);
  const [formError, setFormError] = useState<string | null>(null);

  // Just-created quick probe banner
  const [justCreatedServer, setJustCreatedServer] = useState<{
    serverName: string;
    displayName: string;
  } | null>(null);

  // Delete Confirmation Dialog state
  const [deleteTarget, setDeleteTarget] = useState<McpServerStatusItem | null>(null);
  const [deleting, setDeleting] = useState<boolean>(false);

  const loadAbortRef = useRef<AbortController | null>(null);
  const modalAbortRef = useRef<AbortController | null>(null);
  const toggleAbortMapRef = useRef<Map<string, AbortController>>(new Map());
  const probeAbortMapRef = useRef<Map<string, AbortController>>(new Map());
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const activeTriggerRef = useRef<HTMLButtonElement | null>(null);
  const focusRafRef = useRef<number | null>(null);
  const popoverId = useId();

  useEffect(() => {
    activeTriggerRef.current = activePopover?.triggerEl ?? null;
  }, [activePopover]);

  useEffect(() => {
    const toggleMap = toggleAbortMapRef.current;
    const probeMap = probeAbortMapRef.current;
    return () => {
      loadAbortRef.current?.abort();
      modalAbortRef.current?.abort();
      toggleMap.forEach((ctrl) => ctrl.abort());
      toggleMap.clear();
      probeMap.forEach((ctrl) => ctrl.abort());
      probeMap.clear();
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

              const srvEntry = getOwn(nextServerStats, tc.server_name) ?? {
                calls: 0,
                totalLatencyMs: 0,
              };
              srvEntry.calls += 1;
              srvEntry.totalLatencyMs += latency;
              nextServerStats[tc.server_name] = srvEntry;

              const toolKey = `${tc.server_name}:${tc.tool_name}`;
              const toolEntry = getOwn(nextToolStats, toolKey) ?? {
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

  // --- Portal Tool Contract Popover ---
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
    const measuredHeight = popoverRef.current?.offsetHeight || 268;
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
    server: McpServerStatusItem,
    toolName: string,
    triggerEl: HTMLButtonElement,
  ) => {
    if (
      activePopover &&
      activePopover.server.server_name === server.server_name &&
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
          menuHeight: 268,
          align: "left",
          gap: 8,
          viewportPadding: 12,
          maxMenuHeight: POPOVER_MAX_HEIGHT,
          minMenuWidth: POPOVER_WIDTH,
        }),
      );
    }
    setActivePopover({ server, toolName, triggerEl });
  };

  // --- Hot-Plug Toggle (per server_name lock) ---
  const handleToggle = async (server: McpServerStatusItem, nextEnabled: boolean) => {
    if (!isAdmin) {
      toast.warning("需管理员权限操作 MCP 热插拔。");
      return;
    }
    const name = server.server_name;
    if (getOwn(togglingServers, name)) return;

    const controller = new AbortController();
    toggleAbortMapRef.current.set(name, controller);
    setTogglingServers((prev) => ({ ...prev, [name]: true }));
    try {
      const res = await apiClient.toggleMcpServer(name, nextEnabled, {
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      toast.success(`${res.server_name} 已${res.enabled ? "启用" : "停用"}`, {
        description: res.enabled
          ? "权限网关已恢复工具调度。"
          : "依赖调用将返回 503 MCP_SERVER_DISABLED。",
      });
      await loadServersAndStats(false);
      onStatusChanged();
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error("切换 MCP 服务状态失败");
      }
    } finally {
      if (toggleAbortMapRef.current.get(name) === controller) {
        toggleAbortMapRef.current.delete(name);
      }
      if (!controller.signal.aborted) {
        setTogglingServers((prev) => {
          const next = { ...prev };
          delete next[name];
          return next;
        });
      }
    }
  };

  // --- Probe External MCP Connectivity & Tool Discovery ---
  const handleTestServer = useCallback(
    async (serverName: string) => {
      if (!isAdmin) {
        toast.warning("需管理员权限执行外部 MCP 连通探测。");
        return;
      }
      if (getOwn(probingServers, serverName)) return;

      const controller = new AbortController();
      probeAbortMapRef.current.set(serverName, controller);
      setProbingServers((prev) => ({ ...prev, [serverName]: true }));
      try {
        const res = await apiClient.testMcpServer(serverName, {
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        setProbeLatencies((prev) => ({ ...prev, [serverName]: res.latency_ms }));
        setJustCreatedServer((prev) =>
          prev?.serverName === serverName ? null : prev,
        );
        if (res.ok) {
          toast.success(
            `${serverName} 连通探活成功（${res.latency_ms.toFixed(0)} ms）`,
            {
              description: `已自动发现 ${res.discovered_tools.length} 项外部工具。`,
            },
          );
        } else {
          toast.error(`${serverName} 连通探活失败`, {
            description: res.message,
          });
        }
        await loadServersAndStats(false);
        onStatusChanged();
      } catch (err) {
        if (controller.signal.aborted || isAbortError(err)) return;
        const msg =
          err instanceof ApiClientError
            ? `[${err.errorCode}] ${err.message}`
            : err instanceof Error
              ? err.message
              : "连通探测请求失败";
        toast.error(msg);
      } finally {
        if (probeAbortMapRef.current.get(serverName) === controller) {
          probeAbortMapRef.current.delete(serverName);
        }
        if (!controller.signal.aborted) {
          setProbingServers((prev) => {
            const next = { ...prev };
            delete next[serverName];
            return next;
          });
        }
      }
    },
    [isAdmin, loadServersAndStats, onStatusChanged, probingServers],
  );

  // --- Create / Edit Dialog Lifecycle ---
  const closeEditorDialog = useCallback(() => {
    modalAbortRef.current?.abort();
    modalAbortRef.current = null;
    setEditorOpen(false);
    setEditingServer(null);
    setSubmitting(false);
    setShowAuthToken(false);
    setFormError(null);
    setForm(EMPTY_FORM);
  }, []);

  const openCreateDialog = () => {
    if (!isAdmin) return;
    setEditingServer(null);
    setForm(EMPTY_FORM);
    setShowAuthToken(false);
    setFormError(null);
    setEditorOpen(true);
  };

  const openEditDialog = (server: McpServerStatusItem) => {
    if (!isAdmin || server.is_builtin) return;
    setEditingServer(server);
    setForm({
      serverName: server.server_name,
      displayName: server.display_name || server.server_name,
      description: server.description || "",
      transport:
        server.transport === "http_jsonrpc" ||
        server.transport === "sse" ||
        server.transport === "streamable_http"
          ? server.transport
          : "streamable_http",
      endpointUrl: server.endpoint_url || "",
      permissionMode:
        server.permission_mode === "hitl_write" ? "hitl_write" : "read_only",
      authHeaderName: server.auth_header_name || "Authorization",
      authToken: "",
      clearAuthToken: false,
      enabled: server.enabled,
    });
    setShowAuthToken(false);
    setFormError(null);
    setEditorOpen(true);
  };

  const handleSubmitEditor = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!isAdmin || submitting) return;

    const cleanName = form.serverName.trim();
    const cleanDisplay = form.displayName.trim();
    const cleanUrl = form.endpointUrl.trim();
    const cleanHeader = form.authHeaderName.trim() || "Authorization";
    const cleanToken = form.authToken.trim();

    if (!editingServer && !SERVER_NAME_REGEX.test(cleanName)) {
      setFormError(
        "服务标识须以小写字母或数字开头，长度 2~64，仅允许小写字母、数字、连字符(-)与下划线(_)。",
      );
      return;
    }
    if (cleanDisplay.length < 2) {
      setFormError("展示名称至少需要 2 个字符。");
      return;
    }
    if (!/^https?:\/\/\S+/i.test(cleanUrl)) {
      setFormError("端点 URL 须以 http:// 或 https:// 开头。");
      return;
    }

    modalAbortRef.current?.abort();
    const controller = new AbortController();
    modalAbortRef.current = controller;

    setSubmitting(true);
    setFormError(null);

    try {
      if (editingServer) {
        await apiClient.updateCustomMcpServer(
          editingServer.server_name,
          {
            display_name: cleanDisplay,
            description: form.description.trim(),
            transport: form.transport,
            endpoint_url: cleanUrl,
            permission_mode: form.permissionMode,
            auth_header_name: cleanHeader,
            auth_token: !form.clearAuthToken && cleanToken ? cleanToken : null,
            clear_auth_token: form.clearAuthToken,
            enabled: form.enabled,
          },
          { signal: controller.signal },
        );
        if (controller.signal.aborted) return;
        const targetName = editingServer.server_name;
        closeEditorDialog();
        toast.success(`外部 MCP 服务 ${targetName} 配置已更新`);
        await loadServersAndStats(false);
        onStatusChanged();
      } else {
        const created = await apiClient.createCustomMcpServer(
          {
            server_name: cleanName,
            display_name: cleanDisplay,
            description: form.description.trim(),
            transport: form.transport,
            endpoint_url: cleanUrl,
            permission_mode: form.permissionMode,
            auth_header_name: cleanHeader,
            auth_token: cleanToken || null,
            enabled: form.enabled,
          },
          { signal: controller.signal },
        );
        if (controller.signal.aborted) return;
        closeEditorDialog();
        setJustCreatedServer({
          serverName: created.server_name,
          displayName: created.display_name || created.server_name,
        });
        toast.success(`已接入外部 MCP：${created.server_name}`, {
          description: "点击「立即连通探测」完成握手并自动发现外部工具。",
          action: {
            label: "立即连通探测",
            onClick: () => void handleTestServer(created.server_name),
          },
        });
        await loadServersAndStats(false);
        onStatusChanged();
      }
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "保存外部 MCP 配置失败";
      setFormError(msg);
      toast.error(msg);
    } finally {
      if (modalAbortRef.current === controller) {
        modalAbortRef.current = null;
      }
      if (!controller.signal.aborted) {
        setSubmitting(false);
      }
    }
  };

  // --- Delete External MCP ---
  const closeDeleteDialog = useCallback(() => {
    modalAbortRef.current?.abort();
    modalAbortRef.current = null;
    setDeleteTarget(null);
    setDeleting(false);
  }, []);

  const handleConfirmDelete = async () => {
    if (!deleteTarget || deleting) return;
    modalAbortRef.current?.abort();
    const controller = new AbortController();
    modalAbortRef.current = controller;

    const targetName = deleteTarget.server_name;
    setDeleting(true);
    try {
      await apiClient.deleteCustomMcpServer(targetName, {
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      if (activePopover?.server.server_name === targetName) {
        closePopover(false);
      }
      setJustCreatedServer((prev) =>
        prev?.serverName === targetName ? null : prev,
      );
      closeDeleteDialog();
      toast.success(`已移除外部 MCP 服务：${targetName}`);
      await loadServersAndStats(false);
      onStatusChanged();
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "删除外部 MCP 服务失败";
      toast.error(msg);
    } finally {
      if (modalAbortRef.current === controller) {
        modalAbortRef.current = null;
      }
      if (!controller.signal.aborted) {
        setDeleting(false);
      }
    }
  };

  const builtinServers = useMemo(
    () => servers.filter((s) => s.is_builtin),
    [servers],
  );
  const externalServers = useMemo(
    () => servers.filter((s) => !s.is_builtin),
    [servers],
  );

  const onlineCount = servers.filter((s) => s.enabled).length;
  const activeContract = activePopover
    ? getToolContract(activePopover.server, activePopover.toolName)
    : null;
  const activeToolStat = activePopover
    ? getOwn(
        toolStats,
        `${activePopover.server.server_name}:${activePopover.toolName}`,
      )
    : undefined;

  // --- Portal Tool Contract Popover ---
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
                initial={
                  prefersReduced
                    ? { opacity: 0 }
                    : {
                        opacity: 0,
                        y: popoverCoords.side === "bottom" ? -4 : 4,
                        scale: 0.97,
                      }
                }
                animate={{
                  opacity: 1,
                  y: 0,
                  scale: 1,
                  transition: prefersReduced
                    ? { duration: 0.1 }
                    : APPLE_POPOVER_TRANSITION.enter,
                }}
                exit={
                  prefersReduced
                    ? { opacity: 0, transition: { duration: 0.08 } }
                    : {
                        opacity: 0,
                        y: popoverCoords.side === "bottom" ? -3 : 3,
                        scale: 0.97,
                        transition: APPLE_POPOVER_TRANSITION.exit,
                      }
                }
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
                    <div className="mt-0.5 flex items-center gap-1.5 font-mono text-[10.5px] text-[var(--text-muted)]">
                      <span className="truncate">
                        {activePopover.server.server_name}
                      </span>
                      <span>·</span>
                      <span>
                        {activePopover.server.is_builtin ? "内置核心" : "外部 MCP"}
                      </span>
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
                    入参 Schema
                  </div>
                  {activeContract.params.length > 0 ? (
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
                  ) : activeContract.rawSchemaFallback ? (
                    <pre className="m-0 max-h-36 overflow-auto rounded-lg border border-[var(--glass-hairline)] bg-[var(--glass-code-bg)] p-2 font-mono text-[10.5px] text-[var(--text-secondary)]">
                      {activeContract.rawSchemaFallback}
                    </pre>
                  ) : (
                    <div className="text-[11px] text-[var(--text-muted)]">
                      无额外必填入参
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
      {/* Minimal Editorial Header + Admin Extension Actions */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="text-[10.5px] font-medium uppercase tracking-[0.2em] text-[var(--text-muted)]">
            MODEL CONTEXT PROTOCOL · OPEN EXTENSIONS
          </div>
          <h2 className="mt-1 text-2xl font-semibold tracking-tight text-[var(--text-primary)]">
            MCP 热插拔模块
          </h2>
        </div>

        <div className="flex flex-wrap items-center gap-2">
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
            className="flex h-8 w-8 items-center justify-center rounded-full text-[var(--text-muted)] hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
          </button>

          {isAdmin && onOpenLlmConfig && (
            <RippleButton
              variant="glass"
              size="sm"
              data-mcp-open-llm-btn="true"
              onClick={onOpenLlmConfig}
            >
              <SlidersHorizontal className="h-3.5 w-3.5" />
              <span>大模型配置</span>
            </RippleButton>
          )}

          {isAdmin && (
            <RippleButton
              variant="apple"
              size="sm"
              data-add-external-mcp-btn="true"
              onClick={openCreateDialog}
              className="font-semibold"
            >
              <Plus className="h-3.5 w-3.5" />
              <span>接入外部 MCP</span>
            </RippleButton>
          )}
        </div>
      </div>

      {!isAdmin && (
        <div
          data-mcp-readonly-notice="true"
          className="flex items-center gap-2 rounded-2xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-4 py-2.5 text-xs text-[var(--text-secondary)]"
        >
          <Lock className="h-3.5 w-3.5 shrink-0 text-[var(--text-muted)]" />
          <span>
            需管理员权限操作 MCP 热插拔、增删外部 MCP 或配置在线大模型；当前角色可查阅全部工具契约与真实调用统计。
          </span>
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

      {/* One-Click Probe Callout Right After Adding an External MCP */}
      {justCreatedServer && isAdmin && (
        <div
          data-just-created-probe-banner="true"
          className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[var(--semantic-ok-border)] bg-[var(--semantic-ok-soft)] px-4 py-3 text-xs"
        >
          <div className="flex items-center gap-2 text-emerald-900 dark:text-emerald-100">
            <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
            <span>
              外部 MCP 服务{" "}
              <strong className="font-mono">{justCreatedServer.serverName}</strong>{" "}
              （{justCreatedServer.displayName}）已创建，可立即执行握手探测并拉取外部工具清单。
            </span>
          </div>
          <div className="flex items-center gap-2">
            <RippleButton
              variant="apple"
              size="xs"
              data-quick-probe-created-btn="true"
              disabled={Boolean(getOwn(probingServers, justCreatedServer.serverName))}
              onClick={() => void handleTestServer(justCreatedServer.serverName)}
            >
              {getOwn(probingServers, justCreatedServer.serverName) ? (
                <>
                  <Loader2 className="h-3 w-3 animate-spin" />
                  <span>探测中…</span>
                </>
              ) : (
                <>
                  <Wifi className="h-3 w-3" />
                  <span>立即连通探测 &amp; 发现工具</span>
                </>
              )}
            </RippleButton>
            <button
              type="button"
              aria-label="关闭提示"
              onClick={() => setJustCreatedServer(null)}
              className="flex h-6 w-6 items-center justify-center rounded-full text-emerald-800/70 hover:bg-emerald-500/15 dark:text-emerald-200/70 cursor-pointer"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}

      {/* ================================================================
          SECTION 1: Built-In Core MCP Gateways (3 Equal-Height Cards)
         ================================================================ */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <h3 className="m-0 text-xs font-semibold uppercase tracking-[0.14em] text-[var(--text-muted)]">
              内置核心 MCP 服务
            </h3>
            <span className="rounded-full border border-[var(--glass-hairline)] bg-[var(--glass-pill-bg)] px-2 py-0.5 font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
              {builtinServers.length || 3}
            </span>
          </div>
          <span className="text-[11px] text-[var(--text-muted)]">
            支持热插拔停用与契约检查 · 不可删除
          </span>
        </div>

        {loading && servers.length === 0 ? (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            {[0, 1, 2].map((i) => (
              <Skeleton key={i} className="h-[312px] rounded-2xl" />
            ))}
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3 items-stretch">
            {builtinServers.map((srv, idx) => {
              const meta = getOwn(BUILTIN_SERVER_META, srv.server_name) ?? {
                title: srv.display_name || srv.server_name,
                icon: Blocks,
                offlineImpact: "已离线：该内置服务已通过热插拔开关停用。",
              };
              const ServerIcon = meta.icon;
              const isBusy = Boolean(getOwn(togglingServers, srv.server_name));
              const isReadOnly = srv.access_level === "read_only";
              const stat = getOwn(serverStats, srv.server_name);

              return (
                <motion.div
                  key={srv.server_name}
                  initial={prefersReduced ? false : { opacity: 0, y: 10 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{
                    duration: 0.26,
                    delay: appleStaggerDelay(idx, 0.035),
                    ease: APPLE_EASE,
                  }}
                  onPointerMove={cardSpotlight.onPointerMove}
                  onPointerLeave={cardSpotlight.onPointerLeave}
                  data-apple-surface="true"
                  data-mcp-server-card={srv.server_name}
                  data-builtin="true"
                  data-enabled={srv.enabled ? "true" : "false"}
                  className={cn(
                    "apple-surface liquid-glass-elevated relative flex h-full flex-col overflow-hidden rounded-2xl p-6 shadow-[inset_0_1px_0_rgba(255,255,255,0.06)] transition-[opacity,border-color] duration-200",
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
                        <div className="flex items-center gap-1.5">
                          <span className="truncate font-mono text-sm font-semibold text-[var(--text-primary)]">
                            {srv.server_name}
                          </span>
                        </div>
                        <div className="mt-0.5 flex items-center gap-1.5 text-xs text-[var(--text-muted)]">
                          <span className="truncate">{meta.title}</span>
                          <span className="shrink-0 rounded-full border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-1.5 py-[1px] text-[9.5px] font-medium text-[var(--text-secondary)]">
                            内置核心
                          </span>
                        </div>
                      </div>
                    </div>

                    <Switch
                      checked={srv.enabled}
                      disabled={isBusy || !isAdmin}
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

                  {/* Real Historical Invocation Metric Strip */}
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

                  {/* Aligned Interactive Tools Matrix */}
                  <div className="mt-auto border-t border-[var(--glass-hairline)] pt-4">
                    <div className="mb-2.5 flex items-center justify-between text-[11px] text-[var(--text-muted)]">
                      <span>暴露工具（点击查看契约）</span>
                      <span className="font-mono tabular-nums">{srv.tools.length} 项</span>
                    </div>
                    <div className="flex min-h-[68px] flex-wrap content-start gap-1.5">
                      {srv.tools.map((tool) => {
                        const contract = getToolContract(srv, tool);
                        const isWrite =
                          contract.accessMode === "write_requires_approval";
                        const isOpen =
                          activePopover?.server.server_name === srv.server_name &&
                          activePopover?.toolName === tool;

                        return (
                          <button
                            key={tool}
                            type="button"
                            data-mcp-tool-chip={tool}
                            aria-haspopup="dialog"
                            aria-expanded={isOpen}
                            aria-controls={isOpen ? popoverId : undefined}
                            onClick={(e) => handleChipClick(srv, tool, e.currentTarget)}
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
                                isWrite ? "bg-amber-400/90" : "bg-sky-400/80",
                              )}
                            />
                            <span>{tool}</span>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                </motion.div>
              );
            })}
          </div>
        )}
      </section>

      {/* ================================================================
          SECTION 2: External Custom MCP Extensions (CRUD + Live Probe)
         ================================================================ */}
      <section className="space-y-3 pt-1">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h3 className="m-0 text-xs font-semibold uppercase tracking-[0.14em] text-[var(--text-muted)]">
              外部自定义 MCP 扩展
            </h3>
            <span className="rounded-full border border-[var(--glass-hairline)] bg-[var(--glass-pill-bg)] px-2 py-0.5 font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
              {externalServers.length}
            </span>
          </div>
          <span className="text-[11px] text-[var(--text-muted)]">
            SSRF 安全网关校验 · Encrypt-then-MAC 鉴权加密 · HITL 写保护
          </span>
        </div>

        {externalServers.length === 0 ? (
          <div
            data-external-mcp-empty="true"
            className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-[var(--glass-border)] bg-[var(--glass-subtle-bg)] px-6 py-10 text-center"
          >
            <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-muted)]">
              <Plug className="h-4 w-4" />
            </div>
            <p className="mt-3 mb-0 text-sm font-medium text-[var(--text-primary)]">
              尚未接入外部自定义 MCP 服务
            </p>
            <p className="mt-1 mb-0 max-w-md text-xs leading-relaxed text-[var(--text-muted)]">
              支持自由接入第三方 Streamable HTTP / JSON-RPC / SSE MCP Server（如 MES、ERP、备件库存或 PLC 网关），自动握手发现工具并受 HITL 审批护栏保护。
            </p>
            {isAdmin && (
              <RippleButton
                variant="glass"
                size="sm"
                onClick={openCreateDialog}
                className="mt-4"
              >
                <Plus className="h-3.5 w-3.5" />
                <span>接入首个外部 MCP</span>
              </RippleButton>
            )}
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 items-stretch">
            {externalServers.map((srv, idx) => {
              const isToggling = Boolean(getOwn(togglingServers, srv.server_name));
              const isProbing = Boolean(getOwn(probingServers, srv.server_name));
              const isHitlWrite =
                srv.permission_mode === "hitl_write" ||
                srv.access_level === "read_write_guarded";
              const transportLabel =
                getOwn(TRANSPORT_LABELS, srv.transport) ?? srv.transport;
              const healthBadge =
                getOwn(HEALTH_BADGE_META, srv.last_health_status) ??
                HEALTH_BADGE_META.unknown;
              const latencyMs = getOwn(probeLatencies, srv.server_name);
              const discoveredToolNames =
                srv.discovered_tools.length > 0
                  ? srv.discovered_tools.map((t) => t.name)
                  : srv.tools;

              return (
                <motion.div
                  key={srv.server_name}
                  initial={prefersReduced ? false : { opacity: 0, y: 10 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{
                    duration: 0.26,
                    delay: appleStaggerDelay(idx, 0.035),
                    ease: APPLE_EASE,
                  }}
                  onPointerMove={cardSpotlight.onPointerMove}
                  onPointerLeave={cardSpotlight.onPointerLeave}
                  data-apple-surface="true"
                  data-mcp-server-card={srv.server_name}
                  data-builtin="false"
                  data-enabled={srv.enabled ? "true" : "false"}
                  data-health-status={srv.last_health_status}
                  className={cn(
                    "apple-surface liquid-glass-elevated relative flex h-full flex-col overflow-hidden rounded-2xl p-5 sm:p-6 shadow-[inset_0_1px_0_rgba(255,255,255,0.06)] transition-[opacity,border-color] duration-200",
                    !srv.enabled && "opacity-70 saturate-[0.65]",
                  )}
                >
                  {/* Top Accent Rail */}
                  <div
                    aria-hidden="true"
                    className="pointer-events-none absolute inset-x-0 top-0 h-[2px] overflow-hidden bg-transparent"
                  >
                    {srv.enabled ? (
                      <div
                        className={cn(
                          "h-full w-full opacity-40",
                          srv.last_health_status === "error"
                            ? "bg-rose-400"
                            : isHitlWrite
                              ? "bg-amber-400"
                              : "bg-emerald-400",
                        )}
                      />
                    ) : (
                      <div className="h-full w-full border-t border-dashed border-[var(--glass-border-strong)] opacity-60" />
                    )}
                  </div>

                  {/* Header: Display Name + Server Name + Switch */}
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex items-center gap-3 min-w-0">
                      <div
                        className={cn(
                          "flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-[var(--glass-border)] bg-[var(--glass-pill-bg)]",
                          srv.enabled
                            ? "text-[var(--text-primary)]"
                            : "text-[var(--text-muted)]",
                        )}
                      >
                        <Globe className="h-4 w-4" />
                      </div>
                      <div className="min-w-0">
                        <div className="truncate text-sm font-semibold text-[var(--text-primary)]">
                          {srv.display_name || srv.server_name}
                        </div>
                        <div className="mt-0.5 truncate font-mono text-[11px] text-[var(--text-muted)]">
                          {srv.server_name}
                        </div>
                      </div>
                    </div>

                    <Switch
                      checked={srv.enabled}
                      disabled={isToggling || !isAdmin}
                      data-mcp-switch={srv.server_name}
                      aria-label={`切换 ${srv.server_name} 热插拔状态`}
                      onCheckedChange={(checked) => void handleToggle(srv, checked)}
                    />
                  </div>

                  {/* Badges Row: External + Transport + Permission + Health */}
                  <div className="mt-3.5 flex flex-wrap items-center gap-1.5">
                    <span className="inline-flex items-center gap-1 rounded-full border border-violet-500/25 bg-violet-500/10 px-2 py-0.5 text-[10.5px] font-medium text-violet-700 dark:text-violet-300">
                      外部 MCP
                    </span>
                    <span className="inline-flex items-center rounded-full border border-[var(--glass-hairline)] bg-[var(--glass-pill-bg)] px-2 py-0.5 font-mono text-[10px] text-[var(--text-secondary)]">
                      {transportLabel}
                    </span>
                    {isHitlWrite ? (
                      <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/25 bg-amber-500/10 px-2 py-0.5 text-[10.5px] font-medium text-amber-700 dark:text-amber-300">
                        <ShieldCheck className="h-2.5 w-2.5" />
                        HITL 受控写
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 rounded-full border border-sky-500/20 bg-sky-500/10 px-2 py-0.5 text-[10.5px] font-medium text-sky-700 dark:text-sky-300">
                        <Lock className="h-2.5 w-2.5" />
                        只读隔离
                      </span>
                    )}
                    <span
                      data-external-health-badge={srv.server_name}
                      className={cn(
                        "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10.5px] font-medium",
                        healthBadge.pillClass,
                      )}
                    >
                      <span
                        className={cn("h-1.5 w-1.5 rounded-full", healthBadge.dotClass)}
                      />
                      <span>{healthBadge.label}</span>
                      {latencyMs !== undefined && (
                        <span className="font-mono text-[10px] tabular-nums opacity-85">
                          {latencyMs.toFixed(0)}ms
                        </span>
                      )}
                    </span>
                  </div>

                  {srv.description && (
                    <p className="mt-3 mb-0 text-xs leading-relaxed text-[var(--text-secondary)]">
                      {srv.description}
                    </p>
                  )}

                  {/* Masked Endpoint URL + Auth Header Mask + Last Health Summary */}
                  <div className="mt-3 space-y-1.5 rounded-xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-3 py-2.5 text-[11px]">
                    <div className="flex items-center justify-between gap-2">
                      <span className="shrink-0 text-[var(--text-muted)]">端点 URL</span>
                      <span
                        title={maskEndpointUrl(srv.endpoint_url)}
                        className="truncate font-mono text-[11px] text-[var(--text-primary)]"
                      >
                        {maskEndpointUrl(srv.endpoint_url)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="shrink-0 text-[var(--text-muted)]">鉴权凭据</span>
                      <span className="inline-flex items-center gap-1 truncate font-mono text-[11px] text-[var(--text-secondary)]">
                        {srv.auth_configured ? (
                          <>
                            <KeyRound className="h-3 w-3 shrink-0 text-emerald-500" />
                            <span>
                              已配置认证头 · {srv.auth_token_mask || "••••"}
                            </span>
                          </>
                        ) : (
                          <span className="text-[var(--text-muted)]">未配置认证头</span>
                        )}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="shrink-0 text-[var(--text-muted)]">最近探测</span>
                      <span className="truncate font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
                        {srv.last_checked_at
                          ? formatDateTime(srv.last_checked_at)
                          : "尚未探测"}
                      </span>
                    </div>
                    {srv.last_health_message && (
                      <div
                        className={cn(
                          "border-t border-[var(--glass-hairline)] pt-1.5 text-[11px] leading-snug",
                          srv.last_health_status === "error"
                            ? "text-rose-600 dark:text-rose-400"
                            : "text-[var(--text-secondary)]",
                        )}
                      >
                        {srv.last_health_message}
                      </div>
                    )}
                  </div>

                  {/* Discovered External Tools Matrix */}
                  <div className="mt-4 border-t border-[var(--glass-hairline)] pt-3.5">
                    <div className="mb-2 flex items-center justify-between text-[11px] text-[var(--text-muted)]">
                      <span>已发现外部工具（点击查看契约）</span>
                      <span className="font-mono tabular-nums">
                        {discoveredToolNames.length} 项
                      </span>
                    </div>
                    {discoveredToolNames.length === 0 ? (
                      <div className="rounded-xl border border-dashed border-[var(--glass-hairline)] px-3 py-2.5 text-[11px] text-[var(--text-muted)]">
                        尚未发现外部工具，点击下方「连通探测」自动执行 initialize + tools/list 握手。
                      </div>
                    ) : (
                      <div className="flex flex-wrap gap-1.5">
                        {discoveredToolNames.map((tool) => {
                          const isOpen =
                            activePopover?.server.server_name === srv.server_name &&
                            activePopover?.toolName === tool;
                          return (
                            <button
                              key={tool}
                              type="button"
                              data-mcp-tool-chip={tool}
                              data-external-tool-chip={`${srv.server_name}:${tool}`}
                              aria-haspopup="dialog"
                              aria-expanded={isOpen}
                              aria-controls={isOpen ? popoverId : undefined}
                              onClick={(e) => handleChipClick(srv, tool, e.currentTarget)}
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
                                  isHitlWrite ? "bg-amber-400/90" : "bg-emerald-400/85",
                                )}
                              />
                              <span>{tool}</span>
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>

                  {/* Admin Action Strip: Probe + Edit + Delete */}
                  {isAdmin && (
                    <div className="mt-auto pt-4">
                      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--glass-hairline)] pt-3.5">
                        <RippleButton
                          variant="glass"
                          size="xs"
                          disabled={isProbing}
                          data-mcp-test-btn={srv.server_name}
                          onClick={() => void handleTestServer(srv.server_name)}
                        >
                          {isProbing ? (
                            <>
                              <Loader2 className="h-3 w-3 animate-spin" />
                              <span>探测中…</span>
                            </>
                          ) : (
                            <>
                              <Wifi className="h-3 w-3" />
                              <span>连通探测</span>
                            </>
                          )}
                        </RippleButton>

                        <div className="flex items-center gap-1.5">
                          <RippleButton
                            variant="ghost"
                            size="xs"
                            data-mcp-edit-btn={srv.server_name}
                            onClick={() => openEditDialog(srv)}
                          >
                            <Pencil className="h-3 w-3" />
                            <span>编辑</span>
                          </RippleButton>
                          <RippleButton
                            variant="reject"
                            size="xs"
                            data-mcp-delete-btn={srv.server_name}
                            onClick={() => setDeleteTarget(srv)}
                          >
                            <Trash2 className="h-3 w-3" />
                            <span>删除</span>
                          </RippleButton>
                        </div>
                      </div>
                    </div>
                  )}
                </motion.div>
              );
            })}
          </div>
        )}
      </section>

      {/* ================================================================
          CREATE / EDIT EXTERNAL MCP DIALOG (Scrollable, 1280x720 Zero Clipping)
         ================================================================ */}
      <Dialog
        open={editorOpen}
        onOpenChange={(nextOpen) => {
          if (!nextOpen) closeEditorDialog();
        }}
      >
        <DialogContent
          data-external-mcp-dialog="true"
          className="w-[min(94vw,600px)] max-w-[600px] p-0 overflow-hidden"
        >
          <form
            onSubmit={(e) => void handleSubmitEditor(e)}
            className="flex max-h-[88vh] flex-col"
          >
            {/* Fixed Dialog Header */}
            <div className="shrink-0 border-b border-[var(--glass-hairline)] px-6 pt-5 pb-4 pr-14">
              <DialogTitle className="text-[16px] font-semibold">
                {editingServer ? "编辑外部 MCP 服务" : "接入外部 MCP 服务"}
              </DialogTitle>
              <DialogDescription className="mt-1 text-[11.5px]">
                注册符合 MCP JSON-RPC 2.0 规范的外部服务，自动经 SSRF 安全网关校验与加密凭据存储。
              </DialogDescription>
            </div>

            {/* Scrollable Body */}
            <div
              data-external-mcp-scroll="true"
              className="min-h-0 flex-1 overflow-y-auto px-6 py-4 space-y-4"
            >
              {formError && (
                <div className="flex items-start gap-2 rounded-xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-200">
                  <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                  <span>{formError}</span>
                </div>
              )}

              <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
                <label className="block space-y-1.5">
                  <span className="block text-xs font-medium text-[var(--text-secondary)]">
                    服务标识（server_name）*
                  </span>
                  <input
                    type="text"
                    required
                    readOnly={Boolean(editingServer)}
                    disabled={submitting}
                    data-mcp-form-server-name="true"
                    value={form.serverName}
                    onChange={(e) =>
                      setForm((prev) => ({ ...prev, serverName: e.target.value }))
                    }
                    placeholder="mes-inventory-mcp"
                    className={cn(
                      "h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 font-mono text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none",
                      editingServer && "cursor-not-allowed opacity-65",
                    )}
                  />
                  <span className="block text-[10.5px] text-[var(--text-muted)]">
                    {editingServer
                      ? "服务标识创建后不可修改"
                      : "小写字母/数字开头，允许 - 与 _（2~64 字符）"}
                  </span>
                </label>

                <label className="block space-y-1.5">
                  <span className="block text-xs font-medium text-[var(--text-secondary)]">
                    展示名称（display_name）*
                  </span>
                  <input
                    type="text"
                    required
                    disabled={submitting}
                    data-mcp-form-display-name="true"
                    value={form.displayName}
                    onChange={(e) =>
                      setForm((prev) => ({ ...prev, displayName: e.target.value }))
                    }
                    placeholder="MES 备件库存服务"
                    className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                  />
                </label>
              </div>

              <label className="block space-y-1.5">
                <span className="block text-xs font-medium text-[var(--text-secondary)]">
                  服务用途描述
                </span>
                <textarea
                  rows={2}
                  maxLength={1000}
                  disabled={submitting}
                  data-mcp-form-description="true"
                  value={form.description}
                  onChange={(e) =>
                    setForm((prev) => ({ ...prev, description: e.target.value }))
                  }
                  placeholder="说明该外部 MCP 提供的工业数据或受控操作能力…"
                  className="w-full resize-none rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 py-2 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                />
              </label>

              <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-[180px_1fr]">
                <label className="block space-y-1.5">
                  <span className="block text-xs font-medium text-[var(--text-secondary)]">
                    传输协议 *
                  </span>
                  <select
                    disabled={submitting}
                    data-mcp-form-transport="true"
                    value={form.transport}
                    onChange={(e) =>
                      setForm((prev) => ({
                        ...prev,
                        transport: e.target.value as McpTransportType,
                      }))
                    }
                    className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                  >
                    <option value="streamable_http">Streamable HTTP</option>
                    <option value="http_jsonrpc">HTTP JSON-RPC</option>
                    <option value="sse">SSE</option>
                  </select>
                </label>

                <label className="block space-y-1.5">
                  <span className="block text-xs font-medium text-[var(--text-secondary)]">
                    端点 URL（endpoint_url）*
                  </span>
                  <input
                    type="url"
                    required
                    disabled={submitting}
                    data-mcp-form-endpoint="true"
                    value={form.endpointUrl}
                    onChange={(e) =>
                      setForm((prev) => ({ ...prev, endpointUrl: e.target.value }))
                    }
                    placeholder="https://mcp.example.com/rpc"
                    className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 font-mono text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                  />
                </label>
              </div>

              {/* Permission Mode Cards */}
              <div className="space-y-1.5">
                <span className="block text-xs font-medium text-[var(--text-secondary)]">
                  权限与写保护策略 *
                </span>
                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                  <button
                    type="button"
                    disabled={submitting}
                    data-mcp-perm-option="read_only"
                    onClick={() =>
                      setForm((prev) => ({ ...prev, permissionMode: "read_only" }))
                    }
                    className={cn(
                      "rounded-xl border p-3 text-left transition-[background-color,border-color] duration-150 cursor-pointer",
                      form.permissionMode === "read_only"
                        ? "border-sky-500/45 bg-sky-500/10"
                        : "border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] hover:border-[var(--glass-border-strong)]",
                    )}
                  >
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-[var(--text-primary)]">
                      <Lock className="h-3.5 w-3.5 text-sky-500" />
                      <span>只读隔离（read_only）</span>
                    </div>
                    <p className="mt-1 mb-0 text-[11px] leading-relaxed text-[var(--text-muted)]">
                      适用于查询外部库存、台账、工艺参数等无副作用只读调用。
                    </p>
                  </button>

                  <button
                    type="button"
                    disabled={submitting}
                    data-mcp-perm-option="hitl_write"
                    onClick={() =>
                      setForm((prev) => ({ ...prev, permissionMode: "hitl_write" }))
                    }
                    className={cn(
                      "rounded-xl border p-3 text-left transition-[background-color,border-color] duration-150 cursor-pointer",
                      form.permissionMode === "hitl_write"
                        ? "border-amber-500/45 bg-amber-500/10"
                        : "border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] hover:border-[var(--glass-border-strong)]",
                    )}
                  >
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-[var(--text-primary)]">
                      <ShieldCheck className="h-3.5 w-3.5 text-amber-500" />
                      <span>HITL 受控写（hitl_write）</span>
                    </div>
                    <p className="mt-1 mb-0 text-[11px] leading-relaxed text-[var(--text-muted)]">
                      写操作必经「人工审批」队列二次确认，批准后方调用远程工具。
                    </p>
                  </button>
                </div>
              </div>

              {/* Optional Authentication Header & Token */}
              <div className="space-y-3 rounded-2xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] p-3.5">
                <div className="flex items-center justify-between text-xs">
                  <span className="font-medium text-[var(--text-primary)]">
                    鉴权请求头（可选）
                  </span>
                  <span className="text-[10.5px] text-[var(--text-muted)]">
                    Token 经 Encrypt-then-MAC 加密存储
                  </span>
                </div>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-[170px_1fr]">
                  <label className="block space-y-1">
                    <span className="block text-[11px] text-[var(--text-muted)]">
                      Header 名称
                    </span>
                    <input
                      type="text"
                      disabled={submitting}
                      data-mcp-form-auth-header="true"
                      value={form.authHeaderName}
                      onChange={(e) =>
                        setForm((prev) => ({
                          ...prev,
                          authHeaderName: e.target.value,
                        }))
                      }
                      placeholder="Authorization"
                      className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 font-mono text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                    />
                  </label>

                  <div className="space-y-1">
                    <span className="block text-[11px] text-[var(--text-muted)]">
                      鉴权 Token
                    </span>
                    <div className="relative">
                      <input
                        type={showAuthToken ? "text" : "password"}
                        autoComplete="new-password"
                        spellCheck={false}
                        disabled={submitting || form.clearAuthToken}
                        data-mcp-form-auth-token="true"
                        value={form.authToken}
                        onChange={(e) =>
                          setForm((prev) => ({
                            ...prev,
                            authToken: e.target.value,
                          }))
                        }
                        placeholder={
                          form.clearAuthToken
                            ? "保存时将清空鉴权 Token"
                            : editingServer?.auth_configured
                              ? "留空保持原已加密 Token"
                              : "输入 Bearer Token 或 API Key（可选）"
                        }
                        className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] pl-3 pr-9 font-mono text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none disabled:opacity-50"
                      />
                      <button
                        type="button"
                        aria-label={showAuthToken ? "隐藏鉴权 Token" : "显示鉴权 Token"}
                        disabled={submitting || form.clearAuthToken}
                        onClick={() => setShowAuthToken((v) => !v)}
                        className="absolute right-2 top-1/2 -translate-y-1/2 flex h-7 w-7 items-center justify-center rounded-lg text-[var(--text-muted)] hover:bg-[var(--surface-hover)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-40"
                      >
                        {showAuthToken ? (
                          <EyeOff className="h-3.5 w-3.5" />
                        ) : (
                          <Eye className="h-3.5 w-3.5" />
                        )}
                      </button>
                    </div>
                  </div>
                </div>

                {editingServer?.auth_configured && (
                  <label className="inline-flex items-center gap-2 text-[11px] text-[var(--text-secondary)] cursor-pointer select-none">
                    <input
                      type="checkbox"
                      checked={form.clearAuthToken}
                      disabled={submitting}
                      onChange={(e) =>
                        setForm((prev) => ({
                          ...prev,
                          clearAuthToken: e.target.checked,
                          authToken: e.target.checked ? "" : prev.authToken,
                        }))
                      }
                      className="h-3.5 w-3.5 rounded border-[var(--glass-border-strong)] accent-rose-500"
                    />
                    <span>清空已加密保存的鉴权 Token</span>
                  </label>
                )}
              </div>
            </div>

            {/* Fixed Dialog Footer */}
            <div className="shrink-0 flex items-center justify-end gap-2 border-t border-[var(--glass-hairline)] px-6 py-4">
              <RippleButton
                variant="glass"
                size="sm"
                disabled={submitting}
                onClick={closeEditorDialog}
              >
                取消
              </RippleButton>
              <RippleButton
                type="submit"
                variant="apple"
                size="sm"
                disabled={submitting}
                data-mcp-form-submit="true"
                className="font-semibold"
              >
                {submitting ? (
                  <>
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    <span>保存中…</span>
                  </>
                ) : editingServer ? (
                  <span>保存修改</span>
                ) : (
                  <span>接入外部 MCP</span>
                )}
              </RippleButton>
            </div>
          </form>
        </DialogContent>
      </Dialog>

      {/* ================================================================
          DELETE EXTERNAL MCP CONFIRMATION DIALOG
         ================================================================ */}
      <Dialog
        open={deleteTarget !== null}
        onOpenChange={(nextOpen) => {
          if (!nextOpen && !deleting) closeDeleteDialog();
        }}
      >
        <DialogContent className="max-w-[420px] rounded-[24px] p-6">
          {deleteTarget && (
            <div className="space-y-4">
              <div>
                <DialogTitle className="text-base font-semibold">
                  确认删除外部 MCP 服务？
                </DialogTitle>
                <DialogDescription className="mt-1.5 text-xs leading-relaxed">
                  即将永久移除{" "}
                  <strong className="font-mono text-[var(--text-primary)]">
                    {deleteTarget.server_name}
                  </strong>{" "}
                  （{deleteTarget.display_name || deleteTarget.server_name}）及其加密鉴权凭据与工具缓存。此操作不可撤销。
                </DialogDescription>
              </div>
              <div className="flex items-center justify-end gap-2 pt-1">
                <RippleButton
                  variant="glass"
                  size="sm"
                  disabled={deleting}
                  onClick={closeDeleteDialog}
                >
                  取消
                </RippleButton>
                <RippleButton
                  variant="danger"
                  size="sm"
                  disabled={deleting}
                  data-mcp-confirm-delete-btn="true"
                  onClick={() => void handleConfirmDelete()}
                >
                  {deleting ? (
                    <>
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      <span>删除中…</span>
                    </>
                  ) : (
                    <span>确认删除</span>
                  )}
                </RippleButton>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {portalPopover}
    </div>
  );
}
