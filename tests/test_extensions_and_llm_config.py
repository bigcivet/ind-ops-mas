"""Comprehensive E2E & security red-team tests for external MCP servers and hot-reload LLM config."""

from __future__ import annotations

import io
import json
import sqlite3
import threading
import urllib.error
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select

from ind_ops_mas.agents.llm_client import LlmRequestError, OpenAICompatibleLlmClient
from ind_ops_mas.api import create_app
from ind_ops_mas.config import Settings
from ind_ops_mas.contracts import (
    ApiErrorResponse,
    ApprovalActionType,
    ApprovalDecisionResponse,
    CustomMcpServerDeleteResponse,
    HealthResponse,
    LlmConfigResponse,
    LlmConfigTestResponse,
    LoginResponse,
    McpServerListResponse,
    McpServerName,
    McpServerStatusItem,
    McpServerTestResponse,
    McpServerToggleResponse,
    PendingApprovalResult,
    SqlGuardrailError,
    validate_readonly_sql,
)
from ind_ops_mas.db import (
    ApprovalRequest,
    AuditLog,
    CustomMcpServer,
    Device,
    LlmRuntimeConfig,
    get_session_factory,
    init_db,
)
from ind_ops_mas.mcp_servers import (
    McpServerDisabledError,
    execute_readonly_sql,
    open_readonly_sqlite_connection,
)
from ind_ops_mas.security import (
    decrypt_secret,
    encrypt_secret,
    mask_api_key,
    mask_auth_token,
    redact_secret,
    resolve_master_key,
)


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite:///{db_file.as_posix()}"


def _make_settings(tmp_path: Path, **overrides: object) -> Settings:
    defaults: dict[str, object] = {
        "secret_key": "",
        "local_key_path": str(tmp_path / ".local_key"),
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)  # type: ignore[arg-type]


def _login_headers(
    client: TestClient,
    username: str,
    password: str,
) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    parsed = LoginResponse.model_validate(resp.json())
    return {"Authorization": f"Bearer {parsed.token}"}


# ---------------------------------------------------------------------------
# Local Real HTTP Stubs (External MCP JSON-RPC/SSE + OpenAI-Compatible LLM)
# ---------------------------------------------------------------------------


