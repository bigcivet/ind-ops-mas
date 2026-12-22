/**
 * TypeScript contracts strictly aligned with frozen backend schemas in
 * `src/ind_ops_mas/contracts/{api,agents,mcp_tools,common}.py`.
 */

export type DeviceStatus =
  | "running"
  | "idle"
  | "warning"
  | "fault"
  | "maintenance"
  | "offline";

export type AlertSeverity = "info" | "warning" | "critical";
export type AlertStatus = "open" | "acknowledged" | "resolved";
export type ApprovalStatus = "pending" | "approved" | "rejected";
export type ApprovalActionType =
  | "draft_workorder"
  | "request_status_change"
  | "request_shutdown_advice";

export type McpServerName = "telemetry-mcp" | "knowledge-mcp" | "workorder-mcp";
export type AgentRole = "coordinator" | "diagnostics" | "operations";
export type RunMode = "multi_agent" | "single_agent" | "offline_rule";

export interface ApiErrorResponse {
  ok: false;
  error_code: string;
  message: string;
  detail?: Record<string, unknown> | null;
  trace_id?: string | null;
}

export interface HealthResponse {
  status: "ok" | "degraded";
  version: string;
  offline_fallback: boolean;
  db_ok: boolean;
  mqtt_connected: boolean;
  mcp_servers_enabled: Record<string, boolean>;
  timestamp: string;
}

export interface DeviceItem {
  device_id: string;
  name: string;
  line_id: string;
  device_type: string;
  status: DeviceStatus;
  temp_threshold: number;
  vibration_threshold: number;
  current_threshold: number;
  latest_health_score: number | null;
  updated_at: string;
}

export interface DeviceListResponse {
  devices: DeviceItem[];
  total: number;
}

export interface TelemetryPoint {
  id?: number | null;
  device_id: string;
  ts: string;
  temperature: number;
  vibration: number;
  current: number;
  rpm: number;
  health_score: number;
  is_anomaly: boolean;
}

export interface DeviceTelemetryResponse {
  device_id: string;
  records: TelemetryPoint[];
  count: number;
}

export interface AlertItem {
  alert_id: string;
  device_id: string;
  line_id: string;
  severity: AlertSeverity;
  category: string;
  message: string;
  status: AlertStatus;
  created_at: string;
  resolved_at?: string | null;
}

export interface AlertListResponse {
  alerts: AlertItem[];
  total: number;
}

export interface ToolInvocationRecord {
  trace_id: string;
  server_name: McpServerName;
  tool_name: string;
  caller_agent: AgentRole;
  arguments: Record<string, unknown>;
  ok: boolean;
  error_message?: string | null;
  latency_ms: number;
  ts: string;
}

export interface AgentStepTrace {
  step_index: number;
  agent: AgentRole;
  action: string;
  thought_summary: string;
  tool_calls: ToolInvocationRecord[];
  next_agent?: AgentRole | null;
  latency_ms: number;
}

export interface SopDocChunk {
  doc_name: string;
  section: string;
  score: number;
  excerpt: string;
}

export interface PendingApprovalResult {
  status: "pending_approval";
  approval_id: string;
  requires_human_approval: true;
  action_type: ApprovalActionType;
  target_id: string;
  summary: string;
  created_at: string;
}

export interface CollaborationRequest {
  query: string;
  device_id?: string | null;
  line_id?: string | null;
  mode: RunMode;
  max_steps: number;
  allow_offline_fallback: boolean;
}

export interface CollaborationResponse {
  run_id: string;
  query: string;
  mode: RunMode;
  step_count: number;
  max_steps: number;
  offline_fallback: boolean;
  final_answer: string;
  route: AgentStepTrace[];
  citations: SopDocChunk[];
  pending_approvals: PendingApprovalResult[];
  total_latency_ms: number;
  created_at: string;
}

export interface AgentRunSummary {
  run_id: string;
  query: string;
  mode: RunMode;
  step_count: number;
  max_steps: number;
  offline_fallback: boolean;
  total_latency_ms: number;
  created_at: string;
}

export interface AgentRunListResponse {
  runs: AgentRunSummary[];
  total: number;
}

export type AgentRunDetailResponse = CollaborationResponse;

export interface ApprovalItem {
  approval_id: string;
  run_id?: string | null;
  action_type: ApprovalActionType;
  target_id: string;
  caller_agent: string;
  tool_name: string;
  payload: Record<string, unknown>;
  summary: string;
  status: ApprovalStatus;
  reviewer?: string | null;
  review_comment?: string | null;
  created_at: string;
  decided_at?: string | null;
}

export interface ApprovalListResponse {
  approvals: ApprovalItem[];
  total: number;
}

export interface ApprovalDecisionRequest {
  decision: "approved" | "rejected";
  reviewer: string;
  comment?: string | null;
}

export interface ApprovalDecisionResponse {
  approval_id: string;
  status: "approved" | "rejected";
  action_type: ApprovalActionType;
  target_id: string;
  reviewer: string;
  review_comment?: string | null;
  decided_at: string;
  executed_effect?: string | null;
}

export interface McpServerStatusItem {
  server_name: McpServerName;
  enabled: boolean;
  access_level: "read_only" | "read_write_guarded";
  tools: string[];
  description: string;
}

export interface McpServerListResponse {
  servers: McpServerStatusItem[];
  total: number;
}

export interface McpServerToggleResponse {
  server_name: McpServerName;
  enabled: boolean;
  tools: string[];
  updated_at: string;
}
