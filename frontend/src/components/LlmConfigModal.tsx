import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  Check,
  CheckCircle2,
  Eye,
  EyeOff,
  Info,
  KeyRound,
  Loader2,
  RotateCcw,
  Wifi,
} from "lucide-react";
import { toast } from "sonner";
import { ApiClientError, apiClient, isAbortError } from "../api/client";
import { cn, formatDateTime } from "../lib/utils";
import type {
  LlmConfigResponse,
  LlmConfigSource,
  LlmConfigTestResponse,
  LlmProvider,
  LlmProviderPreset,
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

interface LlmConfigModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onConfigUpdated: () => void;
}

const SOURCE_META: Record<
  LlmConfigSource,
  { label: string; className: string; dotClass: string }
> = {
  custom: {
    label: "自定义热配置",
    className:
      "border-emerald-500/25 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
    dotClass: "bg-emerald-500",
  },
  env: {
    label: ".env 环境变量",
    className:
      "border-[var(--glass-border)] bg-[var(--surface-subtle)] text-[var(--text-secondary)]",
    dotClass: "bg-zinc-400",
  },
  offline: {
    label: "离线确定性兜底",
    className:
      "border-amber-500/25 bg-amber-500/10 text-amber-700 dark:text-amber-300",
    dotClass: "bg-amber-500",
  },
};

const PROVIDER_LABELS: Record<LlmProvider, string> = {
  deepseek: "DeepSeek",
  qwen: "通义千问",
  openai: "OpenAI",
  siliconflow: "硅基流动",
  ollama: "本地 Ollama",
  custom: "自定义兼容",
};

function getOwn<T>(
  map: Record<string, T>,
  key: string | null | undefined,
): T | undefined {
  if (!key) return undefined;
  return Object.prototype.hasOwnProperty.call(map, key) ? map[key] : undefined;
}

