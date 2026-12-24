import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { motion, useReducedMotion } from "motion/react";
import {
  AlertTriangle,
  Eye,
  EyeOff,
  Loader2,
  Pencil,
  Plus,
  RefreshCw,
  Shield,
  Trash2,
  Users,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient, isAbortError } from "../api/client";
import { APPLE_EASE, APPLE_SPRING, appleStaggerDelay } from "../lib/motion";
import { cn, formatDateTime } from "../lib/utils";
import type { UserItem, UserRole } from "../types/api";
import { AppleSurface } from "./fx/AppleSurface";
import { NumberTicker } from "./fx/NumberTicker";
import { RippleButton } from "./fx/RippleButton";
import { Badge } from "./ui/badge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "./ui/dialog";
import { Skeleton } from "./ui/skeleton";
import { Switch } from "./ui/switch";

interface UsersViewProps {
  currentUser: UserItem | null;
  onCurrentUserUpdated?: (updated: UserItem) => void;
}

const USERNAME_RE = /^[a-zA-Z0-9][a-zA-Z0-9_.-]{2,31}$/;

const ROLE_META: Record<
  UserRole,
  { label: string; variant: "violet" | "info" | "neutral"; desc: string }
> = {
  admin: {
    label: "管理员",
    variant: "violet",
    desc: "全量系统控制、MCP 热插拔、产线/设备删除与用户权限管理",
  },
  operator: {
    label: "运维员",
    variant: "info",
    desc: "多智能体诊断、人工审批决策、新建/编辑产线与设备及查看凭证",
  },
  viewer: {
    label: "只读",
    variant: "neutral",
    desc: "设备实时监控、告警、历史轨迹与审批队列只读巡检",
  },
};

function getRoleMeta(role: UserRole) {
  return Object.prototype.hasOwnProperty.call(ROLE_META, role)
    ? ROLE_META[role]
    : ROLE_META.viewer;
}

