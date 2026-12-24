import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Copy,
  Database,
  Loader2,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient, isAbortError } from "../api/client";
import {
  APPLE_EASE,
  APPLE_EASE_EXIT,
  APPLE_SPRING,
  appleStaggerDelay,
} from "../lib/motion";
import { cn, formatDateTime } from "../lib/utils";
import type {
  ApprovalActionType,
  ApprovalItem,
  ApprovalStatus,
  UserItem,
  UserRole,
} from "../types/api";
import { AppleSurface, useAppleSpotlight } from "./fx/AppleSurface";
import { NumberTicker } from "./fx/NumberTicker";
import { RippleButton } from "./fx/RippleButton";
import { Badge } from "./ui/badge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "./ui/dialog";
import { Skeleton } from "./ui/skeleton";

interface ApprovalsViewProps {
  currentUser?: UserItem | null;
  userRole: UserRole;
  onApprovalsChanged: () => void;
}

const ACTION_META: Record<
  ApprovalActionType,
  {
    short: string;
    impactApprove: string;
    impactReject: string;
    dbWriteEffect: string;
    highRisk?: boolean;
  }
> = {
  draft_workorder: {
    short: "起草维修工单",
    impactApprove: "批准后正式签发该维修工单并写入不可篡改审计日志。",
    impactReject: "拒绝后驳回该草稿工单，不会进入现场派工队列。",
    dbWriteEffect: "批准后写入 workorders 表并记录只追加审计日志",
  },
  request_status_change: {
    short: "工单状态变更",
    impactApprove: "批准后按载荷目标状态更新该工单记录并留痕。",
    impactReject: "拒绝后维持原工单状态不变并记录意见。",
    dbWriteEffect: "批准后更新 workorders 表状态字段并记录只追加审计日志",
  },
  request_shutdown_advice: {
    short: "设备停机建议",
    impactApprove:
      "高风险动作：批准后将把目标设备状态切换为「维护中（maintenance）」并确认停机检修建议，请核实工艺安全条件。",
    impactReject: "拒绝后取消该停机建议，设备维持当前运行状态。",
    dbWriteEffect: "批准后将 devices.status 切换为 maintenance 并记录只追加审计日志",
    highRisk: true,
  },
  external_mcp_write: {
    short: "外部 MCP 受控写操作",
    impactApprove:
      "高风险动作：批准后将通过 SSRF 校验网关向外部 MCP 服务发起受控写工具调用（tools/call），并写入不可篡改审计日志。",
    impactReject: "拒绝后拦截该外部 MCP 写请求，不会调用远程外部工具。",
    dbWriteEffect: "批准后执行外部 MCP 远程写工具调用并记录只追加审计日志",
    highRisk: true,
  },
};

const STATUS_META: Record<
  ApprovalStatus,
  { label: string; variant: "warn" | "ok" | "danger" }
> = {
  pending: { label: "待审批", variant: "warn" },
  approved: { label: "已批准", variant: "ok" },
  rejected: { label: "已拒绝", variant: "danger" },
};

const WORKORDER_STATUS_LABELS: Record<string, string> = {
  pending_approval: "待审批",
  approved: "已批准",
  in_progress: "执行中",
  resolved: "已闭环",
  rejected: "已驳回",
};

const SEVERITY_LABELS: Record<string, string> = {
  critical: "严重（critical）",
  warning: "预警（warning）",
  info: "提示（info）",
};

type PriorityBadgeInfo = {
  key: string;
  label: string;
  className: string;
};

