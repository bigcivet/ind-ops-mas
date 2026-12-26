import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import {
  AlertTriangle,
  Archive,
  ArrowLeft,
  BookOpen,
  Check,
  CheckCircle2,
  ChevronDown,
  Copy,
  Loader2,
  Lock,
  Play,
  RefreshCw,
  RotateCcw,
  Trash2,
  Wrench,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient, isAbortError } from "../api/client";
import {
  APPLE_EASE,
  APPLE_EASE_EXIT,
  APPLE_SPRING,
  appleStaggerDelay,
} from "../lib/motion";
import { readEnumParam, syncScopedUrlParams } from "../lib/urlState";
import { cn, formatDateTime } from "../lib/utils";
import type {
  ApprovalActionType,
  ApprovalItem,
  ApprovalStatus,
  DeviceItem,
  DeviceStatus,
  UserItem,
  UserRole,
  WorkorderItem,
  WorkorderStatus,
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

interface ApprovalsViewProps {
  currentUser?: UserItem | null;
  userRole: UserRole;
  onApprovalsChanged: () => void;
  onOpenKnowledge?: (deviceId?: string) => void;
}

type ApprovalsSection = "approvals" | "workorders";
type ArchivedApprovalFilterKey = "all" | "approved" | "rejected";
type WorkorderFilterKey = "approved" | "in_progress" | "resolved" | "all";

const ACTION_META: Record<
  ApprovalActionType,
  {
    short: string;
    impactApprove: string;
    impactReject: string;
    humanEffect: string;
    highRisk?: boolean;
  }
> = {
  draft_workorder: {
    short: "维修工单签发",
    impactApprove: "批准后将正式签发该维修工单进入现场派工队列，并记入不可篡改审计日志。",
    impactReject: "拒绝后将驳回该草稿工单，不会进入现场派工队列。",
    humanEffect: "批准后将正式签发维修工单并写入不可篡改审计日志",
  },
  request_status_change: {
    short: "工单状态变更",
    impactApprove: "批准后将按目标状态更新该维修工单进度并全程留痕。",
    impactReject: "拒绝后维持该工单当前状态不变并记录审批意见。",
    humanEffect: "批准后将同步更新工单流转状态并写入不可篡改审计日志",
  },
  request_shutdown_advice: {
    short: "停机检修建议",
    impactApprove:
      "高风险操作：批准后目标设备将进入受控停机维护态并确认停机检修建议，请确认现场工艺安全条件。",
    impactReject: "拒绝后取消该停机建议，设备维持当前运行状态。",
    humanEffect: "批准后设备将进入受控停机维护态并写入不可篡改审计日志",
    highRisk: true,
  },
  external_mcp_write: {
    short: "外部工具写操作",
    impactApprove:
      "高风险操作：批准后将经安全网关向外部扩展服务执行受控写操作，并记入不可篡改审计日志。",
    impactReject: "拒绝后拦截该外部写请求，不会触发任何远程写调用。",
    humanEffect: "批准后将向外部扩展服务发起受控写调用并写入审计日志",
    highRisk: true,
  },
};

const WORKORDER_STATUS_LABELS: Record<string, string> = {
  pending_approval: "待审批",
  approved: "已批准 · 待开工",
  in_progress: "维修中",
  resolved: "已完工",
  rejected: "已驳回",
};

const WORKORDER_STATUS_DOTS: Record<WorkorderStatus, string> = {
  pending_approval: "bg-zinc-400/80 dark:bg-zinc-500",
  approved: "bg-amber-500/85 dark:bg-amber-400/90",
  in_progress: "bg-sky-500/90 dark:bg-sky-400",
  resolved: "bg-emerald-500/85 dark:bg-emerald-400",
  rejected: "bg-zinc-400/75 dark:bg-zinc-500",
};

const DEVICE_STATUS_META: Record<
  DeviceStatus,
  { label: string; tone: "default" | "ok" | "warn" | "danger" | "lock" }
> = {
  running: { label: "运行中", tone: "ok" },
  idle: { label: "待机", tone: "default" },
  warning: { label: "预警", tone: "warn" },
  fault: { label: "故障", tone: "danger" },
  maintenance: { label: "停机维护锁定", tone: "lock" },
  offline: { label: "离线", tone: "default" },
};

const EXECUTABLE_WORKORDER_STATUSES = new Set<WorkorderStatus>([
  "approved",
  "in_progress",
  "resolved",
]);

const SEVERITY_LABELS: Record<string, string> = {
  critical: "严重",
  warning: "预警",
  info: "提示",
};

const PRIORITY_LABELS: Record<string, string> = {
  urgent: "紧急",
  high: "高优",
  medium: "中优",
  low: "常规",
};

const CALLER_AGENT_LABELS: Record<string, string> = {
  operations: "运维执行智能体",
  diagnostics: "诊断分析智能体",
  coordinator: "调度协同智能体",
  admin: "系统管理员",
  operator: "运维工程师",
};

const METRIC_LABELS: Record<string, string> = {
  temperature: "温度",
  vibration: "振动",
  current: "电流",
  rpm: "转速",
  over_temperature: "温度越限",
  high_vibration: "振动异常",
  overcurrent: "电流过载",
  rpm_drop: "转速失速",
  overspeed: "超速越限",
  pressure_anomaly: "压力异常",
};

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function getOwn<T>(
  map: Record<string, T>,
  key: string | null | undefined,
): T | undefined {
  if (!key) return undefined;
  return Object.prototype.hasOwnProperty.call(map, key) ? map[key] : undefined;
}

function readNonEmptyString(
  obj: Record<string, unknown>,
  key: string,
): string | null {
  if (!Object.prototype.hasOwnProperty.call(obj, key)) return null;
  const val = obj[key];
  if (typeof val !== "string") return null;
  const trimmed = val.trim();
  return trimmed.length > 0 ? trimmed : null;
}

function readPositiveNumber(
  obj: Record<string, unknown>,
  key: string,
): number | null {
  if (!Object.prototype.hasOwnProperty.call(obj, key)) return null;
  const val = obj[key];
  return typeof val === "number" && Number.isFinite(val) && val > 0 ? val : null;
}

/**
 * Translate raw technical identifiers / database phrasing inside agent-generated
 * descriptions into natural Chinese operations prose for executive readability.
 */
function humanizeOperationsCopy(raw: string): string {
  let text = raw.trim();
  text = text.replace(/\bover_temperature\b/gi, "温度越限");
  text = text.replace(/\bhigh_vibration\b/gi, "振动异常");
  text = text.replace(/\bovercurrent\b/gi, "电流过载");
  text = text.replace(/\brpm_drop\b/gi, "转速失速");
  text = text.replace(/\boverspeed\b/gi, "超速越限");
  text = text.replace(/\bpressure_anomaly\b/gi, "压力异常");
  text = text.replace(/\btemperature\b/gi, "温度");
  text = text.replace(/\bvibration\b/gi, "振动");
  text = text.replace(/\bcurrent\b/gi, "电流");
  text = text.replace(/\bdevices\.status\s*(?:->|→|=)\s*maintenance\b/gi, "设备进入受控停机维护态");
  text = text.replace(/\bworkorders\s*表\b/gi, "维修工单系统");
  text = text.replace(/\bpending_approval\b/gi, "待审批");
  text = text.replace(/\bin_progress\b/gi, "执行中");
  text = text.replace(/\brequest_shutdown_advice\b/gi, "受控停机检修");
  text = text.replace(/\bdraft_workorder\b/gi, "维修工单签发");
  text = text.replace(/\brequest_status_change\b/gi, "工单状态流转");
  text = text.replace(/\bcritical\s*级/gi, "严重级");
  text = text.replace(/\bwarning\s*级/gi, "预警级");
  text = text.replace(/\binfo\s*级/gi, "提示级");
  text = text.replace(/\s*\[(critical|warning|info)\]\s*/gi, " ");
  text = text.replace(/[（(]\s*待人工审批\s*[）)]/g, "");
  text = text.replace(/^(?:触发停机评估|运维诉求)[：:]\s*/g, "");
  const segments = text
    .split(/\n+/)
    .map((line) => line.replace(/^(?:运维诉求|诊断结论|异常摘要)[：:]\s*/, "").trim())
    .filter(Boolean);
  // When multi-line descriptions start with the raw user prompt ("请排查...") followed by
  // real diagnostic findings, lead with the diagnostic evidence for executive clarity.
  const filteredSegments =
    segments.length >= 2 && /请排查|请多智能体|起草.*工单|评估是否/.test(segments[0])
      ? segments.slice(1)
      : segments;
  text = filteredSegments.join("；");
  text = text
    .replace(/^[^；;]*?(?:请排查|请多智能体|评估是否)[^；;]*?[；;]\s*/, "")
    .replace(/检出\s+([\u4e00-\u9fa5])/g, "检出$1")
    .replace(/；{2,}/g, "；")
    .replace(/\s{2,}/g, " ")
    .trim();
  return text;
}

interface HumanApprovalModel {
  headline: string;
  summaryText: string;
  consequenceNote: string;
  metaLabel: string;
  dotClass: string;
  facts: Array<{ label: string; value: string; tone?: "default" | "accent" }>;
  deviceId: string | null;
  alertId: string | null;
  externalServerName: string | null;
  externalToolName: string | null;
  externalArgsPreview: string | null;
}

function buildHumanApprovalModel(
  item: ApprovalItem,
  deviceNameById: Record<string, string>,
): HumanApprovalModel {
  const payload = isPlainRecord(item.payload) ? item.payload : {};
  const actionInfo = getOwn(ACTION_META, item.action_type) ?? ACTION_META.draft_workorder;

  const rawDeviceId = readNonEmptyString(payload, "device_id");
  const deviceId =
    rawDeviceId ??
    (item.action_type === "request_shutdown_advice" ? item.target_id : null);
  const deviceName = deviceId
    ? (getOwn(deviceNameById, deviceId) ?? deviceId.toUpperCase())
    : null;
  const deviceShortCode = deviceId ? deviceId.toUpperCase() : null;

  const rawPriority = readNonEmptyString(payload, "priority")?.toLowerCase();
  const priorityLabel = getOwn(PRIORITY_LABELS, rawPriority) ?? null;

  const rawSeverity = readNonEmptyString(payload, "severity")?.toLowerCase();
  const severityLabel = getOwn(SEVERITY_LABELS, rawSeverity) ?? null;

  const rawTargetStatus = readNonEmptyString(payload, "target_status")?.toLowerCase();
  const targetStatusLabel =
    getOwn(WORKORDER_STATUS_LABELS, rawTargetStatus) ?? rawTargetStatus ?? null;

  const downtimeMinutes = readPositiveNumber(payload, "estimated_downtime_minutes");
  const alertId = readNonEmptyString(payload, "alert_id");
  const callerLabel =
    getOwn(CALLER_AGENT_LABELS, item.caller_agent.trim().toLowerCase()) ??
    item.caller_agent;

  const isExternalWrite = item.action_type === "external_mcp_write";
  const externalServerName = isExternalWrite
    ? readNonEmptyString(payload, "server_name")
    : null;
  const externalToolName = isExternalWrite
    ? (readNonEmptyString(payload, "tool_name") ?? item.tool_name)
    : null;

  let externalArgsPreview: string | null = null;
  if (isExternalWrite && Object.prototype.hasOwnProperty.call(payload, "arguments")) {
    const rawArgs = payload.arguments;
    if (isPlainRecord(rawArgs) && Object.keys(rawArgs).length > 0) {
      externalArgsPreview = Object.entries(rawArgs)
        .slice(0, 6)
        .map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`)
        .join(" · ");
    }
  }

  // Extract natural metric nouns from payload title if present (e.g., "temperature/vibration")
  const rawWorkorderTitle = readNonEmptyString(payload, "title");
  let humanMetricsPhrase = "";
  if (rawWorkorderTitle) {
    const matchedMetrics: string[] = [];
    for (const [eng, zh] of Object.entries(METRIC_LABELS)) {
      if (new RegExp(`\\b${eng}\\b`, "i").test(rawWorkorderTitle)) {
        if (!matchedMetrics.includes(zh)) matchedMetrics.push(zh);
      }
    }
    if (matchedMetrics.length === 2) {
      humanMetricsPhrase = matchedMetrics.join("与");
    } else if (matchedMetrics.length > 0) {
      humanMetricsPhrase = matchedMetrics.slice(0, 3).join("、");
    }
  }

  // Craft natural executive Chinese headline
  let headline: string;
  if (item.action_type === "request_shutdown_advice") {
    const targetLabel = deviceName ?? "目标设备";
    const downtimePart = downtimeMinutes ? `（预计 ${downtimeMinutes} 分钟）` : "";
    headline = `对 ${targetLabel} 执行受控停机检修${downtimePart}`;
  } else if (item.action_type === "draft_workorder") {
    const targetLabel = deviceName ?? "目标设备";
    headline = humanMetricsPhrase
      ? `为 ${targetLabel} 签发${humanMetricsPhrase}异常维修工单`
      : `为 ${targetLabel} 签发维修工单`;
  } else if (item.action_type === "request_status_change") {
    headline = targetStatusLabel
      ? `将维修工单状态流转为「${targetStatusLabel}」`
      : "变更维修工单流转状态";
  } else if (item.action_type === "external_mcp_write") {
    headline = externalServerName
      ? `向外部服务「${externalServerName}」执行受控写操作`
      : "向外部扩展服务执行受控写操作";
  } else {
    headline = humanizeOperationsCopy(item.summary);
  }

  // Natural 2-3 line human summary
  const rawDetail =
    readNonEmptyString(payload, "description") ??
    readNonEmptyString(payload, "reason") ??
    item.summary;
  let summaryText = humanizeOperationsCopy(rawDetail);
  if (!summaryText || summaryText === headline) {
    summaryText = actionInfo.humanEffect;
  }

  // Restrained monochrome + single semantic dot meta line
  const isHighUrgency =
    actionInfo.highRisk || rawPriority === "urgent" || rawSeverity === "critical";
  let dotClass = "bg-amber-500/85 dark:bg-amber-400/90";
  if (item.status === "approved") {
    dotClass = "bg-emerald-500/85 dark:bg-emerald-400";
  } else if (item.status === "rejected") {
    dotClass = "bg-zinc-400/75 dark:bg-zinc-500";
  } else if (isHighUrgency) {
    dotClass = "bg-rose-500/90 dark:bg-rose-400";
  }

  const metaParts: string[] = [actionInfo.short];
  if (item.status === "pending") {
    if (actionInfo.highRisk) {
      metaParts.push("高风险");
    } else if (priorityLabel) {
      metaParts.push(priorityLabel);
    }
  } else if (item.status === "approved") {
    metaParts.push("已批准");
  } else if (item.status === "rejected") {
    metaParts.push("已拒绝");
  }

  // Key business facts (borderless horizontal row, max 4 crisp items)
  const facts: Array<{ label: string; value: string; tone?: "default" | "accent" }> = [];
  if (deviceShortCode) {
    facts.push({ label: "目标设备", value: deviceShortCode });
  }
  if (externalServerName) {
    facts.push({ label: "外部服务", value: externalServerName });
  }
  if (severityLabel) {
    facts.push({
      label: "严重等级",
      value: severityLabel,
      tone: rawSeverity === "critical" ? "accent" : "default",
    });
  } else if (priorityLabel) {
    facts.push({
      label: "优先级",
      value: priorityLabel,
      tone: rawPriority === "urgent" ? "accent" : "default",
    });
  }
  if (downtimeMinutes !== null) {
    facts.push({ label: "预计停机", value: `${downtimeMinutes} 分钟` });
  }
  if (targetStatusLabel) {
    facts.push({ label: "目标状态", value: targetStatusLabel });
  }
  facts.push({ label: "发起方", value: callerLabel });

  return {
    headline,
    summaryText,
    consequenceNote: actionInfo.humanEffect,
    metaLabel: metaParts.join(" · "),
    dotClass,
    facts: facts.slice(0, 4),
    deviceId,
    alertId,
    externalServerName,
    externalToolName,
    externalArgsPreview,
  };
}

interface PendingModalState {
  item: ApprovalItem;
  decision: "approved" | "rejected";
  headline: string;
}

type ArchiveDialogAction = "archive" | "restore" | "delete";

interface ArchiveDialogState {
  item: ApprovalItem;
  action: ArchiveDialogAction;
  headline: string;
}

export function ApprovalsView({
  currentUser,
  userRole,
  onApprovalsChanged,
  onOpenKnowledge,
}: ApprovalsViewProps) {
  const prefersReduced = useReducedMotion();
  const cardSpotlight = useAppleSpotlight<HTMLElement>();
  const canDecide = userRole === "admin" || userRole === "operator";
  const canManageArchive = userRole === "admin" && currentUser?.role === "admin";
  const boundReviewer = currentUser?.username ?? null;

  const [activeSection, setActiveSection] = useState<ApprovalsSection>(() =>
    readEnumParam<ApprovalsSection>(
      "section",
      ["approvals", "workorders"],
      "approvals",
    ),
  );
  const [activeApprovals, setActiveApprovals] = useState<ApprovalItem[]>([]);
  const [archivedApprovals, setArchivedApprovals] = useState<ApprovalItem[]>([]);
  const [allWorkorders, setAllWorkorders] = useState<WorkorderItem[]>([]);
  const [devices, setDevices] = useState<DeviceItem[]>([]);
  const [statusFilter, setStatusFilter] = useState<ApprovalStatus | "all">(() =>
    readEnumParam<ApprovalStatus | "all">(
      "filter",
      ["all", "pending", "approved", "rejected"],
      "all",
    ),
  );
  const [archivedStatusFilter, setArchivedStatusFilter] =
    useState<ArchivedApprovalFilterKey>("all");
  const [showArchived, setShowArchived] = useState(false);
  const [woStatusFilter, setWoStatusFilter] = useState<WorkorderFilterKey>(() =>
    readEnumParam<WorkorderFilterKey>(
      "filter",
      ["all", "approved", "in_progress", "resolved"],
      "all",
    ),
  );
  const [defaultReviewer, setDefaultReviewer] = useState<string>(
    boundReviewer ?? "ops-engineer-01",
  );
  const [loading, setLoading] = useState<boolean>(true);
  const [hasLoadedOnce, setHasLoadedOnce] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [expandedDetails, setExpandedDetails] = useState<Set<string>>(() => new Set());
  const [expandedWoDetails, setExpandedWoDetails] = useState<Set<string>>(() => new Set());
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [shimmerId, setShimmerId] = useState<string | null>(null);
  const [startingIds, setStartingIds] = useState<Set<string>>(() => new Set());
  const [busyArchiveIds, setBusyArchiveIds] = useState<Set<string>>(() => new Set());

  const mountedRef = useRef<boolean>(true);
  const canManageArchiveRef = useRef<boolean>(canManageArchive);
  canManageArchiveRef.current = canManageArchive;
  const copyTimerRef = useRef<number | null>(null);
  const shimmerTimerRef = useRef<number | null>(null);
  const loadAbortRef = useRef<AbortController | null>(null);
  const startingIdsRef = useRef<Set<string>>(new Set());
  const busyArchiveIdsRef = useRef<Set<string>>(new Set());
  const archiveAbortRef = useRef<AbortController | null>(null);
  const archiveSubmittingRef = useRef<boolean>(false);
  const archiveCancelBtnRef = useRef<HTMLButtonElement | null>(null);
  const startAbortMapRef = useRef<Map<string, AbortController>>(new Map());
  const completeAbortRef = useRef<AbortController | null>(null);

  // Approval confirmation modal state
  const [modalState, setModalState] = useState<PendingModalState | null>(null);
  const [modalReviewer, setModalReviewer] = useState<string>("ops-engineer-01");
  const [modalComment, setModalComment] = useState<string>("");
  const [submitting, setSubmitting] = useState<boolean>(false);

  // Admin archive / restore / delete confirmation modal state
  const [archiveDialog, setArchiveDialog] = useState<ArchiveDialogState | null>(null);
  const [archiveSubmitting, setArchiveSubmitting] = useState<boolean>(false);

  // Workorder completion Apple Sheet modal state
  const [completeTarget, setCompleteTarget] = useState<WorkorderItem | null>(null);
  const [completeNotes, setCompleteNotes] = useState<string>("");
  const [completeParts, setCompleteParts] = useState<string>("");
  const [restoreDeviceRunning, setRestoreDeviceRunning] = useState<boolean>(true);
  const [resolveRelatedAlerts, setResolveRelatedAlerts] = useState<boolean>(true);
  const [saveAsSop, setSaveAsSop] = useState<boolean>(false);
  const [sopTitle, setSopTitle] = useState<string>("");
  const [completing, setCompleting] = useState<boolean>(false);

  useEffect(() => {
    const activeFilter =
      activeSection === "workorders" ? woStatusFilter : statusFilter;
    syncScopedUrlParams("approvals", {
      section: activeSection === "approvals" ? null : activeSection,
      filter: activeFilter === "all" ? null : activeFilter,
    });
  }, [activeSection, statusFilter, woStatusFilter]);

  useEffect(() => {
    mountedRef.current = true;
    const startMap = startAbortMapRef.current;
    const startLock = startingIdsRef.current;
    const archiveLock = busyArchiveIdsRef.current;
    return () => {
      mountedRef.current = false;
      loadAbortRef.current?.abort();
      completeAbortRef.current?.abort();
      completeAbortRef.current = null;
      archiveAbortRef.current?.abort();
      archiveAbortRef.current = null;
      archiveSubmittingRef.current = false;
      for (const ctrl of startMap.values()) {
        ctrl.abort();
      }
      startMap.clear();
      startLock.clear();
      archiveLock.clear();
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
      if (shimmerTimerRef.current !== null) window.clearTimeout(shimmerTimerRef.current);
    };
  }, []);

  useEffect(() => {
    if (!canManageArchive) {
      archiveAbortRef.current?.abort();
      archiveAbortRef.current = null;
      busyArchiveIdsRef.current.clear();
      setBusyArchiveIds(new Set());
      archiveSubmittingRef.current = false;
      setArchiveSubmitting(false);
      setShowArchived(false);
      setArchivedStatusFilter("all");
      setArchivedApprovals([]);
      setArchiveDialog(null);
    }
  }, [canManageArchive]);

  const triggerShimmer = useCallback((id: string) => {
    setShimmerId(id);
    if (shimmerTimerRef.current !== null) window.clearTimeout(shimmerTimerRef.current);
    shimmerTimerRef.current = window.setTimeout(() => {
      setShimmerId(null);
      shimmerTimerRef.current = null;
    }, 1050);
  }, []);

  const loadApprovals = useCallback(async (manual = false) => {
    loadAbortRef.current?.abort();
    const controller = new AbortController();
    loadAbortRef.current = controller;

    setLoading(true);
    setErrorMsg(null);
    try {
      const [approvalsRes, workordersRes, devicesRes, archivedRes] =
        await Promise.allSettled([
          apiClient.listApprovals(undefined, { signal: controller.signal }, false),
          apiClient.listWorkorders({ limit: 200, signal: controller.signal }),
          apiClient.listDevices({ signal: controller.signal }),
          canManageArchive
            ? apiClient.listApprovals(undefined, { signal: controller.signal }, true)
            : Promise.resolve({ approvals: [], total: 0 }),
        ]);
      if (controller.signal.aborted) return;

      if (approvalsRes.status === "rejected" && workordersRes.status === "rejected") {
        throw approvalsRes.reason;
      }

      if (approvalsRes.status === "fulfilled") {
        setActiveApprovals(approvalsRes.value.approvals);
      }
      if (workordersRes.status === "fulfilled") {
        setAllWorkorders(workordersRes.value.items);
      }
      if (devicesRes.status === "fulfilled") {
        setDevices(devicesRes.value.devices);
      }
      if (archivedRes.status === "fulfilled") {
        setArchivedApprovals(canManageArchive ? archivedRes.value.approvals : []);
      }

      if (approvalsRes.status === "rejected" && !isAbortError(approvalsRes.reason)) {
        const msg =
          approvalsRes.reason instanceof ApiClientError
            ? `[${approvalsRes.reason.errorCode}] ${approvalsRes.reason.message}`
            : "加载审批队列失败";
        setErrorMsg(msg);
      } else if (workordersRes.status === "rejected" && !isAbortError(workordersRes.reason)) {
        const msg =
          workordersRes.reason instanceof ApiClientError
            ? `[${workordersRes.reason.errorCode}] ${workordersRes.reason.message}`
            : "加载维修工单失败";
        setErrorMsg(msg);
      } else if (
        canManageArchive &&
        archivedRes.status === "rejected" &&
        !isAbortError(archivedRes.reason)
      ) {
        const msg =
          archivedRes.reason instanceof ApiClientError
            ? `[${archivedRes.reason.errorCode}] ${archivedRes.reason.message}`
            : "加载已归档审批失败";
        setErrorMsg(msg);
      }

      if (manual) {
        const apprCount =
          approvalsRes.status === "fulfilled" ? approvalsRes.value.approvals.length : 0;
        const woCount =
          workordersRes.status === "fulfilled"
            ? workordersRes.value.items.filter((w) => EXECUTABLE_WORKORDER_STATUSES.has(w.status)).length
            : 0;
        toast.success(`已同步队列（审批 ${apprCount} 条 · 工单 ${woCount} 条）`);
      }
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "加载审批与工单数据失败";
      setErrorMsg(msg);
      toast.error(msg);
    } finally {
      if (loadAbortRef.current === controller) {
        loadAbortRef.current = null;
      }
      if (!controller.signal.aborted) {
        setLoading(false);
        setHasLoadedOnce(true);
      }
    }
  }, [canManageArchive]);

  const loadApprovalsRef = useRef(loadApprovals);
  loadApprovalsRef.current = loadApprovals;

  useEffect(() => {
    void loadApprovals(false);
  }, [loadApprovals]);

  const deviceNameById = useMemo(() => {
    const map: Record<string, string> = Object.create(null);
    for (const d of devices) {
      map[d.device_id] = d.name;
    }
    return map;
  }, [devices]);

  const counts = useMemo(() => {
    let pending = 0;
    let approved = 0;
    let rejected = 0;
    for (const a of activeApprovals) {
      if (a.status === "pending") pending++;
      else if (a.status === "approved") approved++;
      else if (a.status === "rejected") rejected++;
    }
    return { pending, approved, rejected, all: activeApprovals.length };
  }, [activeApprovals]);

  const archivedCounts = useMemo(() => {
    let approved = 0;
    let rejected = 0;
    for (const a of archivedApprovals) {
      if (a.status === "approved") approved++;
      else if (a.status === "rejected") rejected++;
    }
    return { approved, rejected, all: archivedApprovals.length };
  }, [archivedApprovals]);

  const executableWorkorders = useMemo(
    () => allWorkorders.filter((wo) => EXECUTABLE_WORKORDER_STATUSES.has(wo.status)),
    [allWorkorders],
  );

  const woCounts = useMemo(() => {
    let approved = 0;
    let in_progress = 0;
    let resolved = 0;
    for (const wo of executableWorkorders) {
      if (wo.status === "approved") approved++;
      else if (wo.status === "in_progress") in_progress++;
      else if (wo.status === "resolved") resolved++;
    }
    return {
      approved,
      in_progress,
      resolved,
      all: executableWorkorders.length,
      open: approved + in_progress,
    };
  }, [executableWorkorders]);

  const isViewingArchived = canManageArchive && showArchived;

  const approvals = useMemo(() => {
    if (isViewingArchived) {
      if (archivedStatusFilter === "all") return archivedApprovals;
      return archivedApprovals.filter((a) => a.status === archivedStatusFilter);
    }
    if (statusFilter === "all") return activeApprovals;
    return activeApprovals.filter((a) => a.status === statusFilter);
  }, [
    activeApprovals,
    archivedApprovals,
    archivedStatusFilter,
    isViewingArchived,
    statusFilter,
  ]);

  const visibleWorkorders = useMemo(() => {
    if (woStatusFilter === "all") return executableWorkorders;
    return executableWorkorders.filter((wo) => wo.status === woStatusFilter);
  }, [executableWorkorders, woStatusFilter]);

  const openDecisionDialog = (
    item: ApprovalItem,
    decision: "approved" | "rejected",
    headline: string,
  ) => {
    if (!canDecide) {
      toast.warning("只读巡检视角无写操作审批权限。");
      return;
    }
    setModalReviewer(boundReviewer ?? defaultReviewer);
    setModalComment("");
    setModalState({ item, decision, headline });
  };

  const handleConfirmDecision = async () => {
    if (!modalState || submitting) return;
    const cleanReviewer = modalReviewer.trim();
    if (!cleanReviewer) {
      toast.warning("请填写审批人姓名或工号（不可为空白）。");
      return;
    }

    const targetId = modalState.item.approval_id;
    setSubmitting(true);
    try {
      const res = await apiClient.decideApproval(targetId, {
        decision: modalState.decision,
        reviewer: cleanReviewer,
        comment: modalComment.trim() || null,
      });
      setDefaultReviewer(cleanReviewer);
      setModalState(null);
      triggerShimmer(targetId);

      toast.success(
        `审批单 ${res.approval_id} 已${modalState.decision === "approved" ? "批准" : "拒绝"}`,
        { description: res.executed_effect ?? "已写入只追加审计日志。" },
      );
      await loadApprovals(false);
      onApprovalsChanged();
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 409) {
        setModalState(null);
        toast.warning(`重复审批已拦截（409 Conflict · ${err.errorCode}）`, {
          description: `${err.message}，队列已自动同步。`,
        });
        await loadApprovals(false);
        onApprovalsChanged();
      } else if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error(err instanceof Error ? err.message : "提交审批决策失败");
      }
    } finally {
      setSubmitting(false);
    }
  };

  const handleStartWorkorder = async (wo: WorkorderItem) => {
    if (!canDecide) {
      toast.warning("只读巡检视角无维修工单执行权限。");
      return;
    }
    const id = wo.workorder_id;
    if (startingIdsRef.current.has(id)) return;

    startingIdsRef.current.add(id);
    setStartingIds(new Set(startingIdsRef.current));
    const controller = new AbortController();
    startAbortMapRef.current.set(id, controller);

    try {
      const res = await apiClient.startWorkorder(id, { signal: controller.signal });
      if (controller.signal.aborted) return;
      triggerShimmer(id);
      toast.success(`工单 ${res.workorder.workorder_id} 已接单开工`, {
        description: `接单人 ${res.workorder.started_by ?? currentUser?.username ?? "当前工程师"} · 状态已更新为「维修中」`,
      });
      await loadApprovals(false);
      onApprovalsChanged();
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      if (err instanceof ApiClientError && err.status === 409) {
        toast.warning(`工单状态已变更（409 Conflict · ${err.errorCode}）`, {
          description: `${err.message}，列表已自动刷新。`,
        });
        await loadApprovals(false);
        onApprovalsChanged();
      } else if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error(err instanceof Error ? err.message : "接单开工失败");
      }
    } finally {
      if (startAbortMapRef.current.get(id) === controller) {
        startAbortMapRef.current.delete(id);
      }
      startingIdsRef.current.delete(id);
      setStartingIds(new Set(startingIdsRef.current));
    }
  };

  const openCompleteModal = (wo: WorkorderItem) => {
    if (!canDecide) {
      toast.warning("只读巡检视角无维修工单完工闭环权限。");
      return;
    }
    completeAbortRef.current?.abort();
    completeAbortRef.current = null;
    setCompleteNotes("");
    setCompleteParts("");
    setRestoreDeviceRunning(true);
    setResolveRelatedAlerts(true);
    setSaveAsSop(false);
    setSopTitle("");
    setCompleteTarget(wo);
  };

  const closeCompleteModal = () => {
    if (completing) return;
    completeAbortRef.current?.abort();
    completeAbortRef.current = null;
    setCompleteTarget(null);
  };

  const handleConfirmComplete = async () => {
    if (!completeTarget || completing) return;
    const trimmedNotes = completeNotes.trim();
    if (trimmedNotes.length < 5) {
      toast.warning("实际处置说明至少需要 5 个字符，请补充具体排障与恢复措施。");
      return;
    }
    if (trimmedNotes.length > 4000) {
      toast.warning("实际处置说明不能超过 4000 字。");
      return;
    }
    const trimmedParts = completeParts.trim();
    if (trimmedParts.length > 500) {
      toast.warning("更换备件记录不能超过 500 字。");
      return;
    }
    const trimmedSopTitle = saveAsSop ? sopTitle.trim() : "";
    if (saveAsSop && trimmedSopTitle.length > 0 && trimmedSopTitle.length < 2) {
      toast.warning("自定义 SOP 标题至少需要 2 个字符，或留空由系统自动生成。");
      return;
    }

    const targetId = completeTarget.workorder_id;
    completeAbortRef.current?.abort();
    const controller = new AbortController();
    completeAbortRef.current = controller;
    setCompleting(true);

    try {
      const res = await apiClient.completeWorkorder(
        targetId,
        {
          resolution_notes: trimmedNotes,
          replaced_parts: trimmedParts,
          restore_device_running: restoreDeviceRunning,
          resolve_related_alerts: resolveRelatedAlerts,
          save_as_sop: saveAsSop,
          sop_title: saveAsSop && trimmedSopTitle ? trimmedSopTitle : null,
        },
        { signal: controller.signal },
      );
      if (controller.signal.aborted) return;

      setCompleteTarget(null);
      setCompleteNotes("");
      setCompleteParts("");
      setSopTitle("");
      triggerShimmer(targetId);

      const summaryParts: string[] = ["工单已完工"];
      if (res.device_restored) {
        summaryParts.push(
          res.previous_device_status === "maintenance"
            ? "已解除停机维护锁"
            : "设备已恢复运行",
        );
      }
      if (res.resolved_alerts_count > 0) {
        summaryParts.push(`消除 ${res.resolved_alerts_count} 条告警`);
      }
      if (res.created_sop_doc_id) {
        summaryParts.push("已沉淀专属 SOP");
      }

      toast.success(summaryParts.join(" · "), {
        description: res.created_sop_title
          ? `知识库已 0 秒热重载：${res.created_sop_title}`
          : `工单 ${res.workorder.workorder_id} 闭环记录已写入不可篡改审计日志。`,
      });
      await loadApprovals(false);
      onApprovalsChanged();
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      if (err instanceof ApiClientError && err.status === 409) {
        setCompleteTarget(null);
        toast.warning(`工单已完成或状态已变更（409 Conflict · ${err.errorCode}）`, {
          description: `${err.message}，队列已自动同步。`,
        });
        await loadApprovals(false);
        onApprovalsChanged();
      } else if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error(err instanceof Error ? err.message : "提交工单完工闭环失败");
      }
    } finally {
      if (completeAbortRef.current === controller) {
        completeAbortRef.current = null;
      }
      setCompleting(false);
    }
  };

  const openArchiveDialog = (
    item: ApprovalItem,
    action: ArchiveDialogAction,
    headline: string,
  ) => {
    if (!canManageArchive || !canManageArchiveRef.current) {
      toast.warning("仅已登录管理员可执行审批归档与清理操作。");
      return;
    }
    if (archiveSubmitting || archiveSubmittingRef.current) {
      return;
    }
    if (action === "archive" && item.status === "pending") {
      toast.warning("待审批记录需先完成审批决策，暂不可归档。");
      return;
    }
    if (action === "delete" && (item.status === "pending" || !item.archived_at)) {
      toast.warning("仅已归档且已决策的审批记录可永久删除。");
      return;
    }
    if (busyArchiveIdsRef.current.has(item.approval_id)) return;
    setArchiveDialog({ item, action, headline });
  };

  const handleConfirmArchiveAction = async () => {
    if (
      !archiveDialog ||
      archiveSubmitting ||
      archiveSubmittingRef.current ||
      !canManageArchiveRef.current
    ) {
      return;
    }
    const { item, action } = archiveDialog;
    const id = item.approval_id;
    if (busyArchiveIdsRef.current.has(id)) return;

    archiveAbortRef.current?.abort();
    const controller = new AbortController();
    archiveAbortRef.current = controller;

    archiveSubmittingRef.current = true;
    busyArchiveIdsRef.current.add(id);
    setBusyArchiveIds(new Set(busyArchiveIdsRef.current));
    setArchiveSubmitting(true);

    try {
      if (action === "archive") {
        await apiClient.archiveApproval(id, { signal: controller.signal });
        if (controller.signal.aborted || !mountedRef.current || !canManageArchiveRef.current) {
          return;
        }
        toast.success(`审批单 ${id} 已归档`, {
          description: "记录已移入「已归档」视图，可随时恢复。",
        });
      } else if (action === "restore") {
        await apiClient.restoreApproval(id, { signal: controller.signal });
        if (controller.signal.aborted || !mountedRef.current || !canManageArchiveRef.current) {
          return;
        }
        toast.success(`审批单 ${id} 已恢复`, {
          description: "记录已重新回到当前审批列表。",
        });
      } else {
        await apiClient.deleteApproval(id, { signal: controller.signal });
        if (controller.signal.aborted || !mountedRef.current || !canManageArchiveRef.current) {
          return;
        }
        toast.success(`已永久删除审批记录 ${id}`, {
          description: "对应只追加审计日志仍永久保留。",
        });
      }
      setArchiveDialog(null);
      await loadApprovalsRef.current(false);
      if (controller.signal.aborted || !mountedRef.current || !canManageArchiveRef.current) {
        return;
      }
      onApprovalsChanged();
    } catch (err) {
      if (
        controller.signal.aborted ||
        isAbortError(err) ||
        !mountedRef.current ||
        !canManageArchiveRef.current
      ) {
        return;
      }
      if (err instanceof ApiClientError && err.status === 409) {
        setArchiveDialog(null);
        toast.warning(`操作已拦截（409 Conflict · ${err.errorCode}）`, {
          description: `${err.message}，队列已自动同步。`,
        });
        await loadApprovalsRef.current(false);
        if (controller.signal.aborted || !mountedRef.current || !canManageArchiveRef.current) {
          return;
        }
        onApprovalsChanged();
      } else if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        const label = action === "archive" ? "归档" : action === "restore" ? "恢复" : "删除";
        toast.error(err instanceof Error ? err.message : `${label}失败`);
      }
    } finally {
      if (archiveAbortRef.current === controller) {
        archiveAbortRef.current = null;
      }
      busyArchiveIdsRef.current.delete(id);
      if (archiveAbortRef.current === null) {
        archiveSubmittingRef.current = false;
      }
      if (mountedRef.current && !controller.signal.aborted) {
        setBusyArchiveIds(new Set(busyArchiveIdsRef.current));
        if (archiveAbortRef.current === null) {
          setArchiveSubmitting(false);
        }
      }
    }
  };

  const copyText = async (key: string, value: string, label: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedKey(key);
      toast.success(`已复制 ${label}`);
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = window.setTimeout(() => {
        setCopiedKey((prev) => (prev === key ? null : prev));
        copyTimerRef.current = null;
      }, 1600);
    } catch {
      toast.error("复制失败，请手动选中复制");
    }
  };

  const completeNotesTrimmedLen = completeNotes.trim().length;
  const completeRestoreHint = useMemo(() => {
    if (!completeTarget) return "";
    if (completeTarget.device_status === "maintenance") {
      return "将解除 HITL 停机维护锁，并清除实时故障模拟状态";
    }
    if (
      completeTarget.device_status === "offline" ||
      completeTarget.device_status === "idle"
    ) {
      return "离线/待机设备将保持原态，不会误标运行";
    }
    if (
      completeTarget.device_status === "fault" ||
      completeTarget.device_status === "warning"
    ) {
      return "将设备从异常态恢复为运行中，并重置故障模拟";
    }
    return "设备当前已处于运行态，完工后保持正常运行";
  }, [completeTarget]);

  return (
    <div className="mx-auto max-w-[780px] space-y-5">
      {/* Frameless Editorial Header + Role-Invariant Primary Section Switch (待审批 | 维修工单) */}
      <header className="pt-0.5">
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2.5">
          <h2 className="m-0 text-[22px] sm:text-[24px] font-semibold leading-tight tracking-[-0.02em] text-[var(--text-primary)]">
            人工审批
          </h2>

          <div
            role="tablist"
            aria-label="审批与维修工单切换"
            data-approvals-section-switch="true"
            className="inline-flex shrink-0 items-center gap-0.5 rounded-full bg-[var(--glass-pill-bg)] p-0.5"
          >
            {(
              [
                {
                  id: "approvals",
                  label: "待审批",
                  count: counts.pending,
                  accent: counts.pending > 0,
                },
                {
                  id: "workorders",
                  label: "维修工单",
                  count: woCounts.open,
                  accent: woCounts.open > 0,
                },
              ] as const
            ).map((sec) => {
              const active = activeSection === sec.id;
              return (
                <button
                  key={sec.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  data-approvals-section={sec.id}
                  onClick={() => {
                    setActiveSection(sec.id);
                    if (showArchived) {
                      setShowArchived(false);
                    }
                  }}
                  className={cn(
                    "relative inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-xs font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                    active
                      ? "text-[var(--text-primary)]"
                      : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                  )}
                >
                  {active && (
                    <motion.span
                      layoutId="approvals-section-pill"
                      transition={APPLE_SPRING}
                      aria-hidden="true"
                      className="liquid-pill-active pointer-events-none absolute inset-0 rounded-full"
                    />
                  )}
                  <span className="relative z-10">{sec.label}</span>
                  <span
                    data-section-badge={sec.id}
                    className={cn(
                      "relative z-10 font-mono text-[10.5px] tabular-nums",
                      sec.accent
                        ? active
                          ? "font-semibold text-[var(--text-primary)]"
                          : "text-[var(--text-secondary)]"
                        : "opacity-55",
                    )}
                  >
                    {sec.count}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      </header>

      {!canDecide && (
        <div
          data-approvals-readonly-notice="true"
          className="flex items-center gap-2 text-xs text-[var(--text-muted)]"
        >
          <Lock className="h-3.5 w-3.5 shrink-0" />
          <span>
            {activeSection === "approvals"
              ? "只读巡检视角：当前仅可查阅审批决策与审计详情，需运维或管理员角色执行批准或拒绝。"
              : "只读巡检视角：当前仅可查阅维修工单进度与处置闭环记录，需运维或管理员角色接单或完工。"}
          </span>
        </div>
      )}

      {errorMsg && (
        <div className="flex items-center justify-between gap-3 rounded-2xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-4 py-3 text-xs text-rose-700 dark:text-rose-200">
          <span>{errorMsg}</span>
          <RippleButton variant="glass" size="xs" onClick={() => void loadApprovals(true)}>
            重试
          </RippleButton>
        </div>
      )}

      {/* SECTION 1: HITL Approvals Queue */}
      {activeSection === "approvals" && (
        <div data-approvals-section-content="true" className="space-y-5">
          {/* Secondary Approvals Toolbar: Status Filters + Admin Archive Chip + Refresh */}
          <div
            data-approvals-toolbar="true"
            className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--glass-hairline)] pb-4"
          >
            {isViewingArchived ? (
              <div
                role="tablist"
                aria-label="已归档审批状态筛选"
                className="inline-flex flex-wrap items-center gap-0.5 rounded-2xl sm:rounded-full bg-[var(--glass-pill-bg)] p-0.5"
              >
                {(
                  [
                    { id: "all", label: "全部", count: archivedCounts.all },
                    { id: "approved", label: "已批准", count: archivedCounts.approved },
                    { id: "rejected", label: "已拒绝", count: archivedCounts.rejected },
                  ] as const
                ).map((opt) => {
                  const active = archivedStatusFilter === opt.id;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      data-archived-approval-filter={opt.id}
                      onClick={() => setArchivedStatusFilter(opt.id)}
                      className={cn(
                        "relative inline-flex items-center gap-1.5 rounded-full px-2.5 sm:px-3 py-1 text-xs font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                        active
                          ? "text-[var(--text-primary)]"
                          : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                      )}
                    >
                      {active && (
                        <motion.span
                          layoutId="archived-approval-filter-pill"
                          transition={APPLE_SPRING}
                          className="liquid-pill-active absolute inset-0 rounded-full"
                        />
                      )}
                      <span className="relative z-10">{opt.label}</span>
                      <span
                        className={cn(
                          "relative z-10 font-mono text-[10.5px] tabular-nums",
                          active ? "text-[var(--text-secondary)]" : "opacity-65",
                        )}
                      >
                        {opt.count}
                      </span>
                    </button>
                  );
                })}
              </div>
            ) : (
              <div
                role="tablist"
                aria-label="审批状态筛选"
                className="inline-flex flex-wrap items-center gap-0.5 rounded-2xl sm:rounded-full bg-[var(--glass-pill-bg)] p-0.5"
              >
                {(
                  [
                    { id: "pending", label: "待审批", count: counts.pending },
                    { id: "approved", label: "已批准", count: counts.approved },
                    { id: "rejected", label: "已拒绝", count: counts.rejected },
                    { id: "all", label: "全部", count: counts.all },
                  ] as const
                ).map((opt) => {
                  const active = statusFilter === opt.id;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      data-approval-filter={opt.id}
                      onClick={() => setStatusFilter(opt.id)}
                      className={cn(
                        "relative inline-flex items-center gap-1.5 rounded-full px-2.5 sm:px-3 py-1 text-xs font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                        active
                          ? "text-[var(--text-primary)]"
                          : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                      )}
                    >
                      {active && (
                        <motion.span
                          layoutId="approval-filter-pill"
                          transition={APPLE_SPRING}
                          className="liquid-pill-active absolute inset-0 rounded-full"
                        />
                      )}
                      <span className="relative z-10">{opt.label}</span>
                      <span
                        className={cn(
                          "relative z-10 font-mono text-[10.5px] tabular-nums",
                          active ? "text-[var(--text-secondary)]" : "opacity-65",
                        )}
                      >
                        {opt.count}
                      </span>
                    </button>
                  );
                })}
              </div>
            )}

            <div className="ml-auto flex items-center gap-2">
              {canManageArchive && (
                <button
                  type="button"
                  data-approval-archive-toggle="true"
                  aria-pressed={isViewingArchived}
                  onClick={() => setShowArchived((value) => !value)}
                  className={cn(
                    "inline-flex h-7 items-center gap-1.5 rounded-full border px-3 text-xs font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                    isViewingArchived
                      ? "liquid-pill-active border-[var(--glass-border-strong)] text-[var(--text-primary)]"
                      : "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-secondary)] hover:border-[var(--glass-border-strong)] hover:text-[var(--text-primary)]",
                  )}
                >
                  <Archive className="h-3.5 w-3.5 shrink-0 opacity-80" />
                  <span>已归档</span>
                  <span
                    data-approval-archived-count="true"
                    className={cn(
                      "font-mono text-[10.5px] tabular-nums",
                      isViewingArchived ? "text-[var(--text-secondary)]" : "opacity-70",
                    )}
                  >
                    {archivedCounts.all}
                  </span>
                </button>
              )}

              <button
                type="button"
                aria-label="刷新审批队列"
                onClick={() => void loadApprovals(true)}
                disabled={loading}
                className="flex h-7 w-7 items-center justify-center rounded-full text-[var(--text-muted)] hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
              >
                <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
              </button>
            </div>
          </div>

          {/* Admin-only Archived Mode Status Banner */}
          {isViewingArchived && (
            <div
              data-approvals-archived-banner="true"
              className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)] px-4 py-2.5 text-xs"
            >
              <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-[var(--text-secondary)]">
                <span className="inline-flex items-center gap-1.5 font-medium text-[var(--text-primary)]">
                  <Archive className="h-3.5 w-3.5 shrink-0 text-[var(--text-muted)]" />
                  <span>已归档审批记录</span>
                </span>
                <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                  共 {archivedCounts.all} 条
                </span>
                <span className="hidden sm:inline text-[var(--text-muted)]">
                  · 仅管理员可见，支持恢复至当前列表或彻底删除（审计日志永久保留）
                </span>
              </div>
              <button
                type="button"
                data-approval-archive-back="true"
                onClick={() => setShowArchived(false)}
                className="inline-flex shrink-0 items-center gap-1.5 rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-3 py-1 text-xs font-medium text-[var(--text-primary)] transition-colors hover:border-[var(--glass-border-strong)] hover:bg-[var(--surface-hover)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
              >
                <ArrowLeft className="h-3 w-3 shrink-0" />
                <span>返回当前审批</span>
              </button>
            </div>
          )}

          {!hasLoadedOnce && loading && approvals.length === 0 ? (
            <div className="space-y-4">
              <Skeleton className="h-[236px] rounded-[24px]" />
              <Skeleton className="h-[236px] rounded-[24px]" />
            </div>
          ) : approvals.length === 0 ? (
            <div
              data-approvals-empty="true"
              className="flex flex-col items-center justify-center py-20 text-center"
            >
              <div className="flex h-12 w-12 items-center justify-center rounded-full bg-[var(--glass-pill-bg)] text-[var(--text-muted)]">
                {isViewingArchived ? (
                  <Archive className="h-5 w-5" strokeWidth={1.75} />
                ) : (
                  <CheckCircle2 className="h-5 w-5" strokeWidth={1.75} />
                )}
              </div>
              <p className="mt-4 mb-0 text-[15px] font-medium tracking-tight text-[var(--text-primary)]">
                {isViewingArchived
                  ? archivedStatusFilter === "all"
                    ? "暂无已归档审批记录"
                    : "当前筛选下暂无已归档记录"
                  : statusFilter === "pending"
                    ? "当前无待授权操作"
                    : "当前筛选下暂无审批记录"}
              </p>
              <p className="mt-1.5 mb-0 text-xs text-[var(--text-muted)]">
                {isViewingArchived
                  ? "已批准或已拒绝的审批记录归档后会收纳于此，可随时恢复至当前列表或彻底清理"
                  : statusFilter === "pending"
                    ? "所有受控写指令均已闭环，高风险操作将在落库前自动拦截并呈递至此"
                    : "可在「工作台」发起协同诊断以生成新的受控工单或停机建议"}
              </p>
              {isViewingArchived && (
                <button
                  type="button"
                  onClick={() => setShowArchived(false)}
                  className="mt-4 inline-flex items-center gap-1.5 rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-3.5 py-1.5 text-xs font-medium text-[var(--text-primary)] transition-colors hover:border-[var(--glass-border-strong)] hover:bg-[var(--surface-hover)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
                >
                  <ArrowLeft className="h-3.5 w-3.5" />
                  <span>返回当前审批</span>
                </button>
              )}
            </div>
          ) : (
            <div className="space-y-4">
              <AnimatePresence mode="popLayout" initial={false}>
                {approvals.map((item, idx) => {
                  const isPending = item.status === "pending";
                  const safePayload = isPlainRecord(item.payload) ? item.payload : {};
                  const model = buildHumanApprovalModel(item, deviceNameById);
                  const isDetailOpen = expandedDetails.has(item.approval_id);
                  const isArchiveBusy = busyArchiveIds.has(item.approval_id);
                  const showWave = shimmerId === item.approval_id;
                  const approvalCopyKey = `appr-${item.approval_id}`;
                  const targetCopyKey = `target-${item.approval_id}`;
                  const payloadCopyKey = `payload-${item.approval_id}`;
                  const payloadDisplayJson = JSON.stringify(safePayload, null, 2);

                  return (
                    <motion.article
                      key={item.approval_id}
                      layout={prefersReduced ? false : "position"}
                      initial={prefersReduced ? false : { opacity: 0, y: 8 }}
                      animate={{
                        opacity: 1,
                        y: 0,
                        transition: {
                          duration: 0.18,
                          delay: appleStaggerDelay(idx, 0.02, 5),
                          ease: APPLE_EASE,
                        },
                      }}
                      exit={
                        prefersReduced
                          ? { opacity: 0, transition: { duration: 0.1, delay: 0 } }
                          : {
                              opacity: 0,
                              scale: 0.985,
                              y: -4,
                              transition: {
                                duration: 0.12,
                                delay: 0,
                                ease: APPLE_EASE_EXIT,
                              },
                            }
                      }
                      transition={{
                        layout: { duration: 0.2, delay: 0, ease: APPLE_EASE },
                      }}
                      onPointerMove={cardSpotlight.onPointerMove}
                      onPointerLeave={cardSpotlight.onPointerLeave}
                      data-apple-surface="true"
                      data-approval-card={item.approval_id}
                      className="apple-surface liquid-glass-elevated liquid-glass-rim relative overflow-hidden rounded-[24px] p-5 sm:p-6"
                    >
                      {/* Brief Iridescent Shimmer Wave on Approval Decision */}
                      {showWave && (
                        <div
                          aria-hidden="true"
                          className="animate-distortion-wave pointer-events-none absolute inset-0 z-20"
                          style={{
                            background:
                              "linear-gradient(180deg, transparent 0%, rgba(56,189,248,0.12) 32%, rgba(244,114,182,0.1) 52%, rgba(52,211,153,0.12) 70%, transparent 100%)",
                          }}
                        />
                      )}

                      {/* Top Quiet Metadata Line (Single Dot + Pure Text Classification + Time) */}
                      <div className="relative z-10 flex flex-wrap items-center justify-between gap-2">
                        <div className="inline-flex items-center gap-2 text-xs text-[var(--text-secondary)]">
                          <span
                            className={cn("h-1.5 w-1.5 shrink-0 rounded-full", model.dotClass)}
                          />
                          <span className="font-medium">
                            {model.metaLabel}
                            {isViewingArchived ? " · 已归档" : ""}
                          </span>
                        </div>
                        <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                          {formatDateTime(item.created_at)}
                        </span>
                      </div>

                      {/* Hero Natural Chinese Decision Headline */}
                      <h3 className="relative z-10 mt-3.5 mb-0 text-[17px] sm:text-[18px] font-semibold leading-snug tracking-[-0.015em] text-[var(--text-primary)]">
                        {model.headline}
                      </h3>

                      {/* Clean Human-Readable Diagnostic Summary (2-3 Lines, Airy Leading) */}
                      <p className="relative z-10 mt-2.5 mb-0 line-clamp-3 text-[13.5px] leading-[1.7] text-[var(--text-secondary)]">
                        {model.summaryText}
                      </p>

                      {/* Quiet Execution Consequence Note */}
                      <p className="relative z-10 mt-2 mb-0 text-xs text-[var(--text-muted)]">
                        {model.consequenceNote}
                      </p>

                      {/* Frameless Apple Spec Key Facts Row (Zero Bordered Gray Boxes) */}
                      <div
                        data-approval-facts="true"
                        className="relative z-10 mt-5 flex flex-wrap items-center gap-x-6 gap-y-2.5 text-xs"
                      >
                        {model.facts.map((fact) => (
                          <div key={fact.label} className="inline-flex items-baseline gap-1.5">
                            <span className="text-[var(--text-muted)]">{fact.label}</span>
                            <span
                              className={cn(
                                "font-medium",
                                fact.tone === "accent"
                                  ? "text-rose-600/90 dark:text-rose-400"
                                  : "text-[var(--text-primary)]",
                              )}
                            >
                              {fact.value}
                            </span>
                          </div>
                        ))}
                      </div>

                      {/* Quiet Decision & Archive Receipt Metadata (Decided Records Only) */}
                      {!isPending && (
                        <div
                          data-approval-decision-meta={item.approval_id}
                          className="relative z-10 mt-2.5 flex flex-wrap items-baseline gap-x-5 gap-y-1.5 text-xs text-[var(--text-muted)]"
                        >
                          <div className="inline-flex items-baseline gap-1.5">
                            <span>审批人</span>
                            <strong className="font-mono font-medium text-[var(--text-primary)]">
                              {item.reviewer ?? "—"}
                            </strong>
                          </div>
                          {item.decided_at && (
                            <div className="inline-flex items-baseline gap-1.5">
                              <span>审批时间</span>
                              <span className="font-mono tabular-nums text-[var(--text-secondary)]">
                                {formatDateTime(item.decided_at)}
                              </span>
                            </div>
                          )}
                          {isViewingArchived && item.archived_at && (
                            <div className="inline-flex items-baseline gap-1.5">
                              <span>归档时间</span>
                              <span className="font-mono tabular-nums text-[var(--text-secondary)]">
                                {formatDateTime(item.archived_at)}
                              </span>
                            </div>
                          )}
                          {item.review_comment && (
                            <div className="inline-flex min-w-0 items-baseline gap-1.5">
                              <span className="shrink-0">审批意见</span>
                              <span className="break-words text-[var(--text-secondary)]">
                                {item.review_comment}
                              </span>
                            </div>
                          )}
                        </div>
                      )}

                      {/* Single Collapsible Technical & Audit Details Drawer */}
                      <AnimatePresence initial={false}>
                        {isDetailOpen && (
                          <motion.div
                            data-approval-detail-panel={item.approval_id}
                            initial={prefersReduced ? false : { opacity: 0, height: 0 }}
                            animate={{ opacity: 1, height: "auto" }}
                            exit={prefersReduced ? { opacity: 0 } : { opacity: 0, height: 0 }}
                            transition={{ duration: 0.2, ease: APPLE_EASE }}
                            className="relative z-10 overflow-hidden"
                          >
                            <div className="mt-5 border-t border-[var(--glass-hairline)] pt-4 space-y-3.5">
                              <div className="grid grid-cols-1 gap-x-6 gap-y-2.5 text-xs sm:grid-cols-2">
                                <div className="flex items-center justify-between gap-2">
                                  <span className="text-[var(--text-muted)]">审批编号</span>
                                  <button
                                    type="button"
                                    aria-label={`复制审批编号 ${item.approval_id}`}
                                    onClick={() =>
                                      void copyText(
                                        approvalCopyKey,
                                        item.approval_id,
                                        item.approval_id,
                                      )
                                    }
                                    className="inline-flex items-center gap-1.5 font-mono text-[11.5px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                                  >
                                    <span className="truncate">{item.approval_id}</span>
                                    {copiedKey === approvalCopyKey ? (
                                      <Check className="h-3 w-3 shrink-0 text-emerald-500" />
                                    ) : (
                                      <Copy className="h-3 w-3 shrink-0 opacity-55" />
                                    )}
                                  </button>
                                </div>

                                <div className="flex items-center justify-between gap-2">
                                  <span className="text-[var(--text-muted)]">目标编号</span>
                                  <button
                                    type="button"
                                    aria-label={`复制目标编号 ${item.target_id}`}
                                    onClick={() =>
                                      void copyText(
                                        targetCopyKey,
                                        item.target_id,
                                        item.target_id,
                                      )
                                    }
                                    className="inline-flex items-center gap-1.5 font-mono text-[11.5px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                                  >
                                    <span className="truncate">{item.target_id}</span>
                                    {copiedKey === targetCopyKey ? (
                                      <Check className="h-3 w-3 shrink-0 text-emerald-500" />
                                    ) : (
                                      <Copy className="h-3 w-3 shrink-0 opacity-55" />
                                    )}
                                  </button>
                                </div>

                                <div className="flex items-center justify-between gap-2">
                                  <span className="text-[var(--text-muted)]">受控工具</span>
                                  <span className="truncate font-mono text-[11.5px] text-[var(--text-secondary)]">
                                    {model.externalToolName ?? item.tool_name}
                                  </span>
                                </div>

                                <div className="flex items-center justify-between gap-2">
                                  <span className="text-[var(--text-muted)]">关联运行</span>
                                  <span className="truncate font-mono text-[11.5px] text-[var(--text-secondary)]">
                                    {item.run_id ?? "独立提交"}
                                  </span>
                                </div>

                                <div className="flex items-center justify-between gap-2">
                                  <span className="text-[var(--text-muted)]">发起角色</span>
                                  <span className="truncate font-mono text-[11.5px] text-[var(--text-secondary)]">
                                    {item.caller_agent}
                                  </span>
                                </div>

                                {model.alertId && (
                                  <div className="flex items-center justify-between gap-2">
                                    <span className="text-[var(--text-muted)]">关联告警</span>
                                    <span className="truncate font-mono text-[11.5px] text-[var(--text-secondary)]">
                                      {model.alertId}
                                    </span>
                                  </div>
                                )}

                                {model.externalServerName && (
                                  <div className="flex items-center justify-between gap-2">
                                    <span className="text-[var(--text-muted)]">外部服务</span>
                                    <span className="truncate font-mono text-[11.5px] text-[var(--text-secondary)]">
                                      {model.externalServerName}
                                    </span>
                                  </div>
                                )}
                              </div>

                              {model.externalArgsPreview && (
                                <div className="font-mono text-[11px] leading-relaxed text-[var(--text-muted)]">
                                  调用参数：{model.externalArgsPreview}
                                </div>
                              )}

                              <div className="overflow-hidden rounded-2xl bg-[var(--glass-code-bg)]">
                                <div className="flex items-center justify-between border-b border-[var(--glass-hairline)] px-4 py-2">
                                  <span className="text-[11px] font-medium text-[var(--text-muted)]">
                                    载荷 JSON
                                  </span>
                                  <button
                                    type="button"
                                    aria-label="复制结构化载荷 JSON"
                                    onClick={() =>
                                      void copyText(
                                        payloadCopyKey,
                                        JSON.stringify(safePayload, null, 2),
                                        "载荷 JSON",
                                      )
                                    }
                                    className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-medium text-[var(--text-muted)] transition-colors hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)] cursor-pointer"
                                  >
                                    {copiedKey === payloadCopyKey ? (
                                      <>
                                        <Check className="h-3 w-3 text-emerald-500" />
                                        <span>已复制</span>
                                      </>
                                    ) : (
                                      <>
                                        <Copy className="h-3 w-3" />
                                        <span>复制 JSON</span>
                                      </>
                                    )}
                                  </button>
                                </div>
                                <pre className="m-0 max-h-64 overflow-y-auto whitespace-pre-wrap break-words p-4 font-mono text-[11px] leading-relaxed text-[var(--text-secondary)]">
                                  {payloadDisplayJson}
                                </pre>
                              </div>
                            </div>
                          </motion.div>
                        )}
                      </AnimatePresence>

                      {/* Clean 2-End Hairline Footer Bar: Left Details Toggle | Right Contextual Actions */}
                      <div className="relative z-10 mt-5 flex flex-col gap-3 border-t border-[var(--glass-hairline)] pt-4 sm:flex-row sm:items-center sm:justify-between">
                        <button
                          type="button"
                          aria-expanded={isDetailOpen}
                          data-approval-detail-toggle={item.approval_id}
                          onClick={() =>
                            setExpandedDetails((prev) => {
                              const next = new Set(prev);
                              if (next.has(item.approval_id)) {
                                next.delete(item.approval_id);
                              } else {
                                next.add(item.approval_id);
                              }
                              return next;
                            })
                          }
                          className="inline-flex items-center gap-1.5 text-xs font-medium text-[var(--text-muted)] transition-colors hover:text-[var(--text-primary)] cursor-pointer self-start sm:self-auto"
                        >
                          <span>技术与审计详情</span>
                          <ChevronDown
                            className={cn(
                              "h-3.5 w-3.5 transition-transform duration-150",
                              isDetailOpen && "rotate-180",
                            )}
                          />
                        </button>

                        {!isViewingArchived && isPending ? (
                          <div className="flex w-full sm:w-auto items-center gap-2">
                            <RippleButton
                              variant="ghost"
                              size="md"
                              disabled={!canDecide}
                              title={!canDecide ? "只读巡检视角无审批权限" : undefined}
                              data-approval-reject-btn={item.approval_id}
                              className="flex-1 sm:flex-initial h-9 px-4 text-[var(--text-secondary)] hover:text-rose-600 dark:hover:text-rose-400"
                              onClick={() =>
                                openDecisionDialog(item, "rejected", model.headline)
                              }
                            >
                              拒绝
                            </RippleButton>
                            <RippleButton
                              variant="apple"
                              size="md"
                              disabled={!canDecide}
                              title={!canDecide ? "只读巡检视角无审批权限" : undefined}
                              data-approval-approve-btn={item.approval_id}
                              className="flex-1 sm:flex-initial h-9 px-5 font-medium"
                              onClick={() =>
                                openDecisionDialog(item, "approved", model.headline)
                              }
                            >
                              批准执行
                            </RippleButton>
                          </div>
                        ) : canManageArchive && !isViewingArchived && !isPending ? (
                          <div
                            data-approval-admin-actions={item.approval_id}
                            className="flex w-full sm:w-auto items-center justify-end gap-2"
                          >
                            <RippleButton
                              variant="ghost"
                              size="sm"
                              disabled={isArchiveBusy || archiveSubmitting}
                              data-approval-archive-btn={item.approval_id}
                              className="h-8 border border-[var(--glass-border)] px-3 text-xs text-[var(--text-secondary)] hover:border-[var(--glass-border-strong)] hover:text-[var(--text-primary)]"
                              onClick={() =>
                                openArchiveDialog(item, "archive", model.headline)
                              }
                            >
                              {isArchiveBusy ? (
                                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                              ) : (
                                <Archive className="h-3.5 w-3.5" />
                              )}
                              <span>归档</span>
                            </RippleButton>
                          </div>
                        ) : canManageArchive && isViewingArchived ? (
                          <div
                            data-approval-admin-actions={item.approval_id}
                            className="flex w-full sm:w-auto items-center justify-end gap-2"
                          >
                            <RippleButton
                              variant="glass"
                              size="sm"
                              disabled={isArchiveBusy || archiveSubmitting}
                              data-approval-restore-btn={item.approval_id}
                              className="flex-1 sm:flex-initial h-8 px-3.5 text-xs"
                              onClick={() =>
                                openArchiveDialog(item, "restore", model.headline)
                              }
                            >
                              {isArchiveBusy ? (
                                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                              ) : (
                                <RotateCcw className="h-3.5 w-3.5" />
                              )}
                              <span>恢复</span>
                            </RippleButton>
                            {item.status !== "pending" && (
                              <RippleButton
                                variant="reject"
                                size="sm"
                                disabled={isArchiveBusy || archiveSubmitting}
                                data-approval-delete-btn={item.approval_id}
                                className="flex-1 sm:flex-initial h-8 px-3.5 text-xs text-rose-600/90 dark:text-rose-400 hover:bg-rose-500/10"
                                onClick={() =>
                                  openArchiveDialog(item, "delete", model.headline)
                                }
                              >
                                <Trash2 className="h-3.5 w-3.5" />
                                <span>删除</span>
                              </RippleButton>
                            )}
                          </div>
                        ) : null}
                      </div>
                    </motion.article>
                  );
                })}
              </AnimatePresence>
            </div>
          )}
        </div>
      )}

      {/* SECTION 2: Maintenance Workorder Execution Closure Queue */}
      {activeSection === "workorders" && (
        <div data-workorders-view="true" className="space-y-5">
          {/* Secondary Workorders Toolbar: Status Filters + Refresh */}
          <div
            data-workorders-toolbar="true"
            className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--glass-hairline)] pb-4"
          >
            <div
              role="tablist"
              aria-label="维修工单状态筛选"
              className="inline-flex flex-wrap items-center gap-0.5 rounded-2xl sm:rounded-full bg-[var(--glass-pill-bg)] p-0.5"
            >
              {(
                [
                  { id: "approved", label: "待开工", count: woCounts.approved },
                  { id: "in_progress", label: "维修中", count: woCounts.in_progress },
                  { id: "resolved", label: "已完工", count: woCounts.resolved },
                  { id: "all", label: "全部", count: woCounts.all },
                ] as const
              ).map((opt) => {
                const active = woStatusFilter === opt.id;
                return (
                  <button
                    key={opt.id}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    data-workorder-filter={opt.id}
                    onClick={() => setWoStatusFilter(opt.id)}
                    className={cn(
                      "relative inline-flex items-center gap-1.5 rounded-full px-2.5 sm:px-3 py-1 text-xs font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                      active
                        ? "text-[var(--text-primary)]"
                        : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                    )}
                  >
                    {active && (
                      <motion.span
                        layoutId="workorder-filter-pill"
                        transition={APPLE_SPRING}
                        className="liquid-pill-active absolute inset-0 rounded-full"
                      />
                    )}
                    <span className="relative z-10">{opt.label}</span>
                    <span
                      className={cn(
                        "relative z-10 font-mono text-[10.5px] tabular-nums",
                        active ? "text-[var(--text-secondary)]" : "opacity-65",
                      )}
                    >
                      {opt.count}
                    </span>
                  </button>
                );
              })}
            </div>

            <button
              type="button"
              aria-label="刷新维修工单"
              onClick={() => void loadApprovals(true)}
              disabled={loading}
              className="ml-auto flex h-7 w-7 items-center justify-center rounded-full text-[var(--text-muted)] hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
            >
              <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
            </button>
          </div>

          {!hasLoadedOnce && loading && allWorkorders.length === 0 ? (
            <div className="space-y-4">
              <Skeleton className="h-[248px] rounded-[24px]" />
              <Skeleton className="h-[248px] rounded-[24px]" />
            </div>
          ) : visibleWorkorders.length === 0 ? (
            <div
              data-workorders-empty="true"
              className="flex flex-col items-center justify-center py-20 text-center"
            >
              <div className="flex h-12 w-12 items-center justify-center rounded-full bg-[var(--glass-pill-bg)] text-[var(--text-muted)]">
                <Wrench className="h-5 w-5" strokeWidth={1.75} />
              </div>
              <p className="mt-4 mb-0 text-[15px] font-medium tracking-tight text-[var(--text-primary)]">
                {woStatusFilter === "approved"
                  ? "当前无待开工维修工单"
                  : woStatusFilter === "in_progress"
                    ? "当前无维修中工单"
                    : woStatusFilter === "resolved"
                      ? "暂无已完工历史工单"
                      : "暂无已批准的维修工单"}
              </p>
              <p className="mt-1.5 mb-0 text-xs text-[var(--text-muted)]">
                可在「待审批」中批准工单草稿后，在此接单开工并完成设备复归与 SOP 沉淀闭环
              </p>
            </div>
          ) : (
            <div className="space-y-4">
              <AnimatePresence mode="popLayout" initial={false}>
                {visibleWorkorders.map((wo, idx) => {
                  const statusLabel =
                    getOwn(WORKORDER_STATUS_LABELS, wo.status) ?? "处理中";
                  const statusDot =
                    getOwn(WORKORDER_STATUS_DOTS, wo.status) ??
                    WORKORDER_STATUS_DOTS.approved;
                  const priorityLabel =
                    getOwn(PRIORITY_LABELS, wo.priority) ?? "常规";
                  const devStatusInfo =
                    getOwn(DEVICE_STATUS_META, wo.device_status) ??
                    DEVICE_STATUS_META.offline;
                  const callerLabel =
                    getOwn(
                      CALLER_AGENT_LABELS,
                      wo.created_by_agent.trim().toLowerCase(),
                    ) ?? wo.created_by_agent;
                  const cleanTitle = humanizeOperationsCopy(wo.title);
                  const cleanDesc = humanizeOperationsCopy(wo.description);
                  const isDetailOpen = expandedWoDetails.has(wo.workorder_id);
                  const isStarting = startingIds.has(wo.workorder_id);
                  const showWave = shimmerId === wo.workorder_id;
                  const woIdCopyKey = `wo-${wo.workorder_id}`;
                  const woDevCopyKey = `wo-dev-${wo.workorder_id}`;
                  const woSopCopyKey = `wo-sop-${wo.workorder_id}`;
                  const displayTime = wo.completed_at ?? wo.started_at ?? wo.created_at;

                  return (
                    <motion.article
                      key={wo.workorder_id}
                      layout={prefersReduced ? false : "position"}
                      initial={prefersReduced ? false : { opacity: 0, y: 8 }}
                      animate={{
                        opacity: 1,
                        y: 0,
                        transition: {
                          duration: 0.18,
                          delay: appleStaggerDelay(idx, 0.02, 5),
                          ease: APPLE_EASE,
                        },
                      }}
                      exit={
                        prefersReduced
                          ? { opacity: 0, transition: { duration: 0.1, delay: 0 } }
                          : {
                              opacity: 0,
                              scale: 0.985,
                              y: -4,
                              transition: {
                                duration: 0.12,
                                delay: 0,
                                ease: APPLE_EASE_EXIT,
                              },
                            }
                      }
                      transition={{
                        layout: { duration: 0.2, delay: 0, ease: APPLE_EASE },
                      }}
                      onPointerMove={cardSpotlight.onPointerMove}
                      onPointerLeave={cardSpotlight.onPointerLeave}
                      data-apple-surface="true"
                      data-workorder-card={wo.workorder_id}
                      data-workorder-status={wo.status}
                      className="apple-surface liquid-glass-elevated liquid-glass-rim relative overflow-hidden rounded-[24px] p-5 sm:p-6"
                    >
                      {showWave && (
                        <div
                          aria-hidden="true"
                          className="animate-distortion-wave pointer-events-none absolute inset-0 z-20"
                          style={{
                            background:
                              "linear-gradient(180deg, transparent 0%, rgba(56,189,248,0.12) 32%, rgba(244,114,182,0.1) 52%, rgba(52,211,153,0.12) 70%, transparent 100%)",
                          }}
                        />
                      )}

                      {/* Top Quiet Metadata Line */}
                      <div className="relative z-10 flex flex-wrap items-center justify-between gap-2">
                        <div className="inline-flex items-center gap-2 text-xs text-[var(--text-secondary)]">
                          <span
                            className={cn(
                              "h-1.5 w-1.5 shrink-0 rounded-full",
                              statusDot,
                            )}
                          />
                          <span className="font-medium">
                            {statusLabel} · {priorityLabel}
                          </span>
                        </div>
                        <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                          {formatDateTime(displayTime)}
                        </span>
                      </div>

                      {/* Natural Chinese Workorder Title */}
                      <h3 className="relative z-10 mt-3.5 mb-0 text-[17px] sm:text-[18px] font-semibold leading-snug tracking-[-0.015em] text-[var(--text-primary)]">
                        {cleanTitle}
                      </h3>

                      {/* Clean Fault Summary */}
                      <p className="relative z-10 mt-2.5 mb-0 line-clamp-3 text-[13.5px] leading-[1.7] text-[var(--text-secondary)]">
                        {cleanDesc}
                      </p>

                      {/* Frameless Apple Spec Row */}
                      <div
                        data-workorder-facts="true"
                        className="relative z-10 mt-5 flex flex-wrap items-center gap-x-6 gap-y-2.5 text-xs"
                      >
                        <div className="inline-flex items-baseline gap-1.5">
                          <span className="text-[var(--text-muted)]">目标设备</span>
                          <span className="font-medium text-[var(--text-primary)]">
                            {wo.device_name}
                          </span>
                        </div>

                        <div className="inline-flex items-baseline gap-1.5">
                          <span className="text-[var(--text-muted)]">设备状态</span>
                          {wo.device_status === "maintenance" ? (
                            <span
                              data-wo-maintenance-lock={wo.workorder_id}
                              className="inline-flex items-center gap-1 font-medium text-amber-600/95 dark:text-amber-400"
                            >
                              <Lock className="h-3 w-3 shrink-0" />
                              <span>停机维护锁定</span>
                            </span>
                          ) : (
                            <span
                              className={cn(
                                "font-medium",
                                devStatusInfo.tone === "danger"
                                  ? "text-rose-600/90 dark:text-rose-400"
                                  : devStatusInfo.tone === "warn"
                                    ? "text-amber-600/90 dark:text-amber-400"
                                    : devStatusInfo.tone === "ok"
                                      ? "text-emerald-600/90 dark:text-emerald-400"
                                      : "text-[var(--text-primary)]",
                              )}
                            >
                              {devStatusInfo.label}
                            </span>
                          )}
                        </div>

                        <div className="inline-flex items-baseline gap-1.5">
                          <span className="text-[var(--text-muted)]">活跃告警</span>
                          <span
                            className={cn(
                              "font-mono font-medium tabular-nums",
                              wo.active_alert_count > 0
                                ? "text-rose-600/90 dark:text-rose-400"
                                : "text-[var(--text-primary)]",
                            )}
                          >
                            {wo.active_alert_count} 条
                          </span>
                        </div>

                        <div className="inline-flex items-baseline gap-1.5">
                          <span className="text-[var(--text-muted)]">
                            {wo.completed_by
                              ? "完工工程师"
                              : wo.started_by
                                ? "接单人"
                                : "发起方"}
                          </span>
                          <span className="font-medium text-[var(--text-primary)]">
                            {wo.completed_by ?? wo.started_by ?? callerLabel}
                          </span>
                        </div>
                      </div>

                      {/* Resolved Closure Receipt (Frameless Hairline Section, Zero Nested Gray Box) */}
                      {wo.status === "resolved" && (
                        <div
                          data-workorder-resolution={wo.workorder_id}
                          className="relative z-10 mt-5 border-t border-[var(--glass-hairline)] pt-4 space-y-2.5"
                        >
                          {wo.resolution_notes && (
                            <div className="space-y-1">
                              <div className="text-[11px] font-medium text-[var(--text-muted)]">
                                实际处置记录
                              </div>
                              <p className="m-0 whitespace-pre-wrap text-[13px] leading-[1.65] text-[var(--text-primary)]">
                                {wo.resolution_notes}
                              </p>
                            </div>
                          )}

                          {wo.replaced_parts && wo.replaced_parts.trim().length > 0 && (
                            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1 text-xs">
                              <span className="text-[var(--text-muted)]">更换备件</span>
                              <span className="text-[var(--text-secondary)]">
                                {wo.replaced_parts}
                              </span>
                            </div>
                          )}

                          {wo.sop_doc_id && (
                            <div className="pt-1">
                              <button
                                type="button"
                                data-wo-sop-link={wo.workorder_id}
                                onClick={() => onOpenKnowledge?.(wo.device_id)}
                                className="inline-flex items-center gap-2 rounded-full border border-emerald-500/25 bg-emerald-500/[0.08] px-3.5 py-1.5 text-xs font-medium text-emerald-700 dark:text-emerald-300 transition-colors hover:bg-emerald-500/[0.15] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-400"
                              >
                                <BookOpen className="h-3.5 w-3.5 shrink-0" />
                                <span>已沉淀设备专属 SOP · 前往知识库 →</span>
                              </button>
                            </div>
                          )}
                        </div>
                      )}

                      {/* Collapsible Technical & Audit Details Drawer */}
                      <AnimatePresence initial={false}>
                        {isDetailOpen && (
                          <motion.div
                            data-wo-detail-panel={wo.workorder_id}
                            initial={prefersReduced ? false : { opacity: 0, height: 0 }}
                            animate={{ opacity: 1, height: "auto" }}
                            exit={prefersReduced ? { opacity: 0 } : { opacity: 0, height: 0 }}
                            transition={{ duration: 0.2, ease: APPLE_EASE }}
                            className="relative z-10 overflow-hidden"
                          >
                            <div className="mt-5 border-t border-[var(--glass-hairline)] pt-4">
                              <div className="grid grid-cols-1 gap-x-6 gap-y-2.5 text-xs sm:grid-cols-2">
                                <div className="flex items-center justify-between gap-2">
                                  <span className="text-[var(--text-muted)]">工单编号</span>
                                  <button
                                    type="button"
                                    aria-label={`复制工单编号 ${wo.workorder_id}`}
                                    onClick={() =>
                                      void copyText(
                                        woIdCopyKey,
                                        wo.workorder_id,
                                        wo.workorder_id,
                                      )
                                    }
                                    className="inline-flex items-center gap-1.5 font-mono text-[11.5px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                                  >
                                    <span className="truncate">{wo.workorder_id}</span>
                                    {copiedKey === woIdCopyKey ? (
                                      <Check className="h-3 w-3 shrink-0 text-emerald-500" />
                                    ) : (
                                      <Copy className="h-3 w-3 shrink-0 opacity-55" />
                                    )}
                                  </button>
                                </div>

                                <div className="flex items-center justify-between gap-2">
                                  <span className="text-[var(--text-muted)]">设备编号</span>
                                  <button
                                    type="button"
                                    aria-label={`复制设备编号 ${wo.device_id}`}
                                    onClick={() =>
                                      void copyText(
                                        woDevCopyKey,
                                        wo.device_id,
                                        wo.device_id,
                                      )
                                    }
                                    className="inline-flex items-center gap-1.5 font-mono text-[11.5px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                                  >
                                    <span className="truncate">{wo.device_id}</span>
                                    {copiedKey === woDevCopyKey ? (
                                      <Check className="h-3 w-3 shrink-0 text-emerald-500" />
                                    ) : (
                                      <Copy className="h-3 w-3 shrink-0 opacity-55" />
                                    )}
                                  </button>
                                </div>

                                <div className="flex items-center justify-between gap-2">
                                  <span className="text-[var(--text-muted)]">所属产线</span>
                                  <span className="truncate font-mono text-[11.5px] text-[var(--text-secondary)]">
                                    {wo.line_id ?? "—"}
                                  </span>
                                </div>

                                <div className="flex items-center justify-between gap-2">
                                  <span className="text-[var(--text-muted)]">关联告警</span>
                                  <span className="truncate font-mono text-[11.5px] text-[var(--text-secondary)]">
                                    {wo.alert_id ?? "无关联告警"}
                                  </span>
                                </div>

                                <div className="flex items-center justify-between gap-2">
                                  <span className="text-[var(--text-muted)]">创建来源</span>
                                  <span className="truncate font-mono text-[11.5px] text-[var(--text-secondary)]">
                                    {wo.created_by_agent}
                                  </span>
                                </div>

                                <div className="flex items-center justify-between gap-2">
                                  <span className="text-[var(--text-muted)]">创建时间</span>
                                  <span className="truncate font-mono text-[11.5px] tabular-nums text-[var(--text-secondary)]">
                                    {formatDateTime(wo.created_at)}
                                  </span>
                                </div>

                                {wo.started_by && (
                                  <div className="flex items-center justify-between gap-2">
                                    <span className="text-[var(--text-muted)]">接单开工</span>
                                    <span className="truncate font-mono text-[11.5px] tabular-nums text-[var(--text-secondary)]">
                                      {wo.started_by}
                                      {wo.started_at
                                        ? ` · ${formatDateTime(wo.started_at)}`
                                        : ""}
                                    </span>
                                  </div>
                                )}

                                {wo.completed_by && (
                                  <div className="flex items-center justify-between gap-2">
                                    <span className="text-[var(--text-muted)]">完工闭环</span>
                                    <span className="truncate font-mono text-[11.5px] tabular-nums text-[var(--text-secondary)]">
                                      {wo.completed_by}
                                      {wo.completed_at
                                        ? ` · ${formatDateTime(wo.completed_at)}`
                                        : ""}
                                    </span>
                                  </div>
                                )}

                                {wo.sop_doc_id && (
                                  <div className="flex items-center justify-between gap-2 sm:col-span-2">
                                    <span className="text-[var(--text-muted)]">沉淀 SOP 编号</span>
                                    <button
                                      type="button"
                                      aria-label={`复制 SOP 编号 ${wo.sop_doc_id}`}
                                      onClick={() =>
                                        void copyText(
                                          woSopCopyKey,
                                          wo.sop_doc_id ?? "",
                                          wo.sop_doc_id ?? "SOP 编号",
                                        )
                                      }
                                      className="inline-flex items-center gap-1.5 font-mono text-[11.5px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                                    >
                                      <span className="truncate">{wo.sop_doc_id}</span>
                                      {copiedKey === woSopCopyKey ? (
                                        <Check className="h-3 w-3 shrink-0 text-emerald-500" />
                                      ) : (
                                        <Copy className="h-3 w-3 shrink-0 opacity-55" />
                                      )}
                                    </button>
                                  </div>
                                )}
                              </div>
                            </div>
                          </motion.div>
                        )}
                      </AnimatePresence>

                      {/* Minimal Hairline Footer Bar */}
                      <div className="relative z-10 mt-5 flex flex-col gap-3 border-t border-[var(--glass-hairline)] pt-4 sm:flex-row sm:items-center sm:justify-between">
                        <button
                          type="button"
                          aria-expanded={isDetailOpen}
                          data-wo-detail-toggle={wo.workorder_id}
                          onClick={() =>
                            setExpandedWoDetails((prev) => {
                              const next = new Set(prev);
                              if (next.has(wo.workorder_id)) {
                                next.delete(wo.workorder_id);
                              } else {
                                next.add(wo.workorder_id);
                              }
                              return next;
                            })
                          }
                          className="inline-flex items-center gap-1.5 text-xs font-medium text-[var(--text-muted)] transition-colors hover:text-[var(--text-primary)] cursor-pointer self-start sm:self-auto"
                        >
                          <span>技术与审计详情</span>
                          <ChevronDown
                            className={cn(
                              "h-3.5 w-3.5 transition-transform duration-150",
                              isDetailOpen && "rotate-180",
                            )}
                          />
                        </button>

                        {wo.status === "resolved" ? (
                          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-[var(--text-muted)]">
                            <span>
                              完工工程师{" "}
                              <strong className="font-mono font-medium text-[var(--text-primary)]">
                                {wo.completed_by ?? "—"}
                              </strong>
                            </span>
                            <span className="font-mono tabular-nums">
                              {wo.completed_at ? formatDateTime(wo.completed_at) : "—"}
                            </span>
                          </div>
                        ) : !canDecide ? (
                          <span className="inline-flex items-center gap-1.5 text-xs text-[var(--text-muted)]">
                            <Lock className="h-3 w-3 shrink-0" />
                            <span>只读视角 · 需运维或管理员执行</span>
                          </span>
                        ) : wo.status === "approved" ? (
                          <div className="flex w-full sm:w-auto items-center gap-2">
                            <RippleButton
                              variant="glass"
                              size="md"
                              disabled={isStarting}
                              data-wo-start-btn={wo.workorder_id}
                              className="flex-1 sm:flex-initial h-9 px-4"
                              onClick={() => void handleStartWorkorder(wo)}
                            >
                              {isStarting ? (
                                <>
                                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                                  <span>接单中…</span>
                                </>
                              ) : (
                                <>
                                  <Play className="h-3.5 w-3.5" />
                                  <span>接单开工</span>
                                </>
                              )}
                            </RippleButton>
                            <RippleButton
                              variant="apple"
                              size="md"
                              disabled={isStarting}
                              data-wo-complete-btn={wo.workorder_id}
                              className="flex-1 sm:flex-initial h-9 px-5 font-medium"
                              onClick={() => openCompleteModal(wo)}
                            >
                              完工闭环
                            </RippleButton>
                          </div>
                        ) : (
                          <div className="flex w-full sm:w-auto items-center gap-2">
                            <RippleButton
                              variant="apple"
                              size="md"
                              data-wo-complete-btn={wo.workorder_id}
                              className="flex-1 sm:flex-initial h-9 px-5 font-medium"
                              onClick={() => openCompleteModal(wo)}
                            >
                              完工闭环
                            </RippleButton>
                          </div>
                        )}
                      </div>
                    </motion.article>
                  );
                })}
              </AnimatePresence>
            </div>
          )}
        </div>
      )}

      {/* Apple Sheet Receipt Dialog: Workorder Completion Closure (1280x720 Zero-Clip Scrollable) */}
      <Dialog
        open={completeTarget !== null}
        onOpenChange={(open) => {
          if (!open) closeCompleteModal();
        }}
      >
        <DialogContent
          data-wo-complete-dialog="true"
          className="max-w-[500px] max-h-[calc(100vh-2rem)] overflow-y-auto rounded-[28px] p-5 sm:p-6"
        >
          {completeTarget && (
            <div className="space-y-4">
              <div className="flex flex-col items-center text-center">
                <div className="flex h-10 w-10 items-center justify-center rounded-full bg-[#1d1d1f] text-white dark:bg-white dark:text-[#09090b]">
                  <CheckCircle2 className="h-5 w-5" strokeWidth={2.2} />
                </div>
                <DialogTitle className="mt-2.5 text-[17px] font-semibold">
                  维修工单完工闭环
                </DialogTitle>
                <DialogDescription className="mt-1 text-xs leading-relaxed text-[var(--text-secondary)]">
                  {humanizeOperationsCopy(completeTarget.title)} ·{" "}
                  <span className="font-medium text-[var(--text-primary)]">
                    {completeTarget.device_name}
                  </span>
                </DialogDescription>
              </div>

              <div className="space-y-3 border-t border-[var(--glass-hairline)] pt-3.5">
                {/* 1. Resolution Notes (Required 5..4000) */}
                <label className="block space-y-1">
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-medium text-[var(--text-primary)]">
                      实际处置说明 *
                    </span>
                    <span
                      className={cn(
                        "font-mono text-[10.5px] tabular-nums",
                        completeNotesTrimmedLen > 0 && completeNotesTrimmedLen < 5
                          ? "text-amber-600 dark:text-amber-400"
                          : "text-[var(--text-muted)]",
                      )}
                    >
                      {completeNotes.length}/4000
                    </span>
                  </div>
                  <textarea
                    rows={2}
                    maxLength={4000}
                    value={completeNotes}
                    onChange={(e) => setCompleteNotes(e.target.value)}
                    data-complete-notes-input="true"
                    placeholder="请详细记录故障根因确认、现场处置步骤与复检结果（至少 5 字）…"
                    className="w-full resize-none rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 py-2 text-xs leading-relaxed text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                  />
                  {completeNotesTrimmedLen > 0 && completeNotesTrimmedLen < 5 && (
                    <span className="block text-[11px] text-amber-600 dark:text-amber-400">
                      还需至少 {5 - completeNotesTrimmedLen} 个字符方可提交完工闭环。
                    </span>
                  )}
                </label>

                {/* 2. Replaced Parts (Optional <=500) */}
                <label className="block space-y-1">
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-medium text-[var(--text-secondary)]">
                      更换备件记录（选填）
                    </span>
                    <span className="font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
                      {completeParts.length}/500
                    </span>
                  </div>
                  <input
                    type="text"
                    maxLength={500}
                    value={completeParts}
                    onChange={(e) => setCompleteParts(e.target.value)}
                    data-complete-parts-input="true"
                    placeholder="例如：主轴前轴承 7014C × 2、主油路滤芯 × 1"
                    className="h-8 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                  />
                </label>

                {/* 3. Linked Execution Closure Switches (Clean Hairline Rows) */}
                <div className="divide-y divide-[var(--glass-hairline)] border-y border-[var(--glass-hairline)]">
                  <div className="flex items-center justify-between gap-4 py-2.5">
                    <div className="min-w-0 space-y-0.5">
                      <div className="text-xs font-medium text-[var(--text-primary)]">
                        同步恢复设备为运行态
                      </div>
                      <div
                        className={cn(
                          "text-[11px] leading-snug",
                          completeTarget.device_status === "maintenance"
                            ? "text-amber-600/95 dark:text-amber-400"
                            : "text-[var(--text-muted)]",
                        )}
                      >
                        {completeRestoreHint}
                      </div>
                    </div>
                    <Switch
                      checked={restoreDeviceRunning}
                      onCheckedChange={setRestoreDeviceRunning}
                      aria-label="同步恢复设备为运行态"
                      data-complete-restore-switch="true"
                    />
                  </div>

                  <div className="flex items-center justify-between gap-4 py-2.5">
                    <div className="min-w-0 space-y-0.5">
                      <div className="text-xs font-medium text-[var(--text-primary)]">
                        自动消除该设备活跃告警
                      </div>
                      <div className="text-[11px] leading-snug text-[var(--text-muted)]">
                        {completeTarget.active_alert_count > 0
                          ? `当前共有 ${completeTarget.active_alert_count} 条未闭环告警，完工后将一并标记为已解决`
                          : "当前该设备无活跃未闭环告警"}
                      </div>
                    </div>
                    <Switch
                      checked={resolveRelatedAlerts}
                      onCheckedChange={setResolveRelatedAlerts}
                      aria-label="自动消除该设备活跃告警"
                      data-complete-alerts-switch="true"
                    />
                  </div>

                  <div className="py-2.5 space-y-2">
                    <div className="flex items-center justify-between gap-4">
                      <div className="min-w-0 space-y-0.5">
                        <div className="text-xs font-medium text-[var(--text-primary)]">
                          将本次排障经验沉淀为该设备专属 SOP
                        </div>
                        <div className="text-[11px] leading-snug text-[var(--text-muted)]">
                          保存后 0 秒热重载至知识库，仅对该设备生效不串台
                        </div>
                      </div>
                      <Switch
                        checked={saveAsSop}
                        onCheckedChange={setSaveAsSop}
                        aria-label="将本次排障经验沉淀为该设备专属 SOP"
                        data-complete-sop-switch="true"
                      />
                    </div>

                    <AnimatePresence initial={false}>
                      {saveAsSop && (
                        <motion.div
                          initial={prefersReduced ? false : { opacity: 0, height: 0 }}
                          animate={{ opacity: 1, height: "auto" }}
                          exit={prefersReduced ? { opacity: 0 } : { opacity: 0, height: 0 }}
                          transition={{ duration: 0.16, ease: APPLE_EASE }}
                          className="overflow-hidden"
                        >
                          <label className="block space-y-1 pt-0.5">
                            <div className="flex items-center justify-between text-[11px]">
                              <span className="text-[var(--text-secondary)]">
                                SOP 标题（选填，留空自动生成）
                              </span>
                              <span className="font-mono text-[10px] tabular-nums text-[var(--text-muted)]">
                                {sopTitle.length}/200
                              </span>
                            </div>
                            <input
                              type="text"
                              maxLength={200}
                              value={sopTitle}
                              onChange={(e) => setSopTitle(e.target.value)}
                              data-complete-sop-title-input="true"
                              placeholder={`【实战沉淀】${completeTarget.device_name} — ${humanizeOperationsCopy(completeTarget.title)}`}
                              className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                            />
                          </label>
                        </motion.div>
                      )}
                    </AnimatePresence>
                  </div>
                </div>
              </div>

              <div className="space-y-1.5 pt-0.5">
                <RippleButton
                  variant="apple"
                  size="md"
                  data-complete-submit-btn="true"
                  className="h-10 w-full font-semibold"
                  onClick={() => void handleConfirmComplete()}
                  disabled={completing || completeNotesTrimmedLen < 5}
                >
                  {completing ? (
                    <>
                      <Loader2 className="h-4 w-4 animate-spin" />
                      <span>提交闭环中…</span>
                    </>
                  ) : (
                    <span>确认完工闭环</span>
                  )}
                </RippleButton>
                <button
                  type="button"
                  disabled={completing}
                  onClick={closeCompleteModal}
                  className="w-full py-1 text-center text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-40"
                >
                  取消
                </button>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* Apple Centered Receipt Confirmation Dialog (Viewport-Safe Scroll) */}
      <Dialog
        open={modalState !== null}
        onOpenChange={(open) => {
          if (!open && !submitting) setModalState(null);
        }}
      >
        <DialogContent className="max-w-[440px] max-h-[calc(100vh-2rem)] overflow-y-auto rounded-[28px] p-6 sm:p-7">
          {modalState && (
            <div className="space-y-5">
              <div className="flex flex-col items-center text-center">
                <div
                  className={cn(
                    "flex h-11 w-11 items-center justify-center rounded-full",
                    modalState.decision === "approved"
                      ? "bg-[#1d1d1f] text-white dark:bg-white dark:text-[#09090b]"
                      : "bg-rose-500/12 text-rose-500",
                  )}
                >
                  {modalState.decision === "approved" ? (
                    <Check className="h-5 w-5" strokeWidth={2.4} />
                  ) : (
                    <AlertTriangle className="h-5 w-5" />
                  )}
                </div>
                <DialogTitle className="mt-3.5 text-lg font-semibold">
                  {modalState.decision === "approved"
                    ? "确认批准执行"
                    : "确认拒绝此请求"}
                </DialogTitle>
                <DialogDescription className="mt-1.5 text-xs leading-relaxed text-[var(--text-secondary)]">
                  {modalState.headline}
                </DialogDescription>
              </div>

              <p className="m-0 border-y border-[var(--glass-hairline)] py-3 text-xs leading-relaxed text-[var(--text-secondary)]">
                {modalState.decision === "approved"
                  ? (
                      getOwn(ACTION_META, modalState.item.action_type) ??
                      ACTION_META.draft_workorder
                    ).impactApprove
                  : (
                      getOwn(ACTION_META, modalState.item.action_type) ??
                      ACTION_META.draft_workorder
                    ).impactReject}
              </p>

              <div className="space-y-3">
                <label className="block space-y-1.5">
                  <div className="flex items-center justify-between text-xs">
                    <span className="text-[var(--text-secondary)]">
                      {boundReviewer ? "当前审批人（已绑定登录态）" : "审批人 *"}
                    </span>
                    <span className="font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
                      {boundReviewer
                        ? currentUser?.display_name ?? boundReviewer
                        : `${modalReviewer.length}/64`}
                    </span>
                  </div>
                  <input
                    type="text"
                    maxLength={64}
                    readOnly={Boolean(boundReviewer)}
                    value={boundReviewer ?? modalReviewer}
                    onChange={(e) => {
                      if (!boundReviewer) setModalReviewer(e.target.value);
                    }}
                    placeholder="ops-engineer-01"
                    className={cn(
                      "h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 font-mono text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none",
                      boundReviewer && "cursor-default opacity-75",
                    )}
                  />
                </label>

                <label className="block space-y-1.5">
                  <div className="flex items-center justify-between text-xs">
                    <span className="text-[var(--text-secondary)]">审批意见（可选）</span>
                    <span className="font-mono text-[10.5px] tabular-nums text-[var(--text-muted)]">
                      {modalComment.length}/1000
                    </span>
                  </div>
                  <textarea
                    rows={2}
                    maxLength={1000}
                    value={modalComment}
                    onChange={(e) => setModalComment(e.target.value)}
                    placeholder="填写现场核实说明或备注…"
                    className="w-full resize-none rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 py-2 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                  />
                </label>
              </div>

              <div className="space-y-2 pt-1">
                <RippleButton
                  variant={modalState.decision === "approved" ? "apple" : "danger"}
                  size="lg"
                  className="w-full font-semibold"
                  onClick={() => void handleConfirmDecision()}
                  disabled={submitting || !modalReviewer.trim()}
                >
                  {submitting ? (
                    <>
                      <Loader2 className="h-4 w-4 animate-spin" />
                      <span>执行中…</span>
                    </>
                  ) : modalState.decision === "approved" ? (
                    <span>确认执行</span>
                  ) : (
                    <span>确认拒绝</span>
                  )}
                </RippleButton>
                <button
                  type="button"
                  disabled={submitting}
                  onClick={() => setModalState(null)}
                  className="w-full py-1.5 text-center text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-40"
                >
                  取消
                </button>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* Admin-Only Apple Confirmation Dialog: Archive / Restore / Delete Approval */}
      <Dialog
        open={canManageArchive && archiveDialog !== null}
        onOpenChange={(open) => {
          if (!open && !archiveSubmitting && !archiveSubmittingRef.current) {
            setArchiveDialog(null);
          }
        }}
      >
        <DialogContent
          data-approval-archive-dialog="true"
          closeDisabled={archiveSubmitting}
          onOpenAutoFocus={(event) => {
            if (archiveDialog?.action === "delete") {
              event.preventDefault();
              archiveCancelBtnRef.current?.focus();
            }
          }}
          className="max-w-[420px] max-h-[calc(100vh-2rem)] overflow-y-auto rounded-[28px] p-6 sm:p-7"
        >
          {archiveDialog && (
            <div className="space-y-5">
              <div className="flex flex-col items-center text-center">
                <div
                  className={cn(
                    "flex h-11 w-11 items-center justify-center rounded-full",
                    archiveDialog.action === "delete"
                      ? "bg-rose-500/12 text-rose-500"
                      : "bg-[var(--glass-pill-bg)] text-[var(--text-primary)]",
                  )}
                >
                  {archiveDialog.action === "delete" ? (
                    <AlertTriangle className="h-5 w-5" />
                  ) : archiveDialog.action === "restore" ? (
                    <RotateCcw className="h-5 w-5" />
                  ) : (
                    <Archive className="h-5 w-5" />
                  )}
                </div>
                <DialogTitle className="mt-3.5 text-lg font-semibold">
                  {archiveDialog.action === "archive"
                    ? "确认归档审批记录"
                    : archiveDialog.action === "restore"
                      ? "确认恢复审批记录"
                      : "确认永久删除审批记录"}
                </DialogTitle>
                <DialogDescription className="mt-1.5 text-xs leading-relaxed text-[var(--text-secondary)]">
                  {archiveDialog.headline}
                </DialogDescription>
              </div>

              <div className="space-y-2 border-y border-[var(--glass-hairline)] py-3 text-xs leading-relaxed text-[var(--text-secondary)]">
                <p className="m-0">
                  {archiveDialog.action === "archive"
                    ? "归档后该记录将从当前审批列表收纳至管理员「已归档」视图，不影响只追加审计日志，随时可恢复。"
                    : archiveDialog.action === "restore"
                      ? "恢复后该记录将重新显示在当前审批列表中，操作将记入只追加审计日志。"
                      : "将永久删除该已归档审批记录及其审批队列条目。只追加审计日志仍会永久保留。此操作不可撤销。"}
                </p>
                <div className="font-mono text-[11px] text-[var(--text-muted)]">
                  审批编号：{archiveDialog.item.approval_id}
                </div>
              </div>

              <div className="space-y-2 pt-1">
                <RippleButton
                  variant={archiveDialog.action === "delete" ? "danger" : "apple"}
                  size="lg"
                  data-approval-archive-confirm-btn="true"
                  className="w-full font-semibold"
                  onClick={() => void handleConfirmArchiveAction()}
                  disabled={archiveSubmitting}
                >
                  {archiveSubmitting ? (
                    <>
                      <Loader2 className="h-4 w-4 animate-spin" />
                      <span>处理中…</span>
                    </>
                  ) : archiveDialog.action === "archive" ? (
                    <span>确认归档</span>
                  ) : archiveDialog.action === "restore" ? (
                    <span>确认恢复</span>
                  ) : (
                    <span>确认永久删除</span>
                  )}
                </RippleButton>
                <button
                  ref={archiveCancelBtnRef}
                  type="button"
                  data-approval-archive-cancel-btn="true"
                  disabled={archiveSubmitting}
                  onClick={() => setArchiveDialog(null)}
                  className="w-full rounded-full py-1.5 text-center text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
                >
                  取消
                </button>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
