"""外部工厂 ERP / 备件库 Streamable HTTP MCP Server 现场演示脚本。

用途：
- 基于 Python 标准库 ``http.server.ThreadingHTTPServer`` 实现严格合规的
  Streamable HTTP MCP JSON-RPC 2.0 服务端（默认监听 ``127.0.0.1:8765/mcp``）；
- 完整支持 ``initialize``、``notifications/initialized``、``tools/list``、``tools/call`` 握手；
- 提供 2 个贴合工业设备运维场景的外部 ERP 备件工具：
  1. ``check_spare_parts_stock``（只读查询工厂备件库存、仓位与安全库存预警）；
  2. ``reserve_spare_part``（写操作：锁定/预留维修领料备件，在平台以 ``hitl_write`` 接入时
     自动触发 HITL 人工审批拦截演示）；
- 支持可选 ``--auth-token`` Bearer 鉴权（常量时间校验，绝不在日志打印明文密钥）。

示例：
    .\\.venv\\Scripts\\python.exe scripts\\demo_external_mcp.py --port 8765
    .\\.venv\\Scripts\\python.exe scripts\\demo_external_mcp.py --port 8765 --auth-token demo-erp-token
"""

from __future__ import annotations

import argparse
import copy
import hmac
import json
import os
import threading
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Final

MCP_PROTOCOL_VERSION: Final[str] = "2025-03-26"
MAX_REQUEST_BODY_BYTES: Final[int] = 1_048_576  # 1 MiB

# 工厂 ERP 备件台账初始数据（每次创建服务器独立深拷贝，避免测试间状态串扰）
_INITIAL_SPARE_PARTS: Final[list[dict[str, Any]]] = [
    {
        "part_code": "BRG-7214C-P4",
        "part_name": "CNC 主轴精密角接触球轴承 (7214C/P4)",
        "device_type": "cnc_machine",
        "warehouse_bin": "A区-02架-03层",
        "stock_qty": 6,
        "safety_stock": 4,
        "unit": "套",
        "unit_price_cny": 1280.0,
        "lead_time_days": 5,
    },
    {
        "part_code": "SEAL-PUMP-45M",
        "part_name": "液压泵机械密封组件 (耐高温氟橡胶)",
        "device_type": "hydraulic_pump",
        "warehouse_bin": "B区-01架-02层",
        "stock_qty": 2,
        "safety_stock": 3,
        "unit": "套",
        "unit_price_cny": 460.0,
        "lead_time_days": 3,
    },
    {
        "part_code": "BELT-HTD-8M-1120",
        "part_name": "伺服传送带高强度同步皮带 (HTD-8M)",
        "device_type": "conveyor_drive",
        "warehouse_bin": "C区-04架-01层",
        "stock_qty": 9,
        "safety_stock": 4,
        "unit": "条",
        "unit_price_cny": 215.0,
        "lead_time_days": 2,
    },
    {
        "part_code": "FAN-MOTOR-160L",
        "part_name": "三相异步电机强制散热风扇总成",
        "device_type": "induction_motor",
        "warehouse_bin": "A区-05架-01层",
        "stock_qty": 3,
        "safety_stock": 3,
        "unit": "台",
        "unit_price_cny": 340.0,
        "lead_time_days": 4,
    },
    {
        "part_code": "FILT-COMP-3IN1",
        "part_name": "螺杆空压机三滤保养包（空滤/油滤/油分芯）",
        "device_type": "air_compressor",
        "warehouse_bin": "D区-01架-04层",
        "stock_qty": 5,
        "safety_stock": 2,
        "unit": "套",
        "unit_price_cny": 890.0,
        "lead_time_days": 3,
    },
]

