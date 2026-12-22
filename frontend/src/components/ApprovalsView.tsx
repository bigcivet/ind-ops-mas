import { useCallback, useEffect, useState } from "react";
import { ApiClientError, apiClient } from "../api/client";
import type { ApprovalActionType, ApprovalItem, ApprovalStatus } from "../types/api";

interface ApprovalsViewProps {
  onApprovalsChanged: () => void;
}

const ACTION_LABELS: Record<ApprovalActionType, string> = {
  draft_workorder: "起草维修工单 (draft_workorder)",
  request_status_change: "工单状态变更 (request_status_change)",
  request_shutdown_advice: "设备停机建议 (request_shutdown_advice)",
};

const STATUS_LABELS: Record<ApprovalStatus, string> = {
  pending: "待审批",
  approved: "已批准",
  rejected: "已拒绝",
};

export function ApprovalsView({ onApprovalsChanged }: ApprovalsViewProps) {
  const [approvals, setApprovals] = useState<ApprovalItem[]>([]);
  const [statusFilter, setStatusFilter] = useState<ApprovalStatus | "all">("all");
  const [reviewer, setReviewer] = useState<string>("ops-engineer-01");
  const [comments, setComments] = useState<Record<string, string>>({});
  const [submittingId, setSubmittingId] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [feedback, setFeedback] = useState<{
    kind: "success" | "conflict" | "error";
    text: string;
  } | null>(null);

  const loadApprovals = useCallback(async () => {
    setLoading(true);
    try {
      const res = await apiClient.listApprovals(
        statusFilter === "all" ? undefined : statusFilter,
      );
      setApprovals(res.approvals);
    } catch (err) {
      setFeedback({
        kind: "error",
        text: err instanceof Error ? err.message : "加载审批队列失败",
      });
    } finally {
      setLoading(false);
    }
  }, [statusFilter]);

  useEffect(() => {
    void loadApprovals();
  }, [loadApprovals]);

  const handleDecision = async (
    approvalId: string,
    decision: "approved" | "rejected",
  ) => {
    const cleanReviewer = reviewer.trim();
    if (!cleanReviewer) {
      setFeedback({ kind: "error", text: "请先填写审批人姓名或工号（不可为空白）。" });
      return;
    }

    setSubmittingId(approvalId);
    setFeedback(null);
    try {
      const res = await apiClient.decideApproval(approvalId, {
        decision,
        reviewer: cleanReviewer,
        comment: (comments[approvalId] ?? "").trim() || null,
      });
      setFeedback({
        kind: "success",
        text: `审批单 ${res.approval_id} 已${decision === "approved" ? "批准" : "拒绝"}（审批人：${res.reviewer}）。生效动作：${res.executed_effect ?? "已记录审计日志"}`,
      });
      await loadApprovals();
      onApprovalsChanged();
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 409) {
        setFeedback({
          kind: "conflict",
          text: `重复审批拦截（409 Conflict · ${err.errorCode}）：${err.message}，队列已自动刷新。`,
        });
        await loadApprovals();
        onApprovalsChanged();
      } else if (err instanceof ApiClientError) {
        setFeedback({
          kind: "error",
          text: `[${err.errorCode}] ${err.message}`,
        });
      } else {
        setFeedback({
          kind: "error",
          text: err instanceof Error ? err.message : "提交审批决策失败",
        });
      }
    } finally {
      setSubmittingId(null);
    }
  };

  return (
    <div className="view-stack">
      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">人工审批工作台（Human-in-the-Loop）</h2>
            <p className="panel-subtitle">
              所有智能体受控写操作均在审批通过前严格冻结；单次审批具备 409 Conflict 防重入保护并写入只追加审计日志
            </p>
          </div>
          <div className="toolbar-row">
            <label className="reviewer-inline">
              <span className="field-label">当前审批人</span>
              <input
                type="text"
                className="input input-sm"
                maxLength={64}
                value={reviewer}
                onChange={(e) => setReviewer(e.target.value)}
                placeholder="如 ops-engineer-01"
              />
            </label>
            <button type="button" className="btn btn-sm" onClick={() => void loadApprovals()}>
              刷新队列
            </button>
          </div>
        </div>

        <div className="filter-group" style={{ marginBottom: 16 }}>
          {(["all", "pending", "approved", "rejected"] as const).map((st) => (
            <button
              key={st}
              type="button"
              className={`pill-btn ${statusFilter === st ? "pill-btn-active" : ""}`}
              onClick={() => setStatusFilter(st)}
            >
              {st === "all" ? "全部审批单" : STATUS_LABELS[st]}
            </button>
          ))}
        </div>

        {feedback && (
          <div
            className={`alert-banner ${
              feedback.kind === "success"
                ? "alert-banner-ok"
                : feedback.kind === "conflict"
                  ? "alert-banner-warn"
                  : "alert-banner-error"
            }`}
          >
            {feedback.text}
          </div>
        )}

        {loading && approvals.length === 0 ? (
          <div className="empty-box">正在加载人工审批队列...</div>
        ) : approvals.length === 0 ? (
          <div className="empty-box">当前筛选条件下暂无审批单。</div>
        ) : (
          <div className="approval-list">
            {approvals.map((item) => {
              const isPending = item.status === "pending";
              return (
                <div key={item.approval_id} className="approval-card">
                  <div className="approval-card-head">
                    <div className="badge-row">
                      <span className={`badge badge-appr-${item.status}`}>
                        {STATUS_LABELS[item.status]}
                      </span>
                      <span className="mono-tag">{item.approval_id}</span>
                      <span className="badge badge-info">{ACTION_LABELS[item.action_type]}</span>
                    </div>
                    <div className="muted-xs mono">
                      提交时间：{new Date(item.created_at).toLocaleString("zh-CN", { hour12: false })}
                    </div>
                  </div>

                  <p className="approval-summary">{item.summary}</p>

                  <div className="approval-meta-grid">
                    <div>
                      <span className="muted-xs">目标对象 ID：</span>
                      <strong className="mono">{item.target_id}</strong>
                    </div>
                    <div>
                      <span className="muted-xs">发起智能体：</span>
                      <span className="mono">{item.caller_agent}</span>
                    </div>
                    <div>
                      <span className="muted-xs">触发工具：</span>
                      <span className="mono">{item.tool_name}</span>
                    </div>
                    <div>
                      <span className="muted-xs">关联运行 ID：</span>
                      <span className="mono">{item.run_id ?? "独立演示工单"}</span>
                    </div>
                  </div>

                  <details className="payload-details">
                    <summary>查看结构化载荷 Payload JSON</summary>
                    <pre className="json-mini">{JSON.stringify(item.payload, null, 2)}</pre>
                  </details>

                  {isPending ? (
                    <div className="decision-box">
                      <input
                        type="text"
                        className="input"
                        maxLength={1000}
                        placeholder="输入审批意见（可选），例如：已核实主轴温升告警，批准派发检修工单"
                        value={comments[item.approval_id] ?? ""}
                        onChange={(e) =>
                          setComments((prev) => ({
                            ...prev,
                            [item.approval_id]: e.target.value,
                          }))
                        }
                      />
                      <div className="decision-buttons">
                        <button
                          type="button"
                          className="btn btn-approve"
                          disabled={submittingId === item.approval_id}
                          onClick={() => void handleDecision(item.approval_id, "approved")}
                        >
                          {submittingId === item.approval_id ? "提交中..." : "批准并执行"}
                        </button>
                        <button
                          type="button"
                          className="btn btn-reject"
                          disabled={submittingId === item.approval_id}
                          onClick={() => void handleDecision(item.approval_id, "rejected")}
                        >
                          拒绝
                        </button>
                      </div>
                    </div>
                  ) : (
                    <div className="decided-footer">
                      <span>
                        审批人：<strong className="mono">{item.reviewer ?? "—"}</strong>
                      </span>
                      <span>
                        审批时间：
                        <span className="mono">
                          {item.decided_at
                            ? new Date(item.decided_at).toLocaleString("zh-CN", { hour12: false })
                            : "—"}
                        </span>
                      </span>
                      <span>审批意见：{item.review_comment || "（无补充意见）"}</span>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
