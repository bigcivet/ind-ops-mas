import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import {
  AlertCircle,
  ArrowRight,
  Check,
  Loader2,
  Lock,
  Pencil,
  Plus,
  RefreshCw,
  SlidersHorizontal,
  Sparkles,
  Trash2,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient, isAbortError } from "../api/client";
import {
  BUILTIN_MAX_LIMITS,
  BUILTIN_UPPER_ONLY_KEYS,
  MAX_CUSTOM_METRICS_PER_DEVICE,
  clampPrecision,
  evaluateMetricThresholds,
  formatThresholdRangeText,
  validateClientMetricKey,
} from "../lib/thingModel";
import { cn, formatShortTime } from "../lib/utils";
import type {
  DeviceMetricItem,
  DeviceMetricListResponse,
  DeviceMetricUpdateRequest,
  RuleSeverity,
  UserRole,
} from "../types/api";
import { RippleButton } from "./fx/RippleButton";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "./ui/dialog";
import { Skeleton } from "./ui/skeleton";
import { Switch } from "./ui/switch";

interface ThingModelModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  device: {
    device_id: string;
    name: string;
    line_id?: string;
  } | null;
  userRole: UserRole;
  onMetricsChanged?: () => void;
  onJumpToMonitor?: (lineId?: string, deviceId?: string) => void;
}

function parseOptionalThreshold(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const num = Number(trimmed);
  return Number.isFinite(num) ? num : Number.NaN;
}

