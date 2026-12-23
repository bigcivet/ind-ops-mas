"""SSRF-safe external MCP JSON-RPC client for health probing, tool discovery, and proxy calls."""

from __future__ import annotations

import http.client
import json
import logging
import time
import urllib.error
from dataclasses import dataclass, field
from typing import Any, Final

from pydantic import ValidationError

from ind_ops_mas.contracts.api import McpDiscoveredToolItem, McpHealthStatus
from ind_ops_mas.security import (
    MAX_SAFE_HTTP_RESPONSE_BYTES,
    MAX_SAFE_HTTP_TIMEOUT_SECONDS,
    ResponseTooLargeError,
    SsrfValidationError,
    redact_secret,
    safe_http_request,
    validate_http_header_name,
)

logger = logging.getLogger(__name__)

MAX_DISCOVERED_TOOLS: Final[int] = 200
_MCP_PROTOCOL_VERSION: Final[str] = "2025-03-26"


@dataclass(frozen=True)
class ExternalMcpProbeResult:
    """Structured result of probing an external MCP server (never raises 500)."""

    ok: bool
    status: McpHealthStatus
    latency_ms: float
    discovered_tools: list[McpDiscoveredToolItem] = field(default_factory=list)
    message: str = ""


def _build_auth_headers(
    *,
    auth_header_name: str,
    auth_token: str | None,
    session_id: str | None = None,
) -> dict[str, str]:
    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    cleaned_token = (auth_token or "").strip()
    if cleaned_token:
        header_name = validate_http_header_name(auth_header_name or "Authorization")
        if header_name.lower() == "authorization" and " " not in cleaned_token:
            headers[header_name] = f"Bearer {cleaned_token}"
        else:
            headers[header_name] = cleaned_token
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    return headers


def _parse_jsonrpc_body(content_type: str, body_bytes: bytes) -> dict[str, Any]:
    """Parse a JSON-RPC 2.0 response from either ``application/json`` or ``text/event-stream``."""
    raw_text = body_bytes.decode("utf-8", errors="replace").strip()
    if not raw_text:
        raise ValueError("外部 MCP 服务返回了空响应体，不符合 JSON-RPC 2.0 规范。")

    if "text/event-stream" in content_type.lower() or raw_text.startswith(("event:", "data:")):
        last_json: dict[str, Any] | None = None
        data_lines: list[str] = []
        for line in raw_text.splitlines():
            stripped = line.strip()
            if stripped.startswith("data:"):
                data_lines.append(stripped[5:].strip())
            elif stripped == "" and data_lines:
                candidate = "\n".join(data_lines).strip()
                data_lines.clear()
                if candidate and candidate != "[DONE]":
                    try:
                        parsed = json.loads(candidate)
                        if isinstance(parsed, dict):
                            last_json = parsed
                    except json.JSONDecodeError:
                        continue
        if data_lines:
            candidate = "\n".join(data_lines).strip()
            if candidate and candidate != "[DONE]":
                try:
                    parsed = json.loads(candidate)
                    if isinstance(parsed, dict):
                        last_json = parsed
                except json.JSONDecodeError:
                    pass
        if last_json is not None:
            return last_json
        raise ValueError("SSE 响应中未解析到有效的 JSON-RPC 数据帧。")

    parsed = json.loads(raw_text)
    if not isinstance(parsed, dict):
        raise TypeError("外部 MCP 服务返回了非 JSON 对象响应。")
    return parsed


def _extract_discovered_tools(payload: dict[str, Any]) -> list[McpDiscoveredToolItem]:
    result_obj = payload.get("result") if isinstance(payload, dict) else None
    if not isinstance(result_obj, dict):
        return []
    raw_tools = result_obj.get("tools")
    if not isinstance(raw_tools, list):
        return []

    discovered: list[McpDiscoveredToolItem] = []
    seen_names: set[str] = set()
    for item in raw_tools[:MAX_DISCOVERED_TOOLS]:
        if not isinstance(item, dict):
            continue
        raw_name = item.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            continue
        tool_name = raw_name.strip()[:128]
        if tool_name in seen_names:
            continue
        seen_names.add(tool_name)
        desc = str(item.get("description") or "").strip()[:1000]
        raw_schema = item.get("inputSchema")
        if raw_schema is None:
            raw_schema = item.get("input_schema")
        schema = raw_schema if isinstance(raw_schema, dict) else {}
        discovered.append(
            McpDiscoveredToolItem(
                name=tool_name,
                description=desc,
                input_schema=schema,
            )
        )
    return discovered


def _format_http_error_message(status_code: int) -> str:
    if status_code == 401:
        return "HTTP 401：鉴权失败，请检查外部 MCP 服务的鉴权请求头与 Token。"
    if status_code == 403:
        return "HTTP 403：外部 MCP 服务拒绝访问（权限不足）。"
    if status_code == 404:
        return "HTTP 404：未找到 MCP JSON-RPC 端点，请检查 Endpoint URL。"
    if status_code == 405:
        return "HTTP 405：目标端点不支持 POST JSON-RPC 请求，请确认传输协议与路径。"
    if status_code == 429:
        return "HTTP 429：外部 MCP 服务触发限流，请稍后重试。"
    if 500 <= status_code < 600:
        return f"HTTP {status_code}：外部 MCP 服务端内部异常。"
    return f"HTTP {status_code}：外部 MCP 服务返回异常状态码。"