_TOOL_DEFINITIONS: Final[list[dict[str, Any]]] = [
    {
        "name": "check_spare_parts_stock",
        "description": (
            "[只读查询] 按备件编码 (part_code) 或设备类型 (device_type) 查询工厂 ERP 备件库实时库存、"
            "仓位货架、安全库存阈值与缺货预警。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "part_code": {
                    "type": "string",
                    "description": "可选备件编码，例如 BRG-7214C-P4 / SEAL-PUMP-45M / BELT-HTD-8M-1120",
                },
                "device_type": {
                    "type": "string",
                    "description": "可选设备类型，例如 cnc_machine / hydraulic_pump / conveyor_drive / induction_motor / air_compressor",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "reserve_spare_part",
        "description": (
            "[写操作 / 需 HITL 人工审批] 为维修工单在工厂 ERP 备件库锁定并预留指定数量的备件库存，"
            "生成领料预留单号并扣减可用库存。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "part_code": {
                    "type": "string",
                    "description": "目标备件编码，例如 BRG-7214C-P4",
                },
                "quantity": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "description": "预留领料数量（正整数，1..50）",
                },
                "workorder_id": {
                    "type": "string",
                    "description": "关联维修工单号，例如 wo-20261224-001",
                },
                "requested_by": {
                    "type": "string",
                    "description": "领料申请人或智能体标识",
                },
            },
            "required": ["part_code", "quantity"],
            "additionalProperties": False,
        },
    },
]


