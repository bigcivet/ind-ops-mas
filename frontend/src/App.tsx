import {
  Suspense,
  memo,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import {
  Activity,
  ArrowLeftRight,
  Blocks,
  BookOpen,
  Check,
  ChevronDown,
  Command,
  Cpu,
  KeyRound,
  LogIn,
  LogOut,
  Moon,
  ShieldCheck,
  SlidersHorizontal,
  Sun,
  Users,
} from "lucide-react";
import { Toaster, toast } from "sonner";
import {
  AUTH_TOKEN_STORAGE_KEY,
  ApiClientError,
  apiClient,
  clearAuthToken,
  getAuthToken,
  isAbortError,
  setUnauthorizedHandler,
} from "./api/client";
import { CollaborationView } from "./components/CollaborationView";
import { AmbientMeshBackground } from "./components/fx/AmbientMeshBackground";
import { DotMatrixThinkingOrb } from "./components/fx/DotMatrixThinkingOrb";
import { Tooltip, TooltipContent, TooltipTrigger } from "./components/ui/tooltip";
import { ViewLoadingSkeleton } from "./components/ui/view-loading-skeleton";
import { useTheme } from "./context/ThemeContext";
import {
  computeFloatingCoords,
  isTriggerOutsideViewport,
  type FloatingCoords,
} from "./lib/floating";
import {
  APPLE_POPOVER_TRANSITION,
  APPLE_SPRING,
} from "./lib/motion";
import { cn } from "./lib/utils";
import { clearUrlState, readTabFromUrl, syncTabToUrl } from "./lib/urlState";
import {
  LazyApprovalsView,
  LazyAssetIngestView,
  LazyAuditLogsView,
  LazyDashboardView,
  LazyKnowledgeView,
  LazyLlmConfigModal,
  LazyLoginView,
  LazyMcpServersView,
  LazyUsersView,
  preloadLlmConfigModal,
  preloadLoginView,
  preloadTabView,
} from "./lib/viewLoaders";
import type {
  ApprovalItem,
  HealthResponse,
  LoginResponse,
  UserItem,
  UserRole,
} from "./types/api";

type PrimaryTabId = "home" | "monitor" | "approvals";
type ConfigTabId = "assets" | "knowledge" | "mcp" | "users" | "audit-logs";
type TabId = PrimaryTabId | ConfigTabId;

interface PrimaryNavSpec {
  id: PrimaryTabId;
  label: string;
  mobileLabel: string;
  icon: typeof Command;
}

interface ConfigNavSpec {
  id: ConfigTabId;
  label: string;
  title: string;
  description: string;
  group: "assets" | "extensions" | "system";
  icon: typeof Cpu;
  adminOnly?: boolean;
}

const PRIMARY_NAV_ITEMS: PrimaryNavSpec[] = [
  { id: "home", label: "工作台", mobileLabel: "工作台", icon: Command },
  { id: "monitor", label: "设备监控", mobileLabel: "监控", icon: Activity },
  { id: "approvals", label: "人工审批", mobileLabel: "审批", icon: ShieldCheck },
];

const TOP_NAV_ACTIVE_PILL_CLASS =
  "pointer-events-none absolute inset-0 rounded-full bg-[var(--surface)] border border-[var(--border)] shadow-[0_1px_2px_rgba(45,36,24,0.05)]";

function formatClockNow(): string {
  const now = new Date();
  const hh = String(now.getHours()).padStart(2, "0");
  const mm = String(now.getMinutes()).padStart(2, "0");
  const ss = String(now.getSeconds()).padStart(2, "0");
  return `${hh}:${mm}:${ss}`;
}

const TopBarClock = memo(function TopBarClock() {
  const [clockText, setClockText] = useState<string>(() => formatClockNow());

  useEffect(() => {
    const id = window.setInterval(() => {
      setClockText(formatClockNow());
    }, 1000);
    return () => window.clearInterval(id);
  }, []);

  return (
    <span
      data-topbar-clock="true"
      aria-label="当前时间"
      className="hidden sm:inline-block shrink-0 font-mono text-[12px] tabular-nums text-[var(--text-muted)]"
    >
      {clockText}
    </span>
  );
});

const CONFIG_NAV_ITEMS: ConfigNavSpec[] = [
  {
    id: "assets",
    label: "设备接入",
    title: "设备接入与产线",
    description: "HTTP / MQTT 协议管理与自定义设备",
    group: "assets",
    icon: Cpu,
  },
  {
    id: "knowledge",
    label: "知识库",
    title: "SOP 维修知识库",
    description: "多格式手册热上传与分层检索",
    group: "extensions",
    icon: BookOpen,
  },
  {
    id: "mcp",
    label: "MCP",
    title: "MCP 协议中心",
    description: "内置热插拔与外部 MCP 扩展",
    group: "extensions",
    icon: Blocks,
  },
  {
    id: "users",
    label: "用户管理",
    title: "用户与角色管理",
    description: "账号台账与 RBAC 权限分级",
    group: "system",
    icon: Users,
    adminOnly: true,
  },
  {
    id: "audit-logs",
    label: "审计日志",
    title: "审计日志",
    description: "只读追溯系统工具调用与安全事件",
    group: "system",
    icon: ShieldCheck,
    adminOnly: true,
  },
];

function isConfigTabId(tab: TabId): tab is ConfigTabId {
  return tab === "assets" || tab === "knowledge" || tab === "mcp" || tab === "users" || tab === "audit-logs";
}

const ROLE_DISPLAY: Record<
  UserRole,
  { badge: string; badgeClass: string; desc: string }
> = {
  admin: {
    badge: "管理员",
    badgeClass:
      "border-[var(--glass-border)] bg-[var(--surface-subtle)] text-[var(--text-secondary)]",
    desc: "全量系统控制 · MCP 热插拔 · 资产删除 · 用户权限管理",
  },
  operator: {
    badge: "运维员",
    badgeClass:
      "border-[var(--glass-border)] bg-[var(--surface-subtle)] text-[var(--text-secondary)]",
    desc: "多智能体协同诊断 · 人工审批 · 新建/编辑产线与设备",
  },
  viewer: {
    badge: "只读",
    badgeClass:
      "border-[var(--glass-border)] bg-[var(--surface-subtle)] text-[var(--text-muted)]",
    desc: "实时监控 · 告警与审批队列只读巡检（无写操作权限）",
  },
};

function getRoleDisplay(role: UserRole) {
  return Object.prototype.hasOwnProperty.call(ROLE_DISPLAY, role)
    ? ROLE_DISPLAY[role]
    : ROLE_DISPLAY.viewer;
}

interface AuthState {
  checking: boolean;
  authRequired: boolean;
  authenticated: boolean;
  user: UserItem | null;
  permissions: string[];
}

export function App() {
  const { theme, toggleTheme } = useTheme();
  const prefersReduced = useReducedMotion();
  const [auth, setAuth] = useState<AuthState>({
    checking: true,
    authRequired: false,
    authenticated: false,
    user: null,
    permissions: [],
  });

  const [activeTab, setActiveTab] = useState<TabId>(() => readTabFromUrl());
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState<boolean>(false);
  const [pendingApprovals, setPendingApprovals] = useState<number>(0);
  const [pendingApprovalItems, setPendingApprovalItems] = useState<ApprovalItem[]>([]);
  const [statusOpen, setStatusOpen] = useState<boolean>(false);
  const [collabDraft, setCollabDraft] = useState<{
    deviceId: string | null;
    query: string;
  }>({ deviceId: "cnc-01", query: "" });
  const [monitorTarget, setMonitorTarget] = useState<{
    lineId: string | null;
    deviceId: string | null;
    seq: number;
  }>({ lineId: null, deviceId: null, seq: 0 });
  const [knowledgeTarget, setKnowledgeTarget] = useState<{
    deviceId: string | null;
    seq: number;
  }>({ deviceId: null, seq: 0 });
  const [assetsMetricsTarget, setAssetsMetricsTarget] = useState<{
    deviceId: string | null;
    seq: number;
  }>({ deviceId: null, seq: 0 });

  // User Portal Menu state (0px layout shift)
  const [userMenuOpen, setUserMenuOpen] = useState<boolean>(false);
  const [userMenuCoords, setUserMenuCoords] = useState<FloatingCoords | null>(null);
  // Platform Config Secondary Portal Menu state (0px layout shift)
  const [platformMenuOpen, setPlatformMenuOpen] = useState<boolean>(false);
  const [platformMenuCoords, setPlatformMenuCoords] = useState<FloatingCoords | null>(null);
  const [mobileConfigOpen, setMobileConfigOpen] = useState<boolean>(false);

  const [llmModalOpen, setLlmModalOpen] = useState<boolean>(false);
  const [llmModalMounted, setLlmModalMounted] = useState<boolean>(false);
  const [loggingOut, setLoggingOut] = useState<boolean>(false);
  const [manualLoginOpen, setManualLoginOpen] = useState<boolean>(false);
  const [loginNotice, setLoginNotice] = useState<string | null>(null);
  const [sessionGeneration, setSessionGeneration] = useState<number>(0);
  const userTriggerRef = useRef<HTMLButtonElement | null>(null);
  const userMenuRef = useRef<HTMLDivElement | null>(null);
  const userMenuFocusRafRef = useRef<number | null>(null);
  const userMenuId = useId();
  const platformTriggerRef = useRef<HTMLButtonElement | null>(null);
  const platformMenuRef = useRef<HTMLDivElement | null>(null);
  const platformMenuFocusRafRef = useRef<number | null>(null);
  const platformMenuId = useId();
  const mobileConfigTriggerRef = useRef<HTMLButtonElement | null>(null);
  const mobileConfigFocusRafRef = useRef<number | null>(null);
  const mobileConfigSheetId = useId();

  const authRef = useRef<AuthState>(auth);
  const globalSyncInFlightRef = useRef<boolean>(false);
  const globalAbortRef = useRef<AbortController | null>(null);
  const unauthorizedNotifiedRef = useRef<boolean>(false);
  const lastHealthSigRef = useRef<string>("");

  useEffect(() => {
    authRef.current = auth;
  }, [auth]);

  useEffect(() => {
    return () => {
      if (userMenuFocusRafRef.current !== null) {
        cancelAnimationFrame(userMenuFocusRafRef.current);
        userMenuFocusRafRef.current = null;
      }
      if (platformMenuFocusRafRef.current !== null) {
        cancelAnimationFrame(platformMenuFocusRafRef.current);
        platformMenuFocusRafRef.current = null;
      }
      if (mobileConfigFocusRafRef.current !== null) {
        cancelAnimationFrame(mobileConfigFocusRafRef.current);
        mobileConfigFocusRafRef.current = null;
      }
    };
  }, []);

  const abortGlobalSync = useCallback((targetController?: AbortController | null) => {
    const current = globalAbortRef.current;
    if (!current) return;
    if (targetController && current !== targetController) return;
    globalAbortRef.current = null;
    globalSyncInFlightRef.current = false;
    current.abort();
  }, []);

  const resetWorkspaceTransientState = useCallback(() => {
    setUserMenuOpen(false);
    setPlatformMenuOpen(false);
    setMobileConfigOpen(false);
    setLlmModalOpen(false);
    setLlmModalMounted(false);
    setStatusOpen(false);
    setPendingApprovals(0);
    setPendingApprovalItems([]);
    lastHealthSigRef.current = "";
    setHealth(null);
    setHealthError(false);
    setCollabDraft({ deviceId: "cnc-01", query: "" });
    setMonitorTarget({ lineId: null, deviceId: null, seq: 0 });
    setKnowledgeTarget({ deviceId: null, seq: 0 });
    setAssetsMetricsTarget({ deviceId: null, seq: 0 });
    setActiveTab("home");
    clearUrlState();
    setSessionGeneration((g) => g + 1);
  }, []);

  // Bootstrap authentication state via GET /api/auth/me
  useEffect(() => {
    const controller = new AbortController();

    const bootstrapAuth = async () => {
      const hadToken = Boolean(getAuthToken());
      if (!hadToken) {
        // Preload LoginView in parallel with /api/auth/me when no local token exists
        preloadLoginView();
      }
      try {
        const me = await apiClient.getAuthMe({ signal: controller.signal });
        if (controller.signal.aborted) return;
        unauthorizedNotifiedRef.current = false;
        setAuth({
          checking: false,
          authRequired: me.auth_required,
          authenticated: me.authenticated,
          user: me.user,
          permissions: me.permissions,
        });
      } catch (err) {
        if (controller.signal.aborted || isAbortError(err)) return;
        if (err instanceof ApiClientError && err.status === 401) {
          clearAuthToken();
          if (hadToken) {
            // Re-probe without stale token to distinguish auth_required=false vs true
            try {
              const retryMe = await apiClient.getAuthMe({ signal: controller.signal });
              if (controller.signal.aborted) return;
              unauthorizedNotifiedRef.current = false;
              setAuth({
                checking: false,
                authRequired: retryMe.auth_required,
                authenticated: retryMe.authenticated,
                user: retryMe.user,
                permissions: retryMe.permissions,
              });
              return;
            } catch (retryErr) {
              if (controller.signal.aborted || isAbortError(retryErr)) return;
            }
          }
          setAuth({
            checking: false,
            authRequired: true,
            authenticated: false,
            user: null,
            permissions: [],
          });
          return;
        }
        // Network/unreachable fallback
        setAuth({
          checking: false,
          authRequired: false,
          authenticated: false,
          user: null,
          permissions: [],
        });
      }
    };

    void bootstrapAuth();
    return () => {
      controller.abort();
    };
  }, []);

  // Register global 401 handler (deduplicated toast outside state updater + clear stale capsule)
  useEffect(() => {
    setUnauthorizedHandler(() => {
      const currentAuth = authRef.current;
      const wasUnauthenticated = !currentAuth.authenticated && currentAuth.user === null;
      abortGlobalSync();
      resetWorkspaceTransientState();

      if (!unauthorizedNotifiedRef.current) {
        unauthorizedNotifiedRef.current = true;
        toast.warning(
          wasUnauthenticated
            ? "服务端已开启强制鉴权，请登录后继续。"
            : "登录会话已过期或失效，请重新登录。",
        );
      }

      setLoginNotice(
        wasUnauthenticated
          ? "服务端已开启强制鉴权，请登录账号。"
          : "登录会话已过期或失效，请重新登录。",
      );
      setManualLoginOpen(true);
      setAuth((prev) => ({
        ...prev,
        checking: false,
        authRequired: wasUnauthenticated ? true : prev.authRequired,
        authenticated: false,
        user: null,
        permissions: [],
      }));
    });
    return () => {
      setUnauthorizedHandler(null);
    };
  }, [abortGlobalSync, resetWorkspaceTransientState]);

  // Synchronize logout / account switch across browser tabs sharing localStorage
  useEffect(() => {
    const syncControllerRef = { current: null as AbortController | null };
    const handleStorageChange = (event: StorageEvent) => {
      if (event.key !== null && event.key !== AUTH_TOKEN_STORAGE_KEY) {
        return;
      }
      syncControllerRef.current?.abort();
      abortGlobalSync();

      const currentAuth = authRef.current;
      const nextToken = event.newValue && event.newValue.trim() ? event.newValue.trim() : null;
      if (!nextToken) {
        if (event.key === null && !currentAuth.authRequired && !currentAuth.authenticated && currentAuth.user === null) {
          return;
        }
        resetWorkspaceTransientState();
        setLoginNotice("已在其他标签页退出登录，请重新登录。");
        setManualLoginOpen(true);
        setAuth((prev) => ({
          ...prev,
          checking: false,
          authenticated: false,
          user: null,
          permissions: [],
        }));
        return;
      }

      const controller = new AbortController();
      syncControllerRef.current = controller;
      void (async () => {
        try {
          const me = await apiClient.getAuthMe({ signal: controller.signal });
          if (controller.signal.aborted || getAuthToken() !== nextToken) return;
          unauthorizedNotifiedRef.current = false;
          resetWorkspaceTransientState();
          setManualLoginOpen(false);
          setLoginNotice(null);
          setAuth({
            checking: false,
            authRequired: me.auth_required,
            authenticated: me.authenticated,
            user: me.user,
            permissions: me.permissions,
          });
        } catch (err) {
          if (controller.signal.aborted || isAbortError(err)) return;
          if (err instanceof ApiClientError && err.status === 401) {
            if (getAuthToken() === nextToken) {
              clearAuthToken();
            }
            resetWorkspaceTransientState();
            setLoginNotice("登录会话已过期或失效，请重新登录。");
            setManualLoginOpen(true);
            setAuth((prev) => ({
              ...prev,
              checking: false,
              authenticated: false,
              user: null,
              permissions: [],
            }));
            return;
          }
          // Non-401 failure during cross-tab sync: never retain stale prior-role workspace view
          resetWorkspaceTransientState();
          setLoginNotice("跨标签页会话同步失败，请重新登录以确认当前身份。");
          setManualLoginOpen(true);
          setAuth((prev) => ({
            ...prev,
            checking: false,
            authenticated: false,
            user: null,
            permissions: [],
          }));
        }
      })();
    };

    window.addEventListener("storage", handleStorageChange);
    return () => {
      syncControllerRef.current?.abort();
      window.removeEventListener("storage", handleStorageChange);
    };
  }, [abortGlobalSync, resetWorkspaceTransientState]);

  const shouldShowLogin =
    !auth.checking && (manualLoginOpen || (auth.authRequired && !auth.authenticated));
  const canEnterWorkspace = !auth.checking && !shouldShowLogin;
  const effectiveRole: UserRole = auth.user?.role ?? "admin";
  const isConfigActive = isConfigTabId(activeTab);

  const visibleConfigItems = useMemo(
    () =>
      CONFIG_NAV_ITEMS.filter((item) => !item.adminOnly || effectiveRole === "admin"),
    [effectiveRole],
  );

  // Guard against lingering on admin-only tab after switching accounts
  useEffect(() => {
    if ((activeTab === "users" || activeTab === "audit-logs") && effectiveRole !== "admin") {
      setActiveTab("home");
    }
  }, [activeTab, effectiveRole]);

  // Preload initial deep-linked lazy view and keep URL tab param synced via replaceState
  useEffect(() => {
    if (!canEnterWorkspace) return;
    if (activeTab !== "home") {
      preloadTabView(activeTab);
    }
    syncTabToUrl(activeTab);
  }, [activeTab, canEnterWorkspace]);

  const refreshGlobalStatus = useCallback(
    async (options?: { force?: boolean }) => {
      if (!canEnterWorkspace) return;
      const force = Boolean(options?.force);
      if (force) {
        abortGlobalSync();
      } else if (globalSyncInFlightRef.current) {
        return;
      }

      const controller = new AbortController();
      globalAbortRef.current = controller;
      globalSyncInFlightRef.current = true;
      try {
        const [healthRes, approvalsRes] = await Promise.allSettled([
          apiClient.getHealth({ signal: controller.signal }),
          apiClient.listApprovals("pending", { signal: controller.signal }),
        ]);

        if (controller.signal.aborted || globalAbortRef.current !== controller) return;

        if (healthRes.status === "fulfilled") {
          const nextSig = JSON.stringify(healthRes.value);
          if (nextSig !== lastHealthSigRef.current) {
            lastHealthSigRef.current = nextSig;
            setHealth(healthRes.value);
          }
          setHealthError(false);
        } else if (!isAbortError(healthRes.reason)) {
          lastHealthSigRef.current = "";
          setHealthError(true);
        }

        if (approvalsRes.status === "fulfilled") {
          const nextTotal = approvalsRes.value.total;
          const nextItems = approvalsRes.value.approvals;
          setPendingApprovals((prev) => (prev === nextTotal ? prev : nextTotal));
          setPendingApprovalItems((prev) =>
            JSON.stringify(prev) === JSON.stringify(nextItems) ? prev : nextItems,
          );
        }
      } finally {
        if (globalAbortRef.current === controller) {
          globalAbortRef.current = null;
          globalSyncInFlightRef.current = false;
        }
      }
    },
    [abortGlobalSync, canEnterWorkspace],
  );

  useEffect(() => {
    if (!canEnterWorkspace) {
      abortGlobalSync();
      return;
    }

    let disposed = false;

    const triggerSync = () => {
      if (
        disposed ||
        globalSyncInFlightRef.current ||
        (typeof document !== "undefined" && document.visibilityState !== "visible")
      ) {
        return;
      }
      void refreshGlobalStatus({ force: false });
    };

    void refreshGlobalStatus({ force: true });

    const timerId = window.setInterval(triggerSync, 4500);
    const handleVisibilityChange = () => {
      if (document.visibilityState === "hidden") {
        abortGlobalSync();
      } else if (document.visibilityState === "visible") {
        triggerSync();
      }
    };
    document.addEventListener("visibilitychange", handleVisibilityChange);

    return () => {
      disposed = true;
      window.clearInterval(timerId);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      abortGlobalSync();
    };
  }, [abortGlobalSync, canEnterWorkspace, refreshGlobalStatus]);

  // --- Portal User Menu positioning & keyboard/outside-click handling ---
  const updateUserMenuPos = useCallback(() => {
    const triggerEl = userTriggerRef.current;
    if (!triggerEl) return;
    const rect = triggerEl.getBoundingClientRect();
    if (isTriggerOutsideViewport(rect)) {
      setUserMenuOpen(false);
      return;
    }
    const width = userMenuRef.current?.offsetWidth || 264;
    const height = userMenuRef.current?.offsetHeight || 196;
    setUserMenuCoords(
      computeFloatingCoords({
        triggerRect: rect,
        menuWidth: width,
        menuHeight: height,
        align: "right",
        gap: 8,
        viewportPadding: 12,
        maxMenuHeight: 340,
        minMenuWidth: 256,
      }),
    );
  }, []);

  const closeUserMenu = useCallback((restoreFocus = false) => {
    setUserMenuOpen(false);
    if (userMenuFocusRafRef.current !== null) {
      cancelAnimationFrame(userMenuFocusRafRef.current);
      userMenuFocusRafRef.current = null;
    }
    if (restoreFocus) {
      userMenuFocusRafRef.current = requestAnimationFrame(() => {
        userMenuFocusRafRef.current = null;
        userTriggerRef.current?.focus();
      });
    }
  }, []);

  useLayoutEffect(() => {
    if (!userMenuOpen) return;
    updateUserMenuPos();
    const rafId = requestAnimationFrame(updateUserMenuPos);
    window.addEventListener("resize", updateUserMenuPos);
    window.addEventListener("scroll", updateUserMenuPos, true);
    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener("resize", updateUserMenuPos);
      window.removeEventListener("scroll", updateUserMenuPos, true);
    };
  }, [userMenuOpen, updateUserMenuPos]);

  useEffect(() => {
    if (!userMenuOpen) return;
    const onPointerDown = (e: MouseEvent) => {
      const target = e.target as Node | null;
      if (!target) return;
      if (
        userTriggerRef.current?.contains(target) ||
        userMenuRef.current?.contains(target)
      ) {
        return;
      }
      closeUserMenu(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        closeUserMenu(true);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [closeUserMenu, userMenuOpen]);

  // --- Portal Platform Config Secondary Menu positioning & keyboard/outside-click handling ---
  const updatePlatformMenuPos = useCallback(() => {
    const triggerEl = platformTriggerRef.current;
    if (!triggerEl) return;
    const rect = triggerEl.getBoundingClientRect();
    if (isTriggerOutsideViewport(rect)) {
      setPlatformMenuOpen(false);
      return;
    }
    const width = platformMenuRef.current?.offsetWidth || 312;
    const height = platformMenuRef.current?.offsetHeight || 340;
    setPlatformMenuCoords(
      computeFloatingCoords({
        triggerRect: rect,
        menuWidth: width,
        menuHeight: height,
        align: "left",
        gap: 10,
        viewportPadding: 12,
        maxMenuHeight: 460,
        minMenuWidth: 300,
      }),
    );
  }, []);

  const closePlatformMenu = useCallback((restoreFocus = false) => {
    setPlatformMenuOpen(false);
    if (platformMenuFocusRafRef.current !== null) {
      cancelAnimationFrame(platformMenuFocusRafRef.current);
      platformMenuFocusRafRef.current = null;
    }
    if (restoreFocus) {
      platformMenuFocusRafRef.current = requestAnimationFrame(() => {
        platformMenuFocusRafRef.current = null;
        platformTriggerRef.current?.focus();
      });
    }
  }, []);

  useLayoutEffect(() => {
    if (!platformMenuOpen) return;
    updatePlatformMenuPos();
    const rafId = requestAnimationFrame(updatePlatformMenuPos);
    window.addEventListener("resize", updatePlatformMenuPos);
    window.addEventListener("scroll", updatePlatformMenuPos, true);
    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener("resize", updatePlatformMenuPos);
      window.removeEventListener("scroll", updatePlatformMenuPos, true);
    };
  }, [platformMenuOpen, updatePlatformMenuPos]);

  useEffect(() => {
    if (!platformMenuOpen) return;
    const onPointerDown = (e: MouseEvent) => {
      const target = e.target as Node | null;
      if (!target) return;
      if (
        platformTriggerRef.current?.contains(target) ||
        platformMenuRef.current?.contains(target)
      ) {
        return;
      }
      closePlatformMenu(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        closePlatformMenu(true);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [closePlatformMenu, platformMenuOpen]);

  const closeMobileConfig = useCallback((restoreFocus = false) => {
    setMobileConfigOpen(false);
    if (mobileConfigFocusRafRef.current !== null) {
      cancelAnimationFrame(mobileConfigFocusRafRef.current);
      mobileConfigFocusRafRef.current = null;
    }
    if (restoreFocus) {
      mobileConfigFocusRafRef.current = requestAnimationFrame(() => {
        mobileConfigFocusRafRef.current = null;
        mobileConfigTriggerRef.current?.focus();
      });
    }
  }, []);

  useEffect(() => {
    closePlatformMenu(false);
    closeUserMenu(false);
    closeMobileConfig(false);
  }, [activeTab, closeMobileConfig, closePlatformMenu, closeUserMenu]);

  useEffect(() => {
    if (!mobileConfigOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        closeMobileConfig(true);
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [closeMobileConfig, mobileConfigOpen]);

  const handleLoginSuccess = (res: LoginResponse) => {
    unauthorizedNotifiedRef.current = false;
    setLoggingOut(false);
    resetWorkspaceTransientState();
    setManualLoginOpen(false);
    setLoginNotice(null);
    setAuth((prev) => ({
      checking: false,
      authRequired: prev.authRequired,
      authenticated: true,
      user: res.user,
      permissions: res.permissions,
    }));
  };

  const handleOpenLoginFromAnonymous = () => {
    abortGlobalSync();
    setUserMenuOpen(false);
    setPlatformMenuOpen(false);
    setMobileConfigOpen(false);
    setLlmModalOpen(false);
    setLoginNotice(
      "当前后端处于未强制鉴权模式（IND_OPS_AUTH_REQUIRED=false），您可登录指定角色账号以切换权限视角。",
    );
    setManualLoginOpen(true);
  };

  const handleContinueAnonymous = () => {
    if (auth.authRequired) return;
    clearAuthToken();
    abortGlobalSync();
    resetWorkspaceTransientState();
    setManualLoginOpen(false);
    setLoginNotice(null);
    void apiClient
      .getAuthMe()
      .then((me) => {
        setAuth({
          checking: false,
          authRequired: me.auth_required,
          authenticated: me.authenticated,
          user: me.user,
          permissions: me.permissions,
        });
        if (me.auth_required && !me.authenticated) {
          abortGlobalSync();
          resetWorkspaceTransientState();
          setLoginNotice("服务端已开启强制鉴权，请登录账号。");
          setManualLoginOpen(true);
        }
      })
      .catch((err) => {
        if (err instanceof ApiClientError && err.status === 401) {
          clearAuthToken();
          abortGlobalSync();
          resetWorkspaceTransientState();
          setLoginNotice("服务端已开启强制鉴权，请登录账号。");
          setManualLoginOpen(true);
          setAuth({
            checking: false,
            authRequired: true,
            authenticated: false,
            user: null,
            permissions: [],
          });
        }
      });
  };

  const handleLogout = (options?: { switchAccount?: boolean }) => {
    if (loggingOut) return;
    const switchAccount = Boolean(options?.switchAccount);
    const previousToken = getAuthToken();

    // Immediately clear local session, abort polling, reset workspace, and transition to LoginView
    // synchronously so child views unmount before the async server revocation round-trip.
    setLoggingOut(true);
    clearAuthToken();
    abortGlobalSync();
    unauthorizedNotifiedRef.current = false;
    resetWorkspaceTransientState();
    setAuth((prev) => ({
      ...prev,
      checking: false,
      authenticated: false,
      user: null,
      permissions: [],
    }));
    setLoginNotice(
      switchAccount
        ? "已退出当前账号，请选择或输入新账号登录。"
        : "已安全退出登录，可重新登录或切换其他角色账号。",
    );
    setManualLoginOpen(true);
    toast.success(switchAccount ? "已退出当前账号，请登录新账号" : "已安全退出登录");

    if (previousToken) {
      void apiClient
        .logout(previousToken)
        .catch(() => {
          // Local session is already cleared; ignore network hiccup or already-revoked token
        })
        .finally(() => {
          setLoggingOut(false);
        });
    } else {
      setLoggingOut(false);
    }
  };

  const handleOpenLlmModal = useCallback(() => {
    preloadLlmConfigModal();
    setLlmModalMounted(true);
    setLlmModalOpen(true);
  }, []);

  const handleJumpToDiagnose = useCallback((deviceId: string, presetQuery: string) => {
    setCollabDraft({ deviceId, query: presetQuery });
    setActiveTab("home");
  }, []);

  const handleJumpToMonitor = useCallback((lineId?: string, deviceId?: string) => {
    preloadTabView("monitor");
    if (lineId || deviceId) {
      setMonitorTarget((prev) => ({
        lineId: lineId ?? null,
        deviceId: deviceId ?? null,
        seq: prev.seq + 1,
      }));
    }
    setActiveTab("monitor");
  }, []);

  const handleJumpToKnowledge = useCallback((deviceId?: string) => {
    preloadTabView("knowledge");
    if (deviceId) {
      setKnowledgeTarget((prev) => ({
        deviceId,
        seq: prev.seq + 1,
      }));
    }
    setActiveTab("knowledge");
  }, []);

  const handleJumpToDeviceMetrics = useCallback((deviceId: string) => {
    preloadTabView("assets");
    setAssetsMetricsTarget((prev) => ({
      deviceId,
      seq: prev.seq + 1,
    }));
    setActiveTab("assets");
  }, []);

  const handleRefreshGlobalStatus = useCallback(() => {
    void refreshGlobalStatus({ force: true });
  }, [refreshGlobalStatus]);

  const handleJumpToApprovals = useCallback(() => {
    preloadTabView("approvals");
    setActiveTab("approvals");
  }, []);

  const handleJumpToMcp = useCallback(() => {
    preloadTabView("mcp");
    setActiveTab("mcp");
  }, []);

  const handleJumpToAssets = useCallback(() => {
    preloadTabView("assets");
    setActiveTab("assets");
  }, []);

  const handleClearInitialMetricsDevice = useCallback(() => {
    setAssetsMetricsTarget((prev) => ({ ...prev, deviceId: null }));
  }, []);

  const handleClearInitialKnowledgeDevice = useCallback(() => {
    setKnowledgeTarget((prev) => ({ ...prev, deviceId: null }));
  }, []);

  const toasterNode = (
    <Toaster
      theme={theme}
      richColors
      position="bottom-right"
      offset={{ bottom: 20, right: 20 }}
      mobileOffset={{ bottom: 84, right: 12 }}
      closeButton
      toastOptions={{
        classNames: {
          toast:
            "rounded-[16px] font-sans text-xs bg-[var(--surface)] text-[var(--text)] border border-[var(--border)] shadow-[var(--shadow-card)]",
        },
      }}
    />
  );

  // Bootstrapping auth state
  if (auth.checking) {
    return (
      <div className="relative flex min-h-screen flex-col items-center justify-center">
        <AmbientMeshBackground />
        {toasterNode}
        <DotMatrixThinkingOrb active size={56} />
        <span className="mt-4 text-xs text-[var(--text-muted)]">
          正在验证会话…
        </span>
      </div>
    );
  }

  // Require login when backend auth_required is active or when user explicitly logged out / chose to switch account
  if (shouldShowLogin) {
    return (
      <>
        {toasterNode}
        <Suspense fallback={<ViewLoadingSkeleton fullscreen />}>
          <LazyLoginView
            onLoginSuccess={handleLoginSuccess}
            authRequired={auth.authRequired}
            notice={loginNotice}
            onContinueAnonymous={auth.authRequired ? undefined : handleContinueAnonymous}
          />
        </Suspense>
      </>
    );
  }

  const enabledMcpCount = health
    ? Object.values(health.mcp_servers_enabled).filter(Boolean).length
    : 0;
  const totalMcpCount = health ? Object.keys(health.mcp_servers_enabled).length : 3;

  const dbStatusState: "loading" | "offline" | "ok" | "degraded" | "error" = healthError
    ? "offline"
    : health === null
      ? "loading"
      : health.status === "ok"
        ? "ok"
        : health.db_ok
          ? "degraded"
          : "error";

  const llmRuntimeState: "loading" | "offline_err" | "online" | "offline_fallback" | "degraded" =
    healthError
      ? "offline_err"
      : health === null
        ? "loading"
        : health.status === "degraded" && health.db_ok
          ? "degraded"
          : health.offline_fallback
            ? "offline_fallback"
            : "online";

  const mqttConnected = Boolean(health?.mqtt_connected) && !healthError;

  const mqttLabel = healthError
    ? "离线"
    : health === null
      ? "检测中"
      : mqttConnected
        ? "MQTT"
        : "MQTT 离线";

  const activeModelDisplay =
    healthError
      ? "未连接"
      : health === null
        ? "检测中"
        : health.offline_fallback
          ? "离线规则"
          : health.llm_model?.trim() || "在线 LLM";

  const activeSourceLabel =
    health?.llm_source === "custom"
      ? "自定义热配置"
      : health?.llm_source === "env"
        ? ".env 默认"
        : "离线规则兜底";

  const roleUi = getRoleDisplay(effectiveRole);

  return (
    <div className="relative flex min-h-screen flex-col">
      <AmbientMeshBackground />
      {toasterNode}

      {/* Minimal Claude-Style Editorial Top Bar (Matches monitor 1340px width on monitor tab) */}
      <header className="sticky top-0 z-40 w-full border-b border-[var(--border)] bg-[var(--bg)]">
        <div
          className={cn(
            "mx-auto grid h-14 grid-cols-[minmax(0,1fr)_auto] md:grid-cols-[1fr_auto_1fr] items-center gap-2 sm:gap-3 px-3 sm:px-6",
            activeTab === "monitor" ? "max-w-[1340px]" : "max-w-[1100px]",
          )}
        >
          {/* Left Column: Serif System Name (Weight 500, No Gradient, No Decoration) */}
          <button
            type="button"
            data-header-brand="true"
            onClick={() => setActiveTab("home")}
            aria-label="返回工业运维协同工作台首页"
            className="justify-self-start min-w-0 max-w-full flex items-center whitespace-nowrap cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60 rounded-md"
          >
            <span className="truncate font-serif-display text-[15px] sm:text-[17px] leading-none text-[var(--text)]">
              MAS · 工业运维协同
            </span>
          </button>

          {/* Center Column: Quiet 4-Entry Top Navigation + Grouped Secondary Menu */}
          <nav
            aria-label="主导航"
            role="tablist"
            className="hidden md:flex justify-self-center items-center gap-1"
          >
            {PRIMARY_NAV_ITEMS.map((item) => {
              const isActive = activeTab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  data-tab-id={item.id}
                  onMouseEnter={() => preloadTabView(item.id)}
                  onFocus={() => preloadTabView(item.id)}
                  onClick={() => {
                    closePlatformMenu(false);
                    setActiveTab(item.id);
                  }}
                  className={cn(
                    "relative px-3.5 py-1.5 whitespace-nowrap text-[13px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60 rounded-full",
                    isActive
                      ? "text-[var(--text)]"
                      : "text-[var(--text-muted)] hover:text-[var(--text)]",
                  )}
                >
                  {isActive && (
                    <motion.span
                      layoutId="apple-nav-pill"
                      transition={APPLE_SPRING}
                      aria-hidden="true"
                      data-nav-active-pill="true"
                      className={TOP_NAV_ACTIVE_PILL_CLASS}
                    />
                  )}
                  <span className="relative z-10 inline-flex items-center gap-1.5">
                    <span>{item.label}</span>
                    {item.id === "approvals" && pendingApprovals > 0 && (
                      <span className="font-mono text-[11px] font-medium tabular-nums text-[var(--accent)]">
                        {pendingApprovals}
                      </span>
                    )}
                  </span>
                </button>
              );
            })}

            {/* 4th Entry: Platform Config Secondary Grouped Menu Trigger */}
            <button
              ref={platformTriggerRef}
              type="button"
              role="tab"
              aria-selected={isConfigActive}
              aria-haspopup="menu"
              aria-expanded={platformMenuOpen}
              aria-controls={platformMenuOpen ? platformMenuId : undefined}
              data-tab-id="platform"
              data-platform-menu-trigger="true"
              onClick={() => {
                if (platformMenuOpen) {
                  closePlatformMenu(false);
                } else {
                  closeUserMenu(false);
                  const rect = platformTriggerRef.current?.getBoundingClientRect();
                  if (rect && !isTriggerOutsideViewport(rect)) {
                    setPlatformMenuCoords(
                      computeFloatingCoords({
                        triggerRect: rect,
                        menuWidth: 312,
                        menuHeight: 340,
                        align: "left",
                        gap: 10,
                        viewportPadding: 12,
                        maxMenuHeight: 460,
                        minMenuWidth: 300,
                      }),
                    );
                  }
                  setPlatformMenuOpen(true);
                }
              }}
              className={cn(
                "relative px-3.5 py-1.5 whitespace-nowrap text-[13px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60 rounded-full",
                isConfigActive || platformMenuOpen
                  ? "text-[var(--text)]"
                  : "text-[var(--text-muted)] hover:text-[var(--text)]",
              )}
            >
              {isConfigActive && (
                <motion.span
                  layoutId="apple-nav-pill"
                  transition={APPLE_SPRING}
                  aria-hidden="true"
                  data-nav-active-pill="true"
                  className={TOP_NAV_ACTIVE_PILL_CLASS}
                />
              )}
              <span className="relative z-10 inline-flex items-center gap-1">
                <span>平台配置</span>
                <ChevronDown
                  className={cn(
                    "h-3 w-3 opacity-70 transition-transform duration-150",
                    platformMenuOpen && "rotate-180",
                  )}
                />
              </span>
            </button>
          </nav>

          {/* Right Column: Live Clock (tabular-nums) + MQTT Status Dot + Theme Toggle + Identity */}
          <div
            data-header-right="true"
            className="justify-self-end shrink-0 flex items-center gap-1.5 sm:gap-2.5"
          >
            <TopBarClock />

            <Tooltip open={statusOpen} onOpenChange={setStatusOpen}>
              <TooltipTrigger asChild>
                <button
                  type="button"
                  data-status-pill="true"
                  aria-label={
                    effectiveRole === "admin"
                      ? "查看 MQTT 与系统状态或打开大模型热配置"
                      : "查看 MQTT 与系统实时状态"
                  }
                  onMouseEnter={() => {
                    if (effectiveRole === "admin") preloadLlmConfigModal();
                  }}
                  onFocus={() => {
                    if (effectiveRole === "admin") preloadLlmConfigModal();
                  }}
                  onClick={() => {
                    if (effectiveRole === "admin") {
                      setStatusOpen(false);
                      handleOpenLlmModal();
                    } else {
                      setStatusOpen((v) => !v);
                    }
                  }}
                  className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-1.5 sm:px-2 py-1 text-[11px] sm:text-[12px] font-medium text-[var(--text-muted)] transition-colors hover:bg-[var(--surface-hover)] hover:text-[var(--text)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60"
                >
                  <span
                    data-mqtt-status-dot="true"
                    className={cn(
                      "inline-flex h-2 w-2 rounded-full",
                      mqttConnected ? "bg-[var(--ok)]" : "bg-[var(--fault)]",
                    )}
                  />
                  <span className="tabular-nums">{mqttLabel}</span>
                </button>
              </TooltipTrigger>
              <TooltipContent side="bottom" align="end" className="w-64 p-3">
                <div className="space-y-2 text-[11px]">
                  <div className="flex items-center justify-between">
                    <span className="text-[var(--text-muted)]">MQTT 代理连接</span>
                    <span
                      className={cn(
                        "font-mono font-medium",
                        mqttConnected ? "text-[var(--ok)]" : "text-[var(--fault)]",
                      )}
                    >
                      {health === null && !healthError
                        ? "检测中"
                        : mqttConnected
                          ? "已连接"
                          : "未连接"}
                    </span>
                  </div>
                  <div className="flex items-center justify-between">
                    <span className="text-[var(--text-muted)]">SQLite 数据层</span>
                    <span className="font-mono font-medium text-[var(--text)]">
                      {dbStatusState === "ok"
                        ? "正常"
                        : dbStatusState === "offline"
                          ? "离线"
                          : dbStatusState === "degraded"
                            ? "降级"
                            : dbStatusState === "error"
                              ? "异常"
                              : "检测中"}
                    </span>
                  </div>
                  <div className="flex items-center justify-between">
                    <span className="text-[var(--text-muted)]">MCP 工具网关</span>
                    <span className="font-mono font-medium tabular-nums text-[var(--text)]">
                      {health === null && !healthError
                        ? "检测中"
                        : `${enabledMcpCount}/${totalMcpCount} 在线`}
                    </span>
                  </div>
                  <div className="flex items-center justify-between gap-2">
                    <span className="shrink-0 text-[var(--text-muted)]">当前生效模型</span>
                    <span className="truncate font-mono font-medium text-[var(--text)]">
                      {activeModelDisplay}
                    </span>
                  </div>
                  <div className="flex items-center justify-between gap-2">
                    <span className="shrink-0 text-[var(--text-muted)]">推理引擎模式</span>
                    <span className="font-medium text-[var(--text-secondary)]">
                      {llmRuntimeState === "online"
                        ? activeSourceLabel
                        : llmRuntimeState === "offline_fallback"
                          ? "离线规则兜底"
                          : llmRuntimeState === "degraded"
                            ? "推理降级"
                            : llmRuntimeState === "offline_err"
                              ? "未连接"
                              : "检测中"}
                    </span>
                  </div>
                  {effectiveRole === "admin" && (
                    <div className="border-t border-[var(--border)] pt-2 text-[10.5px] text-[var(--text-muted)]">
                      点击可打开大模型 API Key 热配置
                    </div>
                  )}
                </div>
              </TooltipContent>
            </Tooltip>

            <button
              type="button"
              onClick={toggleTheme}
              data-theme-toggle="true"
              aria-label={
                theme === "dark" ? "切换至暖米色浅色模式" : "切换至暖炭深色模式"
              }
              className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-[var(--text-muted)] transition-colors hover:bg-[var(--surface-hover)] hover:text-[var(--text)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60"
            >
              {theme === "dark" ? (
                <Sun className="h-3.5 w-3.5" />
              ) : (
                <Moon className="h-3.5 w-3.5" />
              )}
            </button>

            {/* User Identity Capsule + Portal Menu */}
            <button
              ref={userTriggerRef}
              type="button"
              aria-haspopup="menu"
              aria-expanded={userMenuOpen}
              aria-controls={userMenuOpen ? userMenuId : undefined}
              data-user-menu-trigger="true"
              title={
                auth.user
                  ? `${auth.user.display_name}（@${auth.user.username}）`
                  : "后端当前未开启强制鉴权（IND_OPS_AUTH_REQUIRED=false），点击可登录或切换账号"
              }
              onClick={() => {
                if (userMenuOpen) {
                  closeUserMenu(false);
                } else {
                  closePlatformMenu(false);
                  closeMobileConfig(false);
                  const rect = userTriggerRef.current?.getBoundingClientRect();
                  if (rect && !isTriggerOutsideViewport(rect)) {
                    setUserMenuCoords(
                      computeFloatingCoords({
                        triggerRect: rect,
                        menuWidth: 264,
                        menuHeight: 228,
                        align: "right",
                        gap: 8,
                        viewportPadding: 12,
                        maxMenuHeight: 340,
                        minMenuWidth: 256,
                      }),
                    );
                  }
                  setUserMenuOpen(true);
                }
              }}
              className={cn(
                "inline-flex h-7 items-center gap-1.5 whitespace-nowrap rounded-full border border-[var(--border)] bg-[var(--surface)] pl-2.5 pr-2 text-[11.5px] font-medium text-[var(--text)] transition-colors hover:border-[var(--border-strong)] hover:bg-[var(--surface-hover)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60",
                userMenuOpen && "border-[var(--border-strong)]",
              )}
            >
              <span className="max-w-[60px] sm:max-w-[78px] truncate">
                {auth.user ? auth.user.display_name : "本地模式"}
              </span>
              <span
                className={cn(
                  "hidden sm:inline-flex items-center rounded-full border px-1.5 py-[1px] text-[9.5px] font-medium leading-none",
                  roleUi.badgeClass,
                )}
              >
                {roleUi.badge}
              </span>
              <ChevronDown
                className={cn(
                  "h-3 w-3 text-[var(--text-muted)] transition-transform duration-150",
                  userMenuOpen && "rotate-180",
                )}
              />
            </button>
          </div>
        </div>
      </header>

      {/* Portal User Account Dropdown Menu (Zero Top Bar Layout Shift) */}
      {typeof document !== "undefined" &&
        createPortal(
          <AnimatePresence>
            {userMenuOpen && userMenuCoords && (
              <motion.div
                ref={userMenuRef}
                id={userMenuId}
                role="menu"
                aria-label="当前账户菜单"
                data-user-menu-portal="true"
                initial={
                  prefersReduced
                    ? { opacity: 0 }
                    : {
                        opacity: 0,
                        y: userMenuCoords.side === "bottom" ? -4 : 4,
                        scale: 0.97,
                      }
                }
                animate={{
                  opacity: 1,
                  y: 0,
                  scale: 1,
                  transition: prefersReduced
                    ? { duration: 0.1 }
                    : APPLE_POPOVER_TRANSITION.enter,
                }}
                exit={
                  prefersReduced
                    ? { opacity: 0, transition: { duration: 0.08 } }
                    : {
                        opacity: 0,
                        y: userMenuCoords.side === "bottom" ? -3 : 3,
                        scale: 0.97,
                        transition: APPLE_POPOVER_TRANSITION.exit,
                      }
                }
                style={{
                  position: "fixed",
                  left: userMenuCoords.left,
                  top: userMenuCoords.top,
                  bottom: userMenuCoords.bottom,
                  width: 264,
                  maxHeight: userMenuCoords.maxHeight,
                  transformOrigin: "top right",
                }}
                className="liquid-popover fixed z-50 rounded-2xl p-3.5"
              >
                {auth.user ? (
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-[13px] font-semibold text-[var(--text-primary)]">
                        {auth.user.display_name}
                      </span>
                      <span
                        className={cn(
                          "inline-flex shrink-0 items-center rounded-full border px-2 py-0.5 text-[10px] font-medium leading-none",
                          roleUi.badgeClass,
                        )}
                      >
                        {roleUi.badge}
                      </span>
                    </div>
                    <div className="font-mono text-[11px] text-[var(--text-muted)]">
                      @{auth.user.username}
                    </div>
                    <p className="m-0 pt-1 text-[11px] leading-relaxed text-[var(--text-secondary)]">
                      {roleUi.desc}
                    </p>
                  </div>
                ) : (
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-[13px] font-semibold text-[var(--text-primary)]">
                        本地匿名模式
                      </span>
                      <span
                        className={cn(
                          "inline-flex shrink-0 items-center rounded-full border px-2 py-0.5 text-[10px] font-medium leading-none",
                          roleUi.badgeClass,
                        )}
                      >
                        {roleUi.badge}
                      </span>
                    </div>
                    <div className="font-mono text-[10.5px] text-[var(--text-muted)]">
                      IND_OPS_AUTH_REQUIRED=false
                    </div>
                    <p className="m-0 pt-1 text-[11px] leading-relaxed text-[var(--text-secondary)]">
                      后端当前未开启强制鉴权，您仍可登录指定角色账号以切换用户或验证 RBAC 权限隔离。
                    </p>
                  </div>
                )}

                <div className="mt-3 space-y-1 border-t border-[var(--glass-hairline)] pt-2.5">
                  {effectiveRole === "admin" && (
                    <button
                      type="button"
                      role="menuitem"
                      data-open-llm-config-menu="true"
                      onMouseEnter={() => preloadLlmConfigModal()}
                      onFocus={() => preloadLlmConfigModal()}
                      onClick={() => {
                        closeUserMenu(false);
                        handleOpenLlmModal();
                      }}
                      className="flex w-full items-center justify-between gap-2 rounded-xl px-2.5 py-2 text-xs font-medium text-[var(--text-primary)] transition-colors hover:bg-[var(--surface-hover)] cursor-pointer"
                    >
                      <span className="inline-flex items-center gap-2 min-w-0">
                        <KeyRound className="h-3.5 w-3.5 shrink-0 text-[var(--text-muted)]" />
                        <span className="truncate">大模型与 API Key 配置</span>
                      </span>
                      <span className="shrink-0 rounded-md border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--text-muted)] max-w-[78px] truncate">
                        {activeModelDisplay}
                      </span>
                    </button>
                  )}
                  {auth.user ? (
                    <>
                      <button
                        type="button"
                        role="menuitem"
                        disabled={loggingOut}
                        data-switch-account-btn="true"
                        onMouseEnter={() => preloadLoginView()}
                        onFocus={() => preloadLoginView()}
                        onClick={() => void handleLogout({ switchAccount: true })}
                        className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-xs font-medium text-[var(--text-primary)] transition-colors hover:bg-[var(--surface-hover)] cursor-pointer disabled:opacity-45"
                      >
                        <ArrowLeftRight className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                        <span>{loggingOut ? "正在切换…" : "切换账号"}</span>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        disabled={loggingOut}
                        data-logout-btn="true"
                        onMouseEnter={() => preloadLoginView()}
                        onFocus={() => preloadLoginView()}
                        onClick={() => void handleLogout({ switchAccount: false })}
                        className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-xs font-medium text-[var(--fault)] transition-colors hover:bg-[var(--fault-soft)] cursor-pointer disabled:opacity-45"
                      >
                        <LogOut className="h-3.5 w-3.5" />
                        <span>{loggingOut ? "正在退出…" : "退出登录"}</span>
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      role="menuitem"
                      data-switch-account-btn="true"
                      onMouseEnter={() => preloadLoginView()}
                      onFocus={() => preloadLoginView()}
                      onClick={handleOpenLoginFromAnonymous}
                      className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-xs font-medium text-[var(--text-primary)] transition-colors hover:bg-[var(--surface-hover)] cursor-pointer"
                    >
                      <LogIn className="h-3.5 w-3.5 text-[var(--text-muted)]" />
                      <span>登录 / 切换账号</span>
                    </button>
                  )}
                </div>
              </motion.div>
            )}
          </AnimatePresence>,
          document.body,
        )}

      {/* Portal Platform Config Grouped Secondary Menu (Zero Top Bar Layout Shift) */}
      {typeof document !== "undefined" &&
        createPortal(
          <AnimatePresence>
            {platformMenuOpen && platformMenuCoords && (
              <motion.div
                ref={platformMenuRef}
                id={platformMenuId}
                role="menu"
                aria-label="平台配置二级导航菜单"
                data-platform-menu-portal="true"
                initial={
                  prefersReduced
                    ? { opacity: 0 }
                    : {
                        opacity: 0,
                        y: platformMenuCoords.side === "bottom" ? -5 : 5,
                        scale: 0.97,
                      }
                }
                animate={{
                  opacity: 1,
                  y: 0,
                  scale: 1,
                  transition: prefersReduced
                    ? { duration: 0.1 }
                    : APPLE_POPOVER_TRANSITION.enter,
                }}
                exit={
                  prefersReduced
                    ? { opacity: 0, transition: { duration: 0.08 } }
                    : {
                        opacity: 0,
                        y: platformMenuCoords.side === "bottom" ? -3 : 3,
                        scale: 0.97,
                        transition: APPLE_POPOVER_TRANSITION.exit,
                      }
                }
                style={{
                  position: "fixed",
                  left: platformMenuCoords.left,
                  top: platformMenuCoords.top,
                  bottom: platformMenuCoords.bottom,
                  width: 312,
                  maxHeight: platformMenuCoords.maxHeight,
                  transformOrigin: "top left",
                }}
                className="liquid-popover fixed z-50 overflow-y-auto rounded-2xl p-2"
              >
                {/* Group 1: Assets & Data */}
                <div className="px-2.5 pt-1.5 pb-1 text-[10px] font-medium tracking-[0.12em] text-[var(--text-muted)]">
                  资产与数据
                </div>
                <div className="space-y-0.5">
                  {visibleConfigItems
                    .filter((item) => item.group === "assets")
                    .map((item) => {
                      const Icon = item.icon;
                      const active = activeTab === item.id;
                      return (
                        <button
                          key={item.id}
                          type="button"
                          role="menuitem"
                          data-platform-menu-item={item.id}
                          onMouseEnter={() => preloadTabView(item.id)}
                          onFocus={() => preloadTabView(item.id)}
                          onClick={() => {
                            closePlatformMenu(false);
                            setActiveTab(item.id);
                          }}
                          className={cn(
                            "flex w-full items-start gap-3 rounded-xl px-2.5 py-2 text-left transition-colors cursor-pointer",
                            active
                              ? "bg-[var(--surface-hover)]"
                              : "hover:bg-[var(--surface-hover)]",
                          )}
                        >
                          <span className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-[var(--glass-pill-bg)] text-[var(--text-secondary)]">
                            <Icon className="h-3.5 w-3.5" />
                          </span>
                          <span className="min-w-0 flex-1">
                            <span className="flex items-center justify-between gap-2 text-[12.5px] font-medium text-[var(--text-primary)]">
                              <span className="truncate">{item.title}</span>
                              {active && (
                                <Check className="h-3.5 w-3.5 shrink-0 text-[var(--text-primary)]" />
                              )}
                            </span>
                            <span className="mt-0.5 block truncate text-[11px] text-[var(--text-muted)]">
                              {item.description}
                            </span>
                          </span>
                        </button>
                      );
                    })}
                </div>

                {/* Group 2: Knowledge & Extensions */}
                <div className="mt-2 border-t border-[var(--glass-hairline)] pt-2">
                  <div className="px-2.5 pb-1 text-[10px] font-medium tracking-[0.12em] text-[var(--text-muted)]">
                    知识与扩展
                  </div>
                  <div className="space-y-0.5">
                    {visibleConfigItems
                      .filter((item) => item.group === "extensions")
                      .map((item) => {
                        const Icon = item.icon;
                        const active = activeTab === item.id;
                        return (
                          <button
                            key={item.id}
                            type="button"
                            role="menuitem"
                            data-platform-menu-item={item.id}
                            onMouseEnter={() => preloadTabView(item.id)}
                            onFocus={() => preloadTabView(item.id)}
                            onClick={() => {
                              closePlatformMenu(false);
                              setActiveTab(item.id);
                            }}
                            className={cn(
                              "flex w-full items-start gap-3 rounded-xl px-2.5 py-2 text-left transition-colors cursor-pointer",
                              active
                                ? "bg-black/[0.05] dark:bg-white/[0.08]"
                                : "hover:bg-[var(--surface-hover)]",
                            )}
                          >
                            <span className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-[var(--glass-pill-bg)] text-[var(--text-secondary)]">
                              <Icon className="h-3.5 w-3.5" />
                            </span>
                            <span className="min-w-0 flex-1">
                              <span className="flex items-center justify-between gap-2 text-[12.5px] font-medium text-[var(--text-primary)]">
                                <span className="truncate">{item.title}</span>
                                {active && (
                                  <Check className="h-3.5 w-3.5 shrink-0 text-[var(--text-primary)]" />
                                )}
                              </span>
                              <span className="mt-0.5 block truncate text-[11px] text-[var(--text-muted)]">
                                {item.description}
                              </span>
                            </span>
                          </button>
                        );
                      })}
                  </div>
                </div>

                {/* Group 3: System & Permissions (Admin only) */}
                {effectiveRole === "admin" && (
                  <div className="mt-2 border-t border-[var(--glass-hairline)] pt-2">
                    <div className="px-2.5 pb-1 text-[10px] font-medium tracking-[0.12em] text-[var(--text-muted)]">
                      系统与权限
                    </div>
                    <div className="space-y-0.5">
                      {visibleConfigItems
                        .filter((item) => item.group === "system")
                        .map((item) => {
                          const Icon = item.icon;
                          const active = activeTab === item.id;
                          return (
                            <button
                              key={item.id}
                              type="button"
                              role="menuitem"
                              data-platform-menu-item={item.id}
                              onMouseEnter={() => preloadTabView(item.id)}
                              onFocus={() => preloadTabView(item.id)}
                              onClick={() => {
                                closePlatformMenu(false);
                                setActiveTab(item.id);
                              }}
                              className={cn(
                                "flex w-full items-start gap-3 rounded-xl px-2.5 py-2 text-left transition-colors cursor-pointer",
                                active
                                  ? "bg-black/[0.05] dark:bg-white/[0.08]"
                                  : "hover:bg-[var(--surface-hover)]",
                              )}
                            >
                              <span className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-[var(--glass-pill-bg)] text-[var(--text-secondary)]">
                                <Icon className="h-3.5 w-3.5" />
                              </span>
                              <span className="min-w-0 flex-1">
                                <span className="flex items-center justify-between gap-2 text-[12.5px] font-medium text-[var(--text-primary)]">
                                  <span className="truncate">{item.title}</span>
                                  {active && (
                                    <Check className="h-3.5 w-3.5 shrink-0 text-[var(--text-primary)]" />
                                  )}
                                </span>
                                <span className="mt-0.5 block truncate text-[11px] text-[var(--text-muted)]">
                                  {item.description}
                                </span>
                              </span>
                            </button>
                          );
                        })}

                      <button
                        type="button"
                        role="menuitem"
                        data-platform-menu-item="llm"
                        onMouseEnter={() => preloadLlmConfigModal()}
                        onFocus={() => preloadLlmConfigModal()}
                        onClick={() => {
                          closePlatformMenu(false);
                          handleOpenLlmModal();
                        }}
                        className="flex w-full items-start gap-3 rounded-xl px-2.5 py-2 text-left transition-colors hover:bg-[var(--surface-hover)] cursor-pointer"
                      >
                        <span className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-[var(--glass-pill-bg)] text-[var(--text-secondary)]">
                          <KeyRound className="h-3.5 w-3.5" />
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="flex items-center justify-between gap-2 text-[12.5px] font-medium text-[var(--text-primary)]">
                            <span className="truncate">大模型与 API Key</span>
                            <span className="shrink-0 font-mono text-[10px] text-[var(--text-muted)] max-w-[78px] truncate">
                              {activeModelDisplay}
                            </span>
                          </span>
                          <span className="mt-0.5 block truncate text-[11px] text-[var(--text-muted)]">
                            热切换推理引擎与连接连通性测试
                          </span>
                        </span>
                      </button>
                    </div>
                  </div>
                )}
              </motion.div>
            )}
          </AnimatePresence>,
          document.body,
        )}

      {/* Main Content Stage (1100px default; widened to 1340px on monitor for zero-scroll split view) */}
      <main
        className={cn(
          "mx-auto w-full flex-1 px-4 pb-24 sm:px-6",
          activeTab === "monitor"
            ? "max-w-[1340px] pt-3 sm:pt-3.5 md:pb-4"
            : "max-w-[1100px] pt-6 sm:pt-7 md:pb-12",
        )}
      >
        {/* Lightweight Secondary Sub-Navigation Strip When Inside Platform Config Domain */}
        {isConfigActive && (
          <div
            data-config-subnav="true"
            className="mb-4 flex flex-wrap items-center justify-between gap-3 border-b border-[var(--glass-hairline)] pb-3"
          >
            <div className="flex flex-wrap items-center gap-2.5">
              <span className="text-[11px] font-medium tracking-[0.06em] text-[var(--text-muted)]">
                平台配置
              </span>
              <span className="text-[var(--glass-border-strong)]">/</span>
              <div
                role="tablist"
                aria-label="平台配置二级切换"
                className="inline-flex flex-wrap items-center gap-0.5 rounded-full bg-[var(--glass-pill-bg)] p-0.5"
              >
                {visibleConfigItems.map((item) => {
                  const active = activeTab === item.id;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      data-subnav-tab-id={item.id}
                      onMouseEnter={() => preloadTabView(item.id)}
                      onFocus={() => preloadTabView(item.id)}
                      onClick={() => setActiveTab(item.id)}
                      className={cn(
                        "relative rounded-full px-3 py-1 text-xs font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60",
                        active
                          ? "text-[var(--text-primary)]"
                          : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                      )}
                    >
                      {active && (
                        <motion.span
                          layoutId="apple-config-subnav-pill"
                          transition={APPLE_SPRING}
                          aria-hidden="true"
                          className="liquid-pill-active pointer-events-none absolute inset-0 rounded-full"
                        />
                      )}
                      <span className="relative z-10">{item.label}</span>
                    </button>
                  );
                })}
              </div>
            </div>

            {effectiveRole === "admin" && (
              <button
                type="button"
                onMouseEnter={() => preloadLlmConfigModal()}
                onFocus={() => preloadLlmConfigModal()}
                onClick={handleOpenLlmModal}
                className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11.5px] font-medium text-[var(--text-muted)] transition-colors hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)] cursor-pointer"
              >
                <KeyRound className="h-3 w-3" />
                <span>大模型配置</span>
              </button>
            )}
          </div>
        )}

        <div
          key={`${sessionGeneration}:${activeTab}`}
          className={prefersReduced ? undefined : "apple-view-enter"}
        >
          <Suspense fallback={<ViewLoadingSkeleton />}>
            {activeTab === "home" && (
              <CollaborationView
                userRole={effectiveRole}
                initialDeviceId={collabDraft.deviceId}
                initialQuery={collabDraft.query}
                pendingApprovalCount={pendingApprovals}
                pendingApprovalItems={pendingApprovalItems}
                onApprovalsChanged={handleRefreshGlobalStatus}
                onJumpToApprovals={handleJumpToApprovals}
                onJumpToMonitor={handleJumpToMonitor}
                onJumpToMcp={handleJumpToMcp}
              />
            )}
            {activeTab === "monitor" && (
              <LazyDashboardView
                userRole={effectiveRole}
                initialLineFilter={monitorTarget.lineId}
                initialDeviceId={monitorTarget.deviceId}
                initialSelectSeq={monitorTarget.seq}
                pendingApprovalCount={pendingApprovals}
                pendingApprovalItems={pendingApprovalItems}
                onJumpToApprovals={handleJumpToApprovals}
                onJumpToCollaborate={handleJumpToDiagnose}
                onJumpToMcp={handleJumpToMcp}
                onJumpToAssets={handleJumpToAssets}
                onJumpToKnowledge={handleJumpToKnowledge}
                onJumpToDeviceMetrics={handleJumpToDeviceMetrics}
              />
            )}
            {activeTab === "approvals" && (
              <LazyApprovalsView
                currentUser={auth.user}
                userRole={effectiveRole}
                onApprovalsChanged={handleRefreshGlobalStatus}
                onOpenKnowledge={handleJumpToKnowledge}
              />
            )}
            {activeTab === "assets" && (
              <LazyAssetIngestView
                userRole={effectiveRole}
                initialMetricsDeviceId={assetsMetricsTarget.deviceId}
                initialMetricsSeq={assetsMetricsTarget.seq}
                onClearInitialMetricsDevice={handleClearInitialMetricsDevice}
                onJumpToMonitor={handleJumpToMonitor}
                onJumpToKnowledge={handleJumpToKnowledge}
              />
            )}
            {activeTab === "knowledge" && (
              <LazyKnowledgeView
                userRole={effectiveRole}
                knowledgeMcpEnabled={
                  health
                    ? Object.prototype.hasOwnProperty.call(
                        health.mcp_servers_enabled,
                        "knowledge-mcp",
                      )
                      ? Boolean(health.mcp_servers_enabled["knowledge-mcp"])
                      : true
                    : true
                }
                initialDeviceId={knowledgeTarget.deviceId}
                initialFilterSeq={knowledgeTarget.seq}
                onClearInitialDevice={handleClearInitialKnowledgeDevice}
                onJumpToMcp={handleJumpToMcp}
              />
            )}
            {activeTab === "mcp" && (
              <LazyMcpServersView
                userRole={effectiveRole}
                onStatusChanged={handleRefreshGlobalStatus}
                onOpenLlmConfig={effectiveRole === "admin" ? handleOpenLlmModal : undefined}
              />
            )}
            {activeTab === "users" && effectiveRole === "admin" && (
              <LazyUsersView
                currentUser={auth.user}
                onCurrentUserUpdated={(updated) =>
                  setAuth((prev) =>
                    prev.user && prev.user.user_id === updated.user_id
                      ? { ...prev, user: updated }
                      : prev,
                  )
                }
              />
            )}
            {activeTab === "audit-logs" && <LazyAuditLogsView userRole={effectiveRole} />}
          </Suspense>
        </div>
      </main>

      {effectiveRole === "admin" && (llmModalOpen || llmModalMounted) && (
        <Suspense fallback={null}>
          <LazyLlmConfigModal
            key={sessionGeneration}
            open={llmModalOpen}
            onOpenChange={setLlmModalOpen}
            onConfigUpdated={() => void refreshGlobalStatus({ force: true })}
          />
        </Suspense>
      )}

      {/* Mobile Secondary Config Sheet Portal (< 768px) */}
      {typeof document !== "undefined" &&
        createPortal(
          <AnimatePresence>
            {mobileConfigOpen && (
              <div className="md:hidden fixed inset-0 z-50">
                <motion.div
                  initial={{ opacity: 0 }}
                  animate={{ opacity: 1 }}
                  exit={{ opacity: 0 }}
                  transition={{ duration: 0.16 }}
                  onClick={() => setMobileConfigOpen(false)}
                  className="absolute inset-0 bg-[#1c1a17]/45 dark:bg-[#0e0d0b]/70"
                />
                <motion.div
                  id={mobileConfigSheetId}
                  role="menu"
                  aria-label="移动端平台配置菜单"
                  data-mobile-config-sheet="true"
                  initial={prefersReduced ? { opacity: 0 } : { opacity: 0, y: 16, scale: 0.98 }}
                  animate={{ opacity: 1, y: 0, scale: 1 }}
                  exit={prefersReduced ? { opacity: 0 } : { opacity: 0, y: 12, scale: 0.98 }}
                  transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
                  className="liquid-popover absolute inset-x-3 bottom-20 max-h-[70vh] overflow-y-auto rounded-2xl p-2.5"
                >
                  <div className="px-2.5 pt-1 pb-1.5 text-[10.5px] font-medium tracking-[0.12em] text-[var(--text-muted)]">
                    平台配置
                  </div>
                  <div className="space-y-0.5">
                    {visibleConfigItems.map((item) => {
                      const Icon = item.icon;
                      const active = activeTab === item.id;
                      return (
                        <button
                          key={item.id}
                          type="button"
                          role="menuitem"
                          data-mobile-config-item={item.id}
                          onClick={() => {
                            setMobileConfigOpen(false);
                            setActiveTab(item.id);
                          }}
                          className={cn(
                            "flex w-full items-center gap-3 rounded-xl px-2.5 py-2.5 text-left transition-colors cursor-pointer",
                            active
                              ? "bg-[var(--surface-hover)]"
                              : "hover:bg-[var(--surface-hover)]",
                          )}
                        >
                          <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[var(--glass-pill-bg)] text-[var(--text-secondary)]">
                            <Icon className="h-4 w-4" />
                          </span>
                          <span className="min-w-0 flex-1">
                            <span className="block truncate text-[13px] font-medium text-[var(--text-primary)]">
                              {item.title}
                            </span>
                            <span className="block truncate text-[11px] text-[var(--text-muted)]">
                              {item.description}
                            </span>
                          </span>
                          {active && (
                            <Check className="h-4 w-4 shrink-0 text-[var(--text-primary)]" />
                          )}
                        </button>
                      );
                    })}

                    {effectiveRole === "admin" && (
                      <button
                        type="button"
                        role="menuitem"
                        data-mobile-config-item="llm"
                        onClick={() => {
                          setMobileConfigOpen(false);
                          handleOpenLlmModal();
                        }}
                        className="flex w-full items-center gap-3 rounded-xl px-2.5 py-2.5 text-left transition-colors hover:bg-[var(--surface-hover)] cursor-pointer border-t border-[var(--glass-hairline)] mt-1 pt-2.5"
                      >
                        <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[var(--glass-pill-bg)] text-[var(--text-secondary)]">
                          <KeyRound className="h-4 w-4" />
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="block truncate text-[13px] font-medium text-[var(--text-primary)]">
                            大模型与 API Key
                          </span>
                          <span className="block truncate text-[11px] text-[var(--text-muted)]">
                            当前模型：{activeModelDisplay}
                          </span>
                        </span>
                      </button>
                    )}
                  </div>
                </motion.div>
              </div>
            )}
          </AnimatePresence>,
          document.body,
        )}

      {/* Mobile Fixed Bottom Dock (< 768px) */}
      <nav
        aria-label="移动端底部导航"
        role="tablist"
        data-mobile-dock="true"
        className="md:hidden fixed bottom-3 inset-x-3 z-40"
      >
        <div className="grid grid-cols-4 gap-1 rounded-2xl border border-[var(--border)] bg-[var(--surface)] p-1 shadow-[var(--shadow-card)]">
          {PRIMARY_NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const isActive = activeTab === item.id && !mobileConfigOpen;
            return (
              <button
                key={item.id}
                type="button"
                role="tab"
                aria-selected={isActive}
                data-mobile-tab-id={item.id}
                onClick={() => {
                  setMobileConfigOpen(false);
                  setActiveTab(item.id);
                }}
                className={cn(
                  "relative flex min-w-0 flex-col items-center justify-center gap-0.5 rounded-xl py-1.5 text-[10.5px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60",
                  isActive
                    ? "text-[var(--text)]"
                    : "text-[var(--text-muted)]",
                )}
              >
                {isActive && (
                  <motion.span
                    layoutId="apple-mobile-dock-pill"
                    transition={APPLE_SPRING}
                    className="liquid-pill-active absolute inset-0 rounded-xl"
                  />
                )}
                <span className="relative z-10 flex items-center justify-center">
                  <Icon className="h-4 w-4" />
                  {item.id === "approvals" && pendingApprovals > 0 && (
                    <span className="absolute -right-2.5 -top-1 inline-flex h-3.5 min-w-3.5 items-center justify-center rounded-full bg-[var(--accent)] px-1 font-mono text-[9px] font-semibold tabular-nums text-[#fffdf9]">
                      {pendingApprovals}
                    </span>
                  )}
                </span>
                <span className="relative z-10 truncate">{item.mobileLabel}</span>
              </button>
            );
          })}

          <button
            ref={mobileConfigTriggerRef}
            type="button"
            role="tab"
            aria-selected={isConfigActive || mobileConfigOpen}
            aria-haspopup="menu"
            aria-expanded={mobileConfigOpen}
            aria-controls={mobileConfigOpen ? mobileConfigSheetId : undefined}
            data-mobile-tab-id="platform"
            onClick={() => {
              if (mobileConfigOpen) {
                closeMobileConfig(false);
              } else {
                closeUserMenu(false);
                closePlatformMenu(false);
                setMobileConfigOpen(true);
              }
            }}
            className={cn(
              "relative flex min-w-0 flex-col items-center justify-center gap-0.5 rounded-xl py-1.5 text-[10.5px] font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/60",
              isConfigActive || mobileConfigOpen
                ? "text-[var(--text-primary)]"
                : "text-[var(--text-muted)]",
            )}
          >
            {(isConfigActive || mobileConfigOpen) && (
              <motion.span
                layoutId="apple-mobile-dock-pill"
                transition={APPLE_SPRING}
                className="liquid-pill-active absolute inset-0 rounded-xl"
              />
            )}
            <span className="relative z-10 flex items-center justify-center">
              <SlidersHorizontal className="h-4 w-4" />
            </span>
            <span className="relative z-10 truncate">配置</span>
          </button>
        </div>
      </nav>
    </div>
  );
}

export default App;
