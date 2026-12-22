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
