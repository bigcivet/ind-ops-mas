# 工业设备运维多智能体协同控制台（`frontend/`）

基于 **React 18 + Vite 6 + TypeScript + Tailwind CSS v4 + Fontsource (`Inter Variable` / `JetBrains Mono`) + Radix UI + Motion + Recharts + Sonner + Lucide Icons** 构建的克制、精密 **Apple Liquid Glass** 工业运维中控台，100% 对接后端 11 个冻结 REST 接口（见 [docs/contracts/api_spec.md](../docs/contracts/api_spec.md)）。

## 设计体系与三端响应式特性

- **克制的 Apple Liquid Glass 材质**：90% 宁静中性磨砂玻璃 + 10% 精准语义点缀，自托管 Fontsource 字体（零外网 CDN 依赖），严格遵循 WCAG AA 对比度与 `tabular-nums` 等宽数字对齐；默认深色模式 + 顶栏一键切换浅色答辩/论文截图模式（`localStorage` 持久化）。
- **渐进披露与 Emil Kowalski 交互手感**：协同诊断页结论优先（结构化结论 + SOP 出处 + 待审批快捷条置顶），MCP 工具调用默认折叠为单行摘要芯片、按需点击展开 JSON 参数明细；全站补齐加载骨架屏、空态、错误重试与禁用四态。
- **桌面 / 平板 / 手机三端适配**：桌面（`1440px`）与平板（`768px`）采用悬浮液态玻璃顶栏与自适应 Bento 布局；手机端（`390px`）精简顶栏并切换为底部固定 Apple iOS 风格液态玻璃 Tab Dock，保证全站零水平溢出。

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
