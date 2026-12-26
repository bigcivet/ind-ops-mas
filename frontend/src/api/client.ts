import type {
  AgentRunDetailResponse,
  AgentRunListResponse,
  AlertListResponse,
  AlertSeverity,
  AlertStatus,
  AuditLogListResponse,
  AuditLogQueryParams,
  ApiErrorResponse,
  ApprovalDecisionRequest,
  ApprovalDecisionResponse,
  ApprovalItem,
  ApprovalListResponse,
  ApprovalStatus,
  AuthMeResponse,
  CollaborationRequest,
  CollaborationResponse,
  CustomMcpServerCreateRequest,
  CustomMcpServerDeleteResponse,
  CustomMcpServerUpdateRequest,
  DeviceConnectionResponse,
  DeviceCreatedResponse,
  DeviceCreateRequest,
  DeviceDeleteResponse,
  DeviceItem,
  DeviceListResponse,
  DeviceMetricCreateRequest,
  DeviceMetricDeleteResponse,
  DeviceMetricItem,
  DeviceMetricListResponse,
  DeviceMetricUpdateRequest,
  DeviceStatus,
  DeviceTelemetryResponse,
  DeviceTokenRotateResponse,
  DeviceTypeTemplateListResponse,
  DeviceUpdateRequest,
  HealthResponse,
  HttpPullNowResponse,
  HttpTelemetryIngestRequest,
  HttpTelemetryIngestResponse,
  IngestStatusResponse,
  KnowledgeDocDeleteResponse,
  KnowledgeDocDetail,
  KnowledgeDocListResponse,
  KnowledgeDocSummary,
  KnowledgeDocUpdateRequest,
  KnowledgeScopeType,
  KnowledgeSearchRequest,
  KnowledgeSearchResult,
  KnowledgeTextCreateRequest,
  KnowledgeUploadRequest,
  LlmConfigResponse,
  LlmConfigTestRequest,
  LlmConfigTestResponse,
  LlmConfigUpdateRequest,
  LoginRequest,
  LoginResponse,
  LogoutResponse,
  McpServerListResponse,
  McpServerStatusItem,
  McpServerTestResponse,
  McpServerToggleResponse,
  ProductionLineCreateRequest,
  ProductionLineDeleteResponse,
  ProductionLineItem,
  ProductionLineListResponse,
  PublicIngestEndpointsResponse,
  PublicIngestEndpointsUpdateRequest,
  UserCreateRequest,
  UserDeleteResponse,
  UserItem,
  UserListResponse,
  UserUpdateRequest,
  WorkorderCompleteRequest,
  WorkorderCompleteResponse,
  WorkorderListResponse,
  WorkorderPriority,
  WorkorderStartResponse,
  WorkorderStatus,
} from "../types/api";

export const AUTH_TOKEN_STORAGE_KEY = "ind_ops_auth_token";
let memoryAuthToken: string | null = null;
let storageWriteFailed = false;

export function getAuthToken(): string | null {
  if (storageWriteFailed) {
    return memoryAuthToken;
  }
  try {
    const raw = window.localStorage.getItem(AUTH_TOKEN_STORAGE_KEY);
    const cleaned = raw && raw.trim() ? raw.trim() : null;
    memoryAuthToken = cleaned;
    return cleaned;
  } catch {
    return memoryAuthToken;
  }
}

export function setAuthToken(token: string): void {
  const cleaned = token.trim();
  memoryAuthToken = cleaned || null;
  try {
    if (cleaned) {
      window.localStorage.setItem(AUTH_TOKEN_STORAGE_KEY, cleaned);
    } else {
      window.localStorage.removeItem(AUTH_TOKEN_STORAGE_KEY);
    }
    storageWriteFailed = false;
  } catch {
    storageWriteFailed = true;
    try {
      window.localStorage.removeItem(AUTH_TOKEN_STORAGE_KEY);
    } catch {
      // Ignore secondary cleanup failure; memoryAuthToken remains authoritative
    }
  }
}

export function clearAuthToken(): void {
  memoryAuthToken = null;
  try {
    window.localStorage.removeItem(AUTH_TOKEN_STORAGE_KEY);
    storageWriteFailed = false;
  } catch {
    storageWriteFailed = true;
  }
}