def parse_discovered_tools_json(raw_json: str | None) -> list[McpDiscoveredToolItem]:
    """Safely deserialize ``discovered_tools_json`` stored in SQLite."""
    if not raw_json or not raw_json.strip():
        return []
    try:
        parsed = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    items: list[McpDiscoveredToolItem] = []
    for entry in parsed[:MAX_DISCOVERED_TOOLS]:
        try:
            items.append(McpDiscoveredToolItem.model_validate(entry))
        except ValidationError as exc:
            logger.debug("Skipping invalid cached MCP tool descriptor: %s", exc)
            continue
    return items


def dump_discovered_tools_json(tools: list[McpDiscoveredToolItem]) -> str:
    """Serialize discovered MCP tools into compact JSON for database storage."""
    return json.dumps(
        [t.model_dump(mode="json") for t in tools[:MAX_DISCOVERED_TOOLS]],
        ensure_ascii=False,
    )


def probe_external_mcp_server(
    *,
    endpoint_url: str,
    transport: str = "streamable_http",
    auth_header_name: str = "Authorization",
    auth_token: str | None = None,
    timeout_seconds: float = MAX_SAFE_HTTP_TIMEOUT_SECONDS,
    max_response_bytes: int = MAX_SAFE_HTTP_RESPONSE_BYTES,
) -> ExternalMcpProbeResult:
    """Probe an external MCP server via ``initialize`` + ``tools/list`` with strict SSRF guards."""
    start = time.perf_counter()
    clamped_timeout = max(1.0, min(float(timeout_seconds), MAX_SAFE_HTTP_TIMEOUT_SECONDS))

    def _elapsed() -> float:
        return round(max(0.0, (time.perf_counter() - start) * 1000.0), 2)

    try:
        init_body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": "ind-ops-init-1",
                "method": "initialize",
                "params": {
                    "protocolVersion": _MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "ind-ops-mas", "version": "0.1.0"},
                },
            },
            ensure_ascii=False,
        ).encode("utf-8")

        init_headers = _build_auth_headers(
            auth_header_name=auth_header_name,
            auth_token=auth_token,
        )
        init_status, init_resp_headers, init_resp_bytes = safe_http_request(
            endpoint_url,
            method="POST",
            headers=init_headers,
            body=init_body,
            timeout_seconds=clamped_timeout,
            max_response_bytes=max_response_bytes,
        )
        if not (200 <= init_status < 300):
            return ExternalMcpProbeResult(
                ok=False,
                status="error",
                latency_ms=_elapsed(),
                message=_format_http_error_message(init_status),
            )

        init_payload = _parse_jsonrpc_body(
            init_resp_headers.get("content-type", ""),
            init_resp_bytes,
        )
        init_error = init_payload.get("error")
        if init_error is not None:
            raw_err = (
                str(init_error.get("message") or "initialize 握手被拒绝")
                if isinstance(init_error, dict)
                else str(init_error)
            )
            err_msg = redact_secret(raw_err, auth_token)
            return ExternalMcpProbeResult(
                ok=False,
                status="error",
                latency_ms=_elapsed(),
                message=f"MCP initialize 错误：{err_msg[:300]}",
            )
        if not isinstance(init_payload.get("result"), dict):
            return ExternalMcpProbeResult(
                ok=False,
                status="error",
                latency_ms=_elapsed(),
                message="MCP initialize 响应缺少有效的 result 对象，目标端点不符合 MCP JSON-RPC 2.0 规范。",
            )

        session_id = init_resp_headers.get("mcp-session-id")

        # Best-effort notifications/initialized (some Streamable HTTP servers expect it)
        if transport == "streamable_http":
            notif_body = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/initialized",
                    "params": {},
                },
                ensure_ascii=False,
            ).encode("utf-8")
            try:
                safe_http_request(
                    endpoint_url,
                    method="POST",
                    headers=_build_auth_headers(
                        auth_header_name=auth_header_name,
                        auth_token=auth_token,
                        session_id=session_id,
                    ),
                    body=notif_body,
                    timeout_seconds=min(3.0, clamped_timeout),
                    max_response_bytes=max_response_bytes,
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "Optional notifications/initialized failed: %s",
                    redact_secret(str(exc), auth_token),
                )

        tools_body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": "ind-ops-tools-1",
                "method": "tools/list",
                "params": {},
            },
            ensure_ascii=False,
        ).encode("utf-8")
        tools_status, tools_resp_headers, tools_resp_bytes = safe_http_request(
            endpoint_url,
            method="POST",
            headers=_build_auth_headers(
                auth_header_name=auth_header_name,
                auth_token=auth_token,
                session_id=session_id,
            ),
            body=tools_body,
            timeout_seconds=clamped_timeout,
            max_response_bytes=max_response_bytes,
        )
        if not (200 <= tools_status < 300):
            return ExternalMcpProbeResult(
                ok=False,
                status="error",
                latency_ms=_elapsed(),
                message=_format_http_error_message(tools_status),
            )

        tools_payload = _parse_jsonrpc_body(
            tools_resp_headers.get("content-type", ""),
            tools_resp_bytes,
        )
        tools_error = tools_payload.get("error")
        if tools_error is not None:
            raw_err = (
                str(tools_error.get("message") or "tools/list 调用失败")
                if isinstance(tools_error, dict)
                else str(tools_error)
            )
            err_msg = redact_secret(raw_err, auth_token)
            return ExternalMcpProbeResult(
                ok=False,
                status="error",
                latency_ms=_elapsed(),
                message=f"MCP tools/list 错误：{err_msg[:300]}",
            )
        if not isinstance(tools_payload.get("result"), dict):
            return ExternalMcpProbeResult(
                ok=False,
                status="error",
                latency_ms=_elapsed(),
                message="MCP tools/list 响应缺少有效的 result 对象，目标端点不符合 MCP JSON-RPC 2.0 规范。",
            )

        discovered = _extract_discovered_tools(tools_payload)
        return ExternalMcpProbeResult(
            ok=True,
            status="online",
            latency_ms=_elapsed(),
            discovered_tools=discovered,
            message=f"连通探活成功，已发现 {len(discovered)} 个外部 MCP 工具。",
        )
    except SsrfValidationError as exc:
        return ExternalMcpProbeResult(
            ok=False,
            status="error",
            latency_ms=_elapsed(),
            message=f"SSRF 安全防护拦截：{redact_secret(str(exc), auth_token)}",
        )
    except ResponseTooLargeError as exc:
        return ExternalMcpProbeResult(
            ok=False,
            status="error",
            latency_ms=_elapsed(),
            message=redact_secret(str(exc), auth_token),
        )
    except TimeoutError:
        return ExternalMcpProbeResult(
            ok=False,
            status="error",
            latency_ms=_elapsed(),
            message=f"连接超时：在 {clamped_timeout:.0f}s 内未收到外部 MCP 服务响应。",
        )
    except urllib.error.URLError as exc:
        return ExternalMcpProbeResult(
            ok=False,
            status="error",
            latency_ms=_elapsed(),
            message=f"网络连接失败：{redact_secret(str(exc.reason), auth_token)}",
        )
    except (http.client.HTTPException, OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        return ExternalMcpProbeResult(
            ok=False,
            status="error",
            latency_ms=_elapsed(),
            message=f"MCP 协议通信失败：{redact_secret(str(exc), auth_token)}",
        )


def invoke_external_mcp_tool(
    *,
    endpoint_url: str,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    auth_header_name: str = "Authorization",
    auth_token: str | None = None,
    timeout_seconds: float = MAX_SAFE_HTTP_TIMEOUT_SECONDS,
    max_response_bytes: int = MAX_SAFE_HTTP_RESPONSE_BYTES,
) -> dict[str, Any]:
    """Invoke a single ``tools/call`` JSON-RPC method on an external MCP server safely."""
    clamped_timeout = max(1.0, min(float(timeout_seconds), MAX_SAFE_HTTP_TIMEOUT_SECONDS))
    call_body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": "ind-ops-call-1",
            "method": "tools/call",
            "params": {
                "name": tool_name,
                "arguments": dict(arguments or {}),
            },
        },
        ensure_ascii=False,
    ).encode("utf-8")

    try:
        status_code, resp_headers, resp_bytes = safe_http_request(
            endpoint_url,
            method="POST",
            headers=_build_auth_headers(
                auth_header_name=auth_header_name,
                auth_token=auth_token,
            ),
            body=call_body,
            timeout_seconds=clamped_timeout,
            max_response_bytes=max_response_bytes,
        )
        if not (200 <= status_code < 300):
            raise RuntimeError(_format_http_error_message(status_code))

        payload = _parse_jsonrpc_body(resp_headers.get("content-type", ""), resp_bytes)
        rpc_error = payload.get("error")
        if rpc_error is not None:
            raw_err = (
                str(rpc_error.get("message") or "tools/call 执行失败")
                if isinstance(rpc_error, dict)
                else str(rpc_error)
            )
            err_msg = redact_secret(raw_err, auth_token)
            raise RuntimeError(f"外部 MCP 工具返回错误：{err_msg}")
        result = payload.get("result")
        if isinstance(result, dict):
            return result
        return {"result": result}
    except SsrfValidationError as exc:
        raise SsrfValidationError(redact_secret(str(exc), auth_token)) from None
    except ResponseTooLargeError as exc:
        raise ResponseTooLargeError(redact_secret(str(exc), auth_token)) from None
    except RuntimeError as exc:
        raise RuntimeError(redact_secret(str(exc), auth_token)) from None
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            redact_secret(str(exc) or exc.__class__.__name__, auth_token)
        ) from None


__all__ = [
    "MAX_DISCOVERED_TOOLS",
    "ExternalMcpProbeResult",
    "dump_discovered_tools_json",
    "invoke_external_mcp_tool",
    "parse_discovered_tools_json",
    "probe_external_mcp_server",
]