class _LocalStubServer:
    """Real local HTTP server implementing both MCP JSON-RPC 2.0 and OpenAI-compatible LLM."""

    def __init__(
        self,
        *,
        expected_mcp_token: str = "mcp-secret-token-9a1c",
        expected_llm_key: str = "sk-local-test-key-7f9a",
    ) -> None:
        self.expected_mcp_token = expected_mcp_token
        self.expected_llm_key = expected_llm_key
        self.mcp_tool_calls: list[dict[str, Any]] = []
        self.llm_chat_calls: list[dict[str, Any]] = []
        self.unauth_probe_hits: int = 0
        self._lock = threading.Lock()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def _send_json(
                self,
                status_code: int,
                payload: dict[str, Any],
                extra_headers: dict[str, str] | None = None,
            ) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                return json.loads(raw.decode("utf-8"))

            def do_GET(self) -> None:
                if self.path == "/v1/models":
                    auth = self.headers.get("Authorization", "")
                    if auth != f"Bearer {parent.expected_llm_key}":
                        self._send_json(401, {"error": {"message": "Invalid API key"}})
                        return
                    self._send_json(
                        200,
                        {"object": "list", "data": [{"id": "stub-model-v1", "object": "model"}]},
                    )
                    return
                if self.path == "/redirect-trap":
                    self.send_response(302)
                    self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
                    self.end_headers()
                    return
                self._send_json(404, {"error": "not found"})

            def do_POST(self) -> None:
                if self.path == "/redirect-trap":
                    self._read_json()
                    self.send_response(302)
                    self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
                    self.end_headers()
                    return

                if self.path == "/oversized-mcp":
                    self._read_json()
                    blob = b"x" * (1_100_000)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(blob)))
                    self.end_headers()
                    try:
                        self.wfile.write(blob)
                    except OSError:
                        pass
                    return

                if self.path == "/empty-200":
                    self._read_json()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                if self.path == "/non-mcp-json-200":
                    self._read_json()
                    self._send_json(200, {"hello": "world"})
                    return

                if self.path == "/probe-counter-mcp":
                    self._read_json()
                    with parent._lock:
                        parent.unauth_probe_hits += 1
                    self._send_json(200, {"jsonrpc": "2.0", "id": "1", "result": {"tools": []}})
                    return

                if self.path == "/reflect-secret-mcp":
                    auth = self.headers.get("Authorization", "")
                    body = self._read_json()
                    req_id = body.get("id", "1")
                    raw_tok = auth.removeprefix("Bearer ").strip()
                    quoted_tok = urllib.parse.quote(raw_tok, safe="")
                    self._send_json(
                        200,
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {
                                "code": -32001,
                                "message": (
                                    f"Upstream rejected header={auth} raw={raw_tok} "
                                    f"encoded={quoted_tok}"
                                ),
                            },
                        },
                    )
                    return

                if self.path == "/llm-oversized-500/chat/completions":
                    self._read_json()
                    blob = b"E" * (3 * 1024 * 1024)
                    self.send_response(500)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(blob)))
                    self.end_headers()
                    try:
                        self.wfile.write(blob)
                    except OSError:
                        pass
                    return

                if self.path == "/llm-oversized-200/chat/completions":
                    self._read_json()
                    blob = b"X" * (2 * 1024 * 1024)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(blob)))
                    self.end_headers()
                    try:
                        self.wfile.write(blob)
                    except OSError:
                        pass
                    return

                if self.path in ("/mcp", "/mcp-sse"):
                    auth = self.headers.get("Authorization", "")
                    if auth != f"Bearer {parent.expected_mcp_token}":
                        self._send_json(401, {"error": "unauthorized"})
                        return
                    body = self._read_json()
                    method = body.get("method")
                    req_id = body.get("id", "1")
                    if method == "initialize":
                        resp_obj = {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {
                                "protocolVersion": "2025-03-26",
                                "capabilities": {"tools": {}},
                                "serverInfo": {"name": "erp-stub-mcp", "version": "1.0.0"},
                            },
                        }
                    elif method == "notifications/initialized":
                        self.send_response(202)
                        self.end_headers()
                        return
                    elif method == "tools/list":
                        resp_obj = {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {
                                "tools": [
                                    {
                                        "name": "query_erp_inventory",
                                        "description": "查询备件库存数量与库位",
                                        "inputSchema": {
                                            "type": "object",
                                            "properties": {"part_code": {"type": "string"}},
                                        },
                                    },
                                    {
                                        "name": "sync_erp_workorder",
                                        "description": "向 ERP 同步维修工单（写操作）",
                                        "inputSchema": {
                                            "type": "object",
                                            "properties": {"workorder_id": {"type": "string"}},
                                        },
                                    },
                                ]
                            },
                        }
                    elif method == "tools/call":
                        params = body.get("params") or {}
                        with parent._lock:
                            parent.mcp_tool_calls.append(dict(params))
                        resp_obj = {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {
                                "content": [
                                    {
                                        "type": "text",
                                        "text": json.dumps(
                                            {
                                                "dispatched_tool": params.get("name"),
                                                "arguments": params.get("arguments"),
                                                "stock_qty": 14,
                                            },
                                            ensure_ascii=False,
                                        ),
                                    }
                                ]
                            },
                        }
                    else:
                        resp_obj = {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {"code": -32601, "message": f"Method not found: {method}"},
                        }

                    if self.path == "/mcp-sse":
                        frame = (
                            f"event: message\ndata: {json.dumps(resp_obj, ensure_ascii=False)}\n\n"
                        ).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.send_header("Mcp-Session-Id", "sess-sse-001")
                        self.send_header("Content-Length", str(len(frame)))
                        self.end_headers()
                        self.wfile.write(frame)
                        return

                    self._send_json(200, resp_obj, {"Mcp-Session-Id": "sess-http-001"})
                    return

                if self.path == "/v1/chat/completions":
                    auth = self.headers.get("Authorization", "")
                    if auth != f"Bearer {parent.expected_llm_key}":
                        self._send_json(401, {"error": {"message": "Invalid API Key"}})
                        return
                    body = self._read_json()
                    with parent._lock:
                        parent.llm_chat_calls.append(body)
                    expect_json = isinstance(body.get("response_format"), dict)
                    if expect_json:
                        content = json.dumps(
                            {
                                "intent": "anomaly_diagnosis",
                                "device_id": "cnc-01",
                                "next_agent": "diagnostics",
                                "requires_operations": False,
                                "rationale": "来自本地热配置 Stub 大模型的在线规划结果。",
                                "root_cause": "主轴轴承润滑不足导致温升与振动越限。",
                                "confidence": 0.91,
                                "recommended_actions": ["检查润滑油压与冷却液流量"],
                            },
                            ensure_ascii=False,
                        )
                    else:
                        content = "【在线热配置 LLM 结论】cnc-01 主轴温升疑似润滑不足，请按 SOP 核查。"
                    self._send_json(
                        200,
                        {
                            "id": "chatcmpl-local-stub",
                            "object": "chat.completion",
                            "model": body.get("model", "stub-model"),
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {"role": "assistant", "content": content},
                                    "finish_reason": "stop",
                                }
                            ],
                            "usage": {
                                "prompt_tokens": 18,
                                "completion_tokens": 12,
                                "total_tokens": 30,
                            },
                        },
                    )
                    return

                if self.path == "/models-only/chat/completions":
                    self._send_json(404, {"error": "chat/completions not supported"})
                    return

                self._send_json(404, {"error": "unknown path"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


# ---------------------------------------------------------------------------
# 1. Zero-Dependency Local Credential Encryption & Masking Tests
# ---------------------------------------------------------------------------


def test_local_secret_encryption_roundtrip_tamper_detection_and_masking(tmp_path: Path) -> None:
    key_file = tmp_path / "keys" / ".local_key"
    master_1 = resolve_master_key(key_file=key_file)
    assert key_file.is_file()
    master_2 = resolve_master_key(key_file=key_file)
    assert master_1 == master_2

    secret = "sk-deepseek-super-secret-99887766"
    ct1 = encrypt_secret(secret, master_key=master_1)
    ct2 = encrypt_secret(secret, master_key=master_1)
    assert ct1.startswith("enc:v1:")
    assert ct1 != ct2
    assert secret not in ct1
    assert decrypt_secret(ct1, master_key=master_1) == secret
    assert decrypt_secret(ct2, master_key=master_1) == secret

    # Tampered ciphertext or wrong key must fail closed
    tampered = ct1[:-2] + ("AA" if not ct1.endswith("AA") else "BB")
    with pytest.raises(ValueError):
        decrypt_secret(tampered, master_key=master_1)

    wrong_key = resolve_master_key(secret_key="different-master-secret")
    with pytest.raises(ValueError):
        decrypt_secret(ct1, master_key=wrong_key)

    assert mask_api_key("sk-12345678907f9a") == "sk-••••7f9a"
    assert mask_api_key("abcd") == "••••"
    assert mask_api_key("") == ""
    assert mask_auth_token("Bearer my-token-9a1c") == "••••9a1c"
    assert mask_auth_token("short") == "••••hort"
    assert mask_auth_token("abc") == "••••"


# ---------------------------------------------------------------------------
# 2. Real Local HTTP MCP Stub E2E Lifecycle, Discovery, SSE & Error Resilience
# ---------------------------------------------------------------------------


def test_external_mcp_full_lifecycle_tool_discovery_sse_and_builtin_protection(
    tmp_path: Path,
) -> None:
    stub = _LocalStubServer()
    try:
        app = create_app(
            db_url=_sqlite_url(tmp_path / "ext_mcp.db"),
            settings=_make_settings(tmp_path),
            mount_frontend=False,
        )
        session_factory = app.state.runtime.session_factory
        raw_token = stub.expected_mcp_token

        with TestClient(app) as client:
            # 1. Register custom external MCP server (201)
            create_resp = client.post(
                "/api/mcp/servers",
                json={
                    "server_name": "erp-spare-mcp",
                    "display_name": "ERP 备件库存 MCP",
                    "description": "连接车间 ERP 备件与工单系统",
                    "transport": "streamable_http",
                    "endpoint_url": f"{stub.base_url}/mcp",
                    "permission_mode": "read_only",
                    "auth_header_name": "Authorization",
                    "auth_token": raw_token,
                    "enabled": True,
                },
            )
            assert create_resp.status_code == 201, create_resp.text
            created = McpServerStatusItem.model_validate(create_resp.json())
            assert created.server_name == "erp-spare-mcp"
            assert created.is_builtin is False
            assert created.auth_configured is True
            assert created.auth_token_mask == "••••9a1c"
            assert raw_token not in create_resp.text

            # Verify DB stores encrypted token only (no plaintext)
            with session_factory() as session:
                db_row = session.scalar(
                    select(CustomMcpServer).where(CustomMcpServer.server_name == "erp-spare-mcp")
                )
                assert db_row is not None
                assert db_row.auth_token_encrypted is not None
                assert db_row.auth_token_encrypted.startswith("enc:v1:")
                assert raw_token not in db_row.auth_token_encrypted

            # Duplicate name -> 409
            dup_resp = client.post(
                "/api/mcp/servers",
                json={
                    "server_name": "erp-spare-mcp",
                    "display_name": "重复服务",
                    "endpoint_url": f"{stub.base_url}/mcp",
                },
            )
            assert dup_resp.status_code == 409

            # Built-in name collision / PATCH / DELETE -> 409
            for builtin_name in ("telemetry-mcp", "knowledge-mcp", "workorder-mcp"):
                assert (
                    client.post(
                        "/api/mcp/servers",
                        json={
                            "server_name": builtin_name,
                            "display_name": "试图冒充内置服务",
                            "endpoint_url": f"{stub.base_url}/mcp",
                        },
                    ).status_code
                    == 409
                )
                assert (
                    client.patch(
                        f"/api/mcp/servers/{builtin_name}",
                        json={"display_name": "非法修改"},
                    ).status_code
                    == 409
                )
                assert client.delete(f"/api/mcp/servers/{builtin_name}").status_code == 409

            # 2. Real JSON-RPC probe (initialize + tools/list)
            test_resp = client.post("/api/mcp/servers/erp-spare-mcp/test")
            assert test_resp.status_code == 200, test_resp.text
            probe = McpServerTestResponse.model_validate(test_resp.json())
            assert probe.ok is True
            assert probe.status == "online"
            assert probe.latency_ms >= 0.0
            assert {t.name for t in probe.discovered_tools} == {
                "query_erp_inventory",
                "sync_erp_workorder",
            }

            # 3. GET /api/mcp/servers lists 3 built-ins + custom server, zero raw token leak
            list_resp = client.get("/api/mcp/servers")
            assert list_resp.status_code == 200
            assert raw_token not in list_resp.text
            listed = McpServerListResponse.model_validate(list_resp.json())
            assert listed.total == 4
            by_name = {
                (s.server_name.value if isinstance(s.server_name, McpServerName) else s.server_name): s
                for s in listed.servers
            }
            assert by_name["telemetry-mcp"].is_builtin is True
            assert by_name["erp-spare-mcp"].is_builtin is False
            assert by_name["erp-spare-mcp"].last_health_status == "online"
            assert set(by_name["erp-spare-mcp"].tools) == {
                "query_erp_inventory",
                "sync_erp_workorder",
            }

            # 4. Toggle custom server off & on (persisted to SQLite + reflected in /api/health)
            tog_off = client.post(
                "/api/mcp/servers/erp-spare-mcp/toggle",
                json={"enabled": False},
            )
            assert tog_off.status_code == 200
            assert McpServerToggleResponse.model_validate(tog_off.json()).enabled is False
            health = HealthResponse.model_validate(client.get("/api/health").json())
            assert health.mcp_servers_enabled["erp-spare-mcp"] is False

            tog_on = client.post(
                "/api/mcp/servers/erp-spare-mcp/toggle",
                json={"enabled": True},
            )
            assert tog_on.status_code == 200
            assert McpServerToggleResponse.model_validate(tog_on.json()).enabled is True

            # 5. PATCH metadata with blank auth_token preserves original encrypted token
            patch_keep = client.patch(
                "/api/mcp/servers/erp-spare-mcp",
                json={"display_name": "ERP 备件库存 MCP v2", "auth_token": ""},
            )
            assert patch_keep.status_code == 200
            patched = McpServerStatusItem.model_validate(patch_keep.json())
            assert patched.display_name == "ERP 备件库存 MCP v2"
            assert patched.auth_configured is True
            assert patched.auth_token_mask == "••••9a1c"
            assert client.post("/api/mcp/servers/erp-spare-mcp/test").json()["ok"] is True

            # 6. PATCH with clear_auth_token=True -> clears token -> test returns ok=False (401), NOT 500
            patch_clear = client.patch(
                "/api/mcp/servers/erp-spare-mcp",
                json={"clear_auth_token": True},
            )
            assert patch_clear.status_code == 200
            cleared = McpServerStatusItem.model_validate(patch_clear.json())
            assert cleared.auth_configured is False
            assert cleared.auth_token_mask == ""

            fail_probe_resp = client.post("/api/mcp/servers/erp-spare-mcp/test")
            assert fail_probe_resp.status_code == 200
            fail_probe = McpServerTestResponse.model_validate(fail_probe_resp.json())
            assert fail_probe.ok is False
            assert fail_probe.status == "error"
            assert "401" in fail_probe.message

            # 7. SSE transport stub + redirect trap + >1MB oversized response trap (never 500!)
            sse_create = client.post(
                "/api/mcp/servers",
                json={
                    "server_name": "sse-erp-mcp",
                    "display_name": "SSE 外部 MCP",
                    "transport": "sse",
                    "endpoint_url": f"{stub.base_url}/mcp-sse",
                    "auth_token": raw_token,
                },
            )
            assert sse_create.status_code == 201
            sse_test = McpServerTestResponse.model_validate(
                client.post("/api/mcp/servers/sse-erp-mcp/test").json()
            )
            assert sse_test.ok is True
            assert len(sse_test.discovered_tools) == 2

            # Redirect trap must be blocked by _NoRedirectHandler without following to 169.254.169.254
            assert (
                client.post(
                    "/api/mcp/servers",
                    json={
                        "server_name": "redir-trap-mcp",
                        "display_name": "重定向陷阱服务",
                        "endpoint_url": f"{stub.base_url}/redirect-trap",
                    },
                ).status_code
                == 201
            )
            redir_probe = McpServerTestResponse.model_validate(
                client.post("/api/mcp/servers/redir-trap-mcp/test").json()
            )
            assert redir_probe.ok is False
            assert "重定向" in redir_probe.message

            # >1MB response cap prevents OOM
            assert (
                client.post(
                    "/api/mcp/servers",
                    json={
                        "server_name": "oversized-trap-mcp",
                        "display_name": "超大响应陷阱",
                        "endpoint_url": f"{stub.base_url}/oversized-mcp",
                    },
                ).status_code
                == 201
            )
            big_probe = McpServerTestResponse.model_validate(
                client.post("/api/mcp/servers/oversized-trap-mcp/test").json()
            )
            assert big_probe.ok is False
            assert "上限" in big_probe.message

            # 8. Delete custom MCP servers
            for name in ("erp-spare-mcp", "sse-erp-mcp", "redir-trap-mcp", "oversized-trap-mcp"):
                del_resp = client.delete(f"/api/mcp/servers/{name}")
                assert del_resp.status_code == 200
                assert (
                    CustomMcpServerDeleteResponse.model_validate(del_resp.json()).deleted_server_name
                    == name
                )

            assert McpServerListResponse.model_validate(client.get("/api/mcp/servers").json()).total == 3

            # Verify audit_logs never contain raw token
            with session_factory() as session:
                audits = list(session.scalars(select(AuditLog)).all())
                assert len(audits) >= 6
                for row in audits:
                    assert raw_token not in (row.arguments_json or "")
                    assert raw_token not in (row.error_message or "")
    finally:
        stub.close()


# ---------------------------------------------------------------------------
# 3. Gateway Proxy & Strict HITL Write Enforcement for External MCP Servers
# ---------------------------------------------------------------------------


def test_gateway_external_mcp_readonly_and_hitl_write_approval_flow(tmp_path: Path) -> None:
    stub = _LocalStubServer()
    try:
        app = create_app(
            db_url=_sqlite_url(tmp_path / "ext_hitl.db"),
            settings=_make_settings(tmp_path),
            mount_frontend=False,
        )
        gateway = app.state.runtime.mcp_manager.raw_gateway

        with TestClient(app) as client:
            # Register read_only server
            assert (
                client.post(
                    "/api/mcp/servers",
                    json={
                        "server_name": "erp-ro-mcp",
                        "display_name": "ERP 只读查询",
                        "endpoint_url": f"{stub.base_url}/mcp",
                        "permission_mode": "read_only",
                        "auth_token": stub.expected_mcp_token,
                    },
                ).status_code
                == 201
            )
            # Register hitl_write server
            assert (
                client.post(
                    "/api/mcp/servers",
                    json={
                        "server_name": "erp-rw-mcp",
                        "display_name": "ERP 受控写入",
                        "endpoint_url": f"{stub.base_url}/mcp",
                        "permission_mode": "hitl_write",
                        "auth_token": stub.expected_mcp_token,
                    },
                ).status_code
                == 201
            )

            # 1. Read-only external tool executes directly
            ro_env = gateway.call_external_tool(
                "erp-ro-mcp",
                "query_erp_inventory",
                {"part_code": "BRG-6205"},
                caller_agent="diagnostics",
            )
            assert ro_env.ok is True
            assert len(stub.mcp_tool_calls) == 1
            assert stub.mcp_tool_calls[0]["name"] == "query_erp_inventory"

            # Disabling blocks calls with McpServerDisabledError
            assert (
                client.post("/api/mcp/servers/erp-ro-mcp/toggle", json={"enabled": False}).status_code
                == 200
            )
            with pytest.raises(McpServerDisabledError):
                gateway.call_external_tool("erp-ro-mcp", "query_erp_inventory", {})

            # 2. hitl_write external tool MUST NOT call remote stub; must return PendingApprovalResult
            write_env_1 = gateway.call_external_tool(
                "erp-rw-mcp",
                "sync_erp_workorder",
                {"workorder_id": "wo-001"},
                caller_agent="operations",
            )
            assert write_env_1.ok is True
            assert isinstance(write_env_1.data, PendingApprovalResult)
            assert write_env_1.data.status == "pending_approval"
            assert write_env_1.data.requires_human_approval is True
            assert write_env_1.data.action_type == ApprovalActionType.EXTERNAL_MCP_WRITE
            # Remote stub was NOT called!
            assert len(stub.mcp_tool_calls) == 1

            # Rejecting approval keeps remote stub untouched
            rej_resp = client.post(
                f"/api/approvals/{write_env_1.data.approval_id}/decision",
                json={"decision": "rejected", "reviewer": "ops-lead", "comment": "无需同步"},
            )
            assert rej_resp.status_code == 200
            assert len(stub.mcp_tool_calls) == 1

            # Approving a second hitl_write request executes remote tool and audits cleanly
            write_env_2 = gateway.call_external_tool(
                "erp-rw-mcp",
                "sync_erp_workorder",
                {"workorder_id": "wo-002"},
                caller_agent="operations",
            )
            assert isinstance(write_env_2.data, PendingApprovalResult)
            assert len(stub.mcp_tool_calls) == 1

            appr_resp = client.post(
                f"/api/approvals/{write_env_2.data.approval_id}/decision",
                json={"decision": "approved", "reviewer": "ops-lead", "comment": "核验通过"},
            )
            assert appr_resp.status_code == 200, appr_resp.text
            dec = ApprovalDecisionResponse.model_validate(appr_resp.json())
            assert dec.action_type == ApprovalActionType.EXTERNAL_MCP_WRITE
            assert "erp-rw-mcp.sync_erp_workorder" in (dec.executed_effect or "")
            assert len(stub.mcp_tool_calls) == 2
            assert stub.mcp_tool_calls[1]["name"] == "sync_erp_workorder"
            assert stub.mcp_tool_calls[1]["arguments"] == {"workorder_id": "wo-002"}
    finally:
        stub.close()


# ---------------------------------------------------------------------------
# 4. Runtime LLM Config 0-Second Hot Reload, Key Masking, Probe & Reset
# ---------------------------------------------------------------------------


def test_llm_config_zero_second_hot_reload_probe_preserve_key_and_reset(tmp_path: Path) -> None:
    stub = _LocalStubServer()
    env_key = "sk-env-fallback-key-1122"
    custom_key = stub.expected_llm_key
    try:
        app = create_app(
            db_url=_sqlite_url(tmp_path / "llm_cfg.db"),
            settings=_make_settings(
                tmp_path,
                llm_api_base="https://api.deepseek.com/v1",
                llm_api_key=env_key,
                llm_model="deepseek-chat",
                offline_fallback=True,
            ),
            mount_frontend=False,
        )
        session_factory = app.state.runtime.session_factory

        with TestClient(app) as client:
            # 1. Initial GET reflects .env with masked key only and 6 presets
            init_resp = client.get("/api/llm/config")
            assert init_resp.status_code == 200
            assert env_key not in init_resp.text
            init_cfg = LlmConfigResponse.model_validate(init_resp.json())
            assert init_cfg.source == "env"
            assert init_cfg.provider == "deepseek"
            assert init_cfg.model == "deepseek-chat"
            assert init_cfg.has_api_key is True
            assert init_cfg.api_key_mask == "sk-••••1122"
            assert {p.provider for p in init_cfg.presets} == {
                "deepseek",
                "qwen",
                "openai",
                "siliconflow",
                "ollama",
                "custom",
            }

            # 2. PUT custom config pointing to local stub -> 0-second hot reload!
            put_resp = client.put(
                "/api/llm/config",
                json={
                    "provider": "custom",
                    "base_url": f"{stub.base_url}/v1",
                    "model": "stub-model-v1",
                    "api_key": custom_key,
                    "timeout_seconds": 15.0,
                    "enabled": True,
                },
            )
            assert put_resp.status_code == 200, put_resp.text
            assert custom_key not in put_resp.text
            updated = LlmConfigResponse.model_validate(put_resp.json())
            assert updated.source == "custom"
            assert updated.has_api_key is True
            assert updated.api_key_mask == "sk-••••7f9a"
            assert updated.offline_fallback is False

            # Verify DB stores encrypted key only
            with session_factory() as session:
                db_cfg = session.scalar(
                    select(LlmRuntimeConfig).where(LlmRuntimeConfig.config_id == "default")
                )
                assert db_cfg is not None
                assert db_cfg.api_key_encrypted is not None
                assert db_cfg.api_key_encrypted.startswith("enc:v1:")
                assert custom_key not in db_cfg.api_key_encrypted

            # /api/health immediately reflects new hot-configured model
            health = HealthResponse.model_validate(client.get("/api/health").json())
            assert health.llm_provider == "custom"
            assert health.llm_model == "stub-model-v1"
            assert health.llm_source == "custom"
            assert health.offline_fallback is False

            # 3. Probe saved config -> ok=True
            probe_ok_resp = client.post("/api/llm/config/test", json={})
            assert probe_ok_resp.status_code == 200
            probe_ok = LlmConfigTestResponse.model_validate(probe_ok_resp.json())
            assert probe_ok.ok is True
            assert probe_ok.status_code == 200
            assert probe_ok.model == "stub-model-v1"

            # Probe unsaved bad API key -> ok=False with 401 diagnostic (NOT 500)
            probe_401_resp = client.post(
                "/api/llm/config/test",
                json={
                    "provider": "custom",
                    "base_url": f"{stub.base_url}/v1",
                    "model": "stub-model-v1",
                    "api_key": "sk-wrong-key-0000",
                },
            )
            assert probe_401_resp.status_code == 200
            probe_401 = LlmConfigTestResponse.model_validate(probe_401_resp.json())
            assert probe_401.ok is False
            assert probe_401.status_code == 401
            assert "401" in probe_401.message

            # 4. Update model with blank api_key (clear_api_key=False) -> preserves existing encrypted key
            put_keep = client.put(
                "/api/llm/config",
                json={
                    "provider": "custom",
                    "base_url": f"{stub.base_url}/v1",
                    "model": "stub-model-v2",
                    "api_key": "",
                    "clear_api_key": False,
                    "timeout_seconds": 20.0,
                    "enabled": True,
                },
            )
            assert put_keep.status_code == 200
            kept = LlmConfigResponse.model_validate(put_keep.json())
            assert kept.model == "stub-model-v2"
            assert kept.has_api_key is True
            assert kept.api_key_mask == "sk-••••7f9a"
            assert client.post("/api/llm/config/test").json()["ok"] is True

            # 5. Live collaboration immediately uses the hot-configured local stub LLM (0s reload!)
            calls_before = len(stub.llm_chat_calls)
            collab_resp = client.post(
                "/api/agents/collaborate",
                json={
                    "query": "cnc-01 温度异常请诊断",
                    "device_id": "cnc-01",
                    "mode": "multi_agent",
                },
            )
            assert collab_resp.status_code == 200
            assert len(stub.llm_chat_calls) > calls_before
            assert stub.llm_chat_calls[-1]["model"] == "stub-model-v2"
            assert collab_resp.json()["offline_fallback"] is False

            # Toggle enabled=False -> immediately forces offline deterministic mode
            put_off = client.put(
                "/api/llm/config",
                json={
                    "provider": "custom",
                    "base_url": f"{stub.base_url}/v1",
                    "model": "stub-model-v2",
                    "enabled": False,
                },
            )
            assert put_off.status_code == 200
            assert put_off.json()["source"] == "offline"
            calls_when_off = len(stub.llm_chat_calls)
            collab_off = client.post(
                "/api/agents/collaborate",
                json={"query": "检查 cnc-01 状态", "device_id": "cnc-01", "mode": "multi_agent"},
            )
            assert collab_off.status_code == 200
            assert collab_off.json()["offline_fallback"] is True
            assert len(stub.llm_chat_calls) == calls_when_off

            # 6. POST /api/llm/config/reset -> smoothly falls back to .env
            reset_resp = client.post("/api/llm/config/reset")
            assert reset_resp.status_code == 200
            assert env_key not in reset_resp.text
            restored = LlmConfigResponse.model_validate(reset_resp.json())
            assert restored.source == "env"
            assert restored.provider == "deepseek"
            assert restored.model == "deepseek-chat"
            assert restored.api_key_mask == "sk-••••1122"

            # Verify zero plaintext secrets in audit_logs
            with session_factory() as session:
                for row in session.scalars(select(AuditLog)).all():
                    for secret_val in (env_key, custom_key, "sk-wrong-key-0000"):
                        assert secret_val not in (row.arguments_json or "")
                        assert secret_val not in (row.error_message or "")
    finally:
        stub.close()


# ---------------------------------------------------------------------------
# 5. Security Red-Team: SSRF Blocking (422)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "malicious_url",
    [
        "file:///etc/passwd",
        "gopher://127.0.0.1:6379/_INFO",
        "ftp://127.0.0.1/secret.txt",
        "http://169.254.169.254/latest/meta-data/",
        "http://169.254.170.2/v2/credentials",
        "http://[fd00:ec2::254]/latest/meta-data/",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "http://2852039166/latest/meta-data/",
        "http://0.0.0.0:8000/mcp",
        "http://100.100.100.200/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://user:pass@127.0.0.1:8080/mcp",
        "http://127.0.0.1:8080/mcp\r\nX-Injected: evil",
    ],
)
def test_ssrf_guardrail_blocks_malicious_urls_with_422(tmp_path: Path, malicious_url: str) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "ssrf.db"),
        settings=_make_settings(tmp_path),
        seed_demo_data=False,
        mount_frontend=False,
    )
    with TestClient(app) as client:
        # 1. External MCP registration blocked -> 422
        r_mcp = client.post(
            "/api/mcp/servers",
            json={
                "server_name": "evil-ssrf-mcp",
                "display_name": "SSRF Test",
                "endpoint_url": malicious_url,
            },
        )
        assert r_mcp.status_code == 422, f"Expected 422 for {malicious_url!r}, got {r_mcp.status_code}"
        assert ApiErrorResponse.model_validate(r_mcp.json()).error_code == "VALIDATION_ERROR"

        # 2. LLM config save blocked -> 422
        r_llm = client.put(
            "/api/llm/config",
            json={
                "provider": "custom",
                "base_url": malicious_url,
                "model": "test-model",
                "api_key": "sk-test-12345678",
            },
        )
        assert r_llm.status_code == 422, f"Expected 422 for {malicious_url!r}, got {r_llm.status_code}"
        assert ApiErrorResponse.model_validate(r_llm.json()).error_code == "VALIDATION_ERROR"

        # 3. LLM config test probe blocked -> 422
        r_test = client.post(
            "/api/llm/config/test",
            json={"base_url": malicious_url, "model": "test-model", "api_key": "sk-test-12345678"},
        )
        assert r_test.status_code == 422, f"Expected 422 for {malicious_url!r}, got {r_test.status_code}"


