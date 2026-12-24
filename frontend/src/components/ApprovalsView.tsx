import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronDown,
  Copy,
  Loader2,
  Lock,
  RefreshCw,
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
  DeviceItem,
  UserItem,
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
  approved: "已批准",
  in_progress: "执行中",
  resolved: "已闭环",
  rejected: "已驳回",
};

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
  const [devices, setDevices] = useState<DeviceItem[]>([]);
  const [statusFilter, setStatusFilter] = useState<ApprovalStatus | "all">("all");
  const [defaultReviewer, setDefaultReviewer] = useState<string>(
    boundReviewer ?? "ops-engineer-01",
  );
  const [loading, setLoading] = useState<boolean>(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [expandedDetails, setExpandedDetails] = useState<Set<string>>(() => new Set());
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
      const [approvalsRes, devicesRes] = await Promise.allSettled([
        apiClient.listApprovals(undefined, { signal: controller.signal }),
        apiClient.listDevices({ signal: controller.signal }),
      ]);
      if (controller.signal.aborted) return;

      if (approvalsRes.status === "rejected") {
        throw approvalsRes.reason;
      }

      setAllApprovals(approvalsRes.value.approvals);
      if (devicesRes.status === "fulfilled") {
        setDevices(devicesRes.value.devices);
      }
      if (manual) {
        toast.success(`已刷新审批队列（共 ${approvalsRes.value.approvals.length} 条）`);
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
    <div className="mx-auto max-w-[780px] space-y-7">
      {/* Frameless Editorial Header (Zero Top Banner Box) + Segmented Status Filter */}
      <header className="flex flex-wrap items-end justify-between gap-4 pt-1">
        <div className="space-y-1.5">
          <div className="text-[10.5px] font-medium uppercase tracking-[0.2em] text-[var(--text-muted)]">
            HUMAN-IN-THE-LOOP
          </div>
          <h2 className="m-0 text-[26px] sm:text-[28px] font-semibold leading-tight tracking-[-0.022em] text-[var(--text-primary)]">
            人工审批
          </h2>
          <p className="m-0 text-[13px] text-[var(--text-muted)]">
            所有高风险写操作经人工授权后方可落库，全程记入只追加审计日志
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div
            role="tablist"
            aria-label="审批状态筛选"
            className="inline-flex items-center gap-0.5 rounded-full bg-[var(--glass-pill-bg)] p-0.5"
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
      </header>

      {!canDecide && (
        <div
          data-approvals-readonly-notice="true"
          className="flex items-center gap-2 text-xs text-[var(--text-muted)]"
        >
          <Lock className="h-3.5 w-3.5 shrink-0" />
          <span>只读巡检视角：当前仅可查阅审批决策与审计详情，需运维或管理员角色执行批准或拒绝。</span>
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

      {/* Linear Inbox / Apple Pay Receipt Single-Layer Approval Cards */}
      {loading && allApprovals.length === 0 ? (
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
            <CheckCircle2 className="h-5 w-5" strokeWidth={1.75} />
          </div>
          <p className="mt-4 mb-0 text-[15px] font-medium tracking-tight text-[var(--text-primary)]">
            {statusFilter === "pending"
              ? "当前无待授权操作"
              : "当前筛选下暂无审批记录"}
          </p>
          <p className="mt-1.5 mb-0 text-xs text-[var(--text-muted)]">
            {statusFilter === "pending"
              ? "所有受控写指令均已闭环，高风险操作将在落库前自动拦截并呈递至此"
              : "可在「工作台」发起协同诊断以生成新的受控工单或停机建议"}
          </p>
        </div>
      ) : (
        <div className="space-y-4">
          <AnimatePresence mode="popLayout" initial={false}>
            {approvals.map((item, idx) => {
              const isPending = item.status === "pending";
              const safePayload = isPlainRecord(item.payload) ? item.payload : {};
              const model = buildHumanApprovalModel(item, deviceNameById);
              const isDetailOpen = expandedDetails.has(item.approval_id);
              const showWave = shimmerId === item.approval_id;
              const approvalCopyKey = `appr-${item.approval_id}`;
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
                  className="apple-surface liquid-glass-elevated relative overflow-hidden rounded-[24px] p-6 sm:p-7"
                >
                  {/* Brief Iridescent Shimmer Wave on Approval Decision */}
                  {showWave && (
                    <div
                      aria-hidden="true"
                      className="animate-distortion-wave pointer-events-none absolute inset-0 z-20"
                      style={{
                        background:
                          "linear-gradient(180deg, transparent 0%, rgba(56,189,248,0.18) 35%, rgba(244,114,182,0.16) 55%, rgba(52,211,153,0.18) 72%, transparent 100%)",
                        filter: "blur(16px)",
                      }}
                    />
                  )}

                  {/* Top Quiet Metadata Line (Single Dot + Pure Text Classification + Time) */}
                  <div className="relative z-10 flex flex-wrap items-center justify-between gap-2">
                    <div className="inline-flex items-center gap-2 text-xs text-[var(--text-secondary)]">
                      <span
                        className={cn("h-1.5 w-1.5 shrink-0 rounded-full", model.dotClass)}
                      />
                      <span className="font-medium">{model.metaLabel}</span>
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
                              <span className="font-mono text-[10.5px] uppercase tracking-[0.12em] text-[var(--text-muted)]">
                                PAYLOAD JSON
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
                              {JSON.stringify(safePayload, null, 2)}
                            </pre>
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

                    {isPending ? (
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
                    ) : (
                      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-[var(--text-muted)]">
                        <span>
                          审批人{" "}
                          <strong className="font-mono font-medium text-[var(--text-primary)]">
                            {item.reviewer ?? "—"}
                          </strong>
                        </span>
                        <span className="font-mono tabular-nums">
                          {item.decided_at ? formatDateTime(item.decided_at) : "—"}
                        </span>
                        {item.review_comment && (
                          <span className="truncate max-w-[220px] text-[var(--text-secondary)]">
                            · {item.review_comment}
                          </span>
                        )}
                      </div>
                    )}
                  </div>
                </motion.article>
              );
            })}
          </AnimatePresence>
        </div>
      )}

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
    </div>
  );
}
