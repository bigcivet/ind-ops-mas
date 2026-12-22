# 用于工业设备运维的多智能体协同系统（ind-ops-mas）

> 毕业设计：《用于工业设备运维的多智能体协同系统的设计与实现》

本项目面向工业设备运维场景，构建以**确定性多智能体协同**（调度、诊断、运维执行 + 人机协同审批闭环）为核心、底层采用 **MCP（Model Context Protocol）** 实现工具解耦与热插拔的智能运维系统，并在本机零 API Key 离线兜底环境下提供完整的端到端 Web 演示与 65 题自动化消融评测复现链路。

## 系统架构总览

```text
[React/Vite Web 运维控制台]  <-- REST API (11 冻结端点) -->  [FastAPI ApiRuntime]
                                                                    |
       +------------------------------------------------------------+
       |                                                            |
[MultiAgentOrchestrator]                                    [McpToolGateway]
  ├─ CoordinatorAgent (意图路由 / 证据收口)                    ├─ telemetry-mcp (只读遥测/告警 + 只读SQL纵深防护)
  ├─ DiagnosticsAgent (异常检测 / SOP 混合 RAG)                ├─ knowledge-mcp (6篇中文SOP BM25+TF-IDF混合检索)
  └─ OperationsAgent  (工单去重 / HITL 人工审批拦截)           └─ workorder-mcp (读写隔离, 写操作强制 pending_approval)
       |                                                            |
       +--------------------- [SQLite 7张核心表 + Append-Only AuditLog] ---------------------+
                                             ^
                                             |
                        [MQTT 工业遥测故障注入模拟器 / Ingestor]
```

### 核心特性

- **数据与仿真底座**：本地可复现 MQTT 工业设备遥测故障注入模拟器（过温、轴承振动、电机过流、转速失速、通信中断）与 SQLAlchemy 2.0 SQLite 7 张核心业务/治理表（`audit_logs` 具备 SQLite `BEFORE UPDATE / DELETE` append-only 触发器）。
- **标准化 MCP 工具层**：统一网关 `McpToolGateway` 管理 3 个标准 MCP Server（10 个标准工具），支持运行时热插拔停用/恢复——直连监控 REST 接口（`/api/devices`、`/telemetry`、`/alerts`）在依赖 Server 停用时直接返回 `503 MCP_SERVER_DISABLED`，而 `/api/agents/collaborate` 走单工具故障隔离（网关抛 `McpServerDisabledError` 并落盘 `AuditLog(ok=False)`，编排层优雅降级）；内置只读 SQL 词法校验 + `mode=ro` + `PRAGMA query_only=ON` + `set_authorizer` 纵深防注入护栏。
- **确定性多智能体协同**：硬编码步数上限 `MAX_AGENT_STEPS = 6`、`PendingApprovalResult` 冻结写操作强制进入 `pending_approval` 人工审批队列、零密钥本地离线规则兜底与 OpenAI 兼容在线大模型平滑切换。
- **Web 运维控制台**：设备监控大盘与遥测曲线、多智能体协同调用链与 SOP 引用可视化、人工审批工作台（含并发 TOCTOU 防护与 409 冲突拦截）、MCP 热插拔开关面板。
- **65 题自动化消融评测与 180 DPI 论文图表**：固定随机种子 `seed=20261222` 真实对比 4 组架构方案（单智能体无工具、单智能体+工具、多智能体无 RAG、本文完整方案），自动落盘 JSON/Markdown 报告及 4 张 180 DPI 中文高清论文图。

## 核心契约文档（阶段 1 已冻结）

- 数据库 Schema：[docs/contracts/database_spec.md](docs/contracts/database_spec.md) · `src/ind_ops_mas/db/`
- MQTT 主题与载荷：[docs/contracts/mqtt_spec.md](docs/contracts/mqtt_spec.md) · `src/ind_ops_mas/contracts/mqtt.py`
- MCP 工具与只读 SQL 护栏：[docs/contracts/mcp_tools_spec.md](docs/contracts/mcp_tools_spec.md) · `src/ind_ops_mas/contracts/mcp_tools.py`
- 多智能体协同状态机：[docs/contracts/multi_agent_spec.md](docs/contracts/multi_agent_spec.md) · `src/ind_ops_mas/contracts/agents.py`
- Web REST API：[docs/contracts/api_spec.md](docs/contracts/api_spec.md) · `src/ind_ops_mas/contracts/api.py`

