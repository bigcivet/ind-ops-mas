# 工业设备运维多智能体协同控制台（`frontend/`）

基于 **React 18 + Vite 6 + TypeScript + Tailwind CSS v4 + Radix UI + Motion + Recharts + Sonner + Lucide Icons** 构建的工业精密 Web 运维中控台，100% 对接后端 11 个冻结 REST 接口（见 [docs/contracts/api_spec.md](../docs/contracts/api_spec.md)）。

## 视觉与交互特性

- **双主题切换**：默认 **深色工业精密中控台（Industrial Precision Dark）**，支持顶栏一键切换 **浅色答辩/论文截图模式（Clean Light Mode）**，偏好持久化至 `localStorage`。
- **等宽数字对齐**：所有传感器读数、健康度评分、延迟 ms、步数与时间戳均采用 `tabular-nums`。
- **现代组件与微交互**：基于 Radix UI（Dialog / Switch / Tooltip / Tabs）自持基础组件（`src/components/ui/`），配合 Motion `layoutId` 滑块指示条与折叠过渡、Sonner 全局 Toast 通知以及 Recharts 交互式遥测面积趋势图。

## 四大核心视图

1. **实时监控大屏（`DashboardView.tsx` + `TelemetryChart.tsx`）**：4 张 KPI 指标卡、产线设备台账筛选与健康度进度条、Recharts 温度/振动/电流/转速交互趋势图与额定阈值红虚线、按严重级别排序的活跃告警中心及一键发起协同诊断。
2. **多智能体协同诊断与调用链（`CollaborationView.tsx`）**：自然语言指令与 5 个快捷工业故障/红队测试预设、运行模式与 `max_steps <= 6` 护栏控制、`调度 → 诊断 → 运维执行 → 汇总` 节点流、可折叠 MCP 工具调用参数/耗时/拦截审计明细、SOP `《文档名 — 章节》` 出处引用与历史运行轨迹回放。
3. **人工审批工作台（`ApprovalsView.tsx`）**：状态筛选、待审批横幅、可折叠 JSON 载荷与一键复制、Radix Dialog 二次安全确认弹窗（`reviewer` / `comment` 长度校验与影响提示）及 `409 Conflict` 防重入提示。
4. **MCP 工具服务热插拔状态页（`McpServersView.tsx`）**：`telemetry-mcp`、`knowledge-mcp`、`workorder-mcp` 架构卡片、在线脉冲指示灯、权限级别徽章、暴露工具清单及 Radix Switch 实时热插拔开关。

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