const PRIORITY_MAP: Record<string, PriorityBadgeInfo> = {
  urgent: {
    key: "urgent",
    label: "紧急",
    className:
      "border-rose-500/20 bg-rose-500/10 text-rose-600 dark:text-rose-400/95",
  },
  high: {
    key: "high",
    label: "高优",
    className:
      "border-amber-500/20 bg-amber-500/10 text-amber-700 dark:text-amber-300/95",
  },
  medium: {
    key: "medium",
    label: "中优",
    className:
      "border-sky-500/20 bg-sky-500/10 text-sky-700 dark:text-sky-300/95",
  },
  low: {
    key: "low",
    label: "常规",
    className:
      "border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-secondary)]",
  },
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

interface PayloadPreviewData {
  workorderTitle: string | null;
  deviceId: string | null;
  externalServerName: string | null;
  externalToolName: string | null;
  externalArgsPreview: string | null;
  priorityLabel: string | null;
  targetStatusLabel: string | null;
  severityLabel: string | null;
  downtimeMinutes: number | null;
  alertId: string | null;
  detailText: string | null;
  dbWriteEffect: string;
}

function extractPayloadPreview(item: ApprovalItem): PayloadPreviewData {
  const payload = isPlainRecord(item.payload) ? item.payload : {};
  const workorderTitle = readNonEmptyString(payload, "title");
  const rawDeviceId = readNonEmptyString(payload, "device_id");
  const deviceId =
    rawDeviceId ??
    (item.action_type === "request_shutdown_advice" ? item.target_id : null);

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
      const pairs = Object.entries(rawArgs)
        .slice(0, 6)
        .map(([k, v]) => {
          const valStr = typeof v === "string" ? v : JSON.stringify(v);
          return `${k}=${valStr}`;
        });
      externalArgsPreview = pairs.join(" · ");
    }
  }

  const rawPriority = readNonEmptyString(payload, "priority")?.trim().toLowerCase();
  const mappedPriority = getOwn(PRIORITY_MAP, rawPriority);
  const priorityLabel = mappedPriority
    ? `${mappedPriority.label} (${rawPriority})`
    : rawPriority ?? null;

  const rawTargetStatus = readNonEmptyString(payload, "target_status");
  const mappedTargetStatus = getOwn(WORKORDER_STATUS_LABELS, rawTargetStatus);
  const targetStatusLabel = rawTargetStatus
    ? `${mappedTargetStatus ?? rawTargetStatus} (${rawTargetStatus})`
    : null;

  const rawSeverity = readNonEmptyString(payload, "severity")?.trim().toLowerCase();
  const mappedSeverity = getOwn(SEVERITY_LABELS, rawSeverity);
  const severityLabel = rawSeverity ? (mappedSeverity ?? rawSeverity) : null;

  const downtimeMinutes = readPositiveNumber(
    payload,
    "estimated_downtime_minutes",
  );
  const alertId = readNonEmptyString(payload, "alert_id");
  const detailText =
    readNonEmptyString(payload, "description") ??
    readNonEmptyString(payload, "reason");

  const actionMeta = getOwn(ACTION_META, item.action_type);

  return {
    workorderTitle,
    deviceId,
    externalServerName,
    externalToolName,
    externalArgsPreview,
    priorityLabel,
    targetStatusLabel,
    severityLabel,
    downtimeMinutes,
    alertId,
    detailText,
    dbWriteEffect:
      actionMeta?.dbWriteEffect ?? "批准后按审批动作落库并记录只追加审计日志",
  };
}

/**
 * Pure presentation formatter for approval summaries: extracts English priority tokens
 * into crisp Chinese micro-badges and inserts natural spacing between CJK & Latin/IDs,
 * without mutating backend payloads.
 */
function formatApprovalPresentation(
  item: ApprovalItem,
  detailText: string | null,
): {
  title: string;
  priority: PriorityBadgeInfo | null;
} {
  const safePayload = isPlainRecord(item.payload) ? item.payload : {};
  const payloadPriority = readNonEmptyString(safePayload, "priority")
    ?.trim()
    .toLowerCase();

  let priority: PriorityBadgeInfo | null =
    getOwn(PRIORITY_MAP, payloadPriority) ?? null;

  let text = item.summary.trim();

  // If the backend summary embeds the full payload description/reason after a colon,
  // trim the duplicated tail from the headline so the structured preview carries it cleanly.
  if (detailText) {
    const idx = text.indexOf(detailText);
    if (idx > 6) {
      text = text.slice(0, idx).replace(/[:：\s\-—]+$/, "").trim();
    }
  }

  // Strip raw bracketed severity tokens like "[warning]" / "[critical]" when badges already surface them
  text = text.replace(/\s*\[(critical|warning|info)\]\s*/gi, " ").trim();

  // Extract inline English priority phrases such as "起草urgent优先级维修工单"
  const inlineMatch = text.match(/\b(urgent|high|medium|low)\s*优先级/i);
  if (inlineMatch) {
    const key = inlineMatch[1].trim().toLowerCase();
    const mapped = getOwn(PRIORITY_MAP, key);
    if (!priority && mapped) {
      priority = mapped;
    }
    text = text.replace(/\b(urgent|high|medium|low)\s*优先级/i, "");
  }

  // Extract parenthesized "(待人工审批)" to avoid redundant badge clutter
  text = text.replace(/[（(]\s*待人工审批\s*[）)]/g, "").trim();

  // Insert natural spacing between CJK and Latin/digit boundaries
  text = text
    .replace(/([\u4e00-\u9fa5])([A-Za-z0-9])/g, "$1 $2")
    .replace(/([A-Za-z0-9])([\u4e00-\u9fa5])/g, "$1 $2")
    .replace(/\s*[:：]\s*/g, "：")
    .replace(/\s{2,}/g, " ")
    .trim();

  return { title: text || item.summary, priority };
}