type UnauthorizedHandler = () => void;
let unauthorizedHandler: UnauthorizedHandler | null = null;

export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  unauthorizedHandler = handler;
}

export class ApiClientError extends Error {
  readonly status: number;
  readonly errorCode: string;
  readonly detail?: Record<string, unknown> | null;
  readonly traceId?: string | null;

  constructor(status: number, envelope: ApiErrorResponse) {
    super(envelope.message);
    this.name = "ApiClientError";
    this.status = status;
    this.errorCode = envelope.error_code;
    this.detail = envelope.detail;
    this.traceId = envelope.trace_id;
  }
}

export function isAbortError(err: unknown): boolean {
  return (
    (err instanceof DOMException && err.name === "AbortError") ||
    (err instanceof Error && err.name === "AbortError")
  );
}

interface RequestOptions extends RequestInit {
  skipAuth?: boolean;
  suppressUnauthorizedEvent?: boolean;
}

async function requestJson<T>(url: string, options?: RequestOptions): Promise<T> {
  const { skipAuth = false, suppressUnauthorizedEvent = false, headers: customHeaders, ...init } =
    options ?? {};

  const isFormData =
    typeof FormData !== "undefined" && init.body instanceof FormData;
  const mergedHeaders: Record<string, string> = isFormData
    ? {}
    : {
        "Content-Type": "application/json",
      };

  let sentToken: string | null = null;
  if (!skipAuth) {
    const token = getAuthToken();
    if (token) {
      sentToken = token;
      mergedHeaders.Authorization = `Bearer ${token}`;
    }
  }

  if (customHeaders) {
    const resolved = new Headers(customHeaders);
    resolved.forEach((value, key) => {
      if (isFormData && key.toLowerCase() === "content-type") {
        return;
      }
      mergedHeaders[key] = value;
    });
  }

  const response = await fetch(url, {
    ...init,
    credentials: init.credentials ?? "same-origin",
    headers: mergedHeaders,
  });

  const text = await response.text();
  let parsed: unknown = null;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = null;
    }
  }

  if (!response.ok) {
    if (response.status === 401 && !skipAuth && !suppressUnauthorizedEvent) {
      // Strictly compare against the token originally sent by this request so an in-flight
      // anonymous (sentToken === null) or previous-session 401 never wipes a freshly set token.
      const currentToken = getAuthToken();
      if (currentToken === sentToken) {
        clearAuthToken();
        unauthorizedHandler?.();
      }
    }

    if (
      parsed &&
      typeof parsed === "object" &&
      "error_code" in parsed &&
      "message" in parsed
    ) {
      throw new ApiClientError(response.status, parsed as ApiErrorResponse);
    }
    throw new ApiClientError(response.status, {
      ok: false,
      error_code: `HTTP_${response.status}`,
      message: text || `请求失败（HTTP ${response.status}）`,
    });
  }

  return parsed as T;
}

