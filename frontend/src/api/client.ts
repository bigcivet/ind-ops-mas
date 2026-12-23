import type {
  AgentRunDetailResponse,
  AgentRunListResponse,
  AlertListResponse,
  AlertSeverity,
  AlertStatus,
  ApiErrorResponse,
  ApprovalDecisionRequest,
  ApprovalDecisionResponse,
  ApprovalListResponse,
  ApprovalStatus,
  CollaborationRequest,
  CollaborationResponse,
  DeviceListResponse,
  DeviceStatus,
  DeviceTelemetryResponse,
  HealthResponse,
  McpServerListResponse,
  McpServerName,
  McpServerToggleResponse,
} from "../types/api";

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

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, {
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
    ...init,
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
  getHealth(options?: { signal?: AbortSignal }): Promise<HealthResponse> {
    return requestJson<HealthResponse>("/api/health", { signal: options?.signal });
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

  listApprovals(
    status?: ApprovalStatus,
    options?: { signal?: AbortSignal },
  ): Promise<ApprovalListResponse> {
    const suffix = status ? `?status=${encodeURIComponent(status)}` : "";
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

  listMcpServers(options?: {
    signal?: AbortSignal;
  }): Promise<McpServerListResponse> {
    return requestJson<McpServerListResponse>("/api/mcp/servers", {
      signal: options?.signal,
    });
  },

  toggleMcpServer(
    serverName: McpServerName,
    enabled: boolean,
  ): Promise<McpServerToggleResponse> {
    return requestJson<McpServerToggleResponse>(
      `/api/mcp/servers/${encodeURIComponent(serverName)}/toggle`,
      {
        method: "POST",
        body: JSON.stringify({ enabled }),
      },
    );
  },
};