function getLeftAccentTone(
  item: ApprovalItem,
  priority: PriorityBadgeInfo | null,
): { barClass: string; bleedColor: string; toneName: string } {
  if (item.status === "approved") {
    return {
      barClass: "bg-emerald-500/75 dark:bg-emerald-400/75",
      bleedColor: "rgba(48, 209, 88, 0.08)",
      toneName: "approved",
    };
  }
  if (item.status === "rejected") {
    return {
      barClass: "bg-zinc-400/60 dark:bg-zinc-500/60",
      bleedColor: "rgba(161, 161, 170, 0.05)",
      toneName: "rejected",
    };
  }
  if (
    item.action_type === "request_shutdown_advice" ||
    item.action_type === "external_mcp_write" ||
    priority?.key === "urgent"
  ) {
    return {
      barClass: "bg-rose-500/90 dark:bg-rose-400/90",
      bleedColor: "rgba(244, 63, 94, 0.11)",
      toneName: "critical",
    };
  }
  if (priority?.key === "high") {
    return {
      barClass: "bg-amber-500/90 dark:bg-amber-400/90",
      bleedColor: "rgba(245, 158, 11, 0.10)",
      toneName: "high",
    };
  }
  return {
    barClass: "bg-sky-500/80 dark:bg-sky-400/80",
    bleedColor: "rgba(56, 189, 248, 0.08)",
    toneName: "standard",
  };
}

interface PendingModalState {
  item: ApprovalItem;
  decision: "approved" | "rejected";
}

