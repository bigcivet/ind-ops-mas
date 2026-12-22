# 用于工业设备运维的多智能体协同系统（ind-ops-mas）

> 毕业设计：《用于工业设备运维的多智能体协同系统的设计与实现》

本项目面向工业设备运维场景，构建以确定性多智能体协同（调度、诊断、运维执行 + 人机协同审批闭环）为核心、底层采用 MCP（Model Context Protocol）实现工具解耦与热插拔的智能运维系统。

## 系统组成

- **数据与仿真底座**：本地 MQTT 工业设备遥测模拟器与 SQLAlchemy 2.0 SQLite 7 张核心业务/治理表
- **标准化 MCP 工具层**：`telemetry-mcp`（只读）、`knowledge-mcp`（只读 RAG）、`workorder-mcp`（读写权限隔离 + 人工审批）
- **多智能体协同编排**：确定性状态机（`MAX_AGENT_STEPS = 6` 硬上限）、Human-in-the-Loop 写操作审批拦截与零密钥离线规则兜底
- **Web 运维控制台**：实时监控、协同调用链可视化、人工审批工作台与 MCP 热插拔状态页
- **自动化评测基准**：多维度对比消融实验与论文图表生成脚本

## 核心契约文档（阶段 1 已冻结）

所有并行开发分支（`feat/mqtt-mcp`、`feat/multi-agent`、`feat/web-ui`）必须严格对齐以下契约文档与 Python 模块：

- 数据库 Schema：[docs/contracts/database_spec.md](docs/contracts/database_spec.md) · `src/ind_ops_mas/db/`
- MQTT 主题与载荷：[docs/contracts/mqtt_spec.md](docs/contracts/mqtt_spec.md) · `src/ind_ops_mas/contracts/mqtt.py`
- MCP 工具与只读 SQL 护栏：[docs/contracts/mcp_tools_spec.md](docs/contracts/mcp_tools_spec.md) · `src/ind_ops_mas/contracts/mcp_tools.py`
- 多智能体协同状态机：[docs/contracts/multi_agent_spec.md](docs/contracts/multi_agent_spec.md) · `src/ind_ops_mas/contracts/agents.py`
- Web REST API：[docs/contracts/api_spec.md](docs/contracts/api_spec.md) · `src/ind_ops_mas/contracts/api.py`

## 本地开发与测试（Windows / Linux / macOS）

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
pytest -v
```

> 默认配置支持本机 `127.0.0.1` 零密钥离线运行；如需配置自定义环境变量，请复制 `.env.example` 为 `.env`（严禁提交 `.env` 或临时 `.db` 文件）。
