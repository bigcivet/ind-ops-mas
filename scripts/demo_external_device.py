"""外部真实工业传感器模拟推流演示脚本（支持 HTTP Push 与 MQTT 3.1.1 双协议）。

用途：
- 现场毕业答辩一键模拟外部 PLC / 工业边缘网关向 ind-ops-mas 推送实时遥测帧；
- 携带 4 个核心指标（temperature / vibration / current / rpm）与 3 个真实工业扩展物模型指标
  （oil_pressure 液压油压、bearing_temp 轴承温度、coolant_flow 冷却液流量），实时演示
  「轨道 A 自动发现扩展曲线 Tab + 越限告警联动」；
- 零额外第三方依赖，Windows PowerShell 5.1 + .venv 开箱即用。

示例（HTTP 推流 + 后半段故障注入）：
    .\\.venv\\Scripts\\python.exe scripts\\demo_external_device.py `
        --mode http --device-id cnc-01 --token <设备Token> --count 12 --interval 1.5 --inject-anomaly

示例（MQTT 推流直连内嵌 Broker）：
    .\\.venv\\Scripts\\python.exe scripts\\demo_external_device.py `
        --mode mqtt --device-id cnc-01 --line-id line-a --count 12 --interval 1.5 --inject-anomaly
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final

_MAX_HTTP_RESPONSE_BYTES: Final[int] = 65_536

# 允许直接通过 `python scripts/demo_external_device.py` 运行（自动定位 src/）
_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
if _SRC_DIR.is_dir() and str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))


def mask_device_token(token: str | None) -> str:
    """对设备 Token 脱敏，仅保留安全前后缀，绝不在终端打印完整凭据。"""
    cleaned = (token or "").strip()
    if not cleaned:
        return "<未提供>"
    if len(cleaned) <= 6:
        return "••••"
    return f"{cleaned[:3]}••••{cleaned[-3:]}"


def build_telemetry_frame(
    step_index: int,
    total_steps: int,
    *,
    device_id: str = "cnc-01",
    line_id: str = "line-a",
    inject_anomaly: bool = False,
    timestamp: datetime | None = None,
) -> dict[str, Any]:
    """构建单帧标准工业遥测载荷（4 项核心指标 + 3 项扩展物模型指标）。

    纯函数设计，便于单元测试直接导入校验正常态与异常爬升态数值特征。
    """
    safe_total = max(1, int(total_steps))
    safe_step = max(0, int(step_index))
    ts = timestamp or datetime.now(timezone.utc)
    phase = safe_step * 0.65

    # 平稳基线（正常运行区间）
    temperature = 61.5 + 1.8 * math.sin(phase)
    vibration = 3.10 + 0.28 * math.cos(phase * 0.9)
    current = 24.8 + 1.1 * math.sin(phase * 0.7 + 0.4)
    rpm = 3180.0 + 35.0 * math.cos(phase * 0.5)

    # 3 项工业扩展物模型指标（与 ind_ops_mas.thing_model 工业词典原生对齐）
    oil_pressure = 6.30 + 0.15 * math.sin(phase * 0.8)  # MPa 液压油压（正常 ~6.3 MPa）
    bearing_temp = 55.2 + 1.2 * math.cos(phase * 0.6)  # °C 轴承温度（正常 ~55 °C）
    coolant_flow = 18.6 + 0.4 * math.sin(phase * 0.5 + 0.8)  # L/min 冷却液流量（正常 ~18.6 L/min）

    # 异常注入：在后半段平滑爬升，逐步突破设备主轴温度、轴承温度与液压油压阈值
    anomaly_start = safe_total // 2
    if inject_anomaly and safe_step >= anomaly_start:
        ramp_steps = max(1, safe_total - anomaly_start)
        progress = min(1.0, float(safe_step - anomaly_start + 1) / float(ramp_steps))
        # 平滑 S 曲线因子，让前端折线图呈现真实温升/失压趋势
        smooth = progress * progress * (3.0 - 2.0 * progress)
        temperature += 24.0 * smooth  # 61.5 -> ~85.5 °C（突破 75°C 阈值）
        vibration += 4.2 * smooth  # 3.1 -> ~7.3 mm/s（突破 6.0 mm/s 阈值）
        current += 9.5 * smooth  # 24.8 -> ~34.3 A
        rpm -= 260.0 * smooth  # 轻度负载拖拽降速
        oil_pressure += 3.8 * smooth  # 6.3 -> ~10.1 MPa（油压异常升高）
        bearing_temp += 34.0 * smooth  # 55.2 -> ~89.2 °C（轴承过温）
        coolant_flow -= 8.4 * smooth  # 18.6 -> ~10.2 L/min（冷却液流量衰减）

    return {
        "device_id": device_id,
        "line_id": line_id,
        "timestamp": ts.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "temperature": round(temperature, 2),
        "vibration": round(vibration, 2),
        "current": round(current, 2),
        "rpm": round(max(0.0, rpm), 1),
        "extra": {
            "oil_pressure": round(oil_pressure, 2),
            "bearing_temp": round(bearing_temp, 2),
            "coolant_flow": round(max(0.0, coolant_flow), 2),
        },
    }


def _push_http_frame(
    *,
    base_url: str,
    device_id: str,
    token: str,
    frame: dict[str, Any],
    timeout_seconds: float = 5.0,
) -> tuple[int, dict[str, Any]]:
    endpoint = f"{base_url.rstrip('/')}/api/ingest/http/{urllib.parse.quote(device_id, safe='')}"
    http_body = {
        "temperature": frame["temperature"],
        "vibration": frame["vibration"],
        "current": frame["current"],
        "rpm": frame["rpm"],
        "timestamp": frame["timestamp"],
        "extra": frame["extra"],
    }
    raw_bytes = json.dumps(http_body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=raw_bytes,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Device-Token": token,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            status_code = int(getattr(resp, "status", 200))
            body_text = resp.read(_MAX_HTTP_RESPONSE_BYTES).decode("utf-8", errors="replace")
            parsed = json.loads(body_text) if body_text.strip() else {}
            return status_code, parsed if isinstance(parsed, dict) else {"raw": parsed}
    except urllib.error.HTTPError as exc:
        body_text = ""
        if exc.fp is not None:
            body_text = exc.fp.read(_MAX_HTTP_RESPONSE_BYTES).decode("utf-8", errors="replace")
        try:
            parsed = json.loads(body_text) if body_text.strip() else {}
        except ValueError:
            parsed = {"message": body_text[:300]}
        return int(exc.code), parsed if isinstance(parsed, dict) else {"message": str(parsed)}


def _run_http_demo(args: argparse.Namespace) -> int:
    token = (args.token or os.environ.get("IND_OPS_DEVICE_TOKEN", "")).strip()
    if not token:
        print(
            "[错误] HTTP 推流模式必须提供设备接入令牌（--token <token> 或环境变量 IND_OPS_DEVICE_TOKEN）。\n"
            "       请在 Web 控制台 -> 设备监控 -> 点击设备「接入凭据」复制 X-Device-Token。"
        )
        return 2

    print("============================================================")
    print("  ind-ops-mas | 外部工业传感器 HTTP 实时推流演示")
    print("============================================================")
    print(f"  目标接口 : {args.base_url.rstrip('/')}/api/ingest/http/{args.device_id}")
    print(f"  设备标识 : {args.device_id}（产线 {args.line_id}）")
    print(f"  认证凭据 : {mask_device_token(token)}（已脱敏）")
    print(
        f"  推流计划 : 共 {args.count} 帧，间隔 {args.interval:.1f}s，"
        f"异常注入={'开启（后半段平滑爬升）' if args.inject_anomaly else '关闭（平稳运行）'}"
    )
    print("  扩展物模型: oil_pressure(液压油压) / bearing_temp(轴承温度) / coolant_flow(冷却液流量)")
    print("------------------------------------------------------------")

    succeeded = 0
    for idx in range(args.count):
        frame = build_telemetry_frame(
            idx,
            args.count,
            device_id=args.device_id,
            line_id=args.line_id,
            inject_anomaly=args.inject_anomaly,
        )
        extra = frame["extra"]
        try:
            status_code, resp = _push_http_frame(
                base_url=args.base_url,
                device_id=args.device_id,
                token=token,
                frame=frame,
                timeout_seconds=5.0,
            )
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            print(f"[{idx + 1:02d}/{args.count:02d}] 网络连接失败：{exc}")
            return 1

        if 200 <= status_code < 300:
            succeeded += 1
            health = resp.get("health_score", "-")
            dev_status = resp.get("device_status", "-")
            anomaly_tag = "⚠ 异常越限" if resp.get("is_anomaly") else "正常"
            alerts_new = len(resp.get("alerts_created") or [])
            alerts_upd = len(resp.get("alerts_updated") or [])
            print(
                f"[{idx + 1:02d}/{args.count:02d}] HTTP {status_code} | "
                f"温度={frame['temperature']:.1f}°C 振动={frame['vibration']:.2f}mm/s | "
                f"油压={extra['oil_pressure']:.2f}MPa 轴温={extra['bearing_temp']:.1f}°C "
                f"冷却液={extra['coolant_flow']:.1f}L/m | "
                f"健康分={health} 状态={dev_status} ({anomaly_tag}, 新告警={alerts_new}/更新={alerts_upd})"
            )
        else:
            err_msg = resp.get("message") or str(resp)
            print(f"[{idx + 1:02d}/{args.count:02d}] HTTP {status_code} 拒绝：{err_msg}")
            if status_code in (401, 404):
                return 1

        if idx + 1 < args.count and args.interval > 0:
            time.sleep(args.interval)

    print("------------------------------------------------------------")
    print(f"[完成] HTTP 推流结束：成功 {succeeded}/{args.count} 帧。可在设备监控页查看自动发现的扩展曲线 Tab。")
    return 0 if succeeded == args.count else 1


def _run_mqtt_demo(args: argparse.Namespace) -> int:
    from ind_ops_mas.mqtt.broker import SimpleMqttClient

    topic = args.topic or f"factory/{args.line_id}/{args.device_id}/telemetry"

    print("============================================================")
    print("  ind-ops-mas | 外部工业传感器 MQTT 3.1.1 实时推流演示")
    print("============================================================")
    print(f"  Broker   : {args.mqtt_host}:{args.mqtt_port}")
    print(f"  发布主题 : {topic}")
    print(f"  设备标识 : {args.device_id}（产线 {args.line_id}）")
    print(
        f"  推流计划 : 共 {args.count} 帧，间隔 {args.interval:.1f}s，"
        f"异常注入={'开启（后半段平滑爬升）' if args.inject_anomaly else '关闭（平稳运行）'}"
    )
    print("  扩展物模型: oil_pressure(液压油压) / bearing_temp(轴承温度) / coolant_flow(冷却液流量)")
    print("------------------------------------------------------------")

    client = SimpleMqttClient(client_id=f"demo-sensor-{args.device_id}")
    try:
        client.connect(args.mqtt_host, args.mqtt_port, timeout=5.0)
    except Exception as exc:  # noqa: BLE001
        print(
            f"[错误] 无法连接到 MQTT Broker ({args.mqtt_host}:{args.mqtt_port})：{exc}\n"
            "       请先确认 ind-ops-mas 后端已启动并开启内嵌 MQTT Broker。"
        )
        return 1

    sent = 0
    try:
        for idx in range(args.count):
            frame = build_telemetry_frame(
                idx,
                args.count,
                device_id=args.device_id,
                line_id=args.line_id,
                inject_anomaly=args.inject_anomaly,
            )
            extra = frame["extra"]
            payload_str = json.dumps(frame, ensure_ascii=False)
            client.publish(topic, payload_str, qos=1, timeout=3.0)
            sent += 1
            print(
                f"[{idx + 1:02d}/{args.count:02d}] MQTT PUBACK | "
                f"温度={frame['temperature']:.1f}°C 振动={frame['vibration']:.2f}mm/s | "
                f"油压={extra['oil_pressure']:.2f}MPa 轴温={extra['bearing_temp']:.1f}°C "
                f"冷却液={extra['coolant_flow']:.1f}L/m"
            )
            if idx + 1 < args.count and args.interval > 0:
                time.sleep(args.interval)
    finally:
        client.disconnect()

    print("------------------------------------------------------------")
    print(f"[完成] MQTT 推流结束：已发布 {sent}/{args.count} 帧。可在设备监控页查看扩展物模型动态曲线。")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="ind-ops-mas 外部工业传感器模拟推流脚本（支持 HTTP Push 与 MQTT 3.1.1）。"
    )
    parser.add_argument(
        "--mode",
        choices=("http", "mqtt"),
        default="http",
        help="推流协议模式：http 或 mqtt（默认：http）。",
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8000",
        help="ind-ops-mas FastAPI 服务地址（默认：http://127.0.0.1:8000）。",
    )
    parser.add_argument(
        "--mqtt-host",
        default="127.0.0.1",
        help="MQTT Broker 主机地址（默认：127.0.0.1）。",
    )
    parser.add_argument(
        "--mqtt-port",
        type=int,
        default=1883,
        help="MQTT Broker 端口（默认：1883）。",
    )
    parser.add_argument(
        "--device-id",
        default="cnc-01",
        help="目标设备 ID（默认：cnc-01）。",
    )
    parser.add_argument(
        "--line-id",
        default="line-a",
        help="设备所属产线 ID（默认：line-a）。",
    )
    parser.add_argument(
        "--topic",
        default=None,
        help="可选自定义 MQTT 主题（默认：factory/{line_id}/{device_id}/telemetry）。",
    )
    parser.add_argument(
        "--token",
        default="",
        help="HTTP 模式设备接入令牌 X-Device-Token（也可通过 IND_OPS_DEVICE_TOKEN 环境变量传入）。",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=10,
        help="推送总帧数（默认：10）。",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=2.0,
        help="帧间发送间隔秒数（默认：2.0）。",
    )
    parser.add_argument(
        "--inject-anomaly",
        action="store_true",
        help="在后半段平滑注入主轴过温/液压油压升高/轴承过温/冷却液衰减故障。",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.count < 1:
        print("[错误] --count 必须 >= 1。")
        return 2
    if not math.isfinite(args.interval) or args.interval < 0:
        print("[错误] --interval 必须为非负有限数值。")
        return 2
    if args.mode == "mqtt":
        return _run_mqtt_demo(args)
    return _run_http_demo(args)


if __name__ == "__main__":
    raise SystemExit(main())
