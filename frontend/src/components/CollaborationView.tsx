import { useCallback, useEffect, useState } from "react";
import { ApiClientError, apiClient } from "../api/client";
import type {
  AgentRole,
  AgentRunSummary,
  CollaborationResponse,
  DeviceItem,
  RunMode,
} from "../types/api";

interface CollaborationViewProps {
  initialDeviceId?: string | null;
  initialQuery?: string;
  onApprovalsChanged: () => void;
  onJumpToApprovals: () => void;
}

const ROLE_META: Record<AgentRole, { label: string; badgeClass: string }> = {
  coordinator: { label: "调度智能体 (Coordinator)", badgeClass: "role-coordinator" },
  diagnostics: { label: "诊断智能体 (Diagnostics)", badgeClass: "role-diagnostics" },
  operations: { label: "运维执行智能体 (Operations)", badgeClass: "role-operations" },
};

const MODE_LABELS: Record<RunMode, string> = {
  multi_agent: "多智能体协同 (multi_agent)",
  single_agent: "单智能体消融 (single_agent)",
  offline_rule: "确定性离线规则 (offline_rule)",
};

const PRESET_PROMPTS = [
  {
    label: "CNC 主轴过温振动排查 + 起草工单",
    deviceId: "cnc-01",
    query: "cnc-01 温度和振动异常升高，请协同诊断根因、检索 SOP 出处并起草维修工单",
  },
  {
    label: "液压泵高频振动诊断",
    deviceId: "pump-01",
    query: "pump-01 振动超过阈值，请分析气蚀与滤芯故障风险并给出维护建议",
  },
  {
    label: "CNC 严重异常停机建议申请",
    deviceId: "cnc-01",
    query: "cnc-01 主轴温升持续恶化，请评估是否需要停机检修并提交停机建议审批",
  },
];

