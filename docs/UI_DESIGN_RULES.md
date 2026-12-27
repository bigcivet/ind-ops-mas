# UI 设计规范：Claude 暖米色 / 暖炭深色设计语言

本文档沉淀 `ind-ops-mas` 工业运维多智能体控制台的长期全站视觉与交互规范。设计语言以**暖米色纸质底色、克制衬线标题、陶土橙主强调、安静高信息密度**为核心，同步提供独立调校的**暖炭深色模式**（非简单反色），彻底告别工业大屏冷蓝霓虹、重毛玻璃滥用与花哨渐变模板感。

---

## 1. 设计令牌（Design Tokens）

全站所有页面与弹窗严格以 `frontend/src/styles.css` 中定义的 CSS 变量为唯一色彩源，禁止在业务视图中散落硬编码冷蓝/靛紫/青绿/霓虹/渐变色板。

### 1.1 浅色主题（默认主视觉 · Warm Parchment）

```css
:root,
[data-theme="light"] {
  --bg: #f5f0e8;            /* 页面底色：暖米色 */
  --surface: #fffdf9;       /* 卡片与弹窗底色：纸白 */
  --surface-dark: #2d2a26;  /* 深色强调卡（工作台待审批锚点） */
  --border: #e8e0d0;        /* 常规边框与表格分割线：暖灰 */
  --border-strong: #d5cab7; /* 悬停与聚焦强调边框 */
  --text: #2d2a26;          /* 主文字 */
  --text-muted: #7a7264;    /* 次要说明与表头文字 */
  --accent: #d97757;        /* 陶土橙：唯一主按钮与关键焦点 */
  --accent-hover: #c56445;  /* 主按钮 hover 轻微加深 */
  --ok: #3d7a4a;            /* 状态绿：运行正常 / 在线 / 已通过 */
  --warn: #c9a227;          /* 状态琥珀：预警 / 待关注 / HITL 写保护 */
  --fault: #c0392b;         /* 状态红：故障 / 严重越限 / 不可逆删除 */
  --radius-card: 16px;
  --radius-pill: 999px;
  --shadow-card: 0 2px 12px rgba(90, 70, 40, 0.05);
}
```

### 1.2 深色主题（独立调校 · Warm Charcoal）

```css
[data-theme="dark"] {
  --bg: #1c1a17;            /* 暖炭底色 */
  --surface: #25221e;       /* 暖石卡片/弹窗表面 */
  --surface-dark: #14120f;  /* 深色强调卡 */
  --border: #38332c;        /* 暖炭边框 */
  --border-strong: #4b443b;
  --text: #ece6dc;          /* 暖米白主文字 */
  --text-muted: #9e9587;    /* 暖灰次要文字 */
  --accent: #d97757;        /* 陶土橙 */
  --accent-hover: #c56445;
  --ok: #5ba36a;
  --warn: #dfb94a;
  --fault: #e05a4d;
  --shadow-card: 0 2px 14px rgba(0, 0, 0, 0.28);
}
```

### 1.3 严格色彩边界

- **状态色只表达状态**：`--ok`（正常/在线）、`--warn`（预警/待审批/受控写）、`--fault`（故障/报错/不可逆删除）。
- **陶土橙 `--accent` 极度克制**：每页 / 每组工具栏**严格最多 1 个**陶土橙实心胶囊主按钮（`RippleButton variant="apple"` / `.claude-btn-primary`），以及焦点环、活跃待审批计数等极少量点缀。
- **普通元数据全面中性化**：协议类型（`MQTT` / `HTTP Push` / `HTTP Pull`）、设备型号、产线名、文件格式（`PDF` / `DOCX` / `MD` / `TXT`）、知识库作用域、角色名与时间戳，统一使用极克制的暖灰细边（`--border`）与次要文字，禁止花花绿绿彩色标签堆砌。

---

## 2. 字体与排版（Typography）

1. **三类字体严格分工**
   - **衬线标题与大数字（`.font-serif-display`）**：`Georgia, "Times New Roman", "Noto Serif SC", "Songti SC", "STSong", serif`。字重严格固定为 **`500`**（**严禁加粗到 `700`**），用于顶栏系统名、各页面大标题（`28–32px`）及概览核心大数字（`26–32px`）。
   - **无衬线正文与 UI（`--font-sans`）**：`Inter Variable` + 系统中文无衬线（`PingFang SC` / `Microsoft YaHei`），用于正文、导航、表单、按钮、卡片标题（`15px 600`）与次要说明（`13px muted`）。禁止全站正文衬线化。
   - **等宽数据与代码（`font-mono` + `tabular-nums`）**：`JetBrains Mono`（本地自托管 latin 子集，零外链 CDN），严格用于设备 ID、产线 ID、时间戳、遥测读数、URL/Topic、命令、JSON/Schema、Trace ID 与日志片段，确保数值跳动时布局零抖动。

