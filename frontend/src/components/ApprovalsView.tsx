import { useCallback, useEffect, useMemo, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  FilePlus2,
  Loader2,
  PowerOff,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  UserCheck,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient } from "../api/client";
import { cn, formatDateTime } from "../lib/utils";
import type {
  ApprovalActionType,
  ApprovalItem,
  ApprovalStatus,
} from "../types/api";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "./ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "./ui/dialog";
import { Skeleton } from "./ui/skeleton";

interface ApprovalsViewProps {
  onApprovalsChanged: () => void;
}

const ACTION_META: Record<
  ApprovalActionType,
  {
    label: string;
    short: string;
    icon: typeof FilePlus2;
    impactApprove: string;
    impactReject: string;
    highRisk?: boolean;
  }
> = {
  draft_workorder: {
    label: "起草维修工单 (draft_workorder)",
    short: "起草维修工单",
    icon: FilePlus2,
    impactApprove: "批准后将正式签发该草稿工单并流转至已批准待派单状态，写入不可篡改审计日志。",
    impactReject: "拒绝后该草稿工单将被驳回终止，不会进入现场派工执行队列。",
  },
  request_status_change: {
    label: "工单状态变更 (request_status_change)",
    short: "工单状态变更",
    icon: RefreshCw,
    impactApprove: "批准后将按载荷指定的目标状态更新该维修工单记录并留痕。",
    impactReject: "拒绝后将维持原工单状态不变并记录驳回意见。",
  },
  request_shutdown_advice: {
    label: "设备停机建议 (request_shutdown_advice)",
    short: "设备停机建议",
    icon: PowerOff,
    impactApprove: "高风险动作：批准后将向产线确认该设备的计划停机检修建议，请务必核实工艺安全条件。",
    impactReject: "拒绝后将取消该停机建议，设备继续保持当前运行状态。",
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

interface PendingModalState {
  item: ApprovalItem;
  decision: "approved" | "rejected";
}

export function ApprovalsView({ onApprovalsChanged }: ApprovalsViewProps) {
  const [approvals, setApprovals] = useState<ApprovalItem[]>([]);
  const [statusFilter, setStatusFilter] = useState<ApprovalStatus | "all">("all");
  const [defaultReviewer, setDefaultReviewer] = useState<string>("ops-engineer-01");
  const [loading, setLoading] = useState<boolean>(true);
  const [expandedPayloads, setExpandedPayloads] = useState<Record<string, boolean>>({});
  const [copiedId, setCopiedId] = useState<string | null>(null);

  // Radix Dialog state for secondary confirmation
  const [modalState, setModalState] = useState<PendingModalState | null>(null);
  const [modalReviewer, setModalReviewer] = useState<string>("ops-engineer-01");
  const [modalComment, setModalComment] = useState<string>("");
  const [submitting, setSubmitting] = useState<boolean>(false);

  const loadApprovals = useCallback(
    async (manual = false) => {
      setLoading(true);
      try {
        const res = await apiClient.listApprovals(
          statusFilter === "all" ? undefined : statusFilter,
        );
        setApprovals(res.approvals);
        if (manual) {
          toast.success(`已刷新审批队列（共 ${res.approvals.length} 条记录）`);
        }
      } catch (err) {
        const msg =
          err instanceof ApiClientError
            ? `[${err.errorCode}] ${err.message}`
            : err instanceof Error
              ? err.message
              : "加载审批队列失败";
        toast.error(msg);
      } finally {
        setLoading(false);
      }
    },
    [statusFilter],
  );

  useEffect(() => {
    void loadApprovals(false);
  }, [loadApprovals]);

  const pendingCountInView = useMemo(
    () => approvals.filter((a) => a.status === "pending").length,
    [approvals],
  );

  const openDecisionDialog = (
    item: ApprovalItem,
    decision: "approved" | "rejected",
  ) => {
    setModalReviewer(defaultReviewer);
    setModalComment("");
    setModalState({ item, decision });
  };

  const handleConfirmDecision = async () => {
    if (!modalState) return;
    const cleanReviewer = modalReviewer.trim();
    if (!cleanReviewer) {
      toast.warning("请填写审批人姓名或工号（不可为空白）。");
      return;
    }

    setSubmitting(true);
    try {
      const res = await apiClient.decideApproval(modalState.item.approval_id, {
        decision: modalState.decision,
        reviewer: cleanReviewer,
        comment: modalComment.trim() || null,
      });
      setDefaultReviewer(cleanReviewer);
      setModalState(null);
      toast.success(
        `审批单 ${res.approval_id} 已${modalState.decision === "approved" ? "批准" : "拒绝"}（审批人：${res.reviewer}）`,
        {
          description: res.executed_effect ?? "已写入只追加审计日志。",
        },
      );
      await loadApprovals(false);
      onApprovalsChanged();
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 409) {
        setModalState(null);
        toast.warning(`重复审批已拦截（409 Conflict · ${err.errorCode}）`, {
          description: `${err.message}，审批队列已自动刷新同步。`,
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

  const handleCopyPayload = async (item: ApprovalItem) => {
    try {
      await navigator.clipboard.writeText(JSON.stringify(item.payload, null, 2));
      setCopiedId(item.approval_id);
      toast.success("已复制结构化载荷 JSON");
      window.setTimeout(() => {
        setCopiedId((prev) => (prev === item.approval_id ? null : prev));
      }, 1800);
    } catch {
      toast.error("复制失败，请手动选中复制");
    }
  };

  return (
    <div className="space-y-5">
      {/* Prominent Pending Banner */}
      {pendingCountInView > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--semantic-warn-border)] bg-[var(--semantic-warn-soft)] px-4 py-3.5">
          <div className="flex items-start gap-3">
            <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-amber-500/20 text-amber-600 dark:text-amber-300">
              <ShieldAlert className="h-4 w-4" />
            </div>
            <div>
              <div className="text-sm font-semibold text-amber-900 dark:text-amber-200">
                当前有{" "}
                <span className="font-mono tabular-nums">{pendingCountInView}</span>{" "}
                项智能体受控写操作等待人工审批
              </div>
              <p className="mt-0.5 text-xs text-amber-800/80 dark:text-amber-300/80">
                所有高危写动作在人工二次确认前严格冻结；后端强制执行单次终态防重入（409 Conflict）并持久化审计轨迹。
              </p>
            </div>
          </div>
          <Badge variant="warn" className="font-mono tabular-nums">
            Human-in-the-Loop 已激活
          </Badge>
        </div>
      )}

      <Card>
        <CardHeader>
          <div>
            <CardTitle>
              <ShieldCheck className="h-4 w-4 text-blue-500 dark:text-blue-400" />
              人工审批工作台（Human-in-the-Loop）
            </CardTitle>
            <CardDescription>
              审核多智能体发起的起草工单、工单状态变更与停机建议；点击批准/拒绝将唤起二次安全确认弹窗
            </CardDescription>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <label className="inline-flex items-center gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-subtle)] px-2.5 py-1">
              <UserCheck className="h-3.5 w-3.5 text-[var(--text-muted)]" />
              <span className="text-[11px] text-[var(--text-secondary)]">默认审批人</span>
              <input
                type="text"
                maxLength={64}
                value={defaultReviewer}
                onChange={(e) => setDefaultReviewer(e.target.value)}
                placeholder="ops-engineer-01"
                className="w-32 bg-transparent font-mono text-xs text-[var(--text-primary)] focus:outline-none"
              />
            </label>

            <Button
              variant="outline"
              size="sm"
              onClick={() => void loadApprovals(true)}
              disabled={loading}
            >
              <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
              刷新队列
            </Button>
          </div>
        </CardHeader>

        <CardContent className="space-y-4">
          {/* Status Filter Pills */}
          <div className="inline-flex flex-wrap items-center gap-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-subtle)] p-1">
            {(
              [
                { id: "pending", label: "待审批" },
                { id: "approved", label: "已批准" },
                { id: "rejected", label: "已拒绝" },
                { id: "all", label: "全部审批单" },
              ] as const
            ).map((opt) => (
              <button
                key={opt.id}
                type="button"
                onClick={() => setStatusFilter(opt.id)}
                className={cn(
                  "rounded-md px-3 py-1.5 text-xs font-medium transition-all cursor-pointer",
                  statusFilter === opt.id
                    ? "bg-[var(--surface-card)] text-[var(--text-primary)] shadow-sm"
                    : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]",
                )}
              >
                {opt.label}
              </button>
            ))}
          </div>

          {loading && approvals.length === 0 ? (
            <div className="space-y-3">
              {[0, 1].map((i) => (
                <Skeleton key={i} className="h-44 rounded-xl" />
              ))}
            </div>
          ) : approvals.length === 0 ? (
            <div className="rounded-xl border border-dashed border-[var(--border-default)] py-12 text-center">
              <CheckCircle2 className="mx-auto h-8 w-8 text-emerald-500/70" />
              <p className="mt-2.5 text-sm font-medium text-[var(--text-primary)]">
                当前筛选条件下暂无审批单
              </p>
              <p className="mt-1 text-xs text-[var(--text-muted)]">
                可切换筛选标签或前往「多智能体协同诊断」触发工单起草与停机建议流程
              </p>
            </div>
          ) : (
            <div className="space-y-3.5">
              {approvals.map((item) => {
                const isPending = item.status === "pending";
                const actionInfo = ACTION_META[item.action_type];
                const ActionIcon = actionInfo.icon;
                const stInfo = STATUS_META[item.status];
                const isPayloadOpen = Boolean(expandedPayloads[item.approval_id]);

                return (
                  <div
                    key={item.approval_id}
                    className={cn(
                      "rounded-xl border bg-[var(--surface-elevated)]/80 p-4 transition-colors",
                      isPending
                        ? "border-[var(--semantic-warn-border)]/80"
                        : "border-[var(--border-subtle)]",
                    )}
                  >
                    {/* Card Header */}
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge variant={stInfo.variant}>{stInfo.label}</Badge>
                        <Badge variant="mono">{item.approval_id}</Badge>
                        <Badge variant={actionInfo.highRisk ? "danger" : "info"}>
                          <ActionIcon className="h-3 w-3" />
                          {actionInfo.short}
                        </Badge>
                      </div>
                      <div className="inline-flex items-center gap-1 font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                        <Clock className="h-3 w-3" />
                        <span>{formatDateTime(item.created_at)}</span>
                      </div>
                    </div>

                    {/* Summary */}
                    <p className="mt-3 text-sm font-medium leading-relaxed text-[var(--text-primary)]">
                      {item.summary}
                    </p>

                    {/* 4-cell metadata strip */}
                    <div className="mt-3 grid grid-cols-2 gap-2.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-card)]/70 p-3 text-xs sm:grid-cols-4">
                      <div>
                        <div className="text-[11px] text-[var(--text-muted)]">目标对象 ID</div>
                        <div className="mt-0.5 font-mono font-semibold text-[var(--text-primary)]">
                          {item.target_id}
                        </div>
                      </div>
                      <div>
                        <div className="text-[11px] text-[var(--text-muted)]">发起智能体</div>
                        <div className="mt-0.5 font-mono text-[var(--text-primary)]">
                          {item.caller_agent}
                        </div>
                      </div>
                      <div>
                        <div className="text-[11px] text-[var(--text-muted)]">受控工具</div>
                        <div className="mt-0.5 font-mono text-[var(--text-primary)]">
                          {item.tool_name}
                        </div>
                      </div>
                      <div>
                        <div className="text-[11px] text-[var(--text-muted)]">关联运行 ID</div>
                        <div className="mt-0.5 truncate font-mono text-[var(--text-secondary)]">
                          {item.run_id ?? "独立演示工单"}
                        </div>
                      </div>
                    </div>

                    {/* Collapsible JSON Payload */}
                    <div className="mt-3">
                      <div className="flex items-center justify-between gap-2">
                        <button
                          type="button"
                          onClick={() =>
                            setExpandedPayloads((prev) => ({
                              ...prev,
                              [item.approval_id]: !prev[item.approval_id],
                            }))
                          }
                          className="inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-xs font-medium text-[var(--text-secondary)] transition-colors hover:bg-[var(--surface-subtle)] hover:text-[var(--text-primary)] cursor-pointer"
                        >
                          {isPayloadOpen ? (
                            <ChevronDown className="h-3.5 w-3.5" />
                          ) : (
                            <ChevronRight className="h-3.5 w-3.5" />
                          )}
                          <span>结构化载荷 Payload JSON</span>
                        </button>

                        {isPayloadOpen && (
                          <Button
                            variant="ghost"
                            size="sm"
                            onClick={() => void handleCopyPayload(item)}
                            className="h-7 px-2 text-[11px]"
                          >
                            {copiedId === item.approval_id ? (
                              <>
                                <Check className="h-3 w-3 text-emerald-500" />
                                已复制
                              </>
                            ) : (
                              <>
                                <Copy className="h-3 w-3" />
                                复制 JSON
                              </>
                            )}
                          </Button>
                        )}
                      </div>

                      <AnimatePresence initial={false}>
                        {isPayloadOpen && (
                          <motion.div
                            initial={{ opacity: 0, height: 0 }}
                            animate={{ opacity: 1, height: "auto" }}
                            exit={{ opacity: 0, height: 0 }}
                            transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
                            className="overflow-hidden"
                          >
                            <pre className="mt-2 overflow-x-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-code)] p-3 font-mono text-[11px] leading-relaxed text-[var(--text-secondary)]">
                              {JSON.stringify(item.payload, null, 2)}
                            </pre>
                          </motion.div>
                        )}
                      </AnimatePresence>
                    </div>

                    {/* Action / Audit Footer */}
                    {isPending ? (
                      <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-[var(--border-subtle)] pt-3.5">
                        <span className="text-[11px] text-[var(--text-muted)]">
                          操作需经二次弹窗确认，确保写操作审计可追溯
                        </span>
                        <div className="flex items-center gap-2">
                          <Button
                            variant="reject"
                            size="sm"
                            onClick={() => openDecisionDialog(item, "rejected")}
                          >
                            <XCircle className="h-3.5 w-3.5" />
                            拒绝
                          </Button>
                          <Button
                            variant="approve"
                            size="sm"
                            onClick={() => openDecisionDialog(item, "approved")}
                          >
                            <CheckCircle2 className="h-3.5 w-3.5" />
                            批准并执行
                          </Button>
                        </div>
                      </div>
                    ) : (
                      <div className="mt-4 flex flex-wrap items-center gap-x-5 gap-y-1.5 border-t border-[var(--border-subtle)] pt-3 text-xs text-[var(--text-secondary)]">
                        <span>
                          审批人：
                          <strong className="font-mono text-[var(--text-primary)]">
                            {item.reviewer ?? "—"}
                          </strong>
                        </span>
                        <span>
                          决策时间：
                          <span className="font-mono tabular-nums">
                            {item.decided_at ? formatDateTime(item.decided_at) : "—"}
                          </span>
                        </span>
                        <span>
                          审批意见：{item.review_comment || "（无补充意见）"}
                        </span>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Radix Dialog Secondary Confirmation Modal */}
      <Dialog
        open={modalState !== null}
        onOpenChange={(open) => {
          if (!open && !submitting) setModalState(null);
        }}
      >
        <DialogContent>
          {modalState && (
            <>
              <DialogHeader>
                <DialogTitle className="flex items-center gap-2">
                  {modalState.decision === "approved" ? (
                    <CheckCircle2 className="h-5 w-5 text-emerald-500" />
                  ) : (
                    <AlertTriangle className="h-5 w-5 text-red-500" />
                  )}
                  <span>
                    {modalState.decision === "approved"
                      ? "二次确认：批准并执行受控写操作"
                      : "二次确认：拒绝该审批请求"}
                  </span>
                </DialogTitle>
                <DialogDescription>
                  审批单号{" "}
                  <span className="font-mono font-medium text-[var(--text-primary)]">
                    {modalState.item.approval_id}
                  </span>{" "}
                  · 目标对象{" "}
                  <span className="font-mono font-medium text-[var(--text-primary)]">
                    {modalState.item.target_id}
                  </span>
                </DialogDescription>
              </DialogHeader>

              <div className="mt-4 space-y-4">
                <div
                  className={cn(
                    "rounded-lg border p-3 text-xs leading-relaxed",
                    modalState.decision === "approved" &&
                      ACTION_META[modalState.item.action_type].highRisk
                      ? "border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] text-red-700 dark:text-red-300"
                      : modalState.decision === "approved"
                        ? "border-[var(--semantic-ok-border)] bg-[var(--semantic-ok-soft)] text-emerald-800 dark:text-emerald-300"
                        : "border-[var(--semantic-warn-border)] bg-[var(--semantic-warn-soft)] text-amber-800 dark:text-amber-300",
                  )}
                >
                  <div className="font-semibold mb-1">
                    动作影响说明 · {ACTION_META[modalState.item.action_type].short}
                  </div>
                  <p>
                    {modalState.decision === "approved"
                      ? ACTION_META[modalState.item.action_type].impactApprove
                      : ACTION_META[modalState.item.action_type].impactReject}
                  </p>
                </div>

                <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-subtle)] p-3 text-xs text-[var(--text-secondary)]">
                  <span className="font-medium text-[var(--text-primary)]">工单/动作摘要：</span>
                  {modalState.item.summary}
                </div>

                <label className="flex flex-col gap-1.5">
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-medium text-[var(--text-primary)]">
                      审批人姓名 / 工号 <span className="text-red-500">*</span>
                    </span>
                    <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                      {modalReviewer.length}/64
                    </span>
                  </div>
                  <input
                    type="text"
                    maxLength={64}
                    value={modalReviewer}
                    onChange={(e) => setModalReviewer(e.target.value)}
                    placeholder="例如：ops-engineer-01"
                    className="h-9 rounded-lg border border-[var(--border-default)] bg-[var(--surface-input)] px-3 font-mono text-xs text-[var(--text-primary)] focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-500/30"
                  />
                </label>

                <label className="flex flex-col gap-1.5">
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-medium text-[var(--text-primary)]">
                      审批意见（可选）
                    </span>
                    <span className="font-mono text-[11px] tabular-nums text-[var(--text-muted)]">
                      {modalComment.length}/1000
                    </span>
                  </div>
                  <textarea
                    rows={3}
                    maxLength={1000}
                    value={modalComment}
                    onChange={(e) => setModalComment(e.target.value)}
                    placeholder={
                      modalState.decision === "approved"
                        ? "例如：已复核现场传感器温升趋势与 SOP 规程，批准派发检修工单。"
                        : "例如：当前产线处于关键加工阶段，暂缓执行并改为夜班检修。"
                    }
                    className="w-full resize-none rounded-lg border border-[var(--border-default)] bg-[var(--surface-input)] px-3 py-2 text-xs leading-relaxed text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-500/30"
                  />
                </label>
              </div>

              <DialogFooter>
                <Button
                  variant="outline"
                  onClick={() => setModalState(null)}
                  disabled={submitting}
                >
                  取消
                </Button>
                <Button
                  variant={modalState.decision === "approved" ? "approve" : "destructive"}
                  onClick={() => void handleConfirmDecision()}
                  disabled={submitting}
                >
                  {submitting ? (
                    <>
                      <Loader2 className="h-4 w-4 animate-spin" />
                      提交中...
                    </>
                  ) : modalState.decision === "approved" ? (
                    <>
                      <CheckCircle2 className="h-4 w-4" />
                      确认批准并生效
                    </>
                  ) : (
                    <>
                      <XCircle className="h-4 w-4" />
                      确认拒绝
                    </>
                  )}
                </Button>
              </DialogFooter>
            </>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