export function ApprovalsView({
  currentUser,
  userRole,
  onApprovalsChanged,
}: ApprovalsViewProps) {
  const prefersReduced = useReducedMotion();
  const cardSpotlight = useAppleSpotlight<HTMLElement>();
  const canDecide = userRole === "admin" || userRole === "operator";
  const boundReviewer = currentUser?.username ?? null;

  const [allApprovals, setAllApprovals] = useState<ApprovalItem[]>([]);
  const [statusFilter, setStatusFilter] = useState<ApprovalStatus | "all">("all");
  const [defaultReviewer, setDefaultReviewer] = useState<string>(
    boundReviewer ?? "ops-engineer-01",
  );
  const [loading, setLoading] = useState<boolean>(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [expandedPayloads, setExpandedPayloads] = useState<Record<string, boolean>>({});
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [shimmerId, setShimmerId] = useState<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);
  const shimmerTimerRef = useRef<number | null>(null);
  const loadAbortRef = useRef<AbortController | null>(null);

  const [modalState, setModalState] = useState<PendingModalState | null>(null);
  const [modalReviewer, setModalReviewer] = useState<string>("ops-engineer-01");
  const [modalComment, setModalComment] = useState<string>("");
  const [submitting, setSubmitting] = useState<boolean>(false);

  useEffect(() => {
    return () => {
      loadAbortRef.current?.abort();
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
      if (shimmerTimerRef.current !== null) window.clearTimeout(shimmerTimerRef.current);
    };
  }, []);

  const loadApprovals = useCallback(async (manual = false) => {
    loadAbortRef.current?.abort();
    const controller = new AbortController();
    loadAbortRef.current = controller;

    setLoading(true);
    setErrorMsg(null);
    try {
      const res = await apiClient.listApprovals(undefined, {
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      setAllApprovals(res.approvals);
      if (manual) {
        toast.success(`已刷新审批队列（共 ${res.approvals.length} 条）`);
      }
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "加载审批队列失败";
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
    void loadApprovals(false);
  }, [loadApprovals]);

  const counts = useMemo(() => {
    let pending = 0;
    let approved = 0;
    let rejected = 0;
    for (const a of allApprovals) {
      if (a.status === "pending") pending++;
      else if (a.status === "approved") approved++;
      else if (a.status === "rejected") rejected++;
    }
    return { pending, approved, rejected, all: allApprovals.length };
  }, [allApprovals]);

  const approvals = useMemo(() => {
    if (statusFilter === "all") return allApprovals;
    return allApprovals.filter((a) => a.status === statusFilter);
  }, [allApprovals, statusFilter]);

  const openDecisionDialog = (
    item: ApprovalItem,
    decision: "approved" | "rejected",
  ) => {
    if (!canDecide) {
      toast.warning("只读巡检视角无写操作审批权限。");
      return;
    }
    setModalReviewer(boundReviewer ?? defaultReviewer);
    setModalComment("");
    setModalState({ item, decision });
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
      setShimmerId(targetId);
      if (shimmerTimerRef.current !== null) window.clearTimeout(shimmerTimerRef.current);
      shimmerTimerRef.current = window.setTimeout(() => {
        setShimmerId(null);
        shimmerTimerRef.current = null;
      }, 1050);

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

  return (
    <div className="mx-auto max-w-3xl space-y-5">
      {/* Editorial Minimal Header + Counted Status Segmented Control */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="text-[10.5px] font-medium uppercase tracking-[0.2em] text-[var(--text-muted)]">
            HUMAN-IN-THE-LOOP APPROVALS
          </div>
          <h2 className="mt-1 text-2xl font-semibold tracking-tight text-[var(--text-primary)]">
            人工审批
          </h2>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex items-center gap-0.5 rounded-full bg-[var(--glass-pill-bg)] p-0.5">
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
                  data-approval-filter={opt.id}
                  onClick={() => setStatusFilter(opt.id)}
                  className={cn(
                    "relative inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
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

      {/* HITL Security Posture Summary Bar */}
      <AppleSurface
        data-hitl-summary-bar="true"
        className="liquid-glass flex flex-wrap items-center justify-between gap-3 rounded-2xl px-4 py-3"
      >
        <div className="flex items-center gap-2.5 min-w-0">
          <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-sky-500/20 bg-sky-500/10 text-sky-600 dark:text-sky-400">
            <ShieldCheck className="h-3.5 w-3.5" />
          </div>
          <span className="text-xs font-medium text-[var(--text-primary)]">
            HITL 写操作受控拦截
            <span className="mx-1.5 text-[var(--text-muted)]">·</span>
            <span className="font-normal text-[var(--text-secondary)]">
              100% 人工授权落库
            </span>
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-3 text-xs">
          <div className="inline-flex items-center gap-1.5">
            <span
              className={cn(
                "h-1.5 w-1.5 rounded-full",
                counts.pending > 0 ? "bg-amber-400" : "bg-zinc-400/60",
              )}
            />
            <span className="text-[var(--text-muted)]">待审批</span>
            <NumberTicker
              value={counts.pending}
              className="font-mono font-medium text-[var(--text-primary)]"
            />
          </div>
          <span className="h-3 w-px bg-[var(--glass-hairline)]" />
          <div className="inline-flex items-center gap-1.5">
            <span className="h-1.5 w-1.5 rounded-full bg-emerald-500/85" />
            <span className="text-[var(--text-muted)]">已批准</span>
            <NumberTicker
              value={counts.approved}
              className="font-mono font-medium text-[var(--text-primary)]"
            />
          </div>
          <span className="h-3 w-px bg-[var(--glass-hairline)]" />
          <div className="inline-flex items-center gap-1.5">
            <span className="h-1.5 w-1.5 rounded-full bg-rose-400/80" />
            <span className="text-[var(--text-muted)]">已拒绝</span>
            <NumberTicker
              value={counts.rejected}
              className="font-mono font-medium text-[var(--text-primary)]"
            />
          </div>
        </div>
      </AppleSurface>

      {!canDecide && (
        <div
          data-approvals-readonly-notice="true"
          className="flex items-center gap-2 rounded-2xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-4 py-2.5 text-xs text-[var(--text-secondary)]"
        >
          <span>只读巡检视角：无写操作审批权限，仅可查阅审批记录与载荷详情。</span>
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

      {/* Stripe / Apple Pay Grade Receipt Cards with Smooth Layout Reordering */}
      {loading && allApprovals.length === 0 ? (
        <div className="space-y-4">
          <Skeleton className="h-[264px] rounded-[22px]" />
          <Skeleton className="h-[264px] rounded-[22px]" />
        </div>
      ) : approvals.length === 0 ? (
        <div className="rounded-[22px] border border-dashed border-[var(--glass-border)] py-16 text-center">
          <CheckCircle2 className="mx-auto h-8 w-8 text-emerald-500/80" />
          <p className="mt-3 text-sm font-medium text-[var(--text-primary)]">
            当前筛选条件下暂无审批单
          </p>
          <p className="mt-1 text-xs text-[var(--text-muted)]">
            可在「工作台」发起运维协同诊断触发受控工单或停机建议
          </p>
        </div>
      ) : (
        <div className="space-y-4">
          <AnimatePresence mode="popLayout" initial={false}>
            {approvals.map((item, idx) => {
              const isPending = item.status === "pending";
              const actionInfo =
                getOwn(ACTION_META, item.action_type) ?? ACTION_META.draft_workorder;
              const stInfo =
                getOwn(STATUS_META, item.status) ?? STATUS_META.pending;
              const safePayload = isPlainRecord(item.payload) ? item.payload : {};
              const preview = extractPayloadPreview(item);
              const { title, priority } = formatApprovalPresentation(item, preview.detailText);
              const accent = getLeftAccentTone(item, priority);
              const isPayloadOpen = Boolean(expandedPayloads[item.approval_id]);
              const showWave = shimmerId === item.approval_id;
              const targetCopyKey = `target-${item.approval_id}`;
              const payloadCopyKey = `payload-${item.approval_id}`;

              return (
                <motion.article
                  key={item.approval_id}
                  layout
                  initial={prefersReduced ? false : { opacity: 0, y: 10 }}
                  animate={{
                    opacity: 1,
                    y: 0,
                    transition: {
                      duration: 0.24,
                      delay: appleStaggerDelay(idx, 0.03),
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
                            duration: 0.14,
                            delay: 0,
                            ease: APPLE_EASE_EXIT,
                          },
                        }
                  }
                  transition={{
                    layout: { duration: 0.24, delay: 0, ease: APPLE_EASE },
                  }}
                  onPointerMove={cardSpotlight.onPointerMove}
                  onPointerLeave={cardSpotlight.onPointerLeave}
                  data-apple-surface="true"
                  data-approval-card={item.approval_id}
                  data-accent-tone={accent.toneName}
                  className="apple-surface liquid-glass-elevated relative overflow-hidden rounded-[22px] p-5 pl-6 sm:p-6 sm:pl-7 shadow-[inset_0_1px_0_rgba(255,255,255,0.06)]"
                >
                  {/* 2px Semantic Inner-Edge Light Strip + Whisper-Soft Edge Bleed */}
                  <span
                    aria-hidden="true"
                    className={cn(
                      "pointer-events-none absolute left-0 top-4 bottom-4 w-[2px] rounded-full",
                      accent.barClass,
                    )}
                  />
                  <span
                    aria-hidden="true"
                    className="pointer-events-none absolute inset-y-0 left-0 w-24"
                    style={{
                      background: `linear-gradient(90deg, ${accent.bleedColor} 0%, transparent 100%)`,
                    }}
                  />

                  {/* Reference Video 00:00-00:02 Iridescent Distortion Shimmer Wave */}
                  {showWave && (
                    <div
                      aria-hidden="true"
                      className="animate-distortion-wave pointer-events-none absolute inset-0 z-20"
                      style={{
                        background:
                          "linear-gradient(180deg, transparent 0%, rgba(56,189,248,0.22) 35%, rgba(244,114,182,0.22) 55%, rgba(52,211,153,0.22) 72%, transparent 100%)",
                        filter: "blur(16px)",
                      }}
                    />
                  )}

                  {/* Card Top Meta Row */}
                  <div className="relative z-10 flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge variant={stInfo.variant}>{stInfo.label}</Badge>
                      {priority && (
                        <span
                          className={cn(
                            "inline-flex items-center rounded-full border px-2 py-0.5 text-[10.5px] font-medium leading-tight",
                            priority.className,
                          )}
                        >
                          {priority.label}
                        </span>
                      )}
                      {item.action_type === "external_mcp_write" && (
                        <span className="inline-flex items-center rounded-full border border-amber-500/25 bg-amber-500/10 px-2 py-0.5 text-[10.5px] font-medium leading-tight text-amber-700 dark:text-amber-300">
                          外部 MCP 写保护
                        </span>
                      )}
                      {actionInfo.highRisk && (
                        <span className="inline-flex items-center rounded-full border border-rose-500/20 bg-rose-500/10 px-2 py-0.5 text-[10.5px] font-medium leading-tight text-rose-600 dark:text-rose-400">
                          高风险
                        </span>
                      )}
                      <span className="text-xs text-[var(--text-muted)]">
                        {actionInfo.short}
                      </span>
                    </div>
                    <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                      {formatDateTime(item.created_at)}
                    </span>
                  </div>

                  {/* Clean Formatted Summary + Copyable Target ID Chip */}
                  <div className="relative z-10 mt-3 flex flex-wrap items-center justify-between gap-2">
                    <h3 className="m-0 text-[15px] font-medium leading-snug text-[var(--text-primary)]">
                      {title}
                    </h3>
                    <button
                      type="button"
                      aria-label={`复制目标编号 ${item.target_id}`}
                      onClick={() =>
                        void copyText(targetCopyKey, item.target_id, item.target_id)
                      }
                      className="inline-flex items-center gap-1 rounded-md border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-2 py-0.5 font-mono text-[11px] text-[var(--text-secondary)] transition-colors hover:border-[var(--glass-border-strong)] hover:text-[var(--text-primary)] cursor-pointer"
                    >
                      <span>{item.target_id}</span>
                      {copiedKey === targetCopyKey ? (
                        <Check className="h-3 w-3 text-emerald-500" />
                      ) : (
                        <Copy className="h-2.5 w-2.5 opacity-60" />
                      )}
                    </button>
                  </div>

                  {/* Compact 4-Cell Metadata Strip */}
                  <div className="relative z-10 mt-4 grid grid-cols-2 gap-3 rounded-xl border border-[var(--glass-hairline)] bg-black/[0.02] dark:bg-white/[0.02] px-4 py-3 sm:grid-cols-4">
                    <div className="min-w-0">
                      <div className="text-[11px] text-[var(--text-muted)]">目标对象</div>
                      <div className="mt-0.5 truncate font-mono text-[12.5px] font-medium text-[var(--text-primary)]">
                        {item.target_id}
                      </div>
                    </div>
                    <div className="min-w-0">
                      <div className="text-[11px] text-[var(--text-muted)]">发起智能体</div>
                      <div className="mt-0.5 truncate font-mono text-[12.5px] text-[var(--text-primary)]">
                        {item.caller_agent}
                      </div>
                    </div>
                    <div className="min-w-0">
                      <div className="text-[11px] text-[var(--text-muted)]">受控工具</div>
                      <div className="mt-0.5 truncate font-mono text-[12.5px] text-[var(--text-primary)]">
                        {item.tool_name}
                      </div>
                    </div>
                    <div className="min-w-0">
                      <div className="text-[11px] text-[var(--text-muted)]">关联运行</div>
                      <div className="mt-0.5 truncate font-mono text-[12.5px] text-[var(--text-secondary)]">
                        {item.run_id ?? "独立演示工单"}
                      </div>
                    </div>
                  </div>

                  {/* Structured Business Payload Preview (Decide at a Glance Without Opening Raw JSON) */}
                  <div
                    data-payload-preview="true"
                    className="relative z-10 mt-3 rounded-xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-4 py-3 space-y-2.5"
                  >
                    <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs">
                      {preview.externalServerName && (
                        <div className="shrink-0">
                          <span className="text-[11px] text-[var(--text-muted)]">外部服务：</span>
                          <span className="font-mono text-[11.5px] font-medium text-[var(--text-primary)]">
                            {preview.externalServerName}
                          </span>
                        </div>
                      )}
                      {preview.externalToolName && (
                        <div className="shrink-0">
                          <span className="text-[11px] text-[var(--text-muted)]">远程工具：</span>
                          <span className="font-mono text-[11.5px] font-medium text-[var(--text-primary)]">
                            {preview.externalToolName}
                          </span>
                        </div>
                      )}
                      {preview.workorderTitle && (
                        <div className="min-w-0">
                          <span className="text-[11px] text-[var(--text-muted)]">工单标题：</span>
                          <span className="font-medium text-[var(--text-primary)]">
                            {preview.workorderTitle}
                          </span>
                        </div>
                      )}
                      {preview.deviceId && (
                        <div className="shrink-0">
                          <span className="text-[11px] text-[var(--text-muted)]">目标设备：</span>
                          <span className="font-mono text-[11.5px] font-medium text-[var(--text-primary)]">
                            {preview.deviceId}
                          </span>
                        </div>
                      )}
                      {preview.priorityLabel && (
                        <div className="shrink-0">
                          <span className="text-[11px] text-[var(--text-muted)]">优先级：</span>
                          <span className="font-mono text-[11.5px] text-[var(--text-secondary)]">
                            {preview.priorityLabel}
                          </span>
                        </div>
                      )}
                      {preview.targetStatusLabel && (
                        <div className="shrink-0">
                          <span className="text-[11px] text-[var(--text-muted)]">目标状态：</span>
                          <span className="font-mono text-[11.5px] font-medium text-[var(--text-primary)]">
                            {preview.targetStatusLabel}
                          </span>
                        </div>
                      )}
                      {preview.severityLabel && (
                        <div className="shrink-0">
                          <span className="text-[11px] text-[var(--text-muted)]">严重等级：</span>
                          <span className="font-mono text-[11.5px] text-rose-600 dark:text-rose-400">
                            {preview.severityLabel}
                          </span>
                        </div>
                      )}
                      {preview.downtimeMinutes !== null && (
                        <div className="shrink-0">
                          <span className="text-[11px] text-[var(--text-muted)]">预计停机：</span>
                          <span className="font-mono text-[11.5px] tabular-nums text-[var(--text-primary)]">
                            {preview.downtimeMinutes} 分钟
                          </span>
                        </div>
                      )}
                      {preview.alertId && (
                        <div className="shrink-0">
                          <span className="text-[11px] text-[var(--text-muted)]">关联告警：</span>
                          <span className="font-mono text-[11.5px] text-[var(--text-secondary)]">
                            {preview.alertId}
                          </span>
                        </div>
                      )}
                    </div>

                    {preview.externalArgsPreview && (
                      <div className="rounded-lg border border-[var(--glass-hairline)] bg-[var(--glass-code-bg)] px-3 py-2 font-mono text-[11px] leading-relaxed text-[var(--text-secondary)]">
                        <span className="mr-1.5 text-[var(--text-muted)]">调用参数：</span>
                        <span>{preview.externalArgsPreview}</span>
                      </div>
                    )}

                    {preview.detailText && (
                      <p className="m-0 text-xs leading-relaxed text-[var(--text-secondary)]">
                        {preview.detailText}
                      </p>
                    )}

                    <div className="flex items-center gap-1.5 border-t border-[var(--glass-hairline)] pt-2 text-[11px] text-[var(--text-muted)]">
                      <Database className="h-3 w-3 shrink-0 opacity-75" />
                      <span>{preview.dbWriteEffect}</span>
                    </div>
                  </div>

                  {/* Collapsible Raw JSON Payload Preview */}
                  <AnimatePresence initial={false}>
                    {isPayloadOpen && (
                      <motion.div
                        initial={{ opacity: 0, height: 0 }}
                        animate={{ opacity: 1, height: "auto" }}
                        exit={{ opacity: 0, height: 0 }}
                        transition={{ duration: 0.18, ease: APPLE_EASE }}
                        className="relative z-10 overflow-hidden"
                      >
                        <div className="relative mt-3">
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
                            className="absolute right-2.5 top-2.5 inline-flex items-center gap-1 rounded-md border border-[var(--glass-border)] bg-[var(--surface-card)] px-2 py-1 text-[10.5px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                          >
                            {copiedKey === payloadCopyKey ? (
                              <>
                                <Check className="h-3 w-3 text-emerald-500" />
                                已复制
                              </>
                            ) : (
                              <>
                                <Copy className="h-3 w-3" />
                                复制
                              </>
                            )}
                          </button>
                          <pre className="m-0 overflow-x-auto rounded-xl border border-[var(--glass-hairline)] bg-[var(--glass-code-bg)] p-3.5 pr-20 font-mono text-[11px] leading-relaxed text-[var(--text-secondary)]">
                            {JSON.stringify(safePayload, null, 2)}
                          </pre>
                        </div>
                      </motion.div>
                    )}
                  </AnimatePresence>

                  {/* Refined Stripe / Linear Footer Bar */}
                  <div className="relative z-10 mt-4 flex flex-col gap-3 border-t border-[var(--glass-hairline)] pt-4 sm:flex-row sm:items-center sm:justify-between">
                    <div className="flex flex-wrap items-center gap-3 text-xs">
                      <button
                        type="button"
                        aria-expanded={isPayloadOpen}
                        onClick={() =>
                          setExpandedPayloads((prev) => ({
                            ...prev,
                            [item.approval_id]: !prev[item.approval_id],
                          }))
                        }
                        className="inline-flex items-center gap-1 text-[var(--text-secondary)] transition-colors hover:text-[var(--text-primary)] cursor-pointer"
                      >
                        {isPayloadOpen ? (
                          <ChevronDown className="h-3.5 w-3.5" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5" />
                        )}
                        <span>查看载荷 JSON</span>
                      </button>
                      {isPending && (
                        <>
                          <span className="text-[var(--glass-border-strong)]">·</span>
                          <span className="text-[11px] text-[var(--text-muted)]">
                            人工二次确认后写库
                          </span>
                        </>
                      )}
                    </div>

                    {isPending ? (
                      <div className="flex w-full sm:w-auto items-center gap-2">
                        <RippleButton
                          variant="reject"
                          size="md"
                          disabled={!canDecide}
                          title={!canDecide ? "只读巡检视角无审批权限" : undefined}
                          data-approval-reject-btn={item.approval_id}
                          className="flex-1 sm:flex-initial px-4 h-9"
                          onClick={() => openDecisionDialog(item, "rejected")}
                        >
                          拒绝
                        </RippleButton>
                        <RippleButton
                          variant="apple"
                          size="md"
                          disabled={!canDecide}
                          title={!canDecide ? "只读巡检视角无审批权限" : undefined}
                          data-approval-approve-btn={item.approval_id}
                          className="flex-1 sm:flex-initial px-5 h-9 font-medium"
                          onClick={() => openDecisionDialog(item, "approved")}
                        >
                          批准并执行
                        </RippleButton>
                      </div>
                    ) : (
                      <div className="flex flex-wrap items-center gap-3 text-xs text-[var(--text-muted)]">
                        <span>
                          审批人{" "}
                          <strong className="font-mono font-medium text-[var(--text-primary)]">
                            {item.reviewer ?? "—"}
                          </strong>
                        </span>
                        <span className="font-mono tabular-nums">
                          {item.decided_at ? formatDateTime(item.decided_at) : "—"}
                        </span>
                      </div>
                    )}
                  </div>
                </motion.article>
              );
            })}
          </AnimatePresence>
        </div>
      )}

      {/* Apple Centered Receipt Confirmation Dialog */}
      <Dialog
        open={modalState !== null}
        onOpenChange={(open) => {
          if (!open && !submitting) setModalState(null);
        }}
      >
        <DialogContent className="max-w-[440px] rounded-[28px] p-6 sm:p-7">
          {modalState && (
            <div className="space-y-5">
              <div className="flex flex-col items-center text-center">
                <div
                  className={cn(
                    "flex h-12 w-12 items-center justify-center rounded-full",
                    modalState.decision === "approved"
                      ? "bg-emerald-600/90 text-white"
                      : "bg-rose-500/15 text-rose-500",
                  )}
                >
                  {modalState.decision === "approved" ? (
                    <Check className="h-6 w-6" strokeWidth={2.4} />
                  ) : (
                    <AlertTriangle className="h-5 w-5" />
                  )}
                </div>
                <DialogTitle className="mt-3.5 text-lg font-semibold">
                  {modalState.decision === "approved"
                    ? "二次确认：批准并执行"
                    : "二次确认：拒绝请求"}
                </DialogTitle>
                <DialogDescription className="mt-1 font-mono text-xs">
                  {modalState.item.approval_id} · {modalState.item.target_id}
                </DialogDescription>
              </div>

              <div className="rounded-xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-3.5 py-2.5 text-xs leading-relaxed text-[var(--text-secondary)]">
                {modalState.decision === "approved"
                  ? (getOwn(ACTION_META, modalState.item.action_type) ?? ACTION_META.draft_workorder)
                      .impactApprove
                  : (getOwn(ACTION_META, modalState.item.action_type) ?? ACTION_META.draft_workorder)
                      .impactReject}
              </div>

              <div className="space-y-3">
                <label className="block space-y-1.5">
                  <div className="flex items-center justify-between text-xs">
                    <span className="text-[var(--text-secondary)]">
                      {boundReviewer ? "当前审批人（已由登录态绑定）" : "审批人 *"}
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
                    placeholder="填写核实说明或备注…"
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
    </div>
  );
}