class ErpSparePartsState:
    """线程安全的工厂 ERP 备件库存与预留记录内存状态。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._parts: dict[str, dict[str, Any]] = {
            item["part_code"]: copy.deepcopy(item) for item in _INITIAL_SPARE_PARTS
        }
        self._reservations: list[dict[str, Any]] = []

    @staticmethod
    def _validate_optional_str(value: Any, field_name: str) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError(  # noqa: TRY004 - unified ValueError contract for MCP -32602 validation
                f"参数 {field_name} 必须为字符串类型。"
            )
        return value.strip()

    def check_stock(
        self,
        *,
        part_code: Any = None,
        device_type: Any = None,
    ) -> dict[str, Any]:
        code_filter = self._validate_optional_str(part_code, "part_code").upper()
        type_filter = self._validate_optional_str(device_type, "device_type").lower()
        with self._lock:
            matched: list[dict[str, Any]] = []
            for item in self._parts.values():
                if code_filter and item["part_code"].upper() != code_filter:
                    continue
                if type_filter and item["device_type"].lower() != type_filter:
                    continue
                entry = copy.deepcopy(item)
                entry["low_stock_alert"] = entry["stock_qty"] <= entry["safety_stock"]
                matched.append(entry)

        low_stock_count = sum(1 for item in matched if item["low_stock_alert"])
        summary = (
            f"共查到 {len(matched)} 项工厂 ERP 备件记录（其中 {low_stock_count} 项触发安全库存预警）。"
            if matched
            else "未在 ERP 备件库中找到匹配的备件记录。"
        )
        return {
            "summary": summary,
            "total": len(matched),
            "low_stock_count": low_stock_count,
            "items": matched,
        }

    def reserve_part(
        self,
        *,
        part_code: Any,
        quantity: Any,
        workorder_id: Any = None,
        requested_by: Any = None,
    ) -> dict[str, Any]:
        # 在加锁与扣减库存之前完成全部参数类型及范围校验，杜绝先扣库存后报错导致的库存泄露
        code_key = self._validate_optional_str(part_code, "part_code").upper()
        if not code_key:
            raise ValueError("参数 part_code 不能为空。")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1 or quantity > 50:
            raise ValueError("参数 quantity 必须为 1..50 之间的正整数。")
        clean_workorder_id = (
            self._validate_optional_str(workorder_id, "workorder_id") or "unassigned"
        )
        clean_requested_by = (
            self._validate_optional_str(requested_by, "requested_by") or "ind-ops-mas"
        )

        with self._lock:
            item = self._parts.get(code_key)
            if item is None:
                raise LookupError(f"备件编码 '{code_key}' 不存在。")
            if item["stock_qty"] < quantity:
                raise ValueError(
                    f"备件 '{code_key}'（{item['part_name']}）库存不足："
                    f"当前仅剩 {item['stock_qty']} {item['unit']}，请求预留 {quantity} {item['unit']}。"
                )
            item["stock_qty"] -= quantity
            remaining = int(item["stock_qty"])
            reservation = {
                "reservation_id": f"RSV-{uuid.uuid4().hex[:8].upper()}",
                "part_code": code_key,
                "part_name": item["part_name"],
                "quantity": quantity,
                "unit": item["unit"],
                "warehouse_bin": item["warehouse_bin"],
                "remaining_stock": remaining,
                "low_stock_alert": remaining <= item["safety_stock"],
                "workorder_id": clean_workorder_id,
                "requested_by": clean_requested_by,
                "reserved_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            }
            self._reservations.append(reservation)
            return reservation


class ErpMcpHttpServer(ThreadingHTTPServer):
    """绑定 ERP 状态与可选 Bearer 鉴权令牌的 Streamable HTTP MCP 服务端。"""

    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        auth_token: str | None = None,
    ) -> None:
        self.erp_state = ErpSparePartsState()
        self.auth_token = (auth_token or "").strip() or None
        super().__init__(server_address, _ErpMcpRequestHandler)


class _ErpMcpRequestHandler(BaseHTTPRequestHandler):
    """Streamable HTTP MCP JSON-RPC 2.0 请求处理器。"""

    server: ErpMcpHttpServer
    timeout = 10

    def log_message(self, format: str, *args: Any) -> None:
        # 静默标准库默认 stderr 访问日志，避免干扰演示与 pytest 输出
        return

    def _send_json(
        self,
        status_code: int,
        payload: dict[str, Any] | None,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = (
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if payload is not None
            else b""
        )
        self.send_response(status_code)
        if payload is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _check_auth(self) -> bool:
        expected = self.server.auth_token
        if not expected:
            return True
        auth_header = (self.headers.get("Authorization") or "").strip()
        parts = auth_header.split(" ", 1)
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return False
        return hmac.compare_digest(parts[1].strip().encode("utf-8"), expected.encode("utf-8"))

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in ("/health", "/"):
            self._send_json(
                200,
                {
                    "ok": True,
                    "service": "factory-erp-spare-parts-mcp",
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "endpoint": "/mcp",
                    "auth_enabled": bool(self.server.auth_token),
                },
            )
            return
        if path in ("/mcp", "/mcp/"):
            self._send_json(
                405,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Method Not Allowed: use POST /mcp."},
                },
            )
            return
        self._send_json(404, {"ok": False, "message": f"Unknown path: {path}"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path not in ("/mcp", "/mcp/"):
            self._send_json(404, {"ok": False, "message": f"Unknown MCP endpoint: {path}"})
            return

        if not self._check_auth():
            self._send_json(
                401,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {
                        "code": -32001,
                        "message": "Unauthorized: invalid or missing Bearer token.",
                    },
                },
            )
            return

        try:
            content_len = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(
                400,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Invalid Content-Length header."},
                },
            )
            return

        if content_len < 0 or content_len > MAX_REQUEST_BODY_BYTES:
            self._send_json(
                413,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Request body exceeds 1 MiB limit."},
                },
            )
            return

        raw_body = self.rfile.read(content_len) if content_len > 0 else b""
        try:
            message = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            self._send_json(
                400,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                },
            )
            return

        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            self._send_json(
                400,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request object."},
                },
            )
            return

        req_id = message.get("id")
        method = message.get("method")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}

        if method == "initialize":
            session_id = f"erp-sess-{uuid.uuid4().hex[:12]}"
            self._send_json(
                200,
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {
                            "name": "factory-erp-spare-parts-mcp",
                            "version": "1.0.0",
                        },
                    },
                },
                extra_headers={"Mcp-Session-Id": session_id},
            )
            return

        if method == "notifications/initialized":
            self._send_json(202, None)
            return

        if method == "tools/list":
            self._send_json(
                200,
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"tools": copy.deepcopy(_TOOL_DEFINITIONS)},
                },
            )
            return

        if method == "tools/call":
            tool_name = str(params.get("name") or "").strip()
            arguments = params.get("arguments")
            args_dict = arguments if isinstance(arguments, dict) else {}
            self._handle_tool_call(req_id=req_id, tool_name=tool_name, arguments=args_dict)
            return

        self._send_json(
            200,
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            },
        )

    def _handle_tool_call(
        self,
        *,
        req_id: Any,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> None:
        if tool_name == "check_spare_parts_stock":
            try:
                data = self.server.erp_state.check_stock(
                    part_code=arguments.get("part_code"),
                    device_type=arguments.get("device_type"),
                )
            except ValueError as exc:
                self._send_json(
                    200,
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32602, "message": str(exc)},
                    },
                )
                return
            self._send_json(
                200,
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(data, ensure_ascii=False),
                            }
                        ],
                        "structuredContent": data,
                        "isError": False,
                    },
                },
            )
            return

        if tool_name == "reserve_spare_part":
            try:
                reservation = self.server.erp_state.reserve_part(
                    part_code=arguments.get("part_code"),
                    quantity=arguments.get("quantity", 0),
                    workorder_id=arguments.get("workorder_id"),
                    requested_by=arguments.get("requested_by"),
                )
            except (ValueError, LookupError) as exc:
                self._send_json(
                    200,
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32602, "message": str(exc)},
                    },
                )
                return

            self._send_json(
                200,
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": (
                                    f"已成功预留备件 {reservation['part_code']} × {reservation['quantity']}"
                                    f"{reservation['unit']}（预留单号 {reservation['reservation_id']}，"
                                    f"仓位 {reservation['warehouse_bin']}，剩余库存 {reservation['remaining_stock']}）。"
                                ),
                            }
                        ],
                        "structuredContent": reservation,
                        "isError": False,
                    },
                },
            )
            return

        self._send_json(
            200,
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": f"Unknown tool: {tool_name}"},
            },
        )


def create_erp_mcp_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    auth_token: str | None = None,
) -> ErpMcpHttpServer:
    """创建可复用的工厂 ERP / 备件库 Streamable HTTP MCP 服务端实例（支持 port=0 临时端口测试）。"""
    return ErpMcpHttpServer((host, int(port)), auth_token=auth_token)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="工厂 ERP / 备件库 Streamable HTTP MCP Server 演示脚本。"
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="绑定监听主机（默认安全绑定 127.0.0.1）。",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="绑定监听端口（默认：8765）。",
    )
    parser.add_argument(
        "--auth-token",
        default="",
        help="可选 Bearer 鉴权令牌（也可通过 IND_OPS_DEMO_MCP_TOKEN 环境变量传入）。",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    token = (args.auth_token or os.environ.get("IND_OPS_DEMO_MCP_TOKEN", "")).strip() or None
    server = create_erp_mcp_server(host=args.host, port=args.port, auth_token=token)
    bound_host, bound_port = server.server_address[:2]

    print("============================================================")
    print("  ind-ops-mas | 外部工厂 ERP / 备件库 MCP Server 演示服务")
    print("============================================================")
    print(f"  MCP 端点  : http://{bound_host}:{bound_port}/mcp")
    print(f"  传输协议  : streamable_http (MCP JSON-RPC 2.0 / {MCP_PROTOCOL_VERSION})")
    print(f"  鉴权模式  : {'Bearer Token 已启用' if token else '免鉴权（仅限本机演示）'}")
    print("  暴露工具  :")
    print("    1. check_spare_parts_stock  — 只读查询工厂备件库实时库存与缺货预警")
    print("    2. reserve_spare_part       — [写操作] 预留维修备件（配合 hitl_write 触发人工审批）")
    print("  平台接入提示：在「MCP 服务与大模型扩展」页点击「接入外部 MCP」，填入上述端点即可探活。")
    print("  按 Ctrl+C 停止服务。")
    print("------------------------------------------------------------")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[停止] 正在关闭外部 ERP MCP Server...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