export const apiClient = {
  getAuditLogs(params: AuditLogQueryParams = {}, signal?: AbortSignal): Promise<AuditLogListResponse> {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== null && String(value).trim() !== "") {
        query.set(key, String(value));
      }
    }
    const suffix = query.toString();
    return requestJson<AuditLogListResponse>(`/api/audit-logs${suffix ? `?${suffix}` : ""}`, { signal });
  },

  // -------------------------------------------------------------------------
  // Auth & Session
  // -------------------------------------------------------------------------
  getAuthMe(options?: { signal?: AbortSignal }): Promise<AuthMeResponse> {
    return requestJson<AuthMeResponse>("/api/auth/me", {
      signal: options?.signal,
      suppressUnauthorizedEvent: true,
      cache: "no-store",
    });
  },

  login(payload: LoginRequest): Promise<LoginResponse> {
    return requestJson<LoginResponse>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify(payload),
      skipAuth: true,
      suppressUnauthorizedEvent: true,
      cache: "no-store",
    });
  },

  logout(tokenOverride?: string | null): Promise<LogoutResponse> {
    const token = tokenOverride !== undefined ? tokenOverride : getAuthToken();
    const headers: Record<string, string> = {};
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }
    return requestJson<LogoutResponse>("/api/auth/logout", {
      method: "POST",
      skipAuth: true,
      suppressUnauthorizedEvent: true,
      cache: "no-store",
      headers,
    });
  },

  // -------------------------------------------------------------------------
  // User Management (Admin)
  // -------------------------------------------------------------------------
  listUsers(options?: { signal?: AbortSignal }): Promise<UserListResponse> {
    return requestJson<UserListResponse>("/api/users", {
      signal: options?.signal,
    });
  },

  createUser(payload: UserCreateRequest): Promise<UserItem> {
    return requestJson<UserItem>("/api/users", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  updateUser(userId: string, payload: UserUpdateRequest): Promise<UserItem> {
    return requestJson<UserItem>(`/api/users/${encodeURIComponent(userId)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  },

  deleteUser(userId: string): Promise<UserDeleteResponse> {
    return requestJson<UserDeleteResponse>(`/api/users/${encodeURIComponent(userId)}`, {
      method: "DELETE",
    });
  },

  // -------------------------------------------------------------------------
  // Production Lines
  // -------------------------------------------------------------------------
  listLines(options?: { signal?: AbortSignal }): Promise<ProductionLineListResponse> {
    return requestJson<ProductionLineListResponse>("/api/lines", {
      signal: options?.signal,
    });
  },

  createLine(payload: ProductionLineCreateRequest): Promise<ProductionLineItem> {
    return requestJson<ProductionLineItem>("/api/lines", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  deleteLine(lineId: string): Promise<ProductionLineDeleteResponse> {
    return requestJson<ProductionLineDeleteResponse>(
      `/api/lines/${encodeURIComponent(lineId)}`,
      { method: "DELETE" },
    );
  },

  // -------------------------------------------------------------------------
  // Monitoring, Devices & Unified Protocol Ingestion
  // -------------------------------------------------------------------------
  getHealth(options?: { signal?: AbortSignal }): Promise<HealthResponse> {
    return requestJson<HealthResponse>("/api/health", {
      signal: options?.signal,
      suppressUnauthorizedEvent: true,
    });
  },

  listDevices(params?: {
    line_id?: string;
    status?: DeviceStatus;
    signal?: AbortSignal;
  }): Promise<DeviceListResponse> {
    const qs = new URLSearchParams();
    if (params?.line_id) qs.set("line_id", params.line_id);
    if (params?.status) qs.set("status", params.status);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return requestJson<DeviceListResponse>(`/api/devices${suffix}`, {
      signal: params?.signal,
    });
  },

  createDevice(payload: DeviceCreateRequest): Promise<DeviceCreatedResponse> {
    return requestJson<DeviceCreatedResponse>("/api/devices", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  updateDevice(deviceId: string, payload: DeviceUpdateRequest): Promise<DeviceItem> {
    return requestJson<DeviceItem>(`/api/devices/${encodeURIComponent(deviceId)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  },

  deleteDevice(deviceId: string): Promise<DeviceDeleteResponse> {
    return requestJson<DeviceDeleteResponse>(
      `/api/devices/${encodeURIComponent(deviceId)}`,
      { method: "DELETE" },
    );
  },

  rotateDeviceToken(
    deviceId: string,
    options?: { signal?: AbortSignal },
  ): Promise<DeviceTokenRotateResponse> {
    return requestJson<DeviceTokenRotateResponse>(
      `/api/devices/${encodeURIComponent(deviceId)}/rotate-token`,
      { method: "POST", signal: options?.signal },
    );
  },

  getDeviceConnection(
    deviceId: string,
    options?: { signal?: AbortSignal },
  ): Promise<DeviceConnectionResponse> {
    return requestJson<DeviceConnectionResponse>(
      `/api/devices/${encodeURIComponent(deviceId)}/connection`,
      { signal: options?.signal },
    );
  },

  ingestHttpTelemetry(
    deviceId: string,
    deviceToken: string,
    payload: HttpTelemetryIngestRequest,
  ): Promise<HttpTelemetryIngestResponse> {
    return requestJson<HttpTelemetryIngestResponse>(
      `/api/ingest/http/${encodeURIComponent(deviceId)}`,
      {
        method: "POST",
        skipAuth: true,
        suppressUnauthorizedEvent: true,
        headers: {
          "X-Device-Token": deviceToken,
        },
        body: JSON.stringify(payload),
      },
    );
  },

  getIngestStatus(options?: { signal?: AbortSignal }): Promise<IngestStatusResponse> {
    return requestJson<IngestStatusResponse>("/api/ingest/status", {
      signal: options?.signal,
    });
  },

  getPublicIngestEndpoints(options?: {
    signal?: AbortSignal;
  }): Promise<PublicIngestEndpointsResponse> {
    return requestJson<PublicIngestEndpointsResponse>("/api/ingest/public-endpoints", {
      signal: options?.signal,
      cache: "no-store",
    });
  },

  updatePublicIngestEndpoints(
    payload: PublicIngestEndpointsUpdateRequest,
    options?: { signal?: AbortSignal },
  ): Promise<PublicIngestEndpointsResponse> {
    return requestJson<PublicIngestEndpointsResponse>("/api/ingest/public-endpoints", {
      method: "PUT",
      body: JSON.stringify(payload),
      signal: options?.signal,
      cache: "no-store",
    });
  },

  pullDeviceNow(
    deviceId: string,
    options?: { signal?: AbortSignal },
  ): Promise<HttpPullNowResponse> {
    return requestJson<HttpPullNowResponse>(
      `/api/devices/${encodeURIComponent(deviceId)}/pull-now`,
      {
        method: "POST",
        signal: options?.signal,
        cache: "no-store",
      },
    );
  },

  getDeviceTelemetry(
    deviceId: string,
    params?: { limit?: number; only_anomalies?: boolean; signal?: AbortSignal },
  ): Promise<DeviceTelemetryResponse> {
    const qs = new URLSearchParams();
    if (params?.limit) qs.set("limit", String(params.limit));
    if (params?.only_anomalies) qs.set("only_anomalies", "true");
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return requestJson<DeviceTelemetryResponse>(
      `/api/devices/${encodeURIComponent(deviceId)}/telemetry${suffix}`,
      { signal: params?.signal },
    );
  },

  // -------------------------------------------------------------------------
  // IIoT Custom Device Thing-Model Metrics & Templates (Dual-Track)
  // -------------------------------------------------------------------------
  getMetricTemplates(
    deviceType?: string,
    options?: { signal?: AbortSignal },
  ): Promise<DeviceTypeTemplateListResponse> {
    const qs = new URLSearchParams();
    if (deviceType && deviceType.trim()) {
      qs.set("device_type", deviceType.trim());
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return requestJson<DeviceTypeTemplateListResponse>(
      `/api/ingest/metric-templates${suffix}`,
      { signal: options?.signal },
    );
  },

  getDeviceMetrics(
    deviceId: string,
    options?: { signal?: AbortSignal },
  ): Promise<DeviceMetricListResponse> {
    return requestJson<DeviceMetricListResponse>(
      `/api/devices/${encodeURIComponent(deviceId)}/metrics`,
      { signal: options?.signal },
    );
  },

  createDeviceMetric(
    deviceId: string,
    payload: DeviceMetricCreateRequest,
    options?: { signal?: AbortSignal },
  ): Promise<DeviceMetricItem> {
    return requestJson<DeviceMetricItem>(
      `/api/devices/${encodeURIComponent(deviceId)}/metrics`,
      {
        method: "POST",
        body: JSON.stringify(payload),
        signal: options?.signal,
      },
    );
  },

  updateDeviceMetric(
    deviceId: string,
    metricKey: string,
    payload: DeviceMetricUpdateRequest,
    options?: { signal?: AbortSignal },
  ): Promise<DeviceMetricItem> {
    return requestJson<DeviceMetricItem>(
      `/api/devices/${encodeURIComponent(deviceId)}/metrics/${encodeURIComponent(metricKey)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
        signal: options?.signal,
      },
    );
  },

  deleteDeviceMetric(
    deviceId: string,
    metricKey: string,
    options?: { signal?: AbortSignal },
  ): Promise<DeviceMetricDeleteResponse> {
    return requestJson<DeviceMetricDeleteResponse>(
      `/api/devices/${encodeURIComponent(deviceId)}/metrics/${encodeURIComponent(metricKey)}`,
      {
        method: "DELETE",
        signal: options?.signal,
      },
    );
  },

  listAlerts(params?: {
    device_id?: string;
    line_id?: string;
    severity?: AlertSeverity;
    status?: AlertStatus;
    signal?: AbortSignal;
  }): Promise<AlertListResponse> {
    const qs = new URLSearchParams();
    if (params?.device_id) qs.set("device_id", params.device_id);
    if (params?.line_id) qs.set("line_id", params.line_id);
    if (params?.severity) qs.set("severity", params.severity);
    if (params?.status) qs.set("status", params.status);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return requestJson<AlertListResponse>(`/api/alerts${suffix}`, {
      signal: params?.signal,
    });
  },

  // -------------------------------------------------------------------------
  // Multi-Agent Collaboration
  // -------------------------------------------------------------------------
  collaborate(payload: CollaborationRequest): Promise<CollaborationResponse> {
    return requestJson<CollaborationResponse>("/api/agents/collaborate", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  listAgentRuns(
    limit = 20,
    options?: { signal?: AbortSignal },
  ): Promise<AgentRunListResponse> {
    return requestJson<AgentRunListResponse>(`/api/agents/runs?limit=${limit}`, {
      signal: options?.signal,
    });
  },

  getAgentRun(
    runId: string,
    options?: { signal?: AbortSignal },
  ): Promise<AgentRunDetailResponse> {
    return requestJson<AgentRunDetailResponse>(
      `/api/agents/runs/${encodeURIComponent(runId)}`,
      { signal: options?.signal },
    );
  },

  // -------------------------------------------------------------------------
  // Human-in-the-Loop Approvals
  // -------------------------------------------------------------------------
  listApprovals(
    status?: ApprovalStatus,
    options?: { signal?: AbortSignal },
    archived = false,
  ): Promise<ApprovalListResponse> {
    const params = new URLSearchParams();
    if (status) params.set("status", status);
    if (archived) params.set("archived", "true");
    const suffix = params.size ? `?${params.toString()}` : "";
    return requestJson<ApprovalListResponse>(`/api/approvals${suffix}`, {
      signal: options?.signal,
    });
  },

  decideApproval(
    approvalId: string,
    payload: ApprovalDecisionRequest,
  ): Promise<ApprovalDecisionResponse> {
    return requestJson<ApprovalDecisionResponse>(
      `/api/approvals/${encodeURIComponent(approvalId)}/decision`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  },

  archiveApproval(
    approvalId: string,
    options?: { signal?: AbortSignal },
  ): Promise<ApprovalItem> {
    return requestJson<ApprovalItem>(
      `/api/approvals/${encodeURIComponent(approvalId)}/archive`,
      { method: "POST", signal: options?.signal },
    );
  },

  restoreApproval(
    approvalId: string,
    options?: { signal?: AbortSignal },
  ): Promise<ApprovalItem> {
    return requestJson<ApprovalItem>(
      `/api/approvals/${encodeURIComponent(approvalId)}/restore`,
      { method: "POST", signal: options?.signal },
    );
  },

  deleteApproval(
    approvalId: string,
    options?: { signal?: AbortSignal },
  ): Promise<{ approval_id: string; status: string }> {
    return requestJson(`/api/approvals/${encodeURIComponent(approvalId)}`, {
      method: "DELETE",
      signal: options?.signal,
    });
  },

  // -------------------------------------------------------------------------
  // Maintenance Workorder Execution Closure (PR #19 / #20)
  // -------------------------------------------------------------------------
  listWorkorders(params?: {
    status?: WorkorderStatus;
    device_id?: string;
    priority?: WorkorderPriority;
    limit?: number;
    signal?: AbortSignal;
  }): Promise<WorkorderListResponse> {
    const qs = new URLSearchParams();
    if (params?.status) qs.set("status", params.status);
    if (params?.device_id) qs.set("device_id", params.device_id);
    if (params?.priority) qs.set("priority", params.priority);
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return requestJson<WorkorderListResponse>(`/api/workorders${suffix}`, {
      signal: params?.signal,
    });
  },

  startWorkorder(
    workorderId: string,
    options?: { signal?: AbortSignal },
  ): Promise<WorkorderStartResponse> {
    return requestJson<WorkorderStartResponse>(
      `/api/workorders/${encodeURIComponent(workorderId)}/start`,
      {
        method: "POST",
        body: JSON.stringify({}),
        signal: options?.signal,
      },
    );
  },

  completeWorkorder(
    workorderId: string,
    payload: WorkorderCompleteRequest,
    options?: { signal?: AbortSignal },
  ): Promise<WorkorderCompleteResponse> {
    return requestJson<WorkorderCompleteResponse>(
      `/api/workorders/${encodeURIComponent(workorderId)}/complete`,
      {
        method: "POST",
        body: JSON.stringify(payload),
        signal: options?.signal,
      },
    );
  },

  // -------------------------------------------------------------------------
  // MCP Control Plane (Built-in + Custom External MCP)
  // -------------------------------------------------------------------------
  listMcpServers(options?: {
    signal?: AbortSignal;
  }): Promise<McpServerListResponse> {
    return requestJson<McpServerListResponse>("/api/mcp/servers", {
      signal: options?.signal,
    });
  },

  toggleMcpServer(
    serverName: string,
    enabled: boolean,
    options?: { signal?: AbortSignal },
  ): Promise<McpServerToggleResponse> {
    return requestJson<McpServerToggleResponse>(
      `/api/mcp/servers/${encodeURIComponent(serverName)}/toggle`,
      {
        method: "POST",
        body: JSON.stringify({ enabled }),
        signal: options?.signal,
      },
    );
  },

  createCustomMcpServer(
    payload: CustomMcpServerCreateRequest,
    options?: { signal?: AbortSignal },
  ): Promise<McpServerStatusItem> {
    return requestJson<McpServerStatusItem>("/api/mcp/servers", {
      method: "POST",
      body: JSON.stringify(payload),
      signal: options?.signal,
    });
  },

  updateCustomMcpServer(
    serverName: string,
    payload: CustomMcpServerUpdateRequest,
    options?: { signal?: AbortSignal },
  ): Promise<McpServerStatusItem> {
    return requestJson<McpServerStatusItem>(
      `/api/mcp/servers/${encodeURIComponent(serverName)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
        signal: options?.signal,
      },
    );
  },

  deleteCustomMcpServer(
    serverName: string,
    options?: { signal?: AbortSignal },
  ): Promise<CustomMcpServerDeleteResponse> {
    return requestJson<CustomMcpServerDeleteResponse>(
      `/api/mcp/servers/${encodeURIComponent(serverName)}`,
      {
        method: "DELETE",
        signal: options?.signal,
      },
    );
  },

  testMcpServer(
    serverName: string,
    options?: { signal?: AbortSignal },
  ): Promise<McpServerTestResponse> {
    return requestJson<McpServerTestResponse>(
      `/api/mcp/servers/${encodeURIComponent(serverName)}/test`,
      {
        method: "POST",
        signal: options?.signal,
      },
    );
  },

  // -------------------------------------------------------------------------
  // Runtime LLM Configuration (0-Second Hot Reload, Admin Only)
  // -------------------------------------------------------------------------
  getLlmConfig(options?: { signal?: AbortSignal }): Promise<LlmConfigResponse> {
    return requestJson<LlmConfigResponse>("/api/llm/config", {
      signal: options?.signal,
    });
  },

  updateLlmConfig(
    payload: LlmConfigUpdateRequest,
    options?: { signal?: AbortSignal },
  ): Promise<LlmConfigResponse> {
    return requestJson<LlmConfigResponse>("/api/llm/config", {
      method: "PUT",
      body: JSON.stringify(payload),
      signal: options?.signal,
    });
  },

  resetLlmConfig(options?: { signal?: AbortSignal }): Promise<LlmConfigResponse> {
    return requestJson<LlmConfigResponse>("/api/llm/config/reset", {
      method: "POST",
      signal: options?.signal,
    });
  },

  testLlmConfig(
    payload?: LlmConfigTestRequest,
    options?: { signal?: AbortSignal },
  ): Promise<LlmConfigTestResponse> {
    return requestJson<LlmConfigTestResponse>("/api/llm/config/test", {
      method: "POST",
      body: payload ? JSON.stringify(payload) : undefined,
      signal: options?.signal,
    });
  },

  // -------------------------------------------------------------------------
  // Dynamic SOP Knowledge Base (7 Endpoints)
  // -------------------------------------------------------------------------
  listKnowledgeDocs(params?: {
    scope_type?: KnowledgeScopeType;
    device_id?: string;
    line_id?: string;
    device_type?: string;
    q?: string;
    include_builtin?: boolean;
    signal?: AbortSignal;
  }): Promise<KnowledgeDocListResponse> {
    const qs = new URLSearchParams();
    if (params?.scope_type) qs.set("scope_type", params.scope_type);
    if (params?.device_id) qs.set("device_id", params.device_id);
    if (params?.line_id) qs.set("line_id", params.line_id);
    if (params?.device_type) qs.set("device_type", params.device_type);
    if (params?.q && params.q.trim()) qs.set("q", params.q.trim());
    if (params?.include_builtin !== undefined) {
      qs.set("include_builtin", params.include_builtin ? "true" : "false");
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return requestJson<KnowledgeDocListResponse>(`/api/knowledge/docs${suffix}`, {
      signal: params?.signal,
    });
  },

  getKnowledgeDoc(
    docId: string,
    options?: { signal?: AbortSignal },
  ): Promise<KnowledgeDocDetail> {
    return requestJson<KnowledgeDocDetail>(
      `/api/knowledge/docs/${encodeURIComponent(docId)}`,
      { signal: options?.signal },
    );
  },

  uploadKnowledgeDoc(
    payload: KnowledgeUploadRequest,
    options?: { signal?: AbortSignal },
  ): Promise<KnowledgeDocSummary> {
    const formData = new FormData();
    formData.append("file", payload.file);
    formData.append("scope_type", payload.scope_type);
    if (payload.title && payload.title.trim()) {
      formData.append("title", payload.title.trim());
    }
    if (payload.device_id && payload.device_id.trim()) {
      formData.append("device_id", payload.device_id.trim());
    }
    if (payload.device_type && payload.device_type.trim()) {
      formData.append("device_type", payload.device_type.trim());
    }
    if (payload.line_id && payload.line_id.trim()) {
      formData.append("line_id", payload.line_id.trim());
    }
    if (payload.description !== undefined) {
      formData.append("description", payload.description.trim());
    }
    return requestJson<KnowledgeDocSummary>("/api/knowledge/docs/upload", {
      method: "POST",
      body: formData,
      signal: options?.signal,
    });
  },

  createKnowledgeDocText(
    payload: KnowledgeTextCreateRequest,
    options?: { signal?: AbortSignal },
  ): Promise<KnowledgeDocSummary> {
    return requestJson<KnowledgeDocSummary>("/api/knowledge/docs/text", {
      method: "POST",
      body: JSON.stringify(payload),
      signal: options?.signal,
    });
  },

  updateKnowledgeDoc(
    docId: string,
    payload: KnowledgeDocUpdateRequest,
    options?: { signal?: AbortSignal },
  ): Promise<KnowledgeDocSummary> {
    return requestJson<KnowledgeDocSummary>(
      `/api/knowledge/docs/${encodeURIComponent(docId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(payload),
        signal: options?.signal,
      },
    );
  },

  deleteKnowledgeDoc(
    docId: string,
    options?: { signal?: AbortSignal },
  ): Promise<KnowledgeDocDeleteResponse> {
    return requestJson<KnowledgeDocDeleteResponse>(
      `/api/knowledge/docs/${encodeURIComponent(docId)}`,
      {
        method: "DELETE",
        signal: options?.signal,
      },
    );
  },

  searchKnowledgeDocs(
    payload: KnowledgeSearchRequest,
    options?: { signal?: AbortSignal },
  ): Promise<KnowledgeSearchResult> {
    return requestJson<KnowledgeSearchResult>("/api/knowledge/search", {
      method: "POST",
      body: JSON.stringify(payload),
      signal: options?.signal,
    });
  },
};