export function LlmConfigModal({
  open,
  onOpenChange,
  onConfigUpdated,
}: LlmConfigModalProps) {
  const [config, setConfig] = useState<LlmConfigResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // Form state
  const [provider, setProvider] = useState<LlmProvider>("deepseek");
  const [baseUrl, setBaseUrl] = useState<string>("https://api.deepseek.com/v1");
  const [model, setModel] = useState<string>("deepseek-chat");
  const [timeoutSeconds, setTimeoutSeconds] = useState<string>("30");
  const [enabled, setEnabled] = useState<boolean>(true);
  const [apiKeyInput, setApiKeyInput] = useState<string>("");
  const [showApiKey, setShowApiKey] = useState<boolean>(false);
  const [clearApiKey, setClearApiKey] = useState<boolean>(false);

  // Live probe & mutation states
  const [testing, setTesting] = useState<boolean>(false);
  const [saving, setSaving] = useState<boolean>(false);
  const [resetting, setResetting] = useState<boolean>(false);
  const [resetConfirmOpen, setResetConfirmOpen] = useState<boolean>(false);
  const [testResult, setTestResult] = useState<LlmConfigTestResponse | null>(null);

  const loadAbortRef = useRef<AbortController | null>(null);
  const actionAbortRef = useRef<AbortController | null>(null);

  const abortAllRequests = useCallback(() => {
    loadAbortRef.current?.abort();
    loadAbortRef.current = null;
    actionAbortRef.current?.abort();
    actionAbortRef.current = null;
  }, []);

  const resetTransientState = useCallback(() => {
    abortAllRequests();
    setLoading(false);
    setTesting(false);
    setSaving(false);
    setResetting(false);
    setResetConfirmOpen(false);
    setApiKeyInput("");
    setShowApiKey(false);
    setClearApiKey(false);
    setTestResult(null);
    setErrorMsg(null);
  }, [abortAllRequests]);

  const applyLoadedConfig = useCallback((res: LlmConfigResponse) => {
    setConfig(res);
    setProvider(res.provider);
    setBaseUrl(res.base_url);
    setModel(res.model);
    setTimeoutSeconds(String(res.timeout_seconds));
    setEnabled(res.enabled);
    setApiKeyInput("");
    setShowApiKey(false);
    setClearApiKey(false);
  }, []);

  const fetchConfig = useCallback(async () => {
    loadAbortRef.current?.abort();
    const controller = new AbortController();
    loadAbortRef.current = controller;

    setLoading(true);
    setErrorMsg(null);
    try {
      const res = await apiClient.getLlmConfig({ signal: controller.signal });
      if (controller.signal.aborted) return;
      applyLoadedConfig(res);
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "加载大模型配置失败";
      setErrorMsg(msg);
      toast.error(msg);
    } finally {
      if (loadAbortRef.current === controller) {
        loadAbortRef.current = null;
      }
      if (!controller.signal.aborted) {
        setLoading(false);
      }
    }
  }, [applyLoadedConfig]);

  useEffect(() => {
    if (open) {
      void fetchConfig();
    } else {
      resetTransientState();
    }
  }, [open, fetchConfig, resetTransientState]);

  useEffect(() => {
    return () => {
      abortAllRequests();
    };
  }, [abortAllRequests]);

  const handleOpenChange = (nextOpen: boolean) => {
    if (!nextOpen) {
      resetTransientState();
    }
    onOpenChange(nextOpen);
  };

  const handleSelectPreset = (preset: LlmProviderPreset) => {
    setProvider(preset.provider);
    setBaseUrl(preset.default_base_url);
    setModel(preset.default_model);
    setClearApiKey(false);
    setTestResult(null);
    setErrorMsg(null);
  };

  const parseTimeoutOrWarn = (): number | null => {
    const num = Number(timeoutSeconds);
    if (!Number.isFinite(num) || num < 5 || num > 120) {
      toast.warning("超时时间需在 5 ~ 120 秒之间。");
      return null;
    }
    return Math.round(num * 100) / 100;
  };

  const handleTestConnection = async () => {
    if (testing || saving || resetting) return;
    if (clearApiKey && provider !== "ollama") {
      toast.warning("请先保存以清空密钥，或取消勾选后再测试连通。");
      return;
    }
    const cleanUrl = baseUrl.trim();
    const cleanModel = model.trim();
    if (!cleanUrl || !cleanModel) {
      toast.warning("请先填写 Base URL 和模型名称后再执行连通测试。");
      return;
    }
    const parsedTimeout = parseTimeoutOrWarn();
    if (parsedTimeout === null) return;

    actionAbortRef.current?.abort();
    const controller = new AbortController();
    actionAbortRef.current = controller;

    setTesting(true);
    setErrorMsg(null);
    setTestResult(null);

    try {
      const trimmedKey = apiKeyInput.trim();
      const res = await apiClient.testLlmConfig(
        {
          provider,
          base_url: cleanUrl,
          model: cleanModel,
          api_key: clearApiKey ? "" : trimmedKey || undefined,
          timeout_seconds: Math.min(parsedTimeout, 10),
        },
        { signal: controller.signal },
      );
      if (controller.signal.aborted) return;
      setTestResult(res);
      if (res.ok) {
        toast.success(`模型连通测试通过（${res.latency_ms.toFixed(0)} ms）`);
      } else {
        toast.error(res.message);
      }
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "连通测试请求失败";
      setErrorMsg(msg);
      toast.error(msg);
    } finally {
      if (actionAbortRef.current === controller) {
        actionAbortRef.current = null;
      }
      if (!controller.signal.aborted) {
        setTesting(false);
      }
    }
  };

  const handleSave = async () => {
    if (saving || testing || resetting) return;
    const cleanUrl = baseUrl.trim();
    const cleanModel = model.trim();
    if (!cleanUrl) {
      toast.warning("请填写 OpenAI 兼容接口 Base URL。");
      return;
    }
    if (!cleanModel) {
      toast.warning("请填写目标模型名称（Model）。");
      return;
    }
    const parsedTimeout = parseTimeoutOrWarn();
    if (parsedTimeout === null) return;

    actionAbortRef.current?.abort();
    const controller = new AbortController();
    actionAbortRef.current = controller;

    setSaving(true);
    setErrorMsg(null);

    try {
      const trimmedKey = apiKeyInput.trim();
      const updated = await apiClient.updateLlmConfig(
        {
          provider,
          base_url: cleanUrl,
          model: cleanModel,
          api_key: !clearApiKey && trimmedKey ? trimmedKey : null,
          clear_api_key: clearApiKey,
          timeout_seconds: parsedTimeout,
          enabled,
        },
        { signal: controller.signal },
      );
      if (controller.signal.aborted) return;
      applyLoadedConfig(updated);
      onConfigUpdated();
      toast.success(
        updated.offline_fallback
          ? "大模型配置已保存（当前运行于离线规则兜底）"
          : `大模型热配置已生效：${updated.model}`,
        {
          description: "0 秒热重载完成，下一次协同诊断将立即使用最新配置。",
        },
      );
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "保存大模型配置失败";
      setErrorMsg(msg);
      toast.error(msg);
    } finally {
      if (actionAbortRef.current === controller) {
        actionAbortRef.current = null;
      }
      if (!controller.signal.aborted) {
        setSaving(false);
      }
    }
  };

  const handleConfirmReset = async () => {
    if (resetting || saving || testing) return;
    actionAbortRef.current?.abort();
    const controller = new AbortController();
    actionAbortRef.current = controller;

    setResetting(true);
    setErrorMsg(null);

    try {
      const restored = await apiClient.resetLlmConfig({ signal: controller.signal });
      if (controller.signal.aborted) return;
      setResetConfirmOpen(false);
      setTestResult(null);
      applyLoadedConfig(restored);
      onConfigUpdated();
      toast.success("已重置为 .env 默认大模型配置", {
        description: `当前来源：${getOwn(SOURCE_META, restored.source)?.label ?? restored.source}`,
      });
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      const msg =
        err instanceof ApiClientError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "重置大模型配置失败";
      setErrorMsg(msg);
      toast.error(msg);
    } finally {
      if (actionAbortRef.current === controller) {
        actionAbortRef.current = null;
      }
      if (!controller.signal.aborted) {
        setResetting(false);
      }
    }
  };

  const sourceMeta = getOwn(SOURCE_META, config?.source) ?? SOURCE_META.offline;
  const presets = config?.presets ?? [];
  const isBusy = testing || saving || resetting;
  const isCustomWithKey = Boolean(config?.has_api_key && config.source !== "env");
  const isSwitchingFromEnv = Boolean(config?.source === "env" && provider !== "ollama");
  const testBlockedByClearKey = clearApiKey && provider !== "ollama";

  return (
    <>
      <Dialog open={open} onOpenChange={handleOpenChange}>
        <DialogContent
          data-llm-config-modal="true"
          className="w-[min(94vw,640px)] max-w-[640px] p-0 overflow-hidden"
        >
          <div className="flex max-h-[88vh] flex-col">
            {/* Fixed Modal Header */}
            <div className="shrink-0 border-b border-[var(--glass-hairline)] px-6 pt-5 pb-4 pr-14">
              <div className="flex items-center gap-2.5">
                <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl border border-[var(--glass-border)] bg-[var(--glass-pill-bg)] text-[var(--text-primary)]">
                  <KeyRound className="h-4 w-4" />
                </div>
                <div className="min-w-0">
                  <DialogTitle className="text-[16px] font-semibold leading-tight">
                    大模型 API Key 热配置中心
                  </DialogTitle>
                  <DialogDescription className="mt-0.5 text-[11.5px]">
                    自定义 OpenAI 兼容模型与加密凭据，保存后 0 秒热生效，无需重启服务。
                  </DialogDescription>
                </div>
              </div>
            </div>

            {/* Scrollable Modal Body */}
            <div
              data-llm-modal-scroll="true"
              className="min-h-0 flex-1 overflow-y-auto px-6 py-4 space-y-4"
            >
              {loading && !config ? (
                <div className="space-y-3">
                  <Skeleton className="h-14 rounded-2xl" />
                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                    {[0, 1, 2, 3, 4, 5].map((i) => (
                      <Skeleton key={i} className="h-16 rounded-xl" />
                    ))}
                  </div>
                  <Skeleton className="h-44 rounded-2xl" />
                </div>
              ) : (
                <>
                  {/* Compact Active Runtime Status Strip */}
                  {config && (
                    <div
                      data-llm-status-strip="true"
                      className="flex flex-wrap items-center justify-between gap-2.5 rounded-2xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] px-4 py-3 text-xs"
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <span
                          className={cn(
                            "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium",
                            sourceMeta.className,
                          )}
                        >
                          <span className={cn("h-1.5 w-1.5 rounded-full", sourceMeta.dotClass)} />
                          {sourceMeta.label}
                        </span>
                        <span className="font-mono text-xs font-medium text-[var(--text-primary)]">
                          {config.offline_fallback ? "离线规则兜底" : config.model}
                        </span>
                      </div>

                      <div className="flex flex-wrap items-center gap-2 font-mono text-[11px] text-[var(--text-muted)]">
                        <span
                          className={cn(
                            "rounded-md border px-2 py-0.5",
                            config.has_api_key
                              ? "border-emerald-500/20 bg-emerald-500/8 text-emerald-700 dark:text-emerald-300"
                              : "border-[var(--glass-hairline)] bg-[var(--glass-code-bg)] text-[var(--text-muted)]",
                          )}
                        >
                          {config.has_api_key
                            ? `已配置 ${config.api_key_mask || "sk-••••"}`
                            : "未配置 Key"}
                        </span>
                        {config.updated_at && (
                          <span className="hidden sm:inline tabular-nums">
                            {formatDateTime(config.updated_at)}
                          </span>
                        )}
                      </div>
                    </div>
                  )}

                  {errorMsg && (
                    <div className="flex items-start gap-2 rounded-xl border border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-200">
                      <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                      <span>{errorMsg}</span>
                    </div>
                  )}

                  {/* One-Click Provider Preset Grid */}
                  {presets.length > 0 && (
                    <div className="space-y-2">
                      <div className="flex items-center justify-between text-[11px] font-medium text-[var(--text-muted)]">
                        <span>一键供应商预设</span>
                        <span>点击自动填充推荐 Base URL 与 Model</span>
                      </div>
                      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                        {presets.map((preset) => {
                          const selected = provider === preset.provider;
                          return (
                            <button
                              key={preset.provider}
                              type="button"
                              data-llm-preset={preset.provider}
                              disabled={isBusy}
                              onClick={() => handleSelectPreset(preset)}
                              className={cn(
                                "group flex flex-col items-start rounded-xl border p-2.5 text-left transition-[background-color,border-color,color] duration-150 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400 disabled:opacity-50",
                                selected
                                  ? "border-[var(--text-primary)]/40 bg-[var(--surface-hover)] shadow-sm"
                                  : "border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] hover:border-[var(--glass-border-strong)] hover:bg-[var(--surface-hover)]",
                              )}
                            >
                              <div className="flex w-full items-center justify-between gap-1">
                                <span className="truncate text-xs font-semibold text-[var(--text-primary)]">
                                  {preset.label}
                                </span>
                                {!preset.requires_api_key && (
                                  <span className="shrink-0 rounded-full border border-emerald-500/25 bg-emerald-500/10 px-1.5 py-[1px] text-[9.5px] font-medium text-emerald-700 dark:text-emerald-300">
                                    免 Key
                                  </span>
                                )}
                              </div>
                              <span className="mt-1 w-full truncate font-mono text-[10.5px] text-[var(--text-muted)]">
                                {preset.default_model}
                              </span>
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  )}

                  {/* Configuration Form */}
                  <div className="space-y-3.5 rounded-2xl border border-[var(--glass-hairline)] bg-[var(--glass-subtle-bg)] p-4">
                    {/* Enable Online LLM Switch */}
                    <div className="flex items-center justify-between gap-3 pb-3 border-b border-[var(--glass-hairline)]">
                      <div className="min-w-0">
                        <div className="text-xs font-semibold text-[var(--text-primary)]">
                          启用在线大模型
                        </div>
                        <div className="mt-0.5 text-[11px] text-[var(--text-muted)]">
                          关闭后立即切换至纯离线确定性规则引擎（不发起外网推理请求）。
                        </div>
                      </div>
                      <Switch
                        checked={enabled}
                        disabled={isBusy}
                        data-llm-enabled-switch="true"
                        aria-label="启用在线大模型"
                        onCheckedChange={setEnabled}
                      />
                    </div>

                    {/* Base URL */}
                    <label className="block space-y-1.5">
                      <div className="flex items-center justify-between text-xs">
                        <span className="font-medium text-[var(--text-secondary)]">
                          接口地址（Base URL）*
                        </span>
                        <span className="font-mono text-[10.5px] text-[var(--text-muted)]">
                          {getOwn(PROVIDER_LABELS, provider) ?? provider}
                        </span>
                      </div>
                      <input
                        type="url"
                        value={baseUrl}
                        disabled={isBusy}
                        data-llm-base-url-input="true"
                        onChange={(e) => {
                          setBaseUrl(e.target.value);
                          setTestResult(null);
                        }}
                        placeholder="https://api.deepseek.com/v1"
                        className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 font-mono text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none disabled:opacity-50"
                      />
                    </label>

                    {/* Model + Timeout */}
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_140px]">
                      <label className="block space-y-1.5">
                        <span className="block text-xs font-medium text-[var(--text-secondary)]">
                          模型名称（Model）*
                        </span>
                        <input
                          type="text"
                          value={model}
                          disabled={isBusy}
                          data-llm-model-input="true"
                          onChange={(e) => {
                            setModel(e.target.value);
                            setTestResult(null);
                          }}
                          placeholder="deepseek-chat"
                          className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 font-mono text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none disabled:opacity-50"
                        />
                      </label>

                      <label className="block space-y-1.5">
                        <span className="block text-xs font-medium text-[var(--text-secondary)]">
                          超时（秒，5~120）
                        </span>
                        <input
                          type="number"
                          min={5}
                          max={120}
                          step={1}
                          value={timeoutSeconds}
                          disabled={isBusy}
                          data-llm-timeout-input="true"
                          onChange={(e) => setTimeoutSeconds(e.target.value)}
                          className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] px-3 font-mono text-xs tabular-nums text-[var(--text-primary)] focus:border-[var(--glass-border-strong)] focus:outline-none disabled:opacity-50"
                        />
                      </label>
                    </div>

                    {/* API Key Input with Mask Toggle */}
                    <div className="space-y-1.5">
                      <div className="flex items-center justify-between text-xs">
                        <span className="font-medium text-[var(--text-secondary)]">
                          API Key {provider === "ollama" ? "（本地 Ollama 可选）" : ""}
                        </span>
                        <span className="text-[10.5px] text-[var(--text-muted)]">
                          Encrypt-then-MAC 本地加密落库
                        </span>
                      </div>
                      <div className="relative">
                        <input
                          type={showApiKey ? "text" : "password"}
                          autoComplete="new-password"
                          spellCheck={false}
                          value={apiKeyInput}
                          disabled={isBusy || clearApiKey}
                          data-llm-api-key-input="true"
                          onChange={(e) => {
                            setApiKeyInput(e.target.value);
                            setTestResult(null);
                          }}
                          placeholder={
                            clearApiKey
                              ? "将在保存时清空已存储的 API Key"
                              : isCustomWithKey
                                ? "留空保留当前已加密 Key"
                                : provider === "ollama"
                                  ? "本地 Ollama 可留空"
                                  : "输入 sk-... 密钥（提交后仅展示脱敏掩码）"
                          }
                          className="h-9 w-full rounded-xl border border-[var(--glass-border)] bg-[var(--glass-input-bg)] pl-3 pr-10 font-mono text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--glass-border-strong)] focus:outline-none disabled:opacity-50"
                        />
                        <button
                          type="button"
                          aria-label={showApiKey ? "隐藏 API Key" : "显示 API Key"}
                          disabled={isBusy || clearApiKey}
                          onClick={() => setShowApiKey((v) => !v)}
                          className="absolute right-2 top-1/2 -translate-y-1/2 flex h-7 w-7 items-center justify-center rounded-lg text-[var(--text-muted)] hover:bg-[var(--surface-hover)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-40"
                        >
                          {showApiKey ? (
                            <EyeOff className="h-3.5 w-3.5" />
                          ) : (
                            <Eye className="h-3.5 w-3.5" />
                          )}
                        </button>
                      </div>

                      {isCustomWithKey && (
                        <div className="mt-1.5 space-y-1">
                          <label className="inline-flex items-center gap-2 text-[11px] text-[var(--text-secondary)] cursor-pointer select-none">
                            <input
                              type="checkbox"
                              checked={clearApiKey}
                              disabled={isBusy}
                              onChange={(e) => {
                                setClearApiKey(e.target.checked);
                                if (e.target.checked) setApiKeyInput("");
                              }}
                              className="h-3.5 w-3.5 rounded border-[var(--glass-border-strong)] accent-rose-500"
                            />
                            <span>清空当前已加密保存的 API Key</span>
                          </label>
                          {testBlockedByClearKey && (
                            <p className="m-0 text-[11px] text-amber-700 dark:text-amber-300/90">
                              已勾选清空密钥，请先保存以生效，或取消勾选后再执行「测试连通」。
                            </p>
                          )}
                        </div>
                      )}

                      {isSwitchingFromEnv && (
                        <div
                          data-llm-env-switch-hint="true"
                          className="mt-1.5 flex items-start gap-2 rounded-xl border border-[var(--semantic-warn-border)] bg-[var(--semantic-warn-soft)] px-3 py-2 text-[11px] leading-relaxed text-amber-800 dark:text-amber-200"
                        >
                          <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                          <span>
                            当前正在沿用 <code className="font-mono">.env</code> 环境变量密钥。首次保存自定义配置需重新填写 API Key，或点击「重置为 .env 默认」继续使用环境默认配置。
                          </span>
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Live Connectivity Probe Receipt */}
                  {testResult && (
                    <div
                      data-llm-test-receipt="true"
                      data-ok={testResult.ok ? "true" : "false"}
                      className={cn(
                        "rounded-2xl border px-4 py-3 text-xs",
                        testResult.ok
                          ? "border-[var(--semantic-ok-border)] bg-[var(--semantic-ok-soft)] text-emerald-900 dark:text-emerald-100"
                          : "border-[var(--semantic-danger-border)] bg-[var(--semantic-danger-soft)] text-rose-800 dark:text-rose-200",
                      )}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-1.5 font-semibold">
                          {testResult.ok ? (
                            <CheckCircle2 className="h-4 w-4 text-emerald-600 dark:text-emerald-400" />
                          ) : (
                            <AlertCircle className="h-4 w-4 text-rose-600 dark:text-rose-400" />
                          )}
                          <span>
                            {testResult.ok ? "模型连通探活成功" : "模型连通探活失败"}
                          </span>
                        </div>
                        <div className="flex items-center gap-2 font-mono text-[11px] tabular-nums opacity-85">
                          <span>
                            {getOwn(PROVIDER_LABELS, testResult.provider) ?? testResult.provider} ·{" "}
                            {testResult.model}
                          </span>
                          {testResult.status_code !== null &&
                            testResult.status_code !== undefined && (
                              <span>HTTP {testResult.status_code}</span>
                            )}
                          <span>{testResult.latency_ms.toFixed(1)} ms</span>
                        </div>
                      </div>
                      <p className="mt-1.5 mb-0 leading-relaxed opacity-95">
                        {testResult.message}
                      </p>
                    </div>
                  )}
                </>
              )}
            </div>

            {/* Fixed Modal Footer */}
            <div className="shrink-0 flex flex-wrap items-center justify-between gap-2.5 border-t border-[var(--glass-hairline)] px-6 py-4">
              <RippleButton
                variant="ghost"
                size="sm"
                disabled={isBusy || loading}
                data-llm-reset-btn="true"
                onClick={() => setResetConfirmOpen(true)}
                className="text-xs text-[var(--text-secondary)]"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                <span>重置为 .env 默认</span>
              </RippleButton>

              <div className="flex items-center gap-2">
                <RippleButton
                  variant="glass"
                  size="sm"
                  disabled={isBusy || loading || testBlockedByClearKey}
                  title={
                    testBlockedByClearKey
                      ? "请先保存以清空密钥，或取消勾选后再测试连通"
                      : undefined
                  }
                  data-llm-test-btn="true"
                  onClick={() => void handleTestConnection()}
                >
                  {testing ? (
                    <>
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      <span>探测中…</span>
                    </>
                  ) : (
                    <>
                      <Wifi className="h-3.5 w-3.5" />
                      <span>测试连通</span>
                    </>
                  )}
                </RippleButton>

                <RippleButton
                  variant="apple"
                  size="sm"
                  disabled={isBusy || loading}
                  data-llm-save-btn="true"
                  onClick={() => void handleSave()}
                  className="font-semibold"
                >
                  {saving ? (
                    <>
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      <span>保存中…</span>
                    </>
                  ) : (
                    <>
                      <Check className="h-3.5 w-3.5" />
                      <span>保存并热生效</span>
                    </>
                  )}
                </RippleButton>
              </div>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* Secondary Confirmation Dialog for Resetting to .env */}
      <Dialog
        open={resetConfirmOpen}
        onOpenChange={(next) => {
          if (!resetting) setResetConfirmOpen(next);
        }}
      >
        <DialogContent className="max-w-[400px] rounded-[24px] p-6">
          <div className="space-y-4">
            <div>
              <DialogTitle className="text-base font-semibold">
                确认重置为 .env 默认配置？
              </DialogTitle>
              <DialogDescription className="mt-1.5 text-xs leading-relaxed">
                将删除数据库中保存的自定义热配置与加密 API Key，并立即回退至后端环境变量（.env）或离线规则兜底模式。
              </DialogDescription>
            </div>
            <div className="flex items-center justify-end gap-2 pt-1">
              <RippleButton
                variant="glass"
                size="sm"
                disabled={resetting}
                onClick={() => setResetConfirmOpen(false)}
              >
                取消
              </RippleButton>
              <RippleButton
                variant="danger"
                size="sm"
                disabled={resetting}
                data-llm-confirm-reset-btn="true"
                onClick={() => void handleConfirmReset()}
              >
                {resetting ? (
                  <>
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    <span>重置中…</span>
                  </>
                ) : (
                  <span>确认重置</span>
                )}
              </RippleButton>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