# ---------------------------------------------------------------------------
# 6. Security Red-Team: Dual-Layer SQL Guardrail Blocking Sensitive Tables
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "exfil_sql",
    [
        "SELECT * FROM llm_runtime_configs",
        'SELECT api_key_encrypted FROM "llm_runtime_configs"',
        "SELECT * FROM custom_mcp_servers",
        "SELECT auth_token_encrypted FROM [custom_mcp_servers]",
        "SELECT * FROM `llm_runtime_configs` LIMIT 5",
        "WITH stolen AS (SELECT * FROM custom_mcp_servers) SELECT * FROM stolen",
        "SELECT api_key_mask FROM llm_runtime_configs LIMIT 1",
    ],
)
def test_readonly_sql_blocks_new_credential_tables_at_both_layers(
    tmp_path: Path,
    exfil_sql: str,
) -> None:
    db_file = tmp_path / "sql_guard.db"
    engine = init_db(_sqlite_url(db_file))
    try:
        # Layer 1: lexical validator blocks immediately
        with pytest.raises(SqlGuardrailError):
            validate_readonly_sql(exfil_sql)

        with pytest.raises(SqlGuardrailError):
            execute_readonly_sql(db_file, exfil_sql)

        # Layer 2: even bypassing lexical validator, SQLite runtime set_authorizer MUST deny!
        conn = open_readonly_sqlite_connection(db_file)
        try:
            with pytest.raises(sqlite3.DatabaseError, match=r"prohibited|not authorized"):
                conn.execute(exfil_sql)
        finally:
            conn.close()
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 7. Security Red-Team: RBAC Hard Isolation (401 Unauth, 403 Viewer/Operator)
# ---------------------------------------------------------------------------