export function CollaborationView({
  initialDeviceId,
  initialQuery,
  onApprovalsChanged,
  onJumpToApprovals,
}: CollaborationViewProps) {
  const [devices, setDevices] = useState<DeviceItem[]>([]);
  const [query, setQuery] = useState<string>(
    initialQuery || PRESET_PROMPTS[0].query,
  );
  const [deviceId, setDeviceId] = useState<string>(initialDeviceId ?? "cnc-01");
  const [mode, setMode] = useState<RunMode>("multi_agent");
  const [maxSteps, setMaxSteps] = useState<number>(6);
  const [running, setRunning] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [activeRun, setActiveRun] = useState<CollaborationResponse | null>(null);
  const [runs, setRuns] = useState<AgentRunSummary[]>([]);
  const [loadingRunId, setLoadingRunId] = useState<string | null>(null);
  const [historyError, setHistoryError] = useState<string | null>(null);

  useEffect(() => {
    if (initialDeviceId) setDeviceId(initialDeviceId);
    if (initialQuery) setQuery(initialQuery);
  }, [initialDeviceId, initialQuery]);

  const loadHistory = useCallback(async () => {
    try {
      setHistoryError(null);
      const res = await apiClient.listAgentRuns(20);
      setRuns(res.runs);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setHistoryError(`[${err.errorCode}] ${err.message}`);
      } else {
        setHistoryError(err instanceof Error ? err.message : "拉取历史运行轨迹失败");
      }
    }
  }, []);

  useEffect(() => {
    apiClient
      .listDevices()
      .then((res) => setDevices(res.devices))
      .catch(() => setDevices([]));
    void loadHistory();
  }, [loadHistory]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = query.trim();
    if (!trimmed) {
      setErrorMsg("请输入自然语言运维诊断指令。");
      return;
    }

    setRunning(true);
    setErrorMsg(null);
    try {
      const res = await apiClient.collaborate({
        query: trimmed,
        device_id: deviceId || null,
        mode,
        max_steps: maxSteps,
        allow_offline_fallback: true,
      });
      setActiveRun(res);
      await loadHistory();
      if (res.pending_approvals.length > 0) {
        onApprovalsChanged();
      }
    } catch (err) {
      if (err instanceof ApiClientError) {
        setErrorMsg(`[${err.errorCode}] ${err.message}`);
      } else {
        setErrorMsg(err instanceof Error ? err.message : "多智能体协同执行失败");
      }
    } finally {
      setRunning(false);
    }
  };

  const handleSelectRun = async (runId: string) => {
    setLoadingRunId(runId);
    setErrorMsg(null);
    try {
      const detail = await apiClient.getAgentRun(runId);
      setActiveRun(detail);
    } catch (err) {
      if (err instanceof ApiClientError) {
        setErrorMsg(`[${err.errorCode}] ${err.message}`);
      } else {
        setErrorMsg("加载历史轨迹失败");
      }
    } finally {
      setLoadingRunId(null);
    }
  };

  return (
    <div className="collab-layout">
      {/* Main collaboration workspace */}
      <div className="view-stack">
        <div className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">多智能体协同诊断控制台</h2>
              <p className="panel-subtitle">
                确定性状态机编排（调度 → 诊断 → 运维执行），硬上限 MAX_AGENT_STEPS ≤ 6，写操作强制人工审批
              </p>
            </div>
          </div>

          <div className="preset-strip">
            <span className="muted-xs">快捷演示场景：</span>
            {PRESET_PROMPTS.map((preset) => (
              <button
                key={preset.label}
                type="button"
                className="pill-btn"
                onClick={() => {
                  setDeviceId(preset.deviceId);
                  setQuery(preset.query);
                }}
              >
                {preset.label}
              </button>
            ))}
          </div>

          <form className="collab-form" onSubmit={(e) => void handleSubmit(e)}>
            <div className="form-row-3">
              <label className="field">
                <span className="field-label">目标设备（可选）</span>
                <select
                  value={deviceId}
                  onChange={(e) => setDeviceId(e.target.value)}
                  className="input"
                >
                  <option value="">自动根据问题识别</option>
                  {devices.map((d) => (
                    <option key={d.device_id} value={d.device_id}>
                      {d.device_id} · {d.name}
                    </option>
                  ))}
                  {devices.length === 0 && (
                    <>
                      <option value="cnc-01">cnc-01</option>
                      <option value="pump-01">pump-01</option>
                      <option value="motor-01">motor-01</option>
                    </>
                  )}
                </select>
              </label>

              <label className="field">
                <span className="field-label">运行模式</span>
                <select
                  value={mode}
                  onChange={(e) => setMode(e.target.value as RunMode)}
                  className="input"
                >
                  {(Object.keys(MODE_LABELS) as RunMode[]).map((m) => (
                    <option key={m} value={m}>
                      {MODE_LABELS[m]}
                    </option>
                  ))}
                </select>
              </label>

              <label className="field">
                <span className="field-label">步数护栏上限 (1~6)</span>
                <select
                  value={maxSteps}
                  onChange={(e) => setMaxSteps(Number(e.target.value))}
                  className="input"
                >
                  {[6, 5, 4, 3, 2, 1].map((n) => (
                    <option key={n} value={n}>
                      最多 {n} 步
                    </option>
                  ))}
                </select>
              </label>
            </div>

            <label className="field">
              <span className="field-label">运维诊断自然语言指令</span>
              <textarea
                className="textarea"
                rows={3}
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="例如：cnc-01 温度和振动异常升高，请诊断根因、检索 SOP 并起草维修工单"
              />
            </label>

            {errorMsg && <div className="alert-banner alert-banner-error">{errorMsg}</div>}

            <div className="form-actions">
              <button type="submit" className="btn btn-primary" disabled={running}>
                {running ? "智能体协同推理中..." : "发起多智能体协同诊断"}
              </button>
            </div>
          </form>
        </div>

        {/* Active run result & call chain visualization */}
        {activeRun && (
          <div className="view-stack">
            {/* Final conclusion card */}
            <div className="panel">
              <div className="panel-header">
                <div>
                  <h3 className="panel-title">
                    协同运维结论
                    <span className="mono-tag">{activeRun.run_id}</span>
                  </h3>
                  <p className="panel-subtitle">原始提问：{activeRun.query}</p>
                </div>
                <div className="badge-row">
                  <span className="badge badge-info">{activeRun.mode}</span>
                  <span className="badge badge-neutral mono">
                    步数 {activeRun.step_count}/{activeRun.max_steps}
                  </span>
                  <span className="badge badge-neutral mono">
                    耗时 {activeRun.total_latency_ms.toFixed(1)} ms
                  </span>
                  {activeRun.offline_fallback && (
                    <span className="badge badge-warn">离线规则兜底</span>
                  )}
                </div>
              </div>
              <pre className="final-answer-box">{activeRun.final_answer}</pre>

              {activeRun.pending_approvals.length > 0 && (
                <div className="pending-callout">
                  <div>
                    <strong>已拦截受控写操作（Human-in-the-Loop）</strong>
                    <div className="pending-callout-list">
                      {activeRun.pending_approvals.map((p) => (
                        <div key={p.approval_id} className="pending-pill-line">
                          <span className="mono-tag">{p.approval_id}</span>
                          <span>{p.action_type}</span>
                          <span className="muted-xs">目标：{p.target_id}</span>
                          <span>— {p.summary}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                  <button
                    type="button"
                    className="btn btn-sm btn-primary"
                    onClick={onJumpToApprovals}
                  >
                    前往人工审批工作台 →
                  </button>
                </div>
              )}
            </div>

            {/* Agent step chain timeline */}
            <div className="panel">
              <div className="panel-header">
                <div>
                  <h3 className="panel-title">多智能体流转与 MCP 工具调用链</h3>
                  <p className="panel-subtitle">
                    逐步还原调度 (Coordinator) → 诊断 (Diagnostics) → 运维执行 (Operations) 决策与工具审计轨迹
                  </p>
                </div>
              </div>

              <div className="route-flow-bar">
                {activeRun.route.map((step, idx) => (
                  <div key={step.step_index} className="route-flow-node-wrap">
                    <div className={`route-flow-node ${ROLE_META[step.agent].badgeClass}`}>
                      <span className="mono">#{step.step_index}</span> {ROLE_META[step.agent].label}
                    </div>
                    {idx < activeRun.route.length - 1 && <span className="route-arrow">→</span>}
                  </div>
                ))}
              </div>

              <div className="timeline">
                {activeRun.route.map((step) => (
                  <div key={step.step_index} className="timeline-step">
                    <div className="timeline-step-head">
                      <div className="badge-row">
                        <span className="step-index-circle mono">{step.step_index}</span>
                        <span className={`badge ${ROLE_META[step.agent].badgeClass}`}>
                          {ROLE_META[step.agent].label}
                        </span>
                        <span className="mono-tag">{step.action}</span>
                      </div>
                      <div className="badge-row">
                        {step.next_agent ? (
                          <span className="muted-xs">下一跳 → {step.next_agent}</span>
                        ) : (
                          <span className="badge badge-ok">流程收口</span>
                        )}
                        <span className="muted-xs mono">{step.latency_ms.toFixed(1)} ms</span>
                      </div>
                    </div>

                    <p className="step-thought">{step.thought_summary}</p>

                    {step.tool_calls.length > 0 && (
                      <div className="tool-call-list">
                        {step.tool_calls.map((tc) => (
                          <div
                            key={tc.trace_id}
                            className={`tool-call-card ${tc.ok ? "tool-ok" : "tool-fail"}`}
                          >
                            <div className="tool-call-head">
                              <div className="badge-row">
                                <span className={`badge ${tc.ok ? "badge-ok" : "badge-danger"}`}>
                                  {tc.ok ? "成功" : "拦截/失败"}
                                </span>
                                <span className="mono-tag">{tc.server_name}</span>
                                <strong className="mono">{tc.tool_name}</strong>
                              </div>
                              <span className="muted-xs mono">{tc.latency_ms.toFixed(1)} ms</span>
                            </div>
                            <pre className="json-mini">
                              {JSON.stringify(tc.arguments, null, 2)}
                            </pre>
                            {!tc.ok && tc.error_message && (
                              <div className="tool-error-msg">拦截原因：{tc.error_message}</div>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>

            {/* SOP Knowledge Base Citations */}
            <div className="panel">
              <div className="panel-header">
                <div>
                  <h3 className="panel-title">SOP 知识库出处引用 ({activeRun.citations.length})</h3>
                  <p className="panel-subtitle">由 knowledge-mcp 检索返回的标准化《文档名 — 章节》出处</p>
                </div>
              </div>
              {activeRun.citations.length === 0 ? (
                <div className="empty-box">
                  本次协同未检索到 SOP 出处（可能为纯工单查询或 knowledge-mcp 已停用）。
                </div>
              ) : (
                <div className="citation-grid">
                  {activeRun.citations.map((c, idx) => (
                    <div key={`${c.doc_name}-${idx}`} className="citation-card">
                      <div className="citation-head">
                        <div className="citation-title">
                          《{c.doc_name} — {c.section}》
                        </div>
                        <span className="badge badge-info mono">
                          相关度 {(c.score * 100).toFixed(0)}%
                        </span>
                      </div>
                      <p className="citation-excerpt">{c.excerpt}</p>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      {/* Sidebar: Historical run replay */}
      <aside className="panel history-sidebar">
        <div className="panel-header">
          <div>
            <h3 className="panel-title">历史运行轨迹回放</h3>
            <p className="panel-subtitle">共 {runs.length} 条持久化记录</p>
          </div>
          <button type="button" className="btn btn-sm" onClick={() => void loadHistory()}>
            刷新
          </button>
        </div>

        {historyError && (
          <div className="alert-banner alert-banner-error">{historyError}</div>
        )}

        {runs.length === 0 ? (
          <div className="empty-box">暂无历史协同运行记录，请发起一次诊断。</div>
        ) : (
          <div className="history-list">
            {runs.map((r) => {
              const isSelected = activeRun?.run_id === r.run_id;
              return (
                <button
                  key={r.run_id}
                  type="button"
                  className={`history-item ${isSelected ? "history-item-active" : ""}`}
                  onClick={() => void handleSelectRun(r.run_id)}
                  disabled={loadingRunId === r.run_id}
                >
                  <div className="history-item-top">
                    <span className="mono-tag">{r.run_id}</span>
                    <span className="muted-xs mono">{r.step_count} 步</span>
                  </div>
                  <div className="history-query">{r.query}</div>
                  <div className="history-item-bottom muted-xs">
                    <span>{r.mode}</span>
                    <span className="mono">{r.total_latency_ms.toFixed(0)} ms</span>
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </aside>
    </div>
  );
}
