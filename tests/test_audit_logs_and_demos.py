"""Tests for admin-only audit logs API, 4501-digit JSON hardening, and external demo scripts (PR #23)."""

from __future__ import annotations

import importlib.util
import json
import math
import threading
import urllib.error
import urllib.request
from datetime import timedelta
from pathlib import Path
from types import ModuleType

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from ind_ops_mas.api import create_app
from ind_ops_mas.config import Settings
from ind_ops_mas.contracts import (
    ApiErrorResponse,
    AuditLogListResponse,
    HttpTelemetryIngestRequest,
    LoginResponse,
    PendingApprovalResult,
)
from ind_ops_mas.contracts.common import utc_now
from ind_ops_mas.db import AuditLog, CustomMcpServer, Device, TelemetryRecord
from ind_ops_mas.mcp_servers.external_mcp import (
    invoke_external_mcp_tool,
    probe_external_mcp_server,
)
from ind_ops_mas.mcp_servers.gateway import McpToolGateway
from ind_ops_mas.mqtt import MqttTelemetryIngestor
from ind_ops_mas.mqtt.live_stream import MqttBrokerIngestSubscriber
from ind_ops_mas.security import UserRole, permissions_for_role, redact_secret

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite:///{db_file.as_posix()}"


def _login_headers(
    client: TestClient,
    username: str,
    password: str,
) -> tuple[dict[str, str], LoginResponse]:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    parsed = LoginResponse.model_validate(resp.json())
    return {"Authorization": f"Bearer {parsed.token}"}, parsed