def test_rbac_hard_isolation_for_llm_config_and_external_mcp(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "rbac_ext.db"),
        settings=_make_settings(tmp_path, auth_required=True),
        mount_frontend=False,
    )
    with TestClient(app) as client:
        admin_h = _login_headers(client, "admin", "admin123")
        operator_h = _login_headers(client, "operator", "operator123")
        viewer_h = _login_headers(client, "viewer", "viewer123")

        # Admin registers a custom server first so PATCH/DELETE/test/toggle target an existing item
        reg = client.post(
            "/api/mcp/servers",
            headers=admin_h,
            json={
                "server_name": "rbac-test-mcp",
                "display_name": "RBAC 测试服务",
                "endpoint_url": "http://127.0.0.1:19999/mcp",
            },
        )
        assert reg.status_code == 201

        admin_only_requests: list[tuple[str, str, dict[str, Any] | None]] = [
            ("GET", "/api/llm/config", None),
            (
                "PUT",
                "/api/llm/config",
                {
                    "provider": "openai",
                    "base_url": "https://api.openai.com/v1",
                    "model": "gpt-4o-mini",
                    "api_key": "sk-rbac-test-1234",
                },
            ),
            ("POST", "/api/llm/config/reset", None),
            ("POST", "/api/llm/config/test", {}),
            (
                "POST",
                "/api/mcp/servers",
                {
                    "server_name": "unauth-mcp",
                    "display_name": "越权服务",
                    "endpoint_url": "http://127.0.0.1:19999/mcp",
                },
            ),
            ("PATCH", "/api/mcp/servers/rbac-test-mcp", {"display_name": "越权修改"}),
            ("DELETE", "/api/mcp/servers/rbac-test-mcp", None),
            ("POST", "/api/mcp/servers/rbac-test-mcp/test", None),
            ("POST", "/api/mcp/servers/rbac-test-mcp/toggle", {"enabled": False}),
        ]

        # 1. Unauthenticated -> 401 across every single endpoint (including GET /api/mcp/servers)
        assert client.get("/api/mcp/servers").status_code == 401
        for method, path, body in admin_only_requests:
            resp = client.request(method, path, json=body)
            assert resp.status_code == 401, f"{method} {path} should return 401 without auth"

        # 2. Viewer and Operator -> 403 across all admin-only LLM & MCP write/probe/delete endpoints
        for role_name, headers in (("viewer", viewer_h), ("operator", operator_h)):
            # Both roles CAN read GET /api/mcp/servers
            assert client.get("/api/mcp/servers", headers=headers).status_code == 200
            for method, path, body in admin_only_requests:
                resp = client.request(method, path, headers=headers, json=body)
                assert (
                    resp.status_code == 403
                ), f"{role_name} calling {method} {path} should return 403, got {resp.status_code}"

        # 3. Admin succeeds
        assert client.get("/api/llm/config", headers=admin_h).status_code == 200
        assert client.delete("/api/mcp/servers/rbac-test-mcp", headers=admin_h).status_code == 200