export function UsersView({ currentUser, onCurrentUserUpdated }: UsersViewProps) {
  const prefersReduced = useReducedMotion();
  const [users, setUsers] = useState<UserItem[]>([]);
  const [roleFilter, setRoleFilter] = useState<"all" | UserRole>("all");
  const [loading, setLoading] = useState<boolean>(true);
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // Create / Edit User Dialog
  const [modalMode, setModalMode] = useState<"create" | "edit" | null>(null);
  const [editingUser, setEditingUser] = useState<UserItem | null>(null);
  const [usernameInput, setUsernameInput] = useState<string>("");
  const [displayNameInput, setDisplayNameInput] = useState<string>("");
  const [roleInput, setRoleInput] = useState<UserRole>("operator");
  const [passwordInput, setPasswordInput] = useState<string>("");
  const [showPassword, setShowPassword] = useState<boolean>(false);
  const [activeInput, setActiveInput] = useState<boolean>(true);
  const [saving, setSaving] = useState<boolean>(false);

  // Quick toggle busy map
  const [togglingMap, setTogglingMap] = useState<Record<string, boolean>>({});

  // Delete confirm
  const [deleteTarget, setDeleteTarget] = useState<UserItem | null>(null);
  const [deleting, setDeleting] = useState<boolean>(false);

  const loadAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      loadAbortRef.current?.abort();
    };
  }, []);

  const loadUsers = useCallback(async (manual = false) => {
    loadAbortRef.current?.abort();
    const controller = new AbortController();
    loadAbortRef.current = controller;

    if (manual) setRefreshing(true);
    else setLoading(true);
    setErrorMsg(null);
    try {
      const res = await apiClient.listUsers({ signal: controller.signal });
      if (controller.signal.aborted) return;
      setUsers(res.users);
      if (manual) {
        toast.success(`已刷新用户列表（共 ${res.users.length} 个账号）`);
      }
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "加载用户列表失败";
      setErrorMsg(msg);
      if (manual) toast.error(msg);
    } finally {
      if (loadAbortRef.current === controller) {
        loadAbortRef.current = null;
      }
      if (!controller.signal.aborted) {
        setLoading(false);
        setRefreshing(false);
      }
    }
  }, []);

  useEffect(() => {
    void loadUsers(false);
  }, [loadUsers]);

  const counts = useMemo(() => {
    let admin = 0;
    let operator = 0;
    let viewer = 0;
    for (const u of users) {
      if (u.role === "admin") admin++;
      else if (u.role === "operator") operator++;
      else viewer++;
    }
    return { total: users.length, admin, operator, viewer };
  }, [users]);

  const filteredUsers = useMemo(() => {
    if (roleFilter === "all") return users;
    return users.filter((u) => u.role === roleFilter);
  }, [roleFilter, users]);

  const isSelf = (u: UserItem | null): boolean =>
    Boolean(u && currentUser && u.user_id === currentUser.user_id);

  const openCreateModal = () => {
    setEditingUser(null);
    setUsernameInput("");
    setDisplayNameInput("");
    setRoleInput("operator");
    setPasswordInput("");
    setShowPassword(false);
    setActiveInput(true);
    setModalMode("create");
  };

  const openEditModal = (user: UserItem) => {
    setEditingUser(user);
    setUsernameInput(user.username);
    setDisplayNameInput(user.display_name);
    setRoleInput(user.role);
    setPasswordInput("");
    setShowPassword(false);
    setActiveInput(user.is_active);
    setModalMode("edit");
  };

  const handleSaveUser = async () => {
    if (saving || !modalMode) return;
    const cleanUsername = usernameInput.trim();
    const cleanDisplay = displayNameInput.trim();

    if (modalMode === "create" && !USERNAME_RE.test(cleanUsername)) {
      toast.warning("用户名需 3-32 位，以字母或数字开头，仅允许字母、数字与 _ . -");
      return;
    }
    if (!cleanDisplay) {
      toast.warning("请填写显示名称。");
      return;
    }
    if (modalMode === "create" && passwordInput.length < 6) {
      toast.warning("初始密码长度至少为 6 位。");
      return;
    }
    if (modalMode === "edit" && passwordInput.length > 0 && passwordInput.length < 6) {
      toast.warning("重置密码长度至少为 6 位（不修改请留空）。");
      return;
    }

    setSaving(true);
    try {
      if (modalMode === "create") {
        const created = await apiClient.createUser({
          username: cleanUsername,
          display_name: cleanDisplay,
          role: roleInput,
          password: passwordInput,
          is_active: activeInput,
        });
        toast.success(`已创建账号 ${created.username}`);
        setModalMode(null);
        await loadUsers(false);
      } else if (editingUser) {
        const editingSelf = isSelf(editingUser);
        const updated = await apiClient.updateUser(editingUser.user_id, {
          display_name: cleanDisplay,
          role: editingSelf ? undefined : roleInput,
          is_active: editingSelf ? undefined : activeInput,
          password: passwordInput ? passwordInput : undefined,
        });
        if (editingSelf) {
          onCurrentUserUpdated?.(updated);
        }
        toast.success(`已更新账号 ${updated.username}`);
        setModalMode(null);
        await loadUsers(false);
      }
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 409) {
        toast.warning(`操作被安全策略拦截（409）`, { description: err.message });
      } else if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error(modalMode === "create" ? "创建用户失败" : "更新用户失败");
      }
    } finally {
      setSaving(false);
    }
  };

  const handleToggleActive = async (user: UserItem, nextActive: boolean) => {
    if (isSelf(user)) {
      toast.warning("不能停用当前正在登录的管理员自身账号。");
      return;
    }
    if (togglingMap[user.user_id]) return;

    setTogglingMap((prev) => ({ ...prev, [user.user_id]: true }));
    try {
      await apiClient.updateUser(user.user_id, { is_active: nextActive });
      toast.success(`账号 ${user.username} 已${nextActive ? "启用" : "停用"}`);
      await loadUsers(false);
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 409) {
        toast.warning("操作被安全策略拦截（409）", { description: err.message });
      } else if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error("切换账号状态失败");
      }
    } finally {
      setTogglingMap((prev) => {
        const next = { ...prev };
        delete next[user.user_id];
        return next;
      });
    }
  };

  const handleDeleteUser = async () => {
    if (!deleteTarget || deleting) return;
    setDeleting(true);
    try {
      await apiClient.deleteUser(deleteTarget.user_id);
      toast.success(`已删除账号 ${deleteTarget.username}`);
      setDeleteTarget(null);
      await loadUsers(false);
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 409) {
        toast.warning("删除被拦截（409）", { description: err.message });
      } else if (err instanceof ApiClientError) {
        toast.error(`[${err.errorCode}] ${err.message}`);
      } else {
        toast.error("删除账号失败");
      }
    } finally {
      setDeleting(false);
    }
  };

  const editingSelf = isSelf(editingUser);

  return (
    <div data-users-view="true" className="mx-auto max-w-4xl space-y-5">
      {/* Minimal Editorial Header */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="text-[10.5px] font-medium uppercase tracking-[0.2em] text-[var(--text-muted)]">
            ROLE-BASED ACCESS CONTROL
          </div>
          <h2 className="mt-1 text-2xl font-semibold tracking-tight text-[var(--text-primary)]">
            用户与角色管理
          </h2>
        </div>

        <div className="flex items-center gap-2">
          <RippleButton
            variant="apple"
            size="sm"
            data-create-user-btn="true"
            onClick={openCreateModal}
          >
            <Plus className="h-3.5 w-3.5" />
            <span>新建用户</span>
          </RippleButton>
          <button
            type="button"
            aria-label="刷新用户列表"
            onClick={() => void loadUsers(true)}
            disabled={refreshing}
            className="flex h-8 w-8 items-center justify-center rounded-full text-[var(--text-muted)] transition-colors hover:bg-[var(--glass-pill-bg)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", refreshing && "animate-spin")} />
          </button>
        </div>
      </div>

      {/* Compact Summary Bar */}
      <AppleSurface className="liquid-glass flex flex-wrap items-center justify-between gap-3 rounded-2xl px-4 py-3">
        <div className="flex items-center gap-2.5">
          <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-violet-500/20 bg-violet-500/10 text-violet-600 dark:text-violet-400">
            <Users className="h-3.5 w-3.5" />
          </div>
          <span className="text-xs font-medium text-[var(--text-primary)]">
            RBAC 权限隔离
            <span className="mx-1.5 text-[var(--text-muted)]">·</span>
            <span className="font-normal text-[var(--text-secondary)]">
              scrypt 密码哈希与会话即时吊销
            </span>
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-3 text-xs">
          <div className="inline-flex items-center gap-1.5">
            <span className="text-[var(--text-muted)]">总账号</span>
            <NumberTicker
              value={counts.total}
              className="font-mono font-medium text-[var(--text-primary)]"
            />
          </div>
          <span className="h-3 w-px bg-[var(--glass-hairline)]" />
          <div className="inline-flex items-center gap-1.5">
            <span className="h-1.5 w-1.5 rounded-full bg-violet-400" />
            <span className="text-[var(--text-muted)]">管理员</span>
            <NumberTicker
              value={counts.admin}
              className="font-mono font-medium text-[var(--text-primary)]"
            />
          </div>
          <span className="h-3 w-px bg-[var(--glass-hairline)]" />
          <div className="inline-flex items-center gap-1.5">
            <span className="h-1.5 w-1.5 rounded-full bg-sky-400" />
            <span className="text-[var(--text-muted)]">运维员</span>
            <NumberTicker
              value={counts.operator}
              className="font-mono font-medium text-[var(--text-primary)]"
            />
          </div>
          <span className="h-3 w-px bg-[var(--glass-hairline)]" />
          <div className="inline-flex items-center gap-1.5">
            <span className="h-1.5 w-1.5 rounded-full bg-zinc-400" />
            <span className="text-[var(--text-muted)]">只读</span>
            <NumberTicker
              value={counts.viewer}
              className="font-mono font-medium text-[var(--text-primary)]"
            />
          </div>
        </div>
      </AppleSurface>

      {/* Role Segmented Filter with Apple Spring layoutId Pill */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div
          role="tablist"
          aria-label="按角色筛选用户"
          className="inline-flex flex-wrap items-center gap-0.5 rounded-full bg-[var(--glass-pill-bg)] p-0.5"
        >
          {(
            [
              { id: "all", label: "全部", count: counts.total },
              { id: "admin", label: "管理员", count: counts.admin },
              { id: "operator", label: "运维员", count: counts.operator },
              { id: "viewer", label: "只读", count: counts.viewer },
            ] as const
          ).map((opt) => {
            const active = roleFilter === opt.id;
            return (
              <button
                key={opt.id}
                type="button"
                role="tab"
                aria-selected={active}
                data-user-role-filter={opt.id}
                onClick={() => setRoleFilter(opt.id)}
                className={cn(
                  "relative inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-medium transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400",
                  active
                    ? "text-[var(--text-primary)]"
                    : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                )}
              >
                {active && (
                  <motion.span
                    layoutId="users-role-filter-pill"
                    transition={APPLE_SPRING}
                    aria-hidden="true"
                    className="liquid-pill-active pointer-events-none absolute inset-0 rounded-full"
                  />
                )}
                <span className="relative z-10">{opt.label}</span>
                <span
                  className={cn(
                    "relative z-10 font-mono text-[10.5px] tabular-nums",
                    active ? "text-[var(--text-secondary)]" : "opacity-65",
                  )}
                >
                  {opt.count}
                </span>
              </button>
            );
          })}
        </div>
      </div>

      {errorMsg && (
        <div className="flex items-center justify-between gap-3 rounded-2xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-4 py-3 text-xs text-rose-700 dark:text-rose-200">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>{errorMsg}</span>
          </div>
          <RippleButton variant="glass" size="xs" onClick={() => void loadUsers(true)}>
            重试
          </RippleButton>
        </div>
      )}

      {/* Clean Aligned User List */}
      <AppleSurface className="liquid-glass-elevated overflow-hidden rounded-2xl">
        {loading && users.length === 0 ? (
          <div className="space-y-2 p-4">
            {[0, 1, 2].map((i) => (
              <Skeleton key={i} className="h-16 rounded-xl" />
            ))}
          </div>
        ) : filteredUsers.length === 0 ? (
          <div className="py-14 text-center text-xs text-[var(--text-muted)]">
            当前筛选条件下暂无用户记录。
          </div>
        ) : (
          <div key={roleFilter} className="divide-y divide-[var(--glass-hairline)]">
            {filteredUsers.map((user, idx) => {
              const roleInfo = getRoleMeta(user.role);
              const selfRow = isSelf(user);
              const isToggling = Boolean(togglingMap[user.user_id]);
              return (
                <motion.div
                  key={user.user_id}
                  initial={prefersReduced ? false : { opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{
                    duration: 0.22,
                    delay: appleStaggerDelay(idx, 0.028),
                    ease: APPLE_EASE,
                  }}
                  data-user-row={user.username}
                  className={cn(
                    "flex flex-col gap-3 px-4 py-4 sm:flex-row sm:items-center sm:justify-between sm:px-5 transition-colors hover:bg-[var(--surface-subtle)]",
                    !user.is_active && "opacity-65",
                  )}
                >
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-[13.5px] font-medium text-[var(--text-primary)]">
                        {user.display_name}
                      </span>
                      <span className="font-mono text-xs text-[var(--text-muted)]">
                        @{user.username}
                      </span>
                      <Badge variant={roleInfo.variant}>{roleInfo.label}</Badge>
                      <Badge variant={user.is_active ? "ok" : "neutral"}>
                        {user.is_active ? "启用" : "已停用"}
                      </Badge>
                      {selfRow && (
                        <span className="inline-flex items-center gap-1 rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-2 py-0.5 text-[10px] font-medium text-[var(--text-secondary)]">
                          <Shield className="h-2.5 w-2.5" />
                          当前账号
                        </span>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-2 text-[11px] text-[var(--text-muted)]">
                      <span>{roleInfo.desc}</span>
                      <span className="hidden sm:inline">·</span>
                      <span className="font-mono tabular-nums">
                        创建于 {formatDateTime(user.created_at)}
                      </span>
                    </div>
                  </div>

                  <div className="flex items-center justify-end gap-2.5">
                    <div
                      title={
                        selfRow
                          ? "不可停用当前登录的管理员自身账号"
                          : user.is_active
                            ? "点击停用此账号"
                            : "点击重新启用此账号"
                      }
                      className="flex items-center gap-2"
                    >
                      <Switch
                        checked={user.is_active}
                        disabled={selfRow || isToggling}
                        aria-label={`切换账号 ${user.username} 启停状态`}
                        onCheckedChange={(checked) =>
                          void handleToggleActive(user, checked)
                        }
                      />
                    </div>

                    <button
                      type="button"
                      aria-label={`编辑账号 ${user.username}`}
                      onClick={() => openEditModal(user)}
                      className="flex h-7 w-7 items-center justify-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-secondary)] transition-colors hover:border-[var(--glass-border-strong)] hover:text-[var(--text-primary)] cursor-pointer"
                    >
                      <Pencil className="h-3 w-3" />
                    </button>

                    <button
                      type="button"
                      disabled={selfRow}
                      title={
                        selfRow
                          ? "不可删除当前登录的管理员自身账号"
                          : `删除账号 ${user.username}`
                      }
                      aria-label={`删除账号 ${user.username}`}
                      onClick={() => setDeleteTarget(user)}
                      className="flex h-7 w-7 items-center justify-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-muted)] transition-colors hover:border-[var(--semantic-danger-border)] hover:text-rose-500 cursor-pointer disabled:pointer-events-none disabled:opacity-35"
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  </div>
                </motion.div>
              );
            })}
          </div>
        )}
      </AppleSurface>

      {/* Create / Edit User Dialog */}
      <Dialog
        open={modalMode !== null}
        onOpenChange={(open) => {
          if (!open && !saving) setModalMode(null);
        }}
      >
        <DialogContent className="max-w-[460px]">
          <DialogHeader>
            <DialogTitle>
              {modalMode === "create"
                ? "新建系统用户"
                : `编辑账号 · @${editingUser?.username ?? ""}`}
            </DialogTitle>
            <DialogDescription>
              {modalMode === "create"
                ? "创建具备明确 RBAC 角色边界的工业运维账号。"
                : "修改显示名、角色权限或重置密码（重置密码将立即吊销该账号既有会话）。"}
            </DialogDescription>
          </DialogHeader>

          <div className="mt-4 space-y-3.5">
            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-[var(--text-secondary)]">
                用户名 *
              </span>
              <input
                type="text"
                maxLength={32}
                disabled={modalMode === "edit"}
                value={usernameInput}
                onChange={(e) => setUsernameInput(e.target.value)}
                placeholder="例如 ops_zhang"
                className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 font-mono text-xs text-[var(--text-primary)] placeholder:font-sans placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none disabled:opacity-60"
              />
            </label>

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-[var(--text-secondary)]">
                显示名 *
              </span>
              <input
                type="text"
                maxLength={128}
                value={displayNameInput}
                onChange={(e) => setDisplayNameInput(e.target.value)}
                placeholder="例如 张工（白班运维）"
                className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
              />
            </label>

            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-xs">
                <span className="font-medium text-[var(--text-secondary)]">
                  RBAC 角色 *
                </span>
                {editingSelf && (
                  <span className="text-[11px] text-[var(--text-muted)]">
                    自身管理员账号不可降权
                  </span>
                )}
              </div>
              <div className="grid grid-cols-3 gap-2">
                {(["admin", "operator", "viewer"] as const).map((r) => {
                  const meta = getRoleMeta(r);
                  const selected = roleInput === r;
                  const disabled = editingSelf && r !== "admin";
                  return (
                    <button
                      key={r}
                      type="button"
                      disabled={disabled}
                      onClick={() => setRoleInput(r)}
                      className={cn(
                        "relative rounded-xl border px-2.5 py-2 text-center text-xs font-medium transition-colors cursor-pointer disabled:pointer-events-none disabled:opacity-40",
                        selected
                          ? "border-transparent text-[var(--text-primary)]"
                          : "border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                      )}
                    >
                      {selected && (
                        <motion.span
                          layoutId="user-modal-role-pill"
                          transition={APPLE_SPRING}
                          aria-hidden="true"
                          className="pointer-events-none absolute inset-0 rounded-xl border border-[var(--glass-border-strong)] bg-[var(--surface-hover)]"
                        />
                      )}
                      <span className="relative z-10">{meta.label}</span>
                    </button>
                  );
                })}
              </div>
            </div>

            <label className="block space-y-1.5">
              <span className="text-xs font-medium text-[var(--text-secondary)]">
                {modalMode === "create"
                  ? "初始密码（至少 6 位）*"
                  : "重置密码（留空则保持原密码）"}
              </span>
              <div className="relative flex items-center">
                <input
                  type={showPassword ? "text" : "password"}
                  maxLength={128}
                  value={passwordInput}
                  onChange={(e) => setPasswordInput(e.target.value)}
                  placeholder={modalMode === "create" ? "输入至少 6 位密码" : "留空不修改"}
                  className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] pl-3 pr-9 font-mono text-xs text-[var(--text-primary)] placeholder:font-sans placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                />
                <button
                  type="button"
                  tabIndex={-1}
                  onClick={() => setShowPassword((v) => !v)}
                  aria-label={showPassword ? "隐藏密码" : "显示密码"}
                  className="absolute right-2.5 text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
                >
                  {showPassword ? (
                    <EyeOff className="h-3.5 w-3.5" />
                  ) : (
                    <Eye className="h-3.5 w-3.5" />
                  )}
                </button>
              </div>
            </label>

            <div className="flex items-center justify-between gap-3 rounded-xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-3.5 py-2.5">
              <div>
                <div className="text-xs font-medium text-[var(--text-primary)]">
                  启用账号
                </div>
                <div className="text-[11px] text-[var(--text-muted)]">
                  {editingSelf
                    ? "当前登录的管理员账号无法停用自身。"
                    : "停用后将立即吊销该账号的所有在线会话。"}
                </div>
              </div>
              <Switch
                checked={activeInput}
                disabled={editingSelf}
                onCheckedChange={setActiveInput}
                aria-label="是否启用该账号"
              />
            </div>
          </div>

          <DialogFooter>
            <RippleButton
              variant="glass"
              size="sm"
              disabled={saving}
              onClick={() => setModalMode(null)}
            >
              取消
            </RippleButton>
            <RippleButton
              variant="apple"
              size="sm"
              disabled={saving}
              onClick={() => void handleSaveUser()}
            >
              {saving ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  <span>保存中…</span>
                </>
              ) : modalMode === "create" ? (
                <span>确认创建</span>
              ) : (
                <span>保存更改</span>
              )}
            </RippleButton>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Delete User Confirm Dialog */}
      <Dialog
        open={deleteTarget !== null}
        onOpenChange={(open) => {
          if (!open && !deleting) setDeleteTarget(null);
        }}
      >
        <DialogContent className="max-w-[420px]">
          <DialogHeader>
            <DialogTitle>确认删除用户？</DialogTitle>
            <DialogDescription>
              即将永久删除账号{" "}
              <strong className="font-mono text-[var(--text-primary)]">
                @{deleteTarget?.username}
              </strong>
              （{deleteTarget?.display_name}）并撤销其所有会话。
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <RippleButton
              variant="glass"
              size="sm"
              disabled={deleting}
              onClick={() => setDeleteTarget(null)}
            >
              取消
            </RippleButton>
            <RippleButton
              variant="danger"
              size="sm"
              disabled={deleting}
              onClick={() => void handleDeleteUser()}
            >
              {deleting ? "删除中…" : "确认删除"}
            </RippleButton>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