## 环境安装（Windows PowerShell）

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
# 如需生成 180 DPI 论文图表，额外安装 eval 依赖：
pip install -e ".[dev,eval]"
```

## 本机一键启动演示（零 API Key 离线可运行）

```powershell
# 方式 1：Windows 一键脚本（自动初始化演示数据、检查/构建前端并启动 FastAPI）
.\scripts\start_local.ps1

# 如需清空旧库并重新注入可复现 MQTT 故障演示数据：
.\scripts\start_local.ps1 -ResetDb

# 方式 2：手动分步运行
python scripts\seed_demo_data.py --reset
uvicorn ind_ops_mas.api.app:app --host 127.0.0.1 --port 8000
```

启动后访问：
- Web 控制台：`http://127.0.0.1:8000/`
- 健康检查：`http://127.0.0.1:8000/api/health`
- OpenAPI 文档：`http://127.0.0.1:8000/docs`

> 默认配置支持本机 `127.0.0.1` 零密钥离线运行；如需接入在线 OpenAI 兼容大模型，请复制 `.env.example` 为 `.env` 并填写 `IND_OPS_LLM_API_BASE` / `IND_OPS_LLM_API_KEY` / `IND_OPS_LLM_MODEL`（亦兼容 `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL`）。`.\scripts\start_local.ps1` 启动时会自动加载项目根目录 `.env` 并在健康检查 `/api/health` 中反映在线模式（`offline_fallback: false`），**严禁提交 `.env` 或临时 `.db` 文件**。

## 代码检查与全量测试

```powershell
# Python 代码规范检查
ruff check .

# 全量后端 + E2E + 评测单元测试
pytest -v

# 前端 TypeScript 类型检查与构建验证
cd frontend
npm install
npx tsc --noEmit
npm run build
```

## 65 题自动化消融评测与论文图表复现

> 说明：默认评测在**本机零密钥确定性离线规则模式（`offline_rule` / `offline_fallback=True`）**下运行，真实衡量多智能体协同编排、MCP 工具链、混合 SOP RAG 与安全护栏的确定性工程能力，不等同于外部商用大模型 API 的在线实测表现。

```powershell
# 1. 在固定随机种子（seed=20261222）下真实执行 65 × 4 = 260 次四方案消融评测
#    自动生成 reports/eval_summary.json 与 reports/eval_summary.md
python -m ind_ops_mas.eval.runner --seed 20261222

# 2. 基于 reports/eval_summary.json 生成 4 张 180 DPI 高清中文论文图（reports/figures/*.png）
python -m ind_ops_mas.eval.charts

# 3. 真实在线大模型（如 DeepSeek-V4-Flash）对比评测与 2 张 180 DPI 论文新图
#    通过 --env-file 动态加载本机密钥（绝不落盘任何 API Key），输出独立报告：
#    - reports/eval_llm_comparison.json
#    - reports/eval_llm_comparison.md
#    - reports/figures/eval_llm_ablation_comparison.png
#    - reports/figures/eval_llm_vs_offline_latency.png
python -m ind_ops_mas.eval.runner --live-llm --env-file .env --seed 20261222 --concurrency 4
python -m ind_ops_mas.eval.charts --live-llm
```

> 离线确定性消融基线报告（`reports/eval_summary.{json,md}` 与 `reports/figures/eval_{ablation_comparison,category_heatmap,latency_distribution,safety_interception}.png`）与在线大模型对比报告（`reports/eval_llm_comparison.{json,md}` 与 `reports/figures/eval_llm_{ablation_comparison,vs_offline_latency}.png`）完全解耦、互不覆盖。