export function ThingModelModal({
  open,
  onOpenChange,
  device,
  userRole,
  onMetricsChanged,
  onJumpToMonitor,
}: ThingModelModalProps) {
  const prefersReduced = useReducedMotion();
  const isAdmin = userRole === "admin";

  const [data, setData] = useState<DeviceMetricListResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // Create custom metric form state (admin only)
  const [createOpen, setCreateOpen] = useState<boolean>(false);
  const [newKey, setNewKey] = useState<string>("");
  const [newName, setNewName] = useState<string>("");
  const [newUnit, setNewUnit] = useState<string>("");
  const [newPrecision, setNewPrecision] = useState<string>("1");
  const [newMin, setNewMin] = useState<string>("");
  const [newMax, setNewMax] = useState<string>("");
  const [newSeverity, setNewSeverity] = useState<RuleSeverity>("warning");
  const [newVisible, setNewVisible] = useState<boolean>(true);
  const [creating, setCreating] = useState<boolean>(false);
  const [createError, setCreateError] = useState<string | null>(null);

  // Inline edit state (admin only)
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [editName, setEditName] = useState<string>("");
  const [editUnit, setEditUnit] = useState<string>("");
  const [editPrecision, setEditPrecision] = useState<string>("1");
  const [editMin, setEditMin] = useState<string>("");
  const [editMax, setEditMax] = useState<string>("");
  const [editSeverity, setEditSeverity] = useState<RuleSeverity>("warning");
  const [editEnabled, setEditEnabled] = useState<boolean>(true);
  const [editSortOrder, setEditSortOrder] = useState<string>("100");
  const [editError, setEditError] = useState<string | null>(null);
  const [savingEditKey, setSavingEditKey] = useState<string | null>(null);

  // Inline visibility toggle & two-step delete state
  const [togglingKeys, setTogglingKeys] = useState<ReadonlySet<string>>(() => new Set());
  const [confirmDeleteKey, setConfirmDeleteKey] = useState<string | null>(null);
  const [deletingKey, setDeletingKey] = useState<string | null>(null);

  const loadAbortRef = useRef<AbortController | null>(null);
  const mutationControllersRef = useRef<Set<AbortController>>(new Set());
  const togglingKeysRef = useRef<Set<string>>(new Set());
  const activeDeviceIdRef = useRef<string | null>(null);

  const deviceId = device?.device_id ?? null;

  const abortAllRequests = useCallback(() => {
    loadAbortRef.current?.abort();
    loadAbortRef.current = null;
    for (const controller of mutationControllersRef.current) {
      controller.abort();
    }
    mutationControllersRef.current.clear();
  }, []);

  const registerMutationController = useCallback(() => {
    const controller = new AbortController();
    mutationControllersRef.current.add(controller);
    return controller;
  }, []);

  const releaseMutationController = useCallback((controller: AbortController) => {
    mutationControllersRef.current.delete(controller);
  }, []);

  const resetFormStates = useCallback(() => {
    setLoading(false);
    setRefreshing(false);
    setErrorMsg(null);
    setCreateOpen(false);
    setNewKey("");
    setNewName("");
    setNewUnit("");
    setNewPrecision("1");
    setNewMin("");
    setNewMax("");
    setNewSeverity("warning");
    setNewVisible(true);
    setCreating(false);
    setCreateError(null);
    setEditingKey(null);
    setEditError(null);
    setSavingEditKey(null);
    togglingKeysRef.current.clear();
    setTogglingKeys(new Set());
    setConfirmDeleteKey(null);
    setDeletingKey(null);
  }, []);

  const requestClose = useCallback(
    (afterClose?: () => void) => {
      abortAllRequests();
      activeDeviceIdRef.current = null;
      resetFormStates();
      onOpenChange(false);
      afterClose?.();
    },
    [abortAllRequests, onOpenChange, resetFormStates],
  );

  const fetchMetrics = useCallback(
    async (targetDeviceId: string, manual = false) => {
      loadAbortRef.current?.abort();
      const controller = new AbortController();
      loadAbortRef.current = controller;

      if (manual) setRefreshing(true);
      else setLoading(true);
      setErrorMsg(null);
      try {
        const res = await apiClient.getDeviceMetrics(targetDeviceId, {
          signal: controller.signal,
        });
        if (controller.signal.aborted || activeDeviceIdRef.current !== targetDeviceId) {
          return;
        }
        setData(res);
      } catch (err) {
        if (
          controller.signal.aborted ||
          isAbortError(err) ||
          activeDeviceIdRef.current !== targetDeviceId
        ) {
          return;
        }
        const msg =
          err instanceof ApiClientError
            ? `[${err.errorCode}] ${err.message}`
            : err instanceof Error
              ? err.message
              : "加载设备物模型指标失败";
        setErrorMsg(msg);
      } finally {
        if (loadAbortRef.current === controller) {
          loadAbortRef.current = null;
        }
        if (!controller.signal.aborted && activeDeviceIdRef.current === targetDeviceId) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    },
    [],
  );

  useEffect(() => {
    if (open && deviceId) {
      abortAllRequests();
      activeDeviceIdRef.current = deviceId;
      setData(null);
      resetFormStates();
      void fetchMetrics(deviceId, false);
    } else {
      abortAllRequests();
      activeDeviceIdRef.current = null;
      resetFormStates();
    }
  }, [abortAllRequests, deviceId, fetchMetrics, open, resetFormStates]);

  useEffect(() => {
    return () => {
      abortAllRequests();
      activeDeviceIdRef.current = null;
    };
  }, [abortAllRequests]);

  const items = data?.items ?? [];
  const builtinItems = useMemo(() => items.filter((m) => m.is_builtin), [items]);
  const discoveredItems = useMemo(
    () => items.filter((m) => !m.is_builtin && m.source === "discovered"),
    [items],
  );
  const customItems = useMemo(
    () => items.filter((m) => !m.is_builtin && m.source === "custom"),
    [items],
  );

  const extensionCount = (data?.custom_count ?? 0) + (data?.discovered_count ?? 0);
  const quotaReached = extensionCount >= MAX_CUSTOM_METRICS_PER_DEVICE;

  const startEdit = (item: DeviceMetricItem) => {
    if (!isAdmin) return;
    setConfirmDeleteKey(null);
    setCreateOpen(false);
    setEditingKey(item.metric_key);
    setEditName(item.display_name);
    setEditUnit(item.unit);
    setEditPrecision(String(clampPrecision(item.precision)));
    setEditMin(item.min_threshold !== null ? String(item.min_threshold) : "");
    setEditMax(item.max_threshold !== null ? String(item.max_threshold) : "");
    setEditSeverity(item.severity === "critical" ? "critical" : "warning");
    setEditEnabled(item.enabled !== false);
    setEditSortOrder(String(item.sort_order));
    setEditError(null);
  };

  const handleToggleVisible = async (item: DeviceMetricItem, nextVisible: boolean) => {
    if (!isAdmin || !device || togglingKeysRef.current.has(item.metric_key)) return;
    const targetDeviceId = device.device_id;
    const metricKey = item.metric_key;
    const controller = registerMutationController();
    togglingKeysRef.current.add(metricKey);
    setTogglingKeys(new Set(togglingKeysRef.current));
    try {
      const updated = await apiClient.updateDeviceMetric(
        targetDeviceId,
        metricKey,
        { visible: nextVisible },
        { signal: controller.signal },
      );
      if (controller.signal.aborted || activeDeviceIdRef.current !== targetDeviceId) {
        return;
      }
      setData((prev) =>
        prev
          ? {
              ...prev,
              items: prev.items.map((m) =>
                m.metric_key === updated.metric_key ? updated : m,
              ),
            }
          : prev,
      );
      toast.success(
        `${updated.display_name}已${nextVisible ? "显示在监控曲线" : "从监控曲线隐藏"}`,
      );
      onMetricsChanged?.();
    } catch (err) {
      if (
        controller.signal.aborted ||
        isAbortError(err) ||
        activeDeviceIdRef.current !== targetDeviceId
      ) {
        return;
      }
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : "切换指标显隐失败";
      toast.error(msg);
    } finally {
      releaseMutationController(controller);
      if (
        !controller.signal.aborted &&
        activeDeviceIdRef.current === targetDeviceId &&
        togglingKeysRef.current.delete(metricKey)
      ) {
        setTogglingKeys(new Set(togglingKeysRef.current));
      }
    }
  };

  const handleSaveEdit = async (item: DeviceMetricItem) => {
    if (!isAdmin || !device || savingEditKey) return;
    const targetDeviceId = device.device_id;
    const cleanName = editName.trim();
    const cleanUnit = editUnit.trim();
    const precisionNum = Number(editPrecision);
    const trimmedSortOrder = editSortOrder.trim();
    const sortOrderNum = Number(trimmedSortOrder);

    if (!cleanName || cleanName.length > 64) {
      setEditError("中文显示名不能为空，且不超过 64 个字符。");
      return;
    }
    if (cleanUnit.length > 24) {
      setEditError("单位长度不能超过 24 个字符。");
      return;
    }
    if (!Number.isInteger(precisionNum) || precisionNum < 0 || precisionNum > 3) {
      setEditError("小数精度需为 0~3 的整数。");
      return;
    }
    if (
      !trimmedSortOrder ||
      !Number.isInteger(sortOrderNum) ||
      sortOrderNum < 0 ||
      sortOrderNum > 10000
    ) {
      setEditError("排序权重不能为空，且需为 0~10000 的整数。");
      return;
    }

    const isUpperOnlyBuiltin = BUILTIN_UPPER_ONLY_KEYS.has(item.metric_key);
    const parsedMax = parseOptionalThreshold(editMax);
    const parsedMin = isUpperOnlyBuiltin ? null : parseOptionalThreshold(editMin);

    if (parsedMax !== null && Number.isNaN(parsedMax)) {
      setEditError("告警上限必须为有效数字。");
      return;
    }
    if (parsedMin !== null && Number.isNaN(parsedMin)) {
      setEditError("告警下限必须为有效数字。");
      return;
    }

    if (isUpperOnlyBuiltin) {
      const upperLimit = BUILTIN_MAX_LIMITS.get(item.metric_key) ?? 500;
      if (parsedMax === null || parsedMax <= 0 || parsedMax > upperLimit) {
        setEditError(`内置指标「${item.display_name}」上限阈值必填且需在 (0, ${upperLimit}] 范围内。`);
        return;
      }
    } else if (item.metric_key === "rpm") {
      if (parsedMin !== null && (parsedMin < 0 || parsedMin > 30000)) {
        setEditError("转速下限阈值需在 [0, 30000] 范围内。");
        return;
      }
      if (parsedMax !== null && (parsedMax <= 0 || parsedMax > 30000)) {
        setEditError("转速上限阈值需在 (0, 30000] 范围内。");
        return;
      }
    }

    if (parsedMin !== null && parsedMax !== null && parsedMin >= parsedMax) {
      setEditError("告警下限必须严格小于告警上限。");
      return;
    }

    const payload: DeviceMetricUpdateRequest = {
      display_name: cleanName,
      unit: cleanUnit,
      precision: precisionNum,
      sort_order: sortOrderNum,
      severity: editSeverity,
      enabled: editEnabled,
      max_threshold: parsedMax,
      ...(isUpperOnlyBuiltin ? {} : { min_threshold: parsedMin }),
    };

    const controller = registerMutationController();
    setSavingEditKey(item.metric_key);
    setEditError(null);
    try {
      const updated = await apiClient.updateDeviceMetric(
        targetDeviceId,
        item.metric_key,
        payload,
        { signal: controller.signal },
      );
      if (controller.signal.aborted || activeDeviceIdRef.current !== targetDeviceId) {
        return;
      }
      const promoted = item.source === "discovered" && updated.source === "custom";
      setEditingKey(null);
      toast.success(
        promoted
          ? `已纳管「${updated.display_name}」并升级为自定义指标`
          : `已保存「${updated.display_name}」物模型配置`,
      );
      await fetchMetrics(targetDeviceId, false);
      if (controller.signal.aborted || activeDeviceIdRef.current !== targetDeviceId) {
        return;
      }
      onMetricsChanged?.();
    } catch (err) {
      if (
        controller.signal.aborted ||
        isAbortError(err) ||
        activeDeviceIdRef.current !== targetDeviceId
      ) {
        return;
      }
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "保存指标配置失败";
      setEditError(msg);
      toast.error(msg);
    } finally {
      releaseMutationController(controller);
      if (!controller.signal.aborted && activeDeviceIdRef.current === targetDeviceId) {
        setSavingEditKey(null);
      }
    }
  };

  const handleCreateMetric = async () => {
    if (!isAdmin || !device || creating) return;
    const targetDeviceId = device.device_id;
    const keyCheck = validateClientMetricKey(newKey, { allowBuiltin: false });
    if (!keyCheck.ok) {
      setCreateError(keyCheck.error);
      return;
    }
    const cleanName = newName.trim();
    const cleanUnit = newUnit.trim();
    const precisionNum = Number(newPrecision);
    if (!cleanName || cleanName.length > 64) {
      setCreateError("请填写中文显示名（1~64 字符）。");
      return;
    }
    if (cleanUnit.length > 24) {
      setCreateError("单位长度不能超过 24 字符。");
      return;
    }
    if (!Number.isInteger(precisionNum) || precisionNum < 0 || precisionNum > 3) {
      setCreateError("小数精度需为 0~3 的整数。");
      return;
    }

    const parsedMin = parseOptionalThreshold(newMin);
    const parsedMax = parseOptionalThreshold(newMax);
    if (
      (parsedMin !== null && Number.isNaN(parsedMin)) ||
      (parsedMax !== null && Number.isNaN(parsedMax))
    ) {
      setCreateError("告警上下限必须为合法数字。");
      return;
    }
    if (parsedMin !== null && parsedMax !== null && parsedMin >= parsedMax) {
      setCreateError("告警下限必须严格小于告警上限。");
      return;
    }

    const controller = registerMutationController();
    setCreating(true);
    setCreateError(null);
    try {
      const created = await apiClient.createDeviceMetric(
        targetDeviceId,
        {
          metric_key: keyCheck.key,
          display_name: cleanName,
          unit: cleanUnit,
          min_threshold: parsedMin,
          max_threshold: parsedMax,
          severity: newSeverity,
          enabled: true,
          precision: precisionNum,
          visible: newVisible,
          sort_order: 100 + extensionCount * 10,
        },
        { signal: controller.signal },
      );
      if (controller.signal.aborted || activeDeviceIdRef.current !== targetDeviceId) {
        return;
      }
      toast.success(`已新增自定义指标「${created.display_name}」`, {
        description: `${created.metric_key} 已加入设备物模型与监控曲线。`,
      });
      setNewKey("");
      setNewName("");
      setNewUnit("");
      setNewPrecision("1");
      setNewMin("");
      setNewMax("");
      setNewVisible(true);
      setCreateOpen(false);
      await fetchMetrics(targetDeviceId, false);
      if (controller.signal.aborted || activeDeviceIdRef.current !== targetDeviceId) {
        return;
      }
      onMetricsChanged?.();
    } catch (err) {
      if (
        controller.signal.aborted ||
        isAbortError(err) ||
        activeDeviceIdRef.current !== targetDeviceId
      ) {
        return;
      }
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "创建自定义指标失败";
      setCreateError(msg);
      toast.error(msg);
    } finally {
      releaseMutationController(controller);
      if (!controller.signal.aborted && activeDeviceIdRef.current === targetDeviceId) {
        setCreating(false);
      }
    }
  };

  const handleDeleteMetric = async (item: DeviceMetricItem) => {
    if (!isAdmin || !device || deletingKey) return;
    const targetDeviceId = device.device_id;
    const controller = registerMutationController();
    setDeletingKey(item.metric_key);
    try {
      await apiClient.deleteDeviceMetric(targetDeviceId, item.metric_key, {
        signal: controller.signal,
      });
      if (controller.signal.aborted || activeDeviceIdRef.current !== targetDeviceId) {
        return;
      }
      toast.success(`已删除扩展指标「${item.display_name}」`);
      setConfirmDeleteKey(null);
      if (editingKey === item.metric_key) setEditingKey(null);
      await fetchMetrics(targetDeviceId, false);
      if (controller.signal.aborted || activeDeviceIdRef.current !== targetDeviceId) {
        return;
      }
      onMetricsChanged?.();
    } catch (err) {
      if (
        controller.signal.aborted ||
        isAbortError(err) ||
        activeDeviceIdRef.current !== targetDeviceId
      ) {
        return;
      }
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : "删除扩展指标失败";
      toast.error(msg);
    } finally {
      releaseMutationController(controller);
      if (!controller.signal.aborted && activeDeviceIdRef.current === targetDeviceId) {
        setDeletingKey(null);
      }
    }
  };

  const renderMetricRow = (item: DeviceMetricItem) => {
    const isEditing = editingKey === item.metric_key;
    const isDeleting = deletingKey === item.metric_key;
    const isConfirmingDelete = confirmDeleteKey === item.metric_key;
    const isSaving = savingEditKey === item.metric_key;
    const isToggling = togglingKeys.has(item.metric_key);
    const isUpperOnlyBuiltin = BUILTIN_UPPER_ONLY_KEYS.has(item.metric_key);
    const dec = clampPrecision(item.precision);
    const thresholdText = formatThresholdRangeText(
      item.min_threshold,
      item.max_threshold,
      item.unit,
      dec,
    );
    const evalLast = evaluateMetricThresholds(
      item.last_value,
      item.min_threshold,
      item.max_threshold,
    );

    return (
      <div
        key={item.metric_key}
        data-thing-model-row={item.metric_key}
        data-metric-source={item.source}
        className={cn(
          "rounded-2xl border transition-colors",
          isEditing
            ? "border-[var(--glass-border-strong)] bg-[var(--surface-hover)]"
            : "border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] hover:border-[var(--glass-border)]",
        )}
      >
        <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
          <div className="min-w-0 flex-1 space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[13px] font-medium text-[var(--text-primary)]">
                {item.display_name}
              </span>
              <code className="font-mono text-[11px] text-[var(--text-muted)]">
                {item.metric_key}
              </code>
              {item.source === "discovered" && (
                <span className="inline-flex items-center gap-1 rounded-full border border-sky-500/25 bg-sky-500/10 px-2 py-0.5 text-[10px] font-medium text-sky-700 dark:text-sky-300">
                  <Sparkles className="h-2.5 w-2.5" />
                  <span>自动发现</span>
                </span>
              )}
              {item.source === "custom" && (
                <span className="inline-flex items-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] px-2 py-0.5 text-[10px] font-medium text-[var(--text-secondary)]">
                  自定义
                </span>
              )}
              {!item.visible && (
                <span className="inline-flex items-center rounded-full border border-[var(--glass-hairline)] px-1.5 py-0.5 text-[10px] text-[var(--text-muted)]">
                  已隐藏
                </span>
              )}
              {item.enabled === false && (
                <span className="inline-flex items-center rounded-full border border-[var(--glass-hairline)] px-1.5 py-0.5 text-[10px] text-[var(--text-muted)]">
                  告警已禁用
                </span>
              )}
              {item.enabled !== false && item.severity === "critical" && (
                <span className="inline-flex items-center rounded-full border border-rose-500/30 bg-rose-500/10 px-1.5 py-0.5 text-[10px] font-medium text-rose-600 dark:text-rose-300">
                  严重
                </span>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[11.5px] text-[var(--text-muted)]">
              <span className="inline-flex items-center gap-1.5 font-mono tabular-nums">
                <span className="font-sans text-[var(--text-muted)]">最近读数</span>
                {item.last_value !== null && Number.isFinite(item.last_value) ? (
                  <span
                    className={cn(
                      "font-medium",
                      evalLast.exceeded
                        ? "text-rose-600 dark:text-rose-400"
                        : "text-[var(--text-primary)]",
                    )}
                  >
                    {item.last_value.toFixed(dec)}
                    {item.unit ? ` ${item.unit}` : ""}
                  </span>
                ) : (
                  <span>—</span>
                )}
                {evalLast.exceeded && (
                  <span
                    title="最近读数已越限"
                    className="h-1.5 w-1.5 rounded-full bg-rose-500/90 dark:bg-rose-400"
                  />
                )}
              </span>

              <span className="opacity-40">·</span>

              <span className="inline-flex items-center gap-1.5">
                <span>阈值</span>
                <span
                  className={cn(
                    "font-mono tabular-nums",
                    thresholdText
                      ? "text-[var(--text-secondary)]"
                      : "font-sans text-[var(--text-muted)]",
                  )}
                >
                  {thresholdText ?? "未设阈值"}
                </span>
              </span>

              {item.last_seen_at && (
                <>
                  <span className="hidden sm:inline opacity-40">·</span>
                  <span className="hidden sm:inline font-mono text-[10.5px] tabular-nums">
                    {formatShortTime(item.last_seen_at)}
                  </span>
                </>
              )}
            </div>
          </div>

          {/* Right Controls: Visibility Switch + Edit/Govern + Delete (non-builtin) */}
          <div className="flex shrink-0 items-center gap-2">
            <div className="inline-flex items-center gap-1.5 pr-1">
              <span className="text-[11px] text-[var(--text-muted)]">显示</span>
              <Switch
                checked={item.visible}
                disabled={!isAdmin || isToggling}
                aria-label={`切换指标 ${item.display_name} 监控显隐`}
                data-metric-visible-switch={item.metric_key}
                onCheckedChange={(checked) => void handleToggleVisible(item, checked)}
              />
            </div>

            <RippleButton
              variant={item.source === "discovered" && isAdmin ? "apple" : "glass"}
              size="xs"
              disabled={!isAdmin || isSaving || isDeleting}
              data-metric-edit-btn={item.metric_key}
              title={!isAdmin ? "仅管理员可编辑物模型指标" : undefined}
              onClick={() => {
                if (isEditing) {
                  setEditingKey(null);
                  setEditError(null);
                } else {
                  startEdit(item);
                }
              }}
            >
              <Pencil className="h-3 w-3" />
              <span>
                {isEditing
                  ? "收起"
                  : item.source === "discovered"
                    ? "完善配置"
                    : "编辑"}
              </span>
            </RippleButton>

            {!item.is_builtin && (
              isConfirmingDelete && isAdmin ? (
                <div className="inline-flex items-center gap-1">
                  <RippleButton
                    variant="danger"
                    size="xs"
                    disabled={isDeleting}
                    data-metric-delete-confirm={item.metric_key}
                    onClick={() => void handleDeleteMetric(item)}
                  >
                    {isDeleting ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <span>确认删除</span>
                    )}
                  </RippleButton>
                  <button
                    type="button"
                    disabled={isDeleting}
                    onClick={() => setConfirmDeleteKey(null)}
                    className="rounded-full px-2 py-1 text-[11px] text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
                  >
                    取消
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  disabled={!isAdmin || isDeleting}
                  aria-label={`删除扩展指标 ${item.display_name}`}
                  data-metric-delete-btn={item.metric_key}
                  title={!isAdmin ? "仅管理员可删除扩展指标" : `删除 ${item.display_name}`}
                  onClick={() => {
                    setEditingKey(null);
                    setConfirmDeleteKey(item.metric_key);
                  }}
                  className="flex h-7 w-7 items-center justify-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-muted)] transition-colors hover:border-[var(--semantic-danger-border)] hover:text-rose-500 cursor-pointer disabled:cursor-not-allowed disabled:opacity-40"
                >
                  <Trash2 className="h-3 w-3" />
                </button>
              )
            )}
          </div>
        </div>

        {/* Inline Edit Drawer */}
        <AnimatePresence initial={false}>
          {isEditing && isAdmin && (
            <motion.div
              data-metric-edit-form={item.metric_key}
              initial={prefersReduced ? false : { opacity: 0, height: 0 }}
              animate={{ opacity: 1, height: "auto" }}
              exit={prefersReduced ? { opacity: 0 } : { opacity: 0, height: 0 }}
              transition={{ duration: 0.16 }}
              className="overflow-hidden border-t border-[var(--glass-hairline)]"
            >
              <div className="space-y-3 px-4 py-3.5">
                {item.source === "discovered" && (
                  <p className="m-0 text-[11px] text-sky-700 dark:text-sky-300">
                    保存配置后将自动纳管并升级为自定义指标，实时纳入异常检测与告警去重。
                  </p>
                )}

                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--text-muted)]">中文显示名 *</span>
                    <input
                      type="text"
                      maxLength={64}
                      value={editName}
                      onChange={(e) => setEditName(e.target.value)}
                      data-edit-metric-name="true"
                      className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                    />
                  </label>
                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--text-muted)]">单位</span>
                    <input
                      type="text"
                      maxLength={24}
                      value={editUnit}
                      onChange={(e) => setEditUnit(e.target.value)}
                      placeholder="例如 MPa / L/min"
                      data-edit-metric-unit="true"
                      className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] placeholder:font-sans focus:border-[var(--glass-border-strong)] focus:outline-none"
                    />
                  </label>
                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--text-muted)]">小数位数</span>
                    <select
                      value={editPrecision}
                      onChange={(e) => setEditPrecision(e.target.value)}
                      data-edit-metric-precision="true"
                      className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--surface-input)] px-2.5 font-mono text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                    >
                      <option value="0">0 位整数</option>
                      <option value="1">1 位小数</option>
                      <option value="2">2 位小数</option>
                      <option value="3">3 位小数</option>
                    </select>
                  </label>
                </div>

                <div
                  className={cn(
                    "grid grid-cols-1 gap-2.5",
                    isUpperOnlyBuiltin ? "sm:grid-cols-2" : "sm:grid-cols-3",
                  )}
                >
                  {!isUpperOnlyBuiltin && (
                    <label className="block space-y-1">
                      <span className="text-[11px] text-[var(--text-muted)]">
                        告警下限（可选）
                      </span>
                      <input
                        type="number"
                        step="any"
                        value={editMin}
                        onChange={(e) => setEditMin(e.target.value)}
                        placeholder="留空不设下限"
                        data-edit-metric-min="true"
                        className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] placeholder:font-sans focus:border-[var(--glass-border-strong)] focus:outline-none"
                      />
                    </label>
                  )}

                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--text-muted)]">
                      {isUpperOnlyBuiltin
                        ? `告警上限 * (0 ~ ${BUILTIN_MAX_LIMITS.get(item.metric_key) ?? 500})`
                        : "告警上限（可选）"}
                    </span>
                    <input
                      type="number"
                      step="any"
                      value={editMax}
                      onChange={(e) => setEditMax(e.target.value)}
                      placeholder={isUpperOnlyBuiltin ? "必填上限" : "留空不设上限"}
                      data-edit-metric-max="true"
                      className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] placeholder:font-sans focus:border-[var(--glass-border-strong)] focus:outline-none"
                    />
                  </label>

                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--text-muted)]">排序权重</span>
                    <input
                      type="number"
                      min={0}
                      max={10000}
                      step={10}
                      value={editSortOrder}
                      onChange={(e) => setEditSortOrder(e.target.value)}
                      data-edit-metric-order="true"
                      className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                    />
                  </label>
                </div>

                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--text-muted)]">告警级别</span>
                    <select
                      value={editSeverity}
                      onChange={(e) => setEditSeverity(e.target.value as RuleSeverity)}
                      data-edit-metric-severity="true"
                      className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--surface-input)] px-2.5 text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                    >
                      <option value="warning">告警 (Warning)</option>
                      <option value="critical">严重 (Critical)</option>
                    </select>
                  </label>
                  <div className="flex flex-col justify-between space-y-1">
                    <span className="text-[11px] text-[var(--text-muted)]">告警评估开关</span>
                    <div className="flex h-8 items-center gap-2">
                      <Switch
                        checked={editEnabled}
                        onCheckedChange={setEditEnabled}
                        aria-label="是否启用此指标告警评估"
                        data-edit-metric-enabled="true"
                      />
                      <span className="text-xs text-[var(--text-secondary)]">
                        {editEnabled ? "启用告警检测" : "已禁用告警检测"}
                      </span>
                    </div>
                  </div>
                </div>

                {editError && (
                  <div className="flex items-start gap-2 rounded-xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-3 py-2 text-xs text-rose-700 dark:text-rose-200">
                    <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                    <span>{editError}</span>
                  </div>
                )}

                <div className="flex items-center justify-end gap-2 pt-1">
                  <RippleButton
                    variant="glass"
                    size="xs"
                    disabled={isSaving}
                    onClick={() => {
                      setEditingKey(null);
                      setEditError(null);
                    }}
                  >
                    取消
                  </RippleButton>
                  <RippleButton
                    variant="apple"
                    size="xs"
                    disabled={isSaving}
                    data-edit-metric-save="true"
                    onClick={() => void handleSaveEdit(item)}
                  >
                    {isSaving ? (
                      <>
                        <Loader2 className="h-3 w-3 animate-spin" />
                        <span>保存中…</span>
                      </>
                    ) : (
                      <>
                        <Check className="h-3 w-3" />
                        <span>
                          {item.source === "discovered" ? "保存并纳管" : "保存配置"}
                        </span>
                      </>
                    )}
                  </RippleButton>
                </div>
              </div>
            </motion.div>
          )}
        </AnimatePresence>
      </div>
    );
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(nextOpen) => {
        if (!nextOpen) {
          requestClose();
        } else {
          onOpenChange(true);
        }
      }}
    >
      <DialogContent
        data-thing-model-modal="true"
        className="w-[min(94vw,760px)] max-w-[760px] p-0 overflow-hidden"
      >
        <div className="flex max-h-[88vh] flex-col">
          {/* Fixed Sheet Header */}
          <div className="shrink-0 border-b border-[var(--glass-hairline)] px-6 pt-5 pb-4 pr-14">
            <div className="flex items-start gap-3">
              <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-primary)]">
                <SlidersHorizontal className="h-4 w-4" />
              </div>
              <div className="min-w-0 flex-1">
                <DialogTitle className="flex flex-wrap items-center gap-2 text-[16px] font-semibold leading-tight">
                  <span>物模型指标配置</span>
                  {device && (
                    <span className="font-mono text-xs font-normal text-[var(--text-muted)]">
                      {device.name} · {device.device_id}
                    </span>
                  )}
                </DialogTitle>
                <DialogDescription className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-[11.5px]">
                  <span>双轨设备物模型（内置核心 · 自动发现 · 管理员自定义）</span>
                  {data && (
                    <>
                      <span className="opacity-45">·</span>
                      <span className="font-mono tabular-nums text-[var(--text-secondary)]">
                        总计 {data.total} 项
                      </span>
                      <span className="opacity-45">·</span>
                      <span className="font-mono tabular-nums text-[var(--text-secondary)]">
                        扩展额度 {extensionCount} / {MAX_CUSTOM_METRICS_PER_DEVICE}
                      </span>
                      {data.discovered_count > 0 && (
                        <>
                          <span className="opacity-45">·</span>
                          <span className="font-mono tabular-nums text-sky-600 dark:text-sky-400">
                            待纳管 {data.discovered_count} 项
                          </span>
                        </>
                      )}
                    </>
                  )}
                </DialogDescription>
              </div>
            </div>
          </div>

          {/* Scrollable Sheet Body */}
          <div
            data-thing-model-scroll="true"
            className="min-h-0 flex-1 overflow-y-auto px-6 py-4 space-y-5"
          >
            {/* Role Permission Banner + Toolbar */}
            <div className="flex flex-wrap items-center justify-between gap-2.5">
              {!isAdmin ? (
                <div
                  data-thing-model-readonly-banner="true"
                  className="flex flex-1 items-center gap-2 rounded-xl border border-[var(--glass-border)] bg-[var(--glass-subtle-bg)] px-3.5 py-2 text-xs text-[var(--text-secondary)]"
                >
                  <Lock className="h-3.5 w-3.5 shrink-0 text-[var(--text-muted)]" />
                  <span>物模型与阈值仅管理员可修改 · 当前视角仅供只读查看</span>
                </div>
              ) : (
                <div className="text-[11.5px] text-[var(--text-muted)]">
                  管理员权限 · 支持新增专属指标、完善自动发现字段、配置双阈值与监控显隐
                </div>
              )}

              <div className="flex shrink-0 items-center gap-1.5">
                <RippleButton
                  variant="apple"
                  size="xs"
                  disabled={!isAdmin || quotaReached}
                  data-add-metric-toggle-btn="true"
                  title={
                    !isAdmin
                      ? "仅管理员可新增自定义指标"
                      : quotaReached
                        ? `单台设备最多配置 ${MAX_CUSTOM_METRICS_PER_DEVICE} 个扩展指标`
                        : undefined
                  }
                  onClick={() => {
                    setEditingKey(null);
                    setConfirmDeleteKey(null);
                    setCreateError(null);
                    setCreateOpen((v) => !v);
                  }}
                >
                  <Plus className="h-3.5 w-3.5" />
                  <span>{createOpen ? "收起新增" : "新增自定义指标"}</span>
                </RippleButton>

                {device && (
                  <button
                    type="button"
                    aria-label="刷新物模型指标"
                    disabled={refreshing || loading}
                    onClick={() => void fetchMetrics(device.device_id, true)}
                    className="flex h-7 w-7 items-center justify-center rounded-full border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-40"
                  >
                    <RefreshCw className={cn("h-3.5 w-3.5", refreshing && "animate-spin")} />
                  </button>
                )}
              </div>
            </div>

            {/* Inline Create Custom Metric Panel (Admin Only) */}
            <AnimatePresence initial={false}>
              {createOpen && isAdmin && (
                <motion.div
                  data-create-metric-form="true"
                  initial={prefersReduced ? false : { opacity: 0, height: 0 }}
                  animate={{ opacity: 1, height: "auto" }}
                  exit={prefersReduced ? { opacity: 0 } : { opacity: 0, height: 0 }}
                  transition={{ duration: 0.18 }}
                  className="overflow-hidden"
                >
                  <div className="space-y-3 rounded-2xl border border-[var(--glass-border-strong)] bg-[var(--surface-hover)] p-4">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-[var(--text-primary)]">
                        新增设备专属自定义指标
                      </span>
                      <span className="font-mono text-[10.5px] text-[var(--text-muted)]">
                        键名规范：^[a-z][a-z0-9_]&#123;1,47&#125;$
                      </span>
                    </div>

                    <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
                      <label className="block space-y-1">
                        <span className="text-[11px] text-[var(--text-muted)]">
                          指标键名 (metric_key) *
                        </span>
                        <input
                          type="text"
                          maxLength={48}
                          value={newKey}
                          onChange={(e) => setNewKey(e.target.value)}
                          placeholder="例如 coolant_flow"
                          data-new-metric-key="true"
                          className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] placeholder:font-sans focus:border-[var(--glass-border-strong)] focus:outline-none"
                        />
                      </label>
                      <label className="block space-y-1">
                        <span className="text-[11px] text-[var(--text-muted)]">
                          中文显示名 *
                        </span>
                        <input
                          type="text"
                          maxLength={64}
                          value={newName}
                          onChange={(e) => setNewName(e.target.value)}
                          placeholder="例如 冷却液流量"
                          data-new-metric-name="true"
                          className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                        />
                      </label>
                      <label className="block space-y-1">
                        <span className="text-[11px] text-[var(--text-muted)]">
                          计量单位
                        </span>
                        <input
                          type="text"
                          maxLength={24}
                          value={newUnit}
                          onChange={(e) => setNewUnit(e.target.value)}
                          placeholder="例如 L/min"
                          data-new-metric-unit="true"
                          className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] placeholder:font-sans focus:border-[var(--glass-border-strong)] focus:outline-none"
                        />
                      </label>
                    </div>

                    <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                      <label className="block space-y-1">
                        <span className="text-[11px] text-[var(--text-muted)]">
                          告警下限（可选）
                        </span>
                        <input
                          type="number"
                          step="any"
                          value={newMin}
                          onChange={(e) => setNewMin(e.target.value)}
                          placeholder="例如 10"
                          data-new-metric-min="true"
                          className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] placeholder:font-sans focus:border-[var(--glass-border-strong)] focus:outline-none"
                        />
                      </label>
                      <label className="block space-y-1">
                        <span className="text-[11px] text-[var(--text-muted)]">
                          告警上限（可选）
                        </span>
                        <input
                          type="number"
                          step="any"
                          value={newMax}
                          onChange={(e) => setNewMax(e.target.value)}
                          placeholder="例如 40"
                          data-new-metric-max="true"
                          className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-2.5 font-mono text-xs text-[var(--text-primary)] placeholder:font-sans focus:border-[var(--glass-border-strong)] focus:outline-none"
                        />
                      </label>
                      <label className="block space-y-1">
                        <span className="text-[11px] text-[var(--text-muted)]">
                          告警级别
                        </span>
                        <select
                          value={newSeverity}
                          onChange={(e) => setNewSeverity(e.target.value as RuleSeverity)}
                          data-new-metric-severity="true"
                          className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--surface-input)] px-2.5 text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                        >
                          <option value="warning">告警 (Warning)</option>
                          <option value="critical">严重 (Critical)</option>
                        </select>
                      </label>
                      <label className="block space-y-1">
                        <span className="text-[11px] text-[var(--text-muted)]">
                          小数位数
                        </span>
                        <select
                          value={newPrecision}
                          onChange={(e) => setNewPrecision(e.target.value)}
                          data-new-metric-precision="true"
                          className="h-8 w-full rounded-lg border border-[var(--glass-border)] bg-[var(--surface-input)] px-2.5 font-mono text-xs text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none"
                        >
                          <option value="0">0 位</option>
                          <option value="1">1 位</option>
                          <option value="2">2 位</option>
                          <option value="3">3 位</option>
                        </select>
                      </label>
                      <div className="flex flex-col justify-between space-y-1">
                        <span className="text-[11px] text-[var(--text-muted)]">监控展示</span>
                        <div className="flex h-8 items-center gap-2">
                          <Switch
                            checked={newVisible}
                            onCheckedChange={setNewVisible}
                            aria-label="是否在监控页显示该自定义指标"
                            data-new-metric-visible="true"
                          />
                          <span className="text-xs text-[var(--text-secondary)]">
                            {newVisible ? "显示" : "隐藏"}
                          </span>
                        </div>
                      </div>
                    </div>

                    {createError && (
                      <div className="flex items-start gap-2 rounded-xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-3 py-2 text-xs text-rose-700 dark:text-rose-200">
                        <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                        <span>{createError}</span>
                      </div>
                    )}

                    <div className="flex items-center justify-end gap-2 pt-1">
                      <RippleButton
                        variant="glass"
                        size="xs"
                        disabled={creating}
                        onClick={() => {
                          setCreateOpen(false);
                          setCreateError(null);
                        }}
                      >
                        取消
                      </RippleButton>
                      <RippleButton
                        variant="apple"
                        size="xs"
                        disabled={creating}
                        data-create-metric-submit="true"
                        onClick={() => void handleCreateMetric()}
                      >
                        {creating ? (
                          <>
                            <Loader2 className="h-3 w-3 animate-spin" />
                            <span>创建中…</span>
                          </>
                        ) : (
                          <span>确认创建指标</span>
                        )}
                      </RippleButton>
                    </div>
                  </div>
                </motion.div>
              )}
            </AnimatePresence>

            {errorMsg && (
              <div className="flex items-center justify-between gap-2 rounded-xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-200">
                <div className="flex items-center gap-2">
                  <AlertCircle className="h-4 w-4 shrink-0" />
                  <span>{errorMsg}</span>
                </div>
                {device && (
                  <RippleButton
                    variant="glass"
                    size="xs"
                    onClick={() => void fetchMetrics(device.device_id, true)}
                  >
                    重试
                  </RippleButton>
                )}
              </div>
            )}

            {loading && !data ? (
              <div className="space-y-2.5">
                {[0, 1, 2, 3].map((i) => (
                  <Skeleton key={i} className="h-16 rounded-2xl" />
                ))}
              </div>
            ) : (
              <>
                {/* Group 1: Built-in Core Metrics */}
                <section data-metric-group="builtin" className="space-y-2.5">
                  <div className="flex items-center justify-between px-0.5">
                    <span className="text-xs font-semibold text-[var(--text-primary)]">
                      内置核心指标
                      <span className="ml-1.5 font-mono text-[11px] font-normal tabular-nums text-[var(--text-muted)]">
                        {builtinItems.length}
                      </span>
                    </span>
                    <span className="text-[11px] text-[var(--text-muted)]">
                      受保护不可删除 · 阈值与设备基础配置原子同步
                    </span>
                  </div>
                  <div className="space-y-2">{builtinItems.map(renderMetricRow)}</div>
                </section>

                {/* Group 2: Auto-Discovered Metrics (Track A) */}
                <section data-metric-group="discovered" className="space-y-2.5">
                  <div className="flex items-center justify-between px-0.5">
                    <span className="text-xs font-semibold text-[var(--text-primary)]">
                      自动发现指标
                      <span className="ml-1.5 font-mono text-[11px] font-normal tabular-nums text-[var(--text-muted)]">
                        {discoveredItems.length}
                      </span>
                    </span>
                    <span className="text-[11px] text-[var(--text-muted)]">
                      轨道 A：由 HTTP / MQTT 未知数值字段自动发现，完善配置后纳管
                    </span>
                  </div>
                  {discoveredItems.length === 0 ? (
                    <div className="rounded-2xl border border-dashed border-[var(--glass-border)] px-4 py-4 text-center text-xs text-[var(--text-muted)]">
                      暂无待纳管的自动发现指标。在「接入凭证 → HTTP 实时推送测试」中附带扩展字段即可自动触发发现。
                    </div>
                  ) : (
                    <div className="space-y-2">
                      {discoveredItems.map(renderMetricRow)}
                    </div>
                  )}
                </section>

                {/* Group 3: Admin Custom Metrics (Track B) */}
                <section data-metric-group="custom" className="space-y-2.5">
                  <div className="flex items-center justify-between px-0.5">
                    <span className="text-xs font-semibold text-[var(--text-primary)]">
                      管理员自定义指标
                      <span className="ml-1.5 font-mono text-[11px] font-normal tabular-nums text-[var(--text-muted)]">
                        {customItems.length}
                      </span>
                    </span>
                    <span className="text-[11px] text-[var(--text-muted)]">
                      轨道 B：已纳管或手工定义的专属传感指标，支持双向阈值告警
                    </span>
                  </div>
                  {customItems.length === 0 ? (
                    <div className="rounded-2xl border border-dashed border-[var(--glass-border)] px-4 py-4 text-center text-xs text-[var(--text-muted)]">
                      暂无已配置的自定义扩展指标。
                    </div>
                  ) : (
                    <div className="space-y-2">{customItems.map(renderMetricRow)}</div>
                  )}
                </section>
              </>
            )}
          </div>

          {/* Fixed Sheet Footer */}
          <div className="shrink-0 border-t border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-6 py-3.5 flex flex-wrap items-center justify-between gap-3">
            <span className="text-[11px] text-[var(--text-muted)]">
              {isAdmin
                ? "所有物模型增删改均实时生效并写入只追加审计日志"
                : "如需调整指标阈值、显隐或新增字段，请使用管理员账号登录"}
            </span>
            <div className="flex items-center gap-2">
              {device && onJumpToMonitor && (
                <RippleButton
                  variant="glass"
                  size="sm"
                  data-thing-model-jump-monitor="true"
                  onClick={() => {
                    const lineId = device.line_id;
                    const targetDeviceId = device.device_id;
                    requestClose(() => onJumpToMonitor(lineId, targetDeviceId));
                  }}
                >
                  <span>去监控看曲线</span>
                  <ArrowRight className="h-3.5 w-3.5" />
                </RippleButton>
              )}
              <RippleButton
                variant="apple"
                size="sm"
                data-thing-model-close-btn="true"
                onClick={() => requestClose()}
              >
                完成
              </RippleButton>
            </div>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