def _load_script_module(script_name: str) -> ModuleType:
    script_path = _REPO_ROOT / "scripts" / script_name
    spec = importlib.util.spec_from_file_location(f"demo_script_{script_path.stem}", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# 1. Admin-Only Read-Only Audit Logs API (RBAC, Pagination, Filters, Escaping, Redaction)
# ---------------------------------------------------------------------------


def test_audit_logs_rbac_and_query_boundary_validation(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        embedded_mqtt_broker=False,
        live_telemetry=False,
        auth_required=True,
    )
    app = create_app(
        db_url=_sqlite_url(tmp_path / "audit_rbac.db"),
        settings=cfg,
        mount_frontend=False,
    )

    assert "audit:read" in permissions_for_role(UserRole.ADMIN)
    assert "audit:read" not in permissions_for_role(UserRole.OPERATOR)
    assert "audit:read" not in permissions_for_role(UserRole.VIEWER)

    with TestClient(app) as client:
        # Unauthenticated -> 401
        r_unauth = client.get("/api/audit-logs")
        assert r_unauth.status_code == 401
        assert ApiErrorResponse.model_validate(r_unauth.json()).error_code == "UNAUTHORIZED"

        # Operator -> 403
        op_headers, _ = _login_headers(client, "operator", "operator123")
        r_op = client.get("/api/audit-logs", headers=op_headers)
        assert r_op.status_code == 403
        assert ApiErrorResponse.model_validate(r_op.json()).error_code == "FORBIDDEN"

        # Viewer -> 403
        viewer_headers, _ = _login_headers(client, "viewer", "viewer123")
        r_viewer = client.get("/api/audit-logs", headers=viewer_headers)
        assert r_viewer.status_code == 403
        assert ApiErrorResponse.model_validate(r_viewer.json()).error_code == "FORBIDDEN"

        # Admin -> 200
        admin_headers, _ = _login_headers(client, "admin", "admin123")
        r_admin = client.get("/api/audit-logs", headers=admin_headers)
        assert r_admin.status_code == 200, r_admin.text
        body = AuditLogListResponse.model_validate(r_admin.json())
        assert body.limit == 50
        assert body.offset == 0

        # Boundary checks -> 422
        for bad_query in (
            "limit=0",
            "limit=201",
            "offset=-1",
            "offset=100001",
            f"keyword={'a' * 129}",
            f"server_name={'s' * 65}",
        ):
            r_bad = client.get(f"/api/audit-logs?{bad_query}", headers=admin_headers)
            assert r_bad.status_code == 422, f"Expected 422 for {bad_query}, got {r_bad.status_code}"
            assert ApiErrorResponse.model_validate(r_bad.json()).error_code == "VALIDATION_ERROR"


def test_audit_logs_filtering_pagination_wildcard_escaping_and_redaction(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        embedded_mqtt_broker=False,
        live_telemetry=False,
        auth_required=True,
    )
    app = create_app(
        db_url=_sqlite_url(tmp_path / "audit_filter_redact.db"),
        settings=cfg,
        mount_frontend=False,
    )

    base_ts = utc_now() - timedelta(minutes=10)
    secret_sk = "sk-deepseek-supersecret-998877"
    secret_bearer = "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.secretpayload"
    secret_indops = "indops_device_live_token_abc987654"
    secret_json_val = "raw-top-secret-key-2026"

    with TestClient(app) as client:
        runtime = app.state.runtime
        with runtime.session_factory() as session:
            session.add_all(
                [
                    AuditLog(
                        trace_id="trace-audit-001",
                        server_name="telemetry-mcp",
                        caller_agent="diagnostics",
                        tool_name="get_device_telemetry",
                        arguments_json=json.dumps({"device_id": "cnc-01", "note": "ratio_100%"}),
                        ok=True,
                        error_message=None,
                        latency_ms=12.5,
                        created_at=base_ts + timedelta(seconds=10),
                    ),
                    AuditLog(
                        trace_id="trace-audit-002",
                        server_name="knowledge-mcp",
                        caller_agent="diagnostics",
                        tool_name="search_sop_docs",
                        arguments_json=json.dumps({"query": "spindle_bearing_temp"}),
                        ok=False,
                        error_message=(
                            "MCP server 'knowledge-mcp' is currently disabled; "
                            "refusing tool call (path C:\\logs\\probe_1)."
                        ),
                        latency_ms=1.2,
                        created_at=base_ts + timedelta(seconds=20),
                    ),
                    AuditLog(
                        trace_id="trace-audit-003",
                        server_name="workorder-mcp",
                        caller_agent="operations",
                        tool_name="draft_workorder",
                        arguments_json=json.dumps(
                            {
                                "device_id": "pump-01",
                                "api_key": secret_json_val,
                                "header": secret_bearer,
                                "key_hint": secret_sk,
                                "device_token": secret_indops,
                            }
                        ),
                        ok=False,
                        error_message=(
                            f"Upstream timeout using {secret_sk} and {secret_bearer} "
                            f"for token {secret_indops}"
                        ),
                        latency_ms=88.4,
                        created_at=base_ts + timedelta(seconds=30),
                    ),
                    AuditLog(
                        trace_id="trace-audit-004",
                        server_name="asset-api",
                        caller_agent="admin",
                        tool_name="update_device_thresholds",
                        arguments_json=json.dumps({"device_id": "cnc-01", "temp_threshold": 82.0}),
                        ok=True,
                        error_message=None,
                        latency_ms=4.0,
                        created_at=base_ts + timedelta(seconds=40),
                    ),
                ]
            )
            session.commit()

        admin_headers, _ = _login_headers(client, "admin", "admin123")

        # 1. Default ordering (created_at DESC, id DESC) + metadata lists + status_counts
        r_all = client.get("/api/audit-logs", headers=admin_headers)
        assert r_all.status_code == 200, r_all.text
        raw_text = r_all.text
        parsed = AuditLogListResponse.model_validate(r_all.json())
        assert parsed.total == 4
        assert [it.trace_id for it in parsed.items] == [
            "trace-audit-004",
            "trace-audit-003",
            "trace-audit-002",
            "trace-audit-001",
        ]
        assert parsed.available_servers == [
            "asset-api",
            "knowledge-mcp",
            "telemetry-mcp",
            "workorder-mcp",
        ]
        assert parsed.available_agents == ["admin", "diagnostics", "operations"]
        assert parsed.status_counts == {"success": 2, "error": 1, "blocked": 1}

        # 2. Defensive credential redaction: ZERO plaintext secrets anywhere in response
        for secret in (secret_sk, secret_bearer, secret_indops, secret_json_val):
            assert secret not in raw_text
        err_item = next(it for it in parsed.items if it.trace_id == "trace-audit-003")
        assert err_item.status == "error"
        assert "[REDACTED]" in err_item.args_summary
        assert err_item.error_message is not None and "[REDACTED]" in err_item.error_message
        assert "[REDACTED]" in err_item.result_summary

        # Verify standalone redact_secret also strips indops_ tokens
        assert "indops_secret_12345" not in redact_secret("token=indops_secret_12345 failed")

        # 3. Pagination (limit + offset)
        r_page = client.get("/api/audit-logs?limit=2&offset=1", headers=admin_headers)
        assert r_page.status_code == 200
        page_body = AuditLogListResponse.model_validate(r_page.json())
        assert page_body.total == 4
        assert page_body.limit == 2
        assert page_body.offset == 1
        assert [it.trace_id for it in page_body.items] == ["trace-audit-003", "trace-audit-002"]

        # 4. Exact filters: server_name, tool_name, caller_agent, status
        r_srv = client.get("/api/audit-logs?server_name=telemetry-mcp", headers=admin_headers)
        assert [it.trace_id for it in AuditLogListResponse.model_validate(r_srv.json()).items] == [
            "trace-audit-001"
        ]

        r_agent = client.get("/api/audit-logs?caller_agent=diagnostics", headers=admin_headers)
        agent_body = AuditLogListResponse.model_validate(r_agent.json())
        assert agent_body.total == 2
        assert agent_body.status_counts == {"success": 1, "error": 0, "blocked": 1}

        r_blocked = client.get("/api/audit-logs?status=blocked", headers=admin_headers)
        blocked_body = AuditLogListResponse.model_validate(r_blocked.json())
        assert blocked_body.total == 1
        assert blocked_body.items[0].trace_id == "trace-audit-002"
        assert blocked_body.items[0].status == "blocked"

        r_err = client.get("/api/audit-logs?status=error", headers=admin_headers)
        assert [it.trace_id for it in AuditLogListResponse.model_validate(r_err.json()).items] == [
            "trace-audit-003"
        ]

        r_tool = client.get("/api/audit-logs?tool_name=update_device_thresholds", headers=admin_headers)
        assert [it.trace_id for it in AuditLogListResponse.model_validate(r_tool.json()).items] == [
            "trace-audit-004"
        ]

        # 5. Wildcard escaping ('%', '_', '\') and SQL injection safety
        r_pct = client.get("/api/audit-logs", params={"keyword": "100%"}, headers=admin_headers)
        pct_body = AuditLogListResponse.model_validate(r_pct.json())
        assert pct_body.total == 1
        assert pct_body.items[0].trace_id == "trace-audit-001"

        r_only_pct = client.get("/api/audit-logs", params={"keyword": "%"}, headers=admin_headers)
        assert AuditLogListResponse.model_validate(r_only_pct.json()).total == 1

        r_underscore = client.get(
            "/api/audit-logs",
            params={"keyword": "RATIO_100%"},
            headers=admin_headers,
        )
        assert AuditLogListResponse.model_validate(r_underscore.json()).total == 1

        r_backslash = client.get(
            "/api/audit-logs",
            params={"keyword": "C:\\logs\\probe_1"},
            headers=admin_headers,
        )
        bs_body = AuditLogListResponse.model_validate(r_backslash.json())
        assert bs_body.total == 1
        assert bs_body.items[0].trace_id == "trace-audit-002"

        r_sqli = client.get(
            "/api/audit-logs",
            params={"keyword": "' OR 1=1 --"},
            headers=admin_headers,
        )
        assert r_sqli.status_code == 200
        assert AuditLogListResponse.model_validate(r_sqli.json()).total == 0


# ---------------------------------------------------------------------------
# 2. PR #21 P2 Fix: 4501-Digit JSON Integer ValueError Hardening (HTTP & MQTT)
# ---------------------------------------------------------------------------


def test_http_and_mqtt_ingest_reject_4501_digit_json_integer_cleanly(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        embedded_mqtt_broker=False,
        live_telemetry=False,
        auth_required=False,
    )
    app = create_app(
        db_url=_sqlite_url(tmp_path / "huge_int_hardening.db"),
        settings=cfg,
        mount_frontend=False,
    )
    huge_int_json = b'{"huge_k": 1' + (b"0" * 4500) + b"}"

    with TestClient(app) as client:
        runtime = app.state.runtime
        with runtime.session_factory() as session:
            dev = session.scalar(select(Device).where(Device.device_id == "cnc-01"))
            assert dev is not None
            token = dev.ingest_token
            before_count = int(
                session.scalar(
                    select(func.count(TelemetryRecord.id)).where(
                        TelemetryRecord.device_id == "cnc-01"
                    )
                )
                or 0
            )

        # HTTP path: 4501-digit integer must return 422 VALIDATION_ERROR (never 500)
        resp_huge = client.post(
            "/api/ingest/http/cnc-01",
            content=huge_int_json,
            headers={
                "Content-Type": "application/json",
                "X-Device-Token": token,
            },
        )
        assert resp_huge.status_code == 422, resp_huge.text
        err_body = ApiErrorResponse.model_validate(resp_huge.json())
        assert err_body.error_code == "VALIDATION_ERROR"

        # HTTP path: invalid UTF-8 bytes also returns 422
        resp_utf8 = client.post(
            "/api/ingest/http/cnc-01",
            content=b"\xff\xfe\xfd",
            headers={
                "Content-Type": "application/json",
                "X-Device-Token": token,
            },
        )
        assert resp_utf8.status_code == 422
        assert ApiErrorResponse.model_validate(resp_utf8.json()).error_code == "VALIDATION_ERROR"

        # MQTT ingestor direct path: raises controlled ValueError (zero unhandled crash)
        ingestor = MqttTelemetryIngestor(runtime.session_factory)
        with pytest.raises(ValueError, match="Invalid MQTT JSON payload"):
            ingestor.ingest_to_db("factory/line-a/cnc-01/telemetry", huge_int_json)

        # MQTT subscriber callback path: swallows controlled error safely and keeps working
        subscriber = MqttBrokerIngestSubscriber(runtime.session_factory)
        subscriber._handle_message("factory/line-a/cnc-01/telemetry", huge_int_json)

        with runtime.session_factory() as session:
            after_rejected = int(
                session.scalar(
                    select(func.count(TelemetryRecord.id)).where(
                        TelemetryRecord.device_id == "cnc-01"
                    )
                )
                or 0
            )
            assert after_rejected == before_count

        # Subsequent normal MQTT frame still ingests smoothly
        valid_payload = json.dumps(
            {"temperature": 62.5, "vibration": 3.1, "current": 24.0, "rpm": 3200.0}
        ).encode("utf-8")
        subscriber._handle_message("factory/line-a/cnc-01/telemetry", valid_payload)
        with runtime.session_factory() as session:
            after_valid = int(
                session.scalar(
                    select(func.count(TelemetryRecord.id)).where(
                        TelemetryRecord.device_id == "cnc-01"
                    )
                )
                or 0
            )
            assert after_valid == before_count + 1


# ---------------------------------------------------------------------------
# 3. External ERP / Spare Parts Streamable HTTP MCP Demo Server E2E Tests
# ---------------------------------------------------------------------------


def test_demo_external_mcp_server_protocol_tools_and_hitl_interception(tmp_path: Path) -> None:
    mcp_mod = _load_script_module("demo_external_mcp.py")
    server = mcp_mod.create_erp_mcp_server(host="127.0.0.1", port=0)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{port}/mcp"

    try:
        # 1. Full Streamable HTTP handshake via platform's real probe_external_mcp_server
        probe = probe_external_mcp_server(
            endpoint_url=endpoint,
            transport="streamable_http",
            timeout_seconds=5.0,
        )
        assert probe.ok is True, probe.message
        assert probe.status == "online"
        tool_names = [t.name for t in probe.discovered_tools]
        assert tool_names == ["check_spare_parts_stock", "reserve_spare_part"]

        # 2. Read-only tool: check_spare_parts_stock
        stock_res = invoke_external_mcp_tool(
            endpoint_url=endpoint,
            tool_name="check_spare_parts_stock",
            arguments={"device_type": "cnc_machine"},
            timeout_seconds=5.0,
        )
        structured = stock_res["structuredContent"]
        assert structured["total"] == 1
        assert structured["items"][0]["part_code"] == "BRG-7214C-P4"
        initial_qty = int(structured["items"][0]["stock_qty"])
        assert initial_qty >= 2

        # 3. Write tool direct call: reserve_spare_part
        reserve_res = invoke_external_mcp_tool(
            endpoint_url=endpoint,
            tool_name="reserve_spare_part",
            arguments={
                "part_code": "BRG-7214C-P4",
                "quantity": 2,
                "workorder_id": "wo-demo-test-001",
                "requested_by": "ops-engineer",
            },
            timeout_seconds=5.0,
        )
        rsv_data = reserve_res["structuredContent"]
        assert rsv_data["reservation_id"].startswith("RSV-")
        assert rsv_data["remaining_stock"] == initial_qty - 2

        # 4. Platform McpToolGateway HITL write interception (never hits ERP before human approval)
        cfg = Settings(
            _env_file=None,
            embedded_mqtt_broker=False,
            live_telemetry=False,
            auth_required=False,
        )
        app = create_app(
            db_url=_sqlite_url(tmp_path / "erp_hitl.db"),
            settings=cfg,
            mount_frontend=False,
        )
        with TestClient(app):
            runtime = app.state.runtime
            with runtime.session_factory() as session:
                session.add(
                    CustomMcpServer(
                        server_name="factory-erp-mcp",
                        display_name="工厂 ERP 备件库",
                        description="演示外部 ERP 备件服务",
                        transport="streamable_http",
                        endpoint_url=endpoint,
                        permission_mode="hitl_write",
                        auth_header_name="Authorization",
                        enabled=True,
                    )
                )
                session.commit()

            gateway = McpToolGateway(runtime.session_factory)
            env = gateway.call_external_tool(
                "factory-erp-mcp",
                "reserve_spare_part",
                {"part_code": "BRG-7214C-P4", "quantity": 1, "workorder_id": "wo-hitl-01"},
                caller_agent="operations",
            )
            assert env.ok is True
            assert isinstance(env.data, PendingApprovalResult)
            assert env.data.requires_human_approval is True
            assert env.data.action_type.value == "external_mcp_write"

            # Verify ERP stock was NOT decremented while awaiting approval
            stock_after = invoke_external_mcp_tool(
                endpoint_url=endpoint,
                tool_name="check_spare_parts_stock",
                arguments={"part_code": "BRG-7214C-P4"},
                timeout_seconds=5.0,
            )
            assert stock_after["structuredContent"]["items"][0]["stock_qty"] == initial_qty - 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_demo_external_mcp_server_optional_bearer_auth() -> None:
    mcp_mod = _load_script_module("demo_external_mcp.py")
    token = "erp-demo-bearer-token-2026"
    server = mcp_mod.create_erp_mcp_server(host="127.0.0.1", port=0, auth_token=token)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{port}/mcp"

    try:
        # Missing token -> raw HTTP 401
        req = urllib.request.Request(
            endpoint,
            data=json.dumps({"jsonrpc": "2.0", "id": "1", "method": "tools/list", "params": {}}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req, timeout=5.0)
        assert exc_info.value.code == 401

        # Wrong token via probe -> ok=False with 401 message
        bad_probe = probe_external_mcp_server(
            endpoint_url=endpoint,
            transport="streamable_http",
            auth_token="wrong-token",
            timeout_seconds=5.0,
        )
        assert bad_probe.ok is False
        assert "401" in bad_probe.message

        # Valid Bearer token -> 200 & discovers 2 tools
        ok_probe = probe_external_mcp_server(
            endpoint_url=endpoint,
            transport="streamable_http",
            auth_token=token,
            timeout_seconds=5.0,
        )
        assert ok_probe.ok is True, ok_probe.message
        assert len(ok_probe.discovered_tools) == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


# ---------------------------------------------------------------------------
# 4. External Device Telemetry Demo Script Pure Frame Builder Tests
# ---------------------------------------------------------------------------


def test_demo_external_device_build_telemetry_frame_normal_and_anomaly() -> None:
    dev_mod = _load_script_module("demo_external_device.py")

    # Normal sequence stays finite & healthy with 3 industrial extension metrics
    normal_frames = [
        dev_mod.build_telemetry_frame(
            i,
            10,
            device_id="cnc-01",
            line_id="line-a",
            inject_anomaly=False,
        )
        for i in range(10)
    ]
    for frame in normal_frames:
        assert frame["device_id"] == "cnc-01"
        assert frame["line_id"] == "line-a"
        assert 55.0 <= frame["temperature"] <= 68.0
        assert 2.0 <= frame["vibration"] <= 4.5
        extra = frame["extra"]
        assert set(extra.keys()) == {"oil_pressure", "bearing_temp", "coolant_flow"}
        assert all(math.isfinite(float(v)) for v in extra.values())
        # Must satisfy the real HTTP telemetry ingestion contract
        validated = HttpTelemetryIngestRequest.model_validate(
            {
                "temperature": frame["temperature"],
                "vibration": frame["vibration"],
                "current": frame["current"],
                "rpm": frame["rpm"],
                "timestamp": frame["timestamp"],
                "extra": extra,
            }
        )
        assert set(validated.resolved_extra_metrics().keys()) == {
            "oil_pressure",
            "bearing_temp",
            "coolant_flow",
        }

    # Anomaly injection ramps smoothly in the second half and crosses thresholds
    first_anom = dev_mod.build_telemetry_frame(0, 10, inject_anomaly=True)
    last_anom = dev_mod.build_telemetry_frame(9, 10, inject_anomaly=True)
    assert first_anom["temperature"] < 70.0
    assert last_anom["temperature"] > 80.0
    assert last_anom["vibration"] > 6.5
    assert last_anom["extra"]["oil_pressure"] > first_anom["extra"]["oil_pressure"] + 2.5
    assert last_anom["extra"]["bearing_temp"] > first_anom["extra"]["bearing_temp"] + 25.0
    assert last_anom["extra"]["coolant_flow"] < first_anom["extra"]["coolant_flow"] - 5.0

    # Token masker never leaks raw token
    sample_token = "indops_super_secret_device_token_999"
    masked = dev_mod.mask_device_token(sample_token)
    assert sample_token not in masked
    assert "••••" in masked

    # Non-finite --interval values (nan/inf) are rejected cleanly with exit code 2
    assert dev_mod.main(["--interval", "nan"]) == 2
    assert dev_mod.main(["--interval", "inf"]) == 2
    assert dev_mod.main(["--interval", "-1"]) == 2


# ---------------------------------------------------------------------------
# 5. PR #23 Review Red-Team Regressions (P1 Redaction & P2 Validation/Bounds)
# ---------------------------------------------------------------------------


def test_audit_logs_full_spectrum_redaction_and_escaped_json_quotes(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        embedded_mqtt_broker=False,
        live_telemetry=False,
        auth_required=True,
    )
    app = create_app(
        db_url=_sqlite_url(tmp_path / "audit_redaction_full.db"),
        settings=cfg,
        mount_frontend=False,
    )

    secret_upper_sk = "SK-UPPERCASE-KEY-778899"
    secret_api_kv = "raw_api_key_9911"
    secret_tok_kv = "plain_tok_2233"
    secret_pwd_kv = "factory_pass_4455"
    secret_xdev = "dev_secret_6677"
    secret_basic = "dXNlcjpzZWNyZXRwYXNz"
    secret_url_pass = "url_secret_8899"
    secret_escaped_head = "headSecret111"
    secret_escaped_tail = "tailSecret999"

    # Unit check on redact_secret directly (no double bracket regression on token=indops_...)
    assert redact_secret("token=indops_secret_12345 failed") == "token=[REDACTED] failed"
    assert redact_secret(f"url=https://ops:{secret_url_pass}@erp.local/mcp") == (
        "url=https://ops:[REDACTED]@erp.local/mcp"
    )
    assert secret_upper_sk not in redact_secret(f"Authorization error for {secret_upper_sk}")

    with TestClient(app) as client:
        runtime = app.state.runtime
        with runtime.session_factory() as session:
            session.add(
                AuditLog(
                    trace_id="trace-redact-full",
                    server_name="factory-erp-mcp",
                    caller_agent="operations",
                    tool_name="probe_external",
                    arguments_json=json.dumps(
                        {
                            "password": f'{secret_escaped_head}"middle"{secret_escaped_tail}',
                            "note": "safe-context",
                            "raw_uri": f"https://opsuser:{secret_url_pass}@erp.internal:8765/mcp",
                            "kv_blob": (
                                f"api_key={secret_api_kv}&token={secret_tok_kv};"
                                f"password={secret_pwd_kv} X-Device-Token: {secret_xdev}"
                            ),
                        },
                        ensure_ascii=False,
                    ),
                    ok=False,
                    error_message=(
                        f"Auth failed with {secret_upper_sk}, Authorization: Basic {secret_basic}, "
                        f"https://opsuser:{secret_url_pass}@erp.internal:8765/mcp, "
                        f"api_key={secret_api_kv}, token={secret_tok_kv}, "
                        f"password={secret_pwd_kv}, X-Device-Token: {secret_xdev}"
                    ),
                    latency_ms=15.0,
                    created_at=utc_now(),
                )
            )
            session.commit()

        admin_headers, _ = _login_headers(client, "admin", "admin123")
        resp = client.get("/api/audit-logs", headers=admin_headers)
        assert resp.status_code == 200, resp.text
        raw_text = resp.text

        for secret in (
            secret_upper_sk,
            secret_api_kv,
            secret_tok_kv,
            secret_pwd_kv,
            secret_xdev,
            secret_basic,
            secret_url_pass,
            secret_escaped_head,
            secret_escaped_tail,
        ):
            assert secret not in raw_text, f"Secret leaked in /api/audit-logs response: {secret}"

        parsed = AuditLogListResponse.model_validate(resp.json())
        item = next(it for it in parsed.items if it.trace_id == "trace-redact-full")
        assert "safe-context" in item.args_summary
        assert '"password": "[REDACTED]"' in item.args_summary
        assert "[REDACTED]]" not in raw_text


def test_audit_logs_fail_closed_status_enum_and_nul_byte_rejection(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        embedded_mqtt_broker=False,
        live_telemetry=False,
        auth_required=True,
    )
    app = create_app(
        db_url=_sqlite_url(tmp_path / "audit_enum_nul.db"),
        settings=cfg,
        mount_frontend=False,
    )

    with TestClient(app) as client:
        admin_headers, _ = _login_headers(client, "admin", "admin123")

        # Invalid status enum -> 422 VALIDATION_ERROR
        r_bad_status = client.get(
            "/api/audit-logs",
            params={"status": "invalid_enum"},
            headers=admin_headers,
        )
        assert r_bad_status.status_code == 422, r_bad_status.text
        assert ApiErrorResponse.model_validate(r_bad_status.json()).error_code == "VALIDATION_ERROR"

        # Case-insensitive valid status still succeeds
        r_ok_status = client.get(
            "/api/audit-logs",
            params={"status": "  SUCCESS  "},
            headers=admin_headers,
        )
        assert r_ok_status.status_code == 200

        # NUL byte in any string filter parameter -> 422 VALIDATION_ERROR
        for param_name in ("server_name", "tool_name", "caller_agent", "status", "keyword"):
            r_nul = client.get(
                "/api/audit-logs",
                params={param_name: "abc\x00def"},
                headers=admin_headers,
            )
            assert r_nul.status_code == 422, f"Expected 422 for NUL in {param_name}"
            assert ApiErrorResponse.model_validate(r_nul.json()).error_code == "VALIDATION_ERROR"


def test_demo_external_mcp_rejects_non_string_args_without_leaking_stock() -> None:
    mcp_mod = _load_script_module("demo_external_mcp.py")
    assert getattr(mcp_mod._ErpMcpRequestHandler, "timeout", None) == 10

    server = mcp_mod.create_erp_mcp_server(host="127.0.0.1", port=0)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{port}/mcp"

    def _post_rpc(payload: dict[str, object]) -> dict[str, object]:
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            assert resp.status == 200
            return json.loads(resp.read().decode("utf-8"))

    try:
        # Read initial stock of BRG-7214C-P4
        init_stock = invoke_external_mcp_tool(
            endpoint_url=endpoint,
            tool_name="check_spare_parts_stock",
            arguments={"part_code": "BRG-7214C-P4"},
            timeout_seconds=5.0,
        )
        before_qty = int(init_stock["structuredContent"]["items"][0]["stock_qty"])

        # 1. check_spare_parts_stock with non-string part_code -> JSON-RPC -32602
        bad_check = _post_rpc(
            {
                "jsonrpc": "2.0",
                "id": "bad-check-1",
                "method": "tools/call",
                "params": {
                    "name": "check_spare_parts_stock",
                    "arguments": {"part_code": 12345},
                },
            }
        )
        assert isinstance(bad_check.get("error"), dict)
        assert bad_check["error"]["code"] == -32602

        # 2. reserve_spare_part with non-string workorder_id -> -32602 AND stock unchanged
        bad_reserve_wo = _post_rpc(
            {
                "jsonrpc": "2.0",
                "id": "bad-rsv-1",
                "method": "tools/call",
                "params": {
                    "name": "reserve_spare_part",
                    "arguments": {
                        "part_code": "BRG-7214C-P4",
                        "quantity": 1,
                        "workorder_id": 999,
                    },
                },
            }
        )
        assert isinstance(bad_reserve_wo.get("error"), dict)
        assert bad_reserve_wo["error"]["code"] == -32602

        # 3. reserve_spare_part with non-string part_code / requested_by -> -32602
        for bad_args in (
            {"part_code": 12345, "quantity": 1},
            {"part_code": "BRG-7214C-P4", "quantity": 1, "requested_by": ["bad"]},
        ):
            bad_rsv = _post_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": "bad-rsv-2",
                    "method": "tools/call",
                    "params": {"name": "reserve_spare_part", "arguments": bad_args},
                }
            )
            assert isinstance(bad_rsv.get("error"), dict)
            assert bad_rsv["error"]["code"] == -32602

        # Verify zero stock leakage after all rejected reserve calls
        after_stock = invoke_external_mcp_tool(
            endpoint_url=endpoint,
            tool_name="check_spare_parts_stock",
            arguments={"part_code": "BRG-7214C-P4"},
            timeout_seconds=5.0,
        )
        assert int(after_stock["structuredContent"]["items"][0]["stock_qty"]) == before_qty
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)
