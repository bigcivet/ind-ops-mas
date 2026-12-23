# 工业设备运维多智能体协同控制台（`frontend/`）

基于 **React 18 + Vite 6 + TypeScript + Tailwind CSS v4 + Radix UI + Motion + Recharts + Sonner + Lucide Icons** 构建的 **Apple Liquid Glass（液态玻璃）空间工业运维中控台**，100% 对接后端 11 个冻结 REST 接口（见 [docs/contracts/api_spec.md](../docs/contracts/api_spec.md)）。

## 视觉体系与旗舰微交互

- **Apple Liquid Glass 光学材质 + 动态极光流体底布**：
  - 全局极光渐变流体底布（`AmbientMeshBackground.tsx`）+ 2% SVG 胶片噪点 + 空间点阵坐标网；
  - 默认 **深色液态玻璃模式** + 顶栏一键切换 **Apple 冰川浅色液态玻璃模式（答辩/论文截图模式）**，偏好持久化至 `localStorage`；
  - `LiquidGlassCard.tsx` 采用 `backdrop-filter: blur(28px) saturate(190%)`、顶部光学镜面折射高光边（Specular Rim）、双层内阴影厚度、鼠标追光 Spotlight 与轻柔 3D 微倾视差，关键焦距元素配克制旋转流光边界（`BorderBeam.tsx`）。
- **悬浮液态玻璃灵动岛导航**：Apple visionOS / macOS 风格顶部居中悬浮导航岛，Motion 果冻弹性弹簧共享 `layoutId` 胶囊切换指示器与旋转主题切换按钮。
- **大厂级动效组件库（`src/components/fx/`）**：点击位置扩散液态水波纹与果冻按压按钮（`RippleButton.tsx`）、弹簧滚动等宽数字（`NumberTicker.tsx`）、AI 流体极光思考能量球（`AiThinkingOrb.tsx`）、流动光束 SVG 多智能体拓扑连线（`AnimatedBeamFlow.tsx`）。

## 四大非对称空间 Bento 视图

1. **监控态势大屏（`DashboardView.tsx` + `TelemetryChart.tsx`）**：非对称 Bento 排布——左上全厂健康态势圆环仪表盘与 2×2 玻璃子指标胶囊、右上实时告警灵动流；左下 2 列设备空间矩阵、右下全尺寸沉浸式 Recharts 液态玻璃示波器（霓虹渐变曲线 + 额定告警红虚线 + 磨砂玻璃 Tooltip + 果冻滑块 4 维切换）。
2. **多智能体协同中枢（`CollaborationView.tsx`）**：集成 `AiThinkingOrb` 流体能量球的聚光 AI Command Deck、5 个工业故障与红队 SQL 注入预设、`MAX_AGENT_STEPS ≤ 6` 护栏控制、流动光束拓扑流、可折叠 MCP 工具调用明细、结构化结论、HITL 审批拦截横幅、SOP 文献溯源玻璃卡与历史轨迹回放。
3. **人工审批安全保险库（`ApprovalsView.tsx`）**：流光琥珀预警横幅、果冻滑块状态筛选、可折叠载荷 JSON 与一键复制、Apple 风格毛玻璃 Radix Dialog 二次确认弹窗及 `409 Conflict` 防重入提示。
4. **MCP 硬件模块化热插拔中心（`McpServersView.tsx`）**：3 张硬件模块质感玻璃大卡（启用态光学反射微光 / 停用态雾化休眠）、独立并发锁保护的物理弹性 Radix `Switch` 开关与工具芯片矩阵。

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
