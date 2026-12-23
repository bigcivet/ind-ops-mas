# 工业设备运维多智能体协同控制台（`frontend/`）

基于 **React 18 + Vite 6 + TypeScript + Tailwind CSS v4 + Fontsource (`Inter Variable` / `JetBrains Mono`) + Radix UI + Motion + Recharts + Sonner + Lucide Icons** 构建的极简、克制 **Apple / Editorial 风格**工业设备多智能体运维中控台，100% 对接后端 11 个冻结 REST 接口（见 [docs/contracts/api_spec.md](../docs/contracts/api_spec.md)）。

## 架构与设计特性

- **极简留白与纯正双主题**：深色纯正炭黑绒面（`#09090B` / `#121215`）与浅色 Apple 珍珠白（`#F5F5F7` / `#FFFFFF`）一键切换（`localStorage` 持久化）；无框单行编辑级顶栏 + 自托管 Fontsource 字体（零外网 CDN 依赖）。
- **AI 优先默认工作台（`CollaborationView.tsx`）**：3D 斐波那契球面点阵思考球（`DotMatrixThinkingOrb.tsx`）+ 液态金属关键词点缀 + 柔和棱镜底光主输入框（`PrismaticCommandBox`，含 `+` 快捷故障场景抽屉）+ 画布裸露式水平 3 项关键态势导流 + 结论优先渐进披露与单行折叠 MCP 工具审计链。
- **Apple Master-Detail 设备监控（`DashboardView.tsx` + `TelemetryChart.tsx`）**：左侧极简设备侧栏（设备名 + 状态点 + 健康分）+ 右侧沉浸式单设备舞台（4 项大号等宽数字 + 无延迟 100% 完整绘制 Recharts 趋势曲线 + 仅展示当前设备告警）。
- **Apple 收据风格人工审批（`ApprovalsView.tsx`）**：居中大留白键值对回执卡、居中毛玻璃二次确认弹窗、审批生效棱镜光波反馈与 `409 Conflict` 防重入保护。
- **极简 MCP 热插拔中心（`McpServersView.tsx`）**：`telemetry-mcp`、`knowledge-mcp`、`workorder-mcp` 独立并发锁开关与暴露工具列表。
- **三端响应式**：桌面（`1440px`）、平板（`768px`）与手机（`390px`，配备底部固定 Apple iOS 风格液态玻璃 Tab Dock）全站零横向溢出。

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
