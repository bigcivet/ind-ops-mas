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

export type DeviceProtocol = "mqtt" | "http" | "http_pull";
export type MqttBrokerMode = "platform" | "custom";
export type ExternalMqttConnectionState = "idle" | "connecting" | "connected" | "error";
export type PublicEndpointSource = "custom" | "env" | "default";
export type UserRole = "admin" | "operator" | "viewer";

export type AlertSeverity = "info" | "warning" | "critical";
export type AlertStatus = "open" | "acknowledged" | "resolved";
export type ApprovalStatus = "pending" | "approved" | "rejected";
export type AuditLogStatus = "success" | "error" | "blocked";
export type WorkorderPriority = "low" | "medium" | "high" | "urgent";
export type WorkorderStatus =
  | "pending_approval"
  | "approved"
  | "in_progress"
  | "resolved"
  | "rejected";
export type ApprovalActionType =
  | "draft_workorder"
  | "request_status_change"
  | "request_shutdown_advice"
  | "external_mcp_write";

export type McpServerName = "telemetry-mcp" | "knowledge-mcp" | "workorder-mcp";
export type McpTransportType = "streamable_http" | "http_jsonrpc" | "sse";
export type McpPermissionMode = "read_only" | "hitl_write";
export type McpHealthStatus = "unknown" | "online" | "error";
export type LlmProvider =
  | "deepseek"
  | "qwen"
  | "openai"
  | "siliconflow"
  | "ollama"
  | "custom";
export type LlmConfigSource = "custom" | "env" | "offline";
export type MetricSource = "builtin" | "custom" | "discovered";
export type RuleSeverity = "warning" | "critical";
export type AgentRole = "coordinator" | "diagnostics" | "operations";
export type RunMode = "multi_agent" | "single_agent" | "offline_rule";

export interface ApiErrorResponse {
  ok: false;
  error_code: string;
  message: string;
  detail?: Record<string, unknown> | null;
  trace_id?: string | null;
}

export interface AuditLogItem {
  id: number;
  trace_id: string;
  caller_agent: string;
  server_name: string;
  tool_name: string;
  args_summary: string;
  status: AuditLogStatus;
  result_summary: string;
  error_message?: string | null;
  latency_ms: number;
  created_at: string;
}

export interface AuditLogListResponse {
  items: AuditLogItem[];
  total: number;
  limit: number;
  offset: number;
  available_servers: string[];
  available_agents: string[];
  status_counts: Record<string, number>;
}

export interface AuditLogQueryParams {
  limit?: number;
  offset?: number;
  server_name?: string;
  tool_name?: string;
  caller_agent?: string;
  status?: AuditLogStatus;
  keyword?: string;
}

export interface HealthResponse {
  status: "ok" | "degraded";
  version: string;
  offline_fallback: boolean;
  db_ok: boolean;
  mqtt_connected: boolean;
  mcp_servers_enabled: Record<string, boolean>;
  llm_provider?: string | null;
  llm_model?: string | null;
  llm_source?: LlmConfigSource | null;
  timestamp: string;
}

export interface DeviceMetricRuleInput {
  metric_key: string;
  label: string;
  unit?: string;
  min_threshold?: number | null;
  max_threshold?: number | null;
  severity?: RuleSeverity;
  enabled?: boolean;
  precision?: number;
  visible?: boolean | null;
  sort_order?: number | null;
}

export interface DeviceMetricRuleItem {
  metric_key: string;
  label: string;
  unit: string;
  min_threshold: number | null;
  max_threshold: number | null;
  severity: RuleSeverity;
  enabled: boolean;
  is_builtin: boolean;
  precision: number;
  visible: boolean;
  source: MetricSource;
  sort_order: number;
}

export interface CommonMetricPresetItem {
  metric_key: string;
  label: string;
  unit: string;
  min_threshold: number | null;
  max_threshold: number | null;
  severity: RuleSeverity;
  precision: number;
}

export interface DeviceTypeMetricTemplateItem {
  device_type: string;
  label: string;
  description: string;
  matched_preset: string;
  is_fallback: boolean;
  rules: DeviceMetricRuleItem[];
}

export interface DeviceTypeTemplateListResponse {
  templates: DeviceTypeMetricTemplateItem[];
  common_custom_metrics: CommonMetricPresetItem[];
  resolved_template?: DeviceTypeMetricTemplateItem | null;
}

