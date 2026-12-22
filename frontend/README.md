# 工业设备运维多智能体协同控制台（`frontend/`）

基于 **React 18 + Vite + TypeScript** 构建的 Web 运维控制台，完整对接后端 11 个冻结 REST 接口（见 [docs/contracts/api_spec.md](../docs/contracts/api_spec.md)）。

## 功能视图

1. **实时监控大屏**：设备台账卡片（健康分、状态、产线筛选）、温度/振动/电流/转速 SVG 趋势折线与阈值线、活跃告警列表及一键跳转协同诊断。
2. **多智能体协同诊断与调用链可视化**：自然语言诊断指令、模式切换（`multi_agent` / `single_agent` / `offline_rule`）、`调度 → 诊断 → 运维执行` 步进轨迹、MCP 工具调用参数与耗时审计、SOP `《文档名 — 章节》` 出处引用与历史运行回放。
3. **人工审批工作台（Human-in-the-Loop）**：待审批与历史审批队列、审批人/意见填写、「批准」/「拒绝」闭环操作及 `409 Conflict` 防重入提示。
4. **MCP 工具服务热插拔状态页**：`telemetry-mcp`、`knowledge-mcp`、`workorder-mcp` 实时启停切换与工具清单展示。

## 本地开发与构建

```bash
# 1. 启动后端 FastAPI 服务（项目根目录）
uvicorn ind_ops_mas.api.app:app --host 127.0.0.1 --port 8000

# 2. 启动前端开发服务器（Vite 自动代理 /api -> http://127.0.0.1:8000）
cd frontend
npm install
npm run dev

# 3. 类型检查与生产构建（构建产物位于 frontend/dist，后端启动时自动挂载）
npx tsc --noEmit
npm run build
```