---

## 3. 布局密度与核心组件（Layout & Components）

1. **容器与信息密度**
   - 顶栏与主内容区统一 `max-w-[1100px]` 居中对齐，区块间距 `20–24px`。
   - **疏密有致**：工作台与概览页保持清晰呼吸感；**设备台账、审批列表、SOP 知识库、MCP 服务、用户管理、审计日志等内页保持紧凑、一屏看全**。
2. **卡片与深色强调卡**
   - 标准卡片（`.claude-card`）：`var(--surface)` 底 + `1px solid var(--border)` + `16px` 圆角 + `var(--shadow-card)` 淡暖阴影，无重投影、无渐变、无卡片套卡片。
   - 深色强调卡（`.claude-approval-card`）：`var(--surface-dark)` 底 + 米色字 + 陶土橙主钮 + 描边次钮，作为概览/工作台唯一的深色待审批抓眼锚点。
3. **按钮（胶囊形）**
   - 主按钮：陶土橙实心胶囊（`rounded-full bg-[var(--accent)] text-[#fffdf9]`），hover 仅轻微加深至 `--accent-hover`，**无放大跳动**。
   - 次按钮：透明底 + `1px solid var(--border)` 描边胶囊（`.claude-btn-secondary` / `variant="glass"`），hover 轻微填充 `--surface-hover`。
   - 危险不可逆按钮（删除）：故障红实心胶囊（`variant="danger"`，`bg-[var(--fault)]`）。
   - 按钮文案具体化：统一明确动词 + 对象（如「批准执行」「添加设备」「新建产线」「上传手册」「接入外部 MCP」「新建用户」「删除设备」）。
4. **表格与列表**
   - 行高宽松适度，分割线统一 `1px solid var(--border)`，**无斑马纹**，表头采用 `12px` `var(--text-muted)` 小字。
5. **弹窗（Dialog）**
   - 遮罩采用克制暖炭半透明层（无重毛玻璃叠加），弹窗本体统一 `--surface` 纸白 + `1px solid var(--border)` + `16px` 圆角 + 暖灰输入框。
6. **顶部栏与移动端导航**
   - 顶部栏极简：左衬线系统名、中 4 入口胶囊导航（含 `平台配置` 分组菜单，统一无底部小圆点）、右等宽实时时钟 + MQTT 状态圆点 + 主题切换 + 身份菜单。
   - 审批页顶栏 `[待审批 | 维修工单]` 胶囊切换组跨角色保持 `0.0px` 零偏移。
   - 移动端（`< 768px`）采用底部 4 列暖纸 Dock，所有列表与筛选栏优雅折行、零横向溢出。

---

## 4. 禁区（出现即打回）

- 深蓝 / 深青 / 靛紫 / 荧光绿等冷色工业大屏风、发光边框、网格背景纹
- 渐变按钮、渐变标题字、彩虹流光或无限空转动画（如 `animate-pulse-ring`、`.apple-login-aurora`）
- 彩色标签堆砌（非状态元数据禁止使用彩色 badge）
- emoji 当图标（统一使用 `lucide-react` 线框图标）
- 重投影、重毛玻璃拟态滥用（`backdrop-blur-*`）
- 全站衬线正文或将衬线标题加粗到 `700`
- 破坏业务状态逻辑、RBAC 权限守卫、URL 白名单状态同步或前端包体积红线（`0` 个 `>500 kB` chunk、`0` 循环依赖、`0` 外链 CDN）

---

## 5. 视觉与回归验收清单

每次涉及样式或布局改动，必须通过以下全部检查：

1. **静态色板审计**：扫描 `frontend/src/`，确保 `0` 遗漏 `sky-`/`blue-`/`indigo-`/`violet-`/`purple-`/`cyan-`/`teal-`/`emerald-`/`amber-`/`rose-`/`pink-`/`red-`/`green-`/`orange-` 等硬编码色、`0` 渐变按钮/标题、`0` `backdrop-blur`、`0` `Sparkles`/emoji 图标。
2. **全量自动化校验**：
   - 前端：`npm run typecheck`、`npm run build`、`npm test`（全部 7 套回归套件全绿）。
   - 后端：`ruff check .`、`pytest -v`。
3. **无头 Chrome CDP 实测验收**：在 `1440×900`（暖米色浅色 + 暖炭深色）与 `390×844` 逐页检查登录页、工作台、设备监控、人工审批、设备接入、SOP 知识库、MCP 服务、用户管理、审计日志，确认 `0` JS 报错、`0` 横向溢出（`scrollWidth <= clientWidth + 1`）、全站视觉语言高度统一。