export interface DeviceItem {
  device_id: string;
  name: string;
  line_id: string;
  device_type: string;
  status: DeviceStatus;
  protocol: DeviceProtocol;
  mqtt_topic?: string | null;
  mqtt_broker_mode?: MqttBrokerMode;
  mqtt_broker_host?: string | null;
  mqtt_broker_port?: number | null;
  mqtt_use_tls?: boolean;
  mqtt_username?: string | null;
  has_mqtt_password?: boolean;
  external_mqtt_status?: ExternalMqttConnectionState | null;
  external_mqtt_error?: string | null;
  http_pull_url?: string | null;
  http_pull_interval_sec?: number;
  http_pull_headers?: Record<string, string>;
  http_pull_last_at?: string | null;
  http_pull_last_status_code?: number | null;
  http_pull_last_latency_ms?: number | null;
  http_pull_last_ok?: boolean | null;
  http_pull_last_error?: string | null;
  simulator_enabled: boolean;
  temp_threshold: number;
  vibration_threshold: number;
  current_threshold: number;
  rpm_min_threshold?: number | null;
  rpm_max_threshold?: number | null;
  metric_rules?: DeviceMetricRuleItem[];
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
  extra?: Readonly<Record<string, number>>;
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
  server_name: McpServerName | string;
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

export type KnowledgeFileFormat = "pdf" | "docx" | "md" | "txt";
export type KnowledgeScopeType = "device" | "device_type" | "line" | "global";

export interface SopDocChunk {
  doc_name: string;
  section: string;
  score: number;
  excerpt: string;
  doc_id?: string | null;
  scope_type?: KnowledgeScopeType | null;
  scope_label?: string | null;
  is_builtin?: boolean | null;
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
  archived_at?: string | null;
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

// ---------------------------------------------------------------------------
// Maintenance Workorder Execution Closure Contracts (PR #19 / #20)
// ---------------------------------------------------------------------------

export interface WorkorderItem {
  workorder_id: string;
  device_id: string;
  device_name: string;
  line_id?: string | null;
  device_status: DeviceStatus;
  active_alert_count: number;
  alert_id?: string | null;
  title: string;
  description: string;
  priority: WorkorderPriority;
  status: WorkorderStatus;
  created_by_agent: string;
  resolution_notes: string;
  replaced_parts: string;
  started_by?: string | null;
  started_at?: string | null;
  completed_by?: string | null;
  completed_at?: string | null;
  sop_doc_id?: string | null;
  created_at: string;
  updated_at: string;
}

export interface WorkorderListResponse {
  total: number;
  counts: Record<string, number>;
  items: WorkorderItem[];
}

export interface WorkorderStartResponse {
  workorder: WorkorderItem;
}

export interface WorkorderCompleteRequest {
  resolution_notes: string;
  replaced_parts?: string;
  restore_device_running?: boolean;
  resolve_related_alerts?: boolean;
  save_as_sop?: boolean;
  sop_title?: string | null;
}

export interface WorkorderCompleteResponse {
  workorder: WorkorderItem;
  device_restored: boolean;
  previous_device_status: DeviceStatus;
  current_device_status: DeviceStatus;
  resolved_alerts_count: number;
  created_sop_doc_id?: string | null;
  created_sop_title?: string | null;
}

export interface McpDiscoveredToolItem {
  name: string;
  description: string;
  input_schema: Record<string, unknown>;
}

export interface McpServerStatusItem {
  server_name: McpServerName | string;
  enabled: boolean;
  access_level: "read_only" | "read_write_guarded";
  tools: string[];
  description: string;
  is_builtin: boolean;
  display_name?: string | null;
  transport: "builtin" | McpTransportType;
  endpoint_url?: string | null;
  permission_mode?: McpPermissionMode | null;
  auth_configured: boolean;
  auth_header_name?: string | null;
  auth_token_mask: string;
  discovered_tools: McpDiscoveredToolItem[];
  last_health_status: McpHealthStatus;
  last_health_message: string;
  last_checked_at?: string | null;
}

export interface McpServerListResponse {
  servers: McpServerStatusItem[];
  total: number;
}

export interface McpServerToggleResponse {
  server_name: McpServerName | string;
  enabled: boolean;
  tools: string[];
  updated_at: string;
}

export interface CustomMcpServerCreateRequest {
  server_name: string;
  display_name: string;
  description?: string;
  transport: McpTransportType;
  endpoint_url: string;
  permission_mode: McpPermissionMode;
  auth_header_name?: string;
  auth_token?: string | null;
  enabled?: boolean;
}

export interface CustomMcpServerUpdateRequest {
  display_name?: string | null;
  description?: string | null;
  transport?: McpTransportType | null;
  endpoint_url?: string | null;
  permission_mode?: McpPermissionMode | null;
  auth_header_name?: string | null;
  auth_token?: string | null;
  clear_auth_token?: boolean;
  enabled?: boolean | null;
}

export interface CustomMcpServerDeleteResponse {
  ok: true;
  deleted_server_name: string;
}

export interface McpServerTestResponse {
  server_name: string;
  ok: boolean;
  status: McpHealthStatus;
  latency_ms: number;
  discovered_tools: McpDiscoveredToolItem[];
  message: string;
  checked_at: string;
}

export interface LlmProviderPreset {
  provider: LlmProvider;
  label: string;
  default_base_url: string;
  default_model: string;
  requires_api_key: boolean;
  description: string;
}

export interface LlmConfigResponse {
  source: LlmConfigSource;
  provider: LlmProvider;
  base_url: string;
  model: string;
  timeout_seconds: number;
  enabled: boolean;
  offline_fallback: boolean;
  has_api_key: boolean;
  api_key_mask: string;
  updated_by?: string | null;
  updated_at?: string | null;
  presets: LlmProviderPreset[];
}

export interface LlmConfigUpdateRequest {
  provider: LlmProvider;
  base_url: string;
  model: string;
  api_key?: string | null;
  clear_api_key?: boolean;
  timeout_seconds?: number;
  enabled?: boolean;
}

export interface LlmConfigTestRequest {
  provider?: LlmProvider | null;
  base_url?: string | null;
  model?: string | null;
  api_key?: string | null;
  timeout_seconds?: number | null;
}

export interface LlmConfigTestResponse {
  ok: boolean;
  latency_ms: number;
  provider: LlmProvider;
  model: string;
  status_code?: number | null;
  message: string;
}

// ---------------------------------------------------------------------------
// Extended Contracts: Auth/RBAC, Users, Production Lines, Devices & Ingest
// ---------------------------------------------------------------------------

export interface UserItem {
  user_id: string;
  username: string;
  display_name: string;
  role: UserRole;
  is_active: boolean;
  created_at: string;
}

export interface LoginRequest {
  username: string;
  password: string;
}

export interface LoginResponse {
  token: string;
  expires_at: string;
  user: UserItem;
  permissions: string[];
}

export interface LogoutResponse {
  ok: true;
  message: string;
}

export interface AuthMeResponse {
  auth_required: boolean;
  authenticated: boolean;
  user: UserItem | null;
  permissions: string[];
}

export interface UserListResponse {
  users: UserItem[];
  total: number;
}

export interface UserCreateRequest {
  username: string;
  display_name: string;
  password: string;
  role: UserRole;
  is_active?: boolean;
}

export interface UserUpdateRequest {
  display_name?: string | null;
  role?: UserRole | null;
  is_active?: boolean | null;
  password?: string | null;
}

export interface UserDeleteResponse {
  ok: true;
  deleted_user_id: string;
}

export interface ProductionLineItem {
  line_id: string;
  name: string;
  description: string;
  location: string;
  created_at: string;
  device_count: number;
  online_count: number;
  alert_count: number;
  fault_count: number;
}

export interface ProductionLineListResponse {
  lines: ProductionLineItem[];
  total: number;
}

export interface ProductionLineCreateRequest {
  line_id: string;
  name: string;
  description?: string;
  location?: string;
}

export interface ProductionLineDeleteResponse {
  ok: true;
  deleted_line_id: string;
}

export interface DeviceCreateRequest {
  device_id: string;
  name: string;
  line_id: string;
  device_type: string;
  status?: DeviceStatus;
  protocol: DeviceProtocol;
  simulator_enabled: boolean;
  mqtt_topic?: string | null;
  mqtt_broker_mode?: MqttBrokerMode;
  mqtt_broker_host?: string | null;
  mqtt_broker_port?: number | null;
  mqtt_use_tls?: boolean;
  mqtt_username?: string | null;
  mqtt_password?: string | null;
  http_pull_url?: string | null;
  http_pull_interval_sec?: number;
  http_pull_headers?: Record<string, string> | null;
  temp_threshold?: number | null;
  vibration_threshold?: number | null;
  current_threshold?: number | null;
  rpm_min_threshold?: number | null;
  rpm_max_threshold?: number | null;
  metric_rules?: DeviceMetricRuleInput[] | null;
}

export interface DeviceUpdateRequest {
  name?: string | null;
  line_id?: string | null;
  device_type?: string | null;
  status?: DeviceStatus | null;
  protocol?: DeviceProtocol | null;
  simulator_enabled?: boolean | null;
  mqtt_topic?: string | null;
  mqtt_broker_mode?: MqttBrokerMode | null;
  mqtt_broker_host?: string | null;
  mqtt_broker_port?: number | null;
  mqtt_use_tls?: boolean | null;
  mqtt_username?: string | null;
  mqtt_password?: string | null;
  clear_mqtt_password?: boolean;
  http_pull_url?: string | null;
  http_pull_interval_sec?: number | null;
  http_pull_headers?: Record<string, string> | null;
  temp_threshold?: number | null;
  vibration_threshold?: number | null;
  current_threshold?: number | null;
  rpm_min_threshold?: number | null;
  rpm_max_threshold?: number | null;
  metric_rules?: DeviceMetricRuleInput[] | null;
}

export interface DeviceConnectionResponse {
  device_id: string;
  line_id: string;
  protocol: DeviceProtocol;
  http_ingest_url: string;
  ingest_token: string;
  mqtt_host: string;
  mqtt_port: number;
  mqtt_topic: string;
  mqtt_broker_mode: MqttBrokerMode;
  mqtt_use_tls: boolean;
  mqtt_username?: string | null;
  has_mqtt_password: boolean;
  external_mqtt_status?: ExternalMqttConnectionState | null;
  external_mqtt_error?: string | null;
  http_pull_url?: string | null;
  http_pull_interval_sec: number;
  http_pull_headers: Record<string, string>;
  http_pull_last_at?: string | null;
  http_pull_last_status_code?: number | null;
  http_pull_last_latency_ms?: number | null;
  http_pull_last_ok?: boolean | null;
  http_pull_last_error?: string | null;
  public_endpoints_source: PublicEndpointSource;
  curl_example: string;
  python_http_example: string;
  mqtt_example: string;
}

export interface DeviceCreatedResponse {
  device: DeviceItem;
  ingest_token: string;
  connection: DeviceConnectionResponse;
}

export interface DeviceDeleteResponse {
  ok: true;
  deleted_device_id: string;
}

export interface DeviceTokenRotateResponse {
  device_id: string;
  ingest_token: string;
  rotated_at: string;
}

export interface HttpTelemetryIngestRequest {
  temperature?: number | null;
  vibration?: number | null;
  current?: number | null;
  rpm?: number | null;
  timestamp?: string | null;
  status_hint?: DeviceStatus | null;
  extra?: Record<string, unknown> | null;
}

export interface HttpTelemetryIngestResponse {
  ok: true;
  device_id: string;
  line_id: string;
  telemetry_record_id: number;
  health_score: number;
  is_anomaly: boolean;
  alerts_created: string[];
  alerts_updated: string[];
  device_status: DeviceStatus;
  ts: string;
}

export interface IngestStatusResponse {
  broker_mode: "embedded" | "external" | "disabled";
  mqtt_host: string;
  mqtt_port: number;
  mqtt_connected: boolean;
  mqtt_subscriber_active: boolean;
  live_stream_running: boolean;
  mqtt_messages_ingested: number;
  http_messages_ingested: number;
  active_simulated_devices: number;
  mqtt_devices: number;
  http_devices: number;
  http_pull_devices?: number;
  custom_mqtt_devices?: number;
  external_mqtt_connected?: number;
  last_mqtt_ingest_at?: string | null;
  last_http_ingest_at?: string | null;
}

export interface PublicIngestEndpointsResponse {
  public_http_base_url: string | null;
  public_mqtt_host: string | null;
  public_mqtt_port: number | null;
  public_mqtt_use_tls: boolean;
  effective_http_base_url: string;
  effective_mqtt_host: string;
  effective_mqtt_port: number;
  effective_mqtt_use_tls: boolean;
  source: PublicEndpointSource;
  updated_by?: string | null;
  updated_at?: string | null;
}

export interface PublicIngestEndpointsUpdateRequest {
  public_http_base_url?: string | null;
  public_mqtt_host?: string | null;
  public_mqtt_port?: number | null;
  public_mqtt_use_tls: boolean;
}

export interface HttpPullNowResponse {
  ok: boolean;
  device_id: string;
  status_code?: number | null;
  latency_ms: number;
  pulled_at: string;
  telemetry_record_id?: number | null;
  health_score?: number | null;
  is_anomaly?: boolean | null;
  alerts_created: string[];
  alerts_updated: string[];
  device_status: DeviceStatus;
  error?: string | null;
  truncated: boolean;
}

// ---------------------------------------------------------------------------
// Dynamic SOP Knowledge Base Contracts (PR #13 / #14)
// ---------------------------------------------------------------------------

export interface KnowledgeChunk {
  chunk_id: string;
  chunk_index: number;
  section_title: string;
  content: string;
  keywords: string[];
  char_count: number;
}

export interface KnowledgeDocSummary {
  doc_id: string;
  title: string;
  filename: string;
  file_format: KnowledgeFileFormat;
  scope_type: KnowledgeScopeType;
  device_id?: string | null;
  device_type?: string | null;
  line_id?: string | null;
  scope_label: string;
  description: string;
  chunk_count: number;
  char_count: number;
  is_active: boolean;
  is_builtin: boolean;
  uploaded_by: string;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeDocListResponse {
  total: number;
  builtin_count: number;
  custom_count: number;
  active_chunks: number;
  items: KnowledgeDocSummary[];
}

export interface KnowledgeDocDetail extends KnowledgeDocSummary {
  content_text: string;
  chunks: KnowledgeChunk[];
}

export interface KnowledgeUploadRequest {
  file: File;
  title?: string;
  scope_type: KnowledgeScopeType;
  device_id?: string | null;
  device_type?: string | null;
  line_id?: string | null;
  description?: string;
}

export interface KnowledgeTextCreateRequest {
  title: string;
  content: string;
  file_format: "md" | "txt";
  scope_type: KnowledgeScopeType;
  device_id?: string | null;
  device_type?: string | null;
  line_id?: string | null;
  description?: string;
}

export interface KnowledgeDocUpdateRequest {
  title?: string | null;
  description?: string | null;
  scope_type?: KnowledgeScopeType | null;
  device_id?: string | null;
  device_type?: string | null;
  line_id?: string | null;
  is_active?: boolean | null;
}

export interface KnowledgeDocDeleteResponse {
  ok: true;
  deleted_doc_id: string;
}

export interface KnowledgeSearchRequest {
  query: string;
  device_id?: string | null;
  device_type?: string | null;
  line_id?: string | null;
  top_k?: number;
}

export interface KnowledgeSearchResult {
  query: string;
  results: SopDocChunk[];
  total: number;
}

// ---------------------------------------------------------------------------
// IIoT Custom Device Thing-Model Metric Contracts (PR #21 / #22)
// ---------------------------------------------------------------------------

export interface DeviceMetricItem {
  metric_key: string;
  display_name: string;
  unit: string;
  min_threshold: number | null;
  max_threshold: number | null;
  severity?: RuleSeverity;
  enabled?: boolean;
  precision: number;
  visible: boolean;
  source: MetricSource;
  sort_order: number;
  is_builtin: boolean;
  last_value: number | null;
  last_seen_at: string | null;
}

export interface DeviceMetricListResponse {
  device_id: string;
  total: number;
  builtin_count: number;
  custom_count: number;
  discovered_count: number;
  items: DeviceMetricItem[];
}

export interface DeviceMetricCreateRequest {
  metric_key: string;
  display_name: string;
  unit?: string;
  min_threshold?: number | null;
  max_threshold?: number | null;
  severity?: RuleSeverity;
  enabled?: boolean;
  precision?: number;
  visible?: boolean;
  sort_order?: number;
}

export interface DeviceMetricUpdateRequest {
  display_name?: string | null;
  unit?: string | null;
  min_threshold?: number | null;
  max_threshold?: number | null;
  severity?: RuleSeverity | null;
  enabled?: boolean | null;
  precision?: number | null;
  visible?: boolean | null;
  sort_order?: number | null;
}

export interface DeviceMetricDeleteResponse {
  ok: true;
  device_id: string;
  deleted_metric_key: string;
}