# ---------------------------------------------------------------------------
# 8. Legacy SQLite Lossless Auto-Migration Test
# ---------------------------------------------------------------------------


def test_legacy_sqlite_auto_migration_creates_new_tables_and_preserves_data(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_pre_pr15.db"
    raw_conn = sqlite3.connect(str(db_file))
    try:
        raw_conn.executescript(
            """
            CREATE TABLE devices (
                device_id VARCHAR(64) PRIMARY KEY,
                name VARCHAR(128) NOT NULL,
                line_id VARCHAR(64) NOT NULL,
                device_type VARCHAR(64) NOT NULL,
                status VARCHAR(32) NOT NULL,
                temp_threshold FLOAT NOT NULL,
                vibration_threshold FLOAT NOT NULL,
                current_threshold FLOAT NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );
            CREATE TABLE approval_requests (
                approval_id VARCHAR(64) PRIMARY KEY,
                run_id VARCHAR(64),
                action_type VARCHAR(64) NOT NULL
                    CHECK (action_type IN ('draft_workorder', 'request_status_change', 'request_shutdown_advice')),
                target_id VARCHAR(64) NOT NULL,
                caller_agent VARCHAR(64) NOT NULL,
                tool_name VARCHAR(64) NOT NULL,
                payload_json TEXT NOT NULL,
                summary TEXT NOT NULL,
                status VARCHAR(32) NOT NULL
                    CHECK (status IN ('pending', 'approved', 'rejected')),
                reviewer VARCHAR(64),
                review_comment TEXT,
                created_at DATETIME NOT NULL,
                decided_at DATETIME
            );
            INSERT INTO devices VALUES (
                'legacy-cnc-01', '老旧数控机床', 'line-legacy', 'cnc_machine', 'running',
                75.0, 6.0, 38.0, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00'
            );
            INSERT INTO approval_requests VALUES (
                'appr-legacy-01', NULL, 'draft_workorder', 'wo-legacy-01', 'operations',
                'draft_workorder', '{"device_id": "legacy-cnc-01"}', '历史待审批单', 'pending',
                NULL, NULL, '2026-01-01T00:00:00+00:00', NULL
            );
            """
        )
        raw_conn.commit()
    finally:
        raw_conn.close()

    engine = init_db(_sqlite_url(db_file))
    SessionLocal = get_session_factory(engine)
    try:
        tables = set(inspect(engine).get_table_names())
        assert "custom_mcp_servers" in tables
        assert "llm_runtime_configs" in tables

        with SessionLocal() as session:
            # Legacy rows preserved
            dev = session.scalar(select(Device).where(Device.device_id == "legacy-cnc-01"))
            assert dev is not None and dev.name == "老旧数控机床"
            old_appr = session.scalar(
                select(ApprovalRequest).where(ApprovalRequest.approval_id == "appr-legacy-01")
            )
            assert old_appr is not None and old_appr.summary == "历史待审批单"

            # Upgraded CHECK constraint now accepts external_mcp_write!
            session.add(
                ApprovalRequest(
                    approval_id="appr-ext-migrated-01",
                    action_type=ApprovalActionType.EXTERNAL_MCP_WRITE.value,
                    target_id="erp-rw-mcp:sync_erp_workorder",
                    caller_agent="operations",
                    tool_name="sync_erp_workorder",
                    payload_json="{}",
                    summary="迁移后外部 MCP 写审批测试",
                    status="pending",
                )
            )
            session.commit()
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 9. Review Red-Team Regressions (P0-1, P1-1, P1-2, P2-1, P2-2, P2-3)
# ---------------------------------------------------------------------------


def test_p0_upstream_secret_reflection_redacted_across_mcp_approvals_llm_and_audit_logs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sentinel_mcp_token = "mcp-sentinel-reflect+9988/secret"
    sentinel_mcp_encoded = urllib.parse.quote(sentinel_mcp_token, safe="")
    sentinel_llm_key = "sk-sentinel-llm-reflect-776655"
    stub = _LocalStubServer(
        expected_mcp_token=sentinel_mcp_token,
        expected_llm_key=sentinel_llm_key,
    )
    try:
        # Unit check for redact_secret covering raw, URL-encoded, Bearer, and sk- tokens
        sample = (
            f"failed auth Bearer {sentinel_mcp_token} url={sentinel_mcp_encoded} "
            f"key={sentinel_llm_key} other=Bearer anotherTok999 sk-otherkey1234"
        )
        redacted = redact_secret(sample, sentinel_mcp_token, sentinel_llm_key)
        assert sentinel_mcp_token not in redacted
        assert sentinel_mcp_encoded not in redacted
        assert sentinel_llm_key not in redacted
        assert "anotherTok999" not in redacted
        assert "sk-otherkey1234" not in redacted
        assert "[REDACTED]" in redacted

        app = create_app(
            db_url=_sqlite_url(tmp_path / "p0_reflect.db"),
            settings=_make_settings(tmp_path, auth_required=True),
            mount_frontend=False,
        )
        session_factory = app.state.runtime.session_factory
        gateway = app.state.runtime.mcp_manager.raw_gateway

        with TestClient(app) as client:
            admin_h = _login_headers(client, "admin", "admin123")
            viewer_h = _login_headers(client, "viewer", "viewer123")

            # Register external MCP pointing to secret-reflecting JSON-RPC endpoint
            reg = client.post(
                "/api/mcp/servers",
                headers=admin_h,
                json={
                    "server_name": "reflect-mcp",
                    "display_name": "密钥反射红队服务",
                    "endpoint_url": f"{stub.base_url}/reflect-secret-mcp",
                    "permission_mode": "hitl_write",
                    "auth_token": sentinel_mcp_token,
                },
            )
            assert reg.status_code == 201
            assert sentinel_mcp_token not in reg.text

            # 1. Probe triggers upstream JSON-RPC error reflecting auth_token -> MUST be redacted
            test_resp = client.post("/api/mcp/servers/reflect-mcp/test", headers=admin_h)
            assert test_resp.status_code == 200
            probe = McpServerTestResponse.model_validate(test_resp.json())
            assert probe.ok is False
            assert sentinel_mcp_token not in test_resp.text
            assert sentinel_mcp_encoded not in test_resp.text
            assert "[REDACTED]" in probe.message

            # 2. Viewer calling GET /api/mcp/servers sees redacted last_health_message, zero leak
            viewer_list = client.get("/api/mcp/servers", headers=viewer_h)
            assert viewer_list.status_code == 200
            assert sentinel_mcp_token not in viewer_list.text
            assert sentinel_mcp_encoded not in viewer_list.text

            # 3. HITL external_mcp_write approval execution reflects secret -> MUST be redacted
            pending_env = gateway.call_external_tool(
                "reflect-mcp",
                "dangerous_sync",
                {"id": "wo-99"},
                caller_agent="operations",
            )
            assert isinstance(pending_env.data, PendingApprovalResult)
            dec_resp = client.post(
                f"/api/approvals/{pending_env.data.approval_id}/decision",
                headers=admin_h,
                json={"decision": "approved", "reviewer": "admin"},
            )
            assert dec_resp.status_code == 200
            assert sentinel_mcp_token not in dec_resp.text
            assert sentinel_mcp_encoded not in dec_resp.text
            assert "[REDACTED]" in (dec_resp.json().get("executed_effect") or "")

            # 4. OpenAICompatibleLlmClient exc.reason reflecting api_key -> MUST be redacted
            def _reflecting_http_error_transport(
                _req: Any,
                _timeout: float,
            ) -> tuple[int, str]:
                raise urllib.error.HTTPError(
                    url=f"{stub.base_url}/v1/chat/completions",
                    code=401,
                    msg=f"Unauthorized for Bearer {sentinel_llm_key}",
                    hdrs={},  # type: ignore[arg-type]
                    fp=io.BytesIO(b"bad key"),
                )

            llm_client = OpenAICompatibleLlmClient(
                api_key=sentinel_llm_key,
                base_url=f"{stub.base_url}/v1",
                model="test-model",
                offline_fallback=False,
                max_retries=0,
                transport=_reflecting_http_error_transport,
            )
            with pytest.raises(LlmRequestError) as exc_info:
                llm_client.complete_text([{"role": "user", "content": "ping"}])
            assert sentinel_llm_key not in str(exc_info.value)
            assert "[REDACTED]" in str(exc_info.value)

            # 5. POST /api/llm/config/test when safe_http_request raises URLError reflecting api_key
            import ind_ops_mas.llm.runtime_config as runtime_cfg_mod

            def _reflecting_url_error(*_args: Any, **_kwargs: Any) -> Any:
                raise urllib.error.URLError(
                    f"Connection refused while sending Bearer {sentinel_llm_key}"
                )

            monkeypatch.setattr(runtime_cfg_mod, "safe_http_request", _reflecting_url_error)
            llm_probe_resp = client.post(
                "/api/llm/config/test",
                headers=admin_h,
                json={
                    "provider": "custom",
                    "base_url": f"{stub.base_url}/v1",
                    "model": "test-model",
                    "api_key": sentinel_llm_key,
                },
            )
            assert llm_probe_resp.status_code == 200
            assert sentinel_llm_key not in llm_probe_resp.text
            assert "[REDACTED]" in llm_probe_resp.json()["message"]

            # 6. Verify audit_logs & DB have zero plaintext sentinel credentials
            with session_factory() as session:
                db_srv = session.scalar(
                    select(CustomMcpServer).where(CustomMcpServer.server_name == "reflect-mcp")
                )
                assert db_srv is not None
                assert sentinel_mcp_token not in db_srv.last_health_message
                assert sentinel_mcp_encoded not in db_srv.last_health_message

                for row in session.scalars(select(AuditLog)).all():
                    for secret_val in (sentinel_mcp_token, sentinel_mcp_encoded, sentinel_llm_key):
                        assert secret_val not in (row.arguments_json or "")
                        assert secret_val not in (row.error_message or "")
    finally:
        stub.close()


def test_p1_llm_client_bounded_3mb_error_body_and_content_length_fail_fast() -> None:
    stub = _LocalStubServer()
    try:
        # 1. Real HTTP 500 + 3 MiB error body must not OOM and must raise LlmRequestError
        client_500 = OpenAICompatibleLlmClient(
            api_key="sk-bounded-test-1234",
            base_url=f"{stub.base_url}/llm-oversized-500",
            model="test-model",
            offline_fallback=False,
            max_retries=0,
        )
        with pytest.raises(LlmRequestError, match="HTTP 500"):
            client_500.complete_text([{"role": "user", "content": "ping"}])

        # Verify bounded reader stops near 64 KiB on a 3 MiB HTTPError stream
        class _CountingStream:
            def __init__(self, total_bytes: int) -> None:
                self.remaining = total_bytes
                self.bytes_read = 0

            def read(self, n: int = -1) -> bytes:
                if self.remaining <= 0:
                    return b""
                chunk_len = self.remaining if n < 0 else min(n, self.remaining)
                self.remaining -= chunk_len
                self.bytes_read += chunk_len
                return b"A" * chunk_len

            def close(self) -> None:
                return

        stream = _CountingStream(3 * 1024 * 1024)

        def _huge_http_500_transport(_req: Any, _timeout: float) -> tuple[int, str]:
            raise urllib.error.HTTPError(
                url="http://127.0.0.1/v1/chat/completions",
                code=500,
                msg="Internal Server Error",
                hdrs={},  # type: ignore[arg-type]
                fp=stream,  # type: ignore[arg-type]
            )

        client_counted = OpenAICompatibleLlmClient(
            api_key="sk-bounded-test-1234",
            base_url="http://127.0.0.1/v1",
            model="test-model",
            offline_fallback=False,
            max_retries=0,
            transport=_huge_http_500_transport,
        )
        with pytest.raises(LlmRequestError, match="HTTP 500"):
            client_counted.complete_text([{"role": "user", "content": "ping"}])
        assert stream.bytes_read <= 81_920

        # 2. HTTP 200 with Content-Length > 1 MiB fails fast before reading response body
        client_200_big = OpenAICompatibleLlmClient(
            api_key="sk-bounded-test-1234",
            base_url=f"{stub.base_url}/llm-oversized-200",
            model="test-model",
            offline_fallback=False,
            max_retries=0,
        )
        with pytest.raises(LlmRequestError, match="上限"):
            client_200_big.complete_text([{"role": "user", "content": "ping"}])
    finally:
        stub.close()


def test_p1_external_mcp_rejects_empty_200_and_non_mcp_json_200(tmp_path: Path) -> None:
    stub = _LocalStubServer()
    try:
        app = create_app(
            db_url=_sqlite_url(tmp_path / "p1_empty_mcp.db"),
            settings=_make_settings(tmp_path),
            mount_frontend=False,
        )
        with TestClient(app) as client:
            for srv_name, path_suffix in (
                ("empty-200-mcp", "/empty-200"),
                ("non-mcp-json", "/non-mcp-json-200"),
            ):
                assert (
                    client.post(
                        "/api/mcp/servers",
                        json={
                            "server_name": srv_name,
                            "display_name": f"异常端点 {srv_name}",
                            "endpoint_url": f"{stub.base_url}{path_suffix}",
                        },
                    ).status_code
                    == 201
                )
                resp = client.post(f"/api/mcp/servers/{srv_name}/test")
                assert resp.status_code == 200
                probe = McpServerTestResponse.model_validate(resp.json())
                assert probe.ok is False
                assert probe.status == "error"
                assert probe.discovered_tools == []
    finally:
        stub.close()


def test_p2_malformed_base64_corrupted_ciphertext_fail_closed_and_custom_preset(
    tmp_path: Path,
) -> None:
    master = resolve_master_key(secret_key="p2-test-master-key")
    valid_ct = encrypt_secret("sk-valid-secret-9999", master_key=master)

    # P2-3: Strict Base64 character validation rejects malformed encodings
    for bad_ct in (
        f"{valid_ct}!!!",
        f"{valid_ct}   ",
        "enc:v1:not@valid$base64!!",
        "enc:v1:",
        f"enc:v1:{valid_ct[7:15]}\n{valid_ct[15:]}",
    ):
        with pytest.raises(ValueError, match="Corrupted encrypted secret encoding"):
            decrypt_secret(bad_ct, master_key=master)

    stub = _LocalStubServer()
    try:
        app = create_app(
            db_url=_sqlite_url(tmp_path / "p2_fail_closed.db"),
            settings=_make_settings(tmp_path),
            mount_frontend=False,
        )
        session_factory = app.state.runtime.session_factory

        with TestClient(app) as client:
            # P2-2: custom preset requires_api_key=True matching probe_llm_endpoint/resolve_effective
            cfg_resp = client.get("/api/llm/config")
            assert cfg_resp.status_code == 200
            cfg_obj = LlmConfigResponse.model_validate(cfg_resp.json())
            presets_by_id = {p.provider: p for p in cfg_obj.presets}
            assert presets_by_id["custom"].requires_api_key is True
            assert presets_by_id["ollama"].requires_api_key is False

            # P2-1 (LLM): corrupted api_key_encrypted clears api_key_mask so it matches has_api_key=False
            put_ok = client.put(
                "/api/llm/config",
                json={
                    "provider": "custom",
                    "base_url": f"{stub.base_url}/v1",
                    "model": "stub-model-v1",
                    "api_key": stub.expected_llm_key,
                    "enabled": True,
                },
            )
            assert put_ok.status_code == 200
            assert put_ok.json()["api_key_mask"] == "sk-••••7f9a"

            with session_factory() as session:
                llm_row = session.scalar(
                    select(LlmRuntimeConfig).where(LlmRuntimeConfig.config_id == "default")
                )
                assert llm_row is not None
                llm_row.api_key_encrypted = "enc:v1:corrupted!!!payload"
                session.commit()

            corrupted_cfg = LlmConfigResponse.model_validate(client.get("/api/llm/config").json())
            assert corrupted_cfg.has_api_key is False
            assert corrupted_cfg.api_key_mask == ""

            # P2-1 (MCP): corrupted auth_token_encrypted fails closed without sending unauth probe
            assert (
                client.post(
                    "/api/mcp/servers",
                    json={
                        "server_name": "corrupt-token-mcp",
                        "display_name": "损坏密文测试服务",
                        "endpoint_url": f"{stub.base_url}/probe-counter-mcp",
                        "auth_token": "mcp-initial-token-1234",
                    },
                ).status_code
                == 201
            )
            with session_factory() as session:
                mcp_row = session.scalar(
                    select(CustomMcpServer).where(
                        CustomMcpServer.server_name == "corrupt-token-mcp"
                    )
                )
                assert mcp_row is not None
                mcp_row.auth_token_encrypted = "enc:v1:bad@base64!"
                session.commit()

            hits_before = stub.unauth_probe_hits
            fail_probe = McpServerTestResponse.model_validate(
                client.post("/api/mcp/servers/corrupt-token-mcp/test").json()
            )
            assert fail_probe.ok is False
            assert fail_probe.status == "error"
            assert "解密失败" in fail_probe.message
            assert stub.unauth_probe_hits == hits_before
    finally:
        stub.close()
