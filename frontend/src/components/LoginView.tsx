import { useState, type FormEvent } from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import {
  AlertCircle,
  ChevronDown,
  Eye,
  EyeOff,
  Loader2,
  Lock,
  Moon,
  Sun,
  User,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient, setAuthToken } from "../api/client";
import { useTheme } from "../context/ThemeContext";
import { APPLE_EASE, APPLE_PRESS_TAP } from "../lib/motion";
import { cn } from "../lib/utils";
import type { LoginResponse, UserRole } from "../types/api";
import { AmbientMeshBackground } from "./fx/AmbientMeshBackground";
import { AppleSurface } from "./fx/AppleSurface";
import { DotMatrixThinkingOrb } from "./fx/DotMatrixThinkingOrb";
import { RippleButton } from "./fx/RippleButton";

interface LoginViewProps {
  onLoginSuccess: (res: LoginResponse) => void;
  authRequired?: boolean;
  notice?: string | null;
  onContinueAnonymous?: () => void;
}

const DEMO_ACCOUNTS: Array<{
  username: string;
  password: string;
  role: UserRole;
  roleLabel: string;
  title: string;
  summary: string;
}> = [
  {
    username: "admin",
    password: "admin123",
    role: "admin",
    roleLabel: "管理员",
    title: "系统管理员",
    summary: "全量管控 · MCP / 用户 / 删除",
  },
  {
    username: "operator",
    password: "operator123",
    role: "operator",
    roleLabel: "运维员",
    title: "运维工程师",
    summary: "协同诊断 · 审批 · 产线/设备接入",
  },
  {
    username: "viewer",
    password: "viewer123",
    role: "viewer",
    roleLabel: "只读",
    title: "只读巡检员",
    summary: "实时监控 · 告警与审批查阅",
  },
];

