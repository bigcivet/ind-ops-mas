# MQTT 主题与载荷契约规范（MQTT Spec）

> 对应代码实现：[mqtt.py](../../src/ind_ops_mas/contracts/mqtt.py)
> 适用分支：`feat/mqtt-mcp`（仿真器与 Broker 订阅入库）

## 1. 主题命名规范

所有设备侧 MQTT 消息必须遵循统一的五段式主题结构：

| 通道 | 主题模板 | 说明 |
| --- | --- | --- |
| 遥测时序 | `factory/{line_id}/device/{device_id}/telemetry` | 周期性传感器采样与健康度评分 |
| 设备状态 | `factory/{line_id}/device/{device_id}/status` | 设备运行态变更与在线心跳 |
| 告警事件 | `factory/{line_id}/device/{device_id}/alert` | 阈值越限或异常检测触发的实时告警 |

### 标识符正则约束

- `line_id`：`^[a-z0-9][a-z0-9_-]{1,31}$`（如 `line-a`、`line_01`）
- `device_id`：`^[a-z0-9][a-z0-9_-]{1,63}$`（如 `cnc-01`、`pump-01`）
- 发布端与订阅端统一调用辅助函数 `build_mqtt_topic(line_id, device_id, channel)` 与 `parse_mqtt_topic(topic)`，禁止手拼主题字符串，解析函数严格拦截 `+`/`#` 通配符及非法段数。

## 2. 载荷模型（Pydantic v2，`extra="forbid"`, `allow_inf_nan=False`）

### 2.1 `TelemetryPayload`

```json
{
  "device_id": "cnc-01",
  "line_id": "line-a",
  "ts": "2026-12-22T08:00:00Z",
  "temperature": 68.4,
  "vibration": 4.2,
  "current": 31.5,
  "rpm": 3200.0,
  "health_score": 91.5,
  "is_anomaly": false
}
```

| 字段 | 类型 | 物理量合法范围 | 说明 |
| --- | --- | --- | --- |
| `device_id` | `str` | 匹配 `DEVICE_ID_PATTERN` | 设备 ID |
| `line_id` | `str` | 匹配 `LINE_ID_PATTERN` | 产线 ID |
| `ts` | `datetime` | ISO-8601 UTC | 采样时间戳 |
| `temperature` | `float` | `[-40.0, 250.0]` | 设备温度（°C） |
| `vibration` | `float` | `[0.0, 100.0]` | 振动有效值（mm/s RMS） |
| `current` | `float` | `[0.0, 500.0]` | 运行电流（A） |
| `rpm` | `float` | `[0.0, 30000.0]` | 主轴/电机转速（RPM） |
| `health_score` | `float` | `[0.0, 100.0]` | 综合健康度评分 |
| `is_anomaly` | `bool` | `true` / `false` | 是否标记为异常样本 |

### 2.2 `DeviceStatusPayload`

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `device_id` | `str` | `DEVICE_ID_PATTERN` | 设备 ID |
| `line_id` | `str` | `LINE_ID_PATTERN` | 产线 ID |
| `ts` | `datetime` | ISO-8601 UTC | 状态变更时间 |
| `status` | `DeviceStatus` | `running` / `idle` / `warning` / `fault` / `maintenance` / `offline` | 运行状态枚举 |
| `uptime_seconds` | `int` | `>= 0` | 连续运行时长（秒） |
| `message` | `str \| null` | `<= 500` 字符 | 可选状态备注 |

### 2.3 `AlertEventPayload`

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `alert_id` | `str` | 长度 `3..64` | 告警唯一 ID |
| `device_id` | `str` | `DEVICE_ID_PATTERN` | 设备 ID |
| `line_id` | `str` | `LINE_ID_PATTERN` | 产线 ID |
| `ts` | `datetime` | ISO-8601 UTC | 告警触发时间 |
| `severity` | `AlertSeverity` | `info` / `warning` / `critical` | 告警等级 |
| `category` | `str` | 长度 `2..64` | 告警分类（如 `over_temperature`） |
| `message` | `str` | 长度 `1..1000` | 告警说明 |
| `metric_name` | `str \| null` | `<= 64` 字符 | 触发越限的指标名 |
| `metric_value` | `float \| null` | 非 NaN/Inf | 实测值 |
| `threshold_value` | `float \| null` | 非 NaN/Inf | 对应阈值 |


---

## 3. 统一协议接入与内嵌 MQTT 3.1.1 Broker（PR #11）

### 3.1 内嵌纯 Python MQTT 3.1.1 Broker

- 代码实现：[broker.py](../../src/ind_ops_mas/mqtt/broker.py)（基于标准库 `asyncio`，零第三方依赖）。
- 支持 `CONNECT`/`CONNACK`、`PUBLISH` (QoS 0/1 + `PUBACK`)、`SUBSCRIBE`/`SUBACK`（含 `+`/`#` 通配符）、`UNSUBSCRIBE`/`UNSUBACK`、`PINGREQ`/`PINGRESP`、`DISCONNECT` 及单包大小防 OOM 护栏（默认 256 KiB）。
- 启动策略（`IND_OPS_EMBEDDED_MQTT_BROKER=true`）：若 `mqtt_host:mqtt_port`（默认 `127.0.0.1:1883`）已被外部 Mosquitto/EMQX 占用则自动复用外部 Broker；空闲时自动启动内嵌 Broker，并由内置 MQTT 订阅客户端持续接收并写入统一 `MqttTelemetryIngestor` 管线。

### 3.2 兼容主题格式与精简 JSON 载荷

- **标准五段式**（既有契约）：`factory/{line_id}/device/{device_id}/{channel}`
- **设备默认四段式**（便捷硬件接入）：`factory/{line_id}/{device_id}/telemetry`
- **自定义主题**：支持通过 `devices.mqtt_topic` 绑定任意无通配符主题。
- 外部硬件发送遥测 JSON 时允许省略 `device_id`、`line_id`、`health_score` 与 `ts`（由主题与后端健康度引擎自动补全）；若显式传入 `device_id` 或 `line_id` 则仍强制校验与主题一致。

### 3.3 标准 HTTP Push 接入（与 MQTT 共享同一套入库管线）

- 端点：`POST /api/ingest/http/{device_id}`
- 鉴权：请求头 `X-Device-Token: <ingest_token>`（或 `Authorization: Bearer <ingest_token>`），后端使用 `hmac.compare_digest` 恒定时间校验。
- 内置模拟器仅对 `simulator_enabled=true` 的设备按其 `protocol` 字段分别发起真实 HTTP POST 或 MQTT PUBLISH；外部真实硬件设为 `simulator_enabled=false` 时互不干扰。