export function LoginView({
  onLoginSuccess,
  authRequired = true,
  notice = null,
  onContinueAnonymous,
}: LoginViewProps) {
  const { theme, toggleTheme } = useTheme();
  const prefersReduced = useReducedMotion();
  const [username, setUsername] = useState<string>("");
  const [password, setPassword] = useState<string>("");
  const [formFocused, setFormFocused] = useState<boolean>(false);
  const [showPassword, setShowPassword] = useState<boolean>(false);
  const [demoOpen, setDemoOpen] = useState<boolean>(true);
  const [submitting, setSubmitting] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (submitting) return;
    const cleanUser = username.trim();
    if (!cleanUser || !password) {
      setErrorMsg("请输入用户名与密码。");
      return;
    }

    setSubmitting(true);
    setErrorMsg(null);
    try {
      const res = await apiClient.login({ username: cleanUser, password });
      setAuthToken(res.token);
      toast.success(`欢迎回来，${res.user.display_name}`);
      onLoginSuccess(res);
    } catch (err) {
      const msg =
        err instanceof ApiClientError
          ? err.status === 401
            ? "用户名或密码不正确，或该账号已停用。"
            : `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "登录请求失败，请检查后端服务状态。";
      setErrorMsg(msg);
    } finally {
      setSubmitting(false);
    }
  };

  const fillDemoAccount = (acct: (typeof DEMO_ACCOUNTS)[number]) => {
    setUsername(acct.username);
    setPassword(acct.password);
    setErrorMsg(null);
  };

  return (
    <div
      data-login-view="true"
      className="relative flex min-h-screen flex-col items-center justify-center px-4 py-10"
    >
      <AmbientMeshBackground />
      <div
        aria-hidden="true"
        className="apple-login-aurora pointer-events-none fixed inset-0 z-0"
      />

      {/* Top-right quiet theme switcher */}
      <div className="fixed right-5 top-4 z-30 flex items-center gap-2">
        <motion.button
          type="button"
          whileTap={prefersReduced ? undefined : APPLE_PRESS_TAP}
          onClick={toggleTheme}
          aria-label={
            theme === "dark" ? "切换至浅色珍珠白模式" : "切换至深色纯黑模式"
          }
          className="flex h-8 w-8 items-center justify-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-muted)] backdrop-blur-md transition-colors hover:border-[var(--glass-border-strong)] hover:text-[var(--text-primary)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
        >
          {theme === "dark" ? (
            <Sun className="h-3.5 w-3.5" />
          ) : (
            <Moon className="h-3.5 w-3.5" />
          )}
        </motion.button>
      </div>

      <div className="relative z-10 w-full max-w-[404px] space-y-6">
        {/* Sculptural Orb & Minimal Editorial Brand (Apple Staggered Entrance) */}
        <div className="flex flex-col items-center text-center">
          <motion.div
            initial={prefersReduced ? false : { opacity: 0, scale: 0.92, y: 8 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            transition={{ duration: 0.28, ease: APPLE_EASE }}
          >
            <DotMatrixThinkingOrb
              active={submitting}
              focused={formFocused}
              size={74}
            />
          </motion.div>

          <motion.div
            initial={prefersReduced ? false : { opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.28, delay: 0.055, ease: APPLE_EASE }}
            className="flex flex-col items-center"
          >
            <div className="mt-4 flex items-center gap-2 text-[10.5px] font-medium uppercase tracking-[0.22em] text-[var(--text-muted)]">
              <span>MULTI-AGENT INDUSTRIAL O&amp;M</span>
              <span>·</span>
              <span className="liquid-metal-text font-mono text-xs font-bold tracking-wider">
                MAS
              </span>
            </div>
            <h1 className="mt-2 text-[22px] font-semibold tracking-tight text-[var(--text-primary)]">
              工业运维协同控制台
            </h1>
            <p className="mt-1.5 text-xs text-[var(--text-muted)]">
              使用 RBAC 身份会话接入统一协议数据面与多智能体工作台
            </p>
          </motion.div>
        </div>

        {/* Pure Restrained Login Surface with Apple Specular Refraction */}
        <motion.div
          initial={prefersReduced ? false : { opacity: 0, y: 12, scale: 0.99 }}
          animate={{ opacity: 1, y: 0, scale: 1 }}
          transition={{ duration: 0.3, delay: 0.11, ease: APPLE_EASE }}
        >
          <AppleSurface
            onFocus={() => setFormFocused(true)}
            onBlur={(e) => {
              if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
                setFormFocused(false);
              }
            }}
            className="minimal-composer rounded-[26px] p-6 sm:p-7"
          >
          <form onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
            {notice && (
              <div
                role="status"
                data-login-notice="true"
                className="rounded-xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)] px-3 py-2 text-[11.5px] leading-relaxed text-[var(--text-secondary)]"
              >
                {notice}
              </div>
            )}

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-[var(--text-secondary)]">
                用户名
              </span>
              <div className="relative flex items-center">
                <User className="pointer-events-none absolute left-3 h-3.5 w-3.5 text-[var(--text-muted)]" />
                <input
                  type="text"
                  name="username"
                  autoComplete="username"
                  autoFocus
                  maxLength={64}
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  placeholder="例如 admin / operator / viewer"
                  disabled={submitting}
                  className="h-10 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] pl-9 pr-3 font-mono text-[13px] text-[var(--text-primary)] placeholder:font-sans placeholder:text-[var(--text-muted)] transition-colors focus:border-[var(--glass-border-strong)] focus:outline-none disabled:opacity-50"
                />
              </div>
            </label>

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-[var(--text-secondary)]">
                密码
              </span>
              <div className="relative flex items-center">
                <Lock className="pointer-events-none absolute left-3 h-3.5 w-3.5 text-[var(--text-muted)]" />
                <input
                  type={showPassword ? "text" : "password"}
                  name="password"
                  autoComplete="current-password"
                  maxLength={128}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="输入登录密码"
                  disabled={submitting}
                  className="h-10 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] pl-9 pr-10 font-mono text-[13px] text-[var(--text-primary)] placeholder:font-sans placeholder:text-[var(--text-muted)] transition-colors focus:border-[var(--glass-border-strong)] focus:outline-none disabled:opacity-50"
                />
                <button
                  type="button"
                  tabIndex={-1}
                  aria-label={showPassword ? "隐藏密码" : "显示密码"}
                  onClick={() => setShowPassword((v) => !v)}
                  className="absolute right-2.5 flex h-6 w-6 items-center justify-center rounded-md text-[var(--text-muted)] transition-colors hover:text-[var(--text-primary)] cursor-pointer"
                >
                  {showPassword ? (
                    <EyeOff className="h-3.5 w-3.5" />
                  ) : (
                    <Eye className="h-3.5 w-3.5" />
                  )}
                </button>
              </div>
            </label>

            {errorMsg && (
              <div
                role="alert"
                className="flex items-start gap-2 rounded-xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-3 py-2.5 text-xs text-rose-700 dark:text-rose-200"
              >
                <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span>{errorMsg}</span>
              </div>
            )}

            <RippleButton
              type="submit"
              variant="apple"
              size="lg"
              disabled={submitting || !username.trim() || !password}
              data-login-submit="true"
              className="mt-1 w-full font-semibold"
            >
              {submitting ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" />
                  <span>正在验证身份…</span>
                </>
              ) : (
                <span>登录控制台</span>
              )}
            </RippleButton>
          </form>

          {/* Subtle Collapsible Demo Quick-Fill (Still Submits Real /api/auth/login) */}
          <div className="mt-5 border-t border-[var(--glass-hairline)] pt-4">
            <button
              type="button"
              onClick={() => setDemoOpen((v) => !v)}
              aria-expanded={demoOpen}
              className="flex w-full items-center justify-between text-[11px] font-medium text-[var(--text-muted)] transition-colors hover:text-[var(--text-primary)] cursor-pointer"
            >
              <span>本地演示账号快捷填入</span>
              <ChevronDown
                className={cn(
                  "h-3.5 w-3.5 transition-transform duration-200",
                  demoOpen && "rotate-180",
                )}
              />
            </button>

            <AnimatePresence initial={false}>
              {demoOpen && (
                <motion.div
                  initial={{ opacity: 0, height: 0 }}
                  animate={{ opacity: 1, height: "auto" }}
                  exit={{ opacity: 0, height: 0 }}
                  transition={{ duration: 0.2, ease: APPLE_EASE }}
                  className="overflow-hidden"
                >
                  <div className="mt-2.5 grid grid-cols-3 gap-2">
                    {DEMO_ACCOUNTS.map((acct) => {
                      const active = username === acct.username;
                      return (
                        <button
                          key={acct.username}
                          type="button"
                          data-demo-fill={acct.username}
                          onClick={() => fillDemoAccount(acct)}
                          title={`${acct.title}：${acct.summary}`}
                          className={cn(
                            "flex flex-col items-start rounded-xl border px-2.5 py-2 text-left transition-[background-color,border-color,transform] duration-150 active:scale-[0.975] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                            active
                              ? "border-[var(--glass-border-strong)] bg-[var(--surface-hover)]"
                              : "border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] hover:border-[var(--glass-border-strong)] hover:bg-[var(--surface-hover)]",
                          )}
                        >
                          <span className="font-mono text-[11.5px] font-medium text-[var(--text-primary)]">
                            {acct.username}
                          </span>
                          <span className="mt-0.5 text-[10px] text-[var(--text-muted)]">
                            {acct.title}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                  <p className="mt-2 mb-0 text-[10.5px] leading-relaxed text-[var(--text-muted)]">
                    点击填入默认演示凭据后，仍通过后端 <code className="font-mono">POST /api/auth/login</code> 完成真实会话鉴权。
                  </p>
                </motion.div>
              )}
            </AnimatePresence>
          </div>
          </AppleSurface>
        </motion.div>

        {!authRequired && onContinueAnonymous && (
          <div className="text-center">
            <button
              type="button"
              data-continue-anonymous-btn="true"
              onClick={onContinueAnonymous}
              className="text-xs font-medium text-[var(--text-muted)] underline-offset-4 transition-colors hover:text-[var(--text-primary)] hover:underline cursor-pointer"
            >
              暂不登录，返回匿名本地模式
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
