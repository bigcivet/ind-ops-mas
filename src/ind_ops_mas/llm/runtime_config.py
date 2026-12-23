"""Zero-restart runtime LLM configuration service with encrypted key storage and probe."""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
from dataclasses import dataclass
from datetime import datetime
from typing import Final, cast

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ind_ops_mas.agents.llm_client import OpenAICompatibleLlmClient
from ind_ops_mas.config import Settings
from ind_ops_mas.contracts.api import (
    LlmConfigResponse,
    LlmConfigSource,
    LlmConfigTestRequest,
    LlmConfigTestResponse,
    LlmConfigUpdateRequest,
    LlmProvider,
    LlmProviderPreset,
)
from ind_ops_mas.contracts.common import utc_now
from ind_ops_mas.db.models import LlmRuntimeConfig
from ind_ops_mas.security import (
    MAX_SAFE_HTTP_RESPONSE_BYTES,
    MAX_SAFE_HTTP_TIMEOUT_SECONDS,
    ResponseTooLargeError,
    SsrfValidationError,
    decrypt_secret,
    encrypt_secret,
    mask_api_key,
    redact_secret,
    resolve_master_key,
    safe_http_request,
    validate_safe_http_url,
)

DEFAULT_LLM_CONFIG_ID: Final[str] = "default"

LLM_PROVIDER_PRESETS: Final[tuple[LlmProviderPreset, ...]] = (
    LlmProviderPreset(
        provider="deepseek",
        label="DeepSeek",
        default_base_url="https://api.deepseek.com/v1",
        default_model="deepseek-chat",
        requires_api_key=True,
        description="DeepSeek OpenAI 兼容接口（推荐用于高性价比中文工业诊断）。",
    ),
    LlmProviderPreset(
        provider="qwen",
        label="通义千问 DashScope",
        default_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen-plus",
        requires_api_key=True,
        description="阿里云百炼 DashScope OpenAI 兼容模式。",
    ),
    LlmProviderPreset(
        provider="openai",
        label="OpenAI",
        default_base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        requires_api_key=True,
        description="OpenAI 官方 Chat Completions 接口。",
    ),
    LlmProviderPreset(
        provider="siliconflow",
        label="硅基流动 SiliconFlow",
        default_base_url="https://api.siliconflow.cn/v1",
        default_model="Qwen/Qwen2.5-7B-Instruct",
        requires_api_key=True,
        description="硅基流动托管开源大模型 OpenAI 兼容接口。",
    ),
    LlmProviderPreset(
        provider="ollama",
        label="本地 Ollama",
        default_base_url="http://127.0.0.1:11434/v1",
        default_model="qwen2.5:7b",
        requires_api_key=False,
        description="工厂内网或本机 Ollama 私有化部署（可免 API Key 运行）。",
    ),
    LlmProviderPreset(
        provider="custom",
        label="自定义 OpenAI 兼容",
        default_base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        requires_api_key=True,
        description="任意 OpenAI 兼容推理网关（vLLM / LiteLLM / One-API 等；免密钥本机部署请选择 Ollama）。",
    ),
)


def infer_provider_from_base_url(base_url: str) -> LlmProvider:
    """Infer a provider preset identifier from an OpenAI-compatible ``base_url``."""
    lowered = (base_url or "").strip().lower()
    if "deepseek" in lowered:
        return "deepseek"
    if "dashscope" in lowered or "aliyuncs.com" in lowered:
        return "qwen"
    if "siliconflow" in lowered:
        return "siliconflow"
    if "11434" in lowered or "ollama" in lowered:
        return "ollama"
    if "api.openai.com" in lowered:
        return "openai"
    return "custom"


@dataclass(frozen=True)
class EffectiveLlmConfig:
    """Resolved runtime LLM settings (internal use only; never serialize ``api_key``)."""

    source: LlmConfigSource
    provider: LlmProvider
    base_url: str
    model: str
    api_key: str
    has_api_key: bool
    api_key_mask: str
    timeout_seconds: float
    enabled: bool
    offline_fallback: bool
    updated_by: str | None = None
    updated_at: datetime | None = None

    @property
    def is_online_ready(self) -> bool:
        """Return True when online LLM execution is enabled and usable."""
        if not self.enabled:
            return False
        return bool(self.api_key.strip())

    @property
    def is_offline_mode(self) -> bool:
        """Mirror ``Settings.is_offline_mode`` using live runtime config."""
        if not self.enabled:
            return True
        return self.offline_fallback and not self.is_online_ready

    @property
    def can_execute_llm_or_fallback(self) -> bool:
        """Return True if either online LLM or deterministic offline fallback can execute."""
        return self.is_online_ready or self.offline_fallback or not self.enabled

    def to_public_response(self) -> LlmConfigResponse:
        """Convert to a safe HTTP response model with masked key only."""
        return LlmConfigResponse(
            source=self.source,
            provider=self.provider,
            base_url=self.base_url,
            model=self.model,
            timeout_seconds=self.timeout_seconds,
            enabled=self.enabled,
            offline_fallback=self.is_offline_mode,
            has_api_key=self.has_api_key,
            api_key_mask=self.api_key_mask,
            updated_by=self.updated_by,
            updated_at=self.updated_at,
            presets=list(LLM_PROVIDER_PRESETS),
        )


def _clamp_timeout(value: float) -> float:
    return round(max(5.0, min(float(value), 120.0)), 2)


def _format_probe_http_error(status_code: int) -> str:
    if status_code == 401:
        return "HTTP 401：API Key 无效或未授权，请检查密钥配置。"
    if status_code == 403:
        return "HTTP 403：无权访问该模型或账号余额受限。"
    if status_code == 404:
        return "HTTP 404：未找到推理接口或模型名称不存在，请检查 Base URL 与 Model。"
    if status_code == 429:
        return "HTTP 429：请求触发速率限制或额度已耗尽。"
    if 500 <= status_code < 600:
        return f"HTTP {status_code}：上游模型服务端异常，请稍后重试。"
    return f"HTTP {status_code}：模型接口返回异常状态码。"


def probe_llm_endpoint(
    *,
    provider: LlmProvider,
    base_url: str,
    model: str,
    api_key: str,
    timeout_seconds: float = MAX_SAFE_HTTP_TIMEOUT_SECONDS,
) -> LlmConfigTestResponse:
    """Execute a lightweight, SSRF-guarded OpenAI-compatible connectivity probe (never 500)."""
    start = time.perf_counter()
    clamped_timeout = max(1.0, min(float(timeout_seconds), MAX_SAFE_HTTP_TIMEOUT_SECONDS))
    cleaned_base = base_url.strip().rstrip("/")
    cleaned_model = model.strip()
    cleaned_key = api_key.strip()

    def _elapsed() -> float:
        return round(max(0.0, (time.perf_counter() - start) * 1000.0), 2)

    if not cleaned_key and provider != "ollama":
        return LlmConfigTestResponse(
            ok=False,
            latency_ms=_elapsed(),
            provider=provider,
            model=cleaned_model,
            status_code=None,
            message="未配置 API Key，请先填写 API Key 后再执行探活测试。",
        )

    completions_url = (
        cleaned_base
        if cleaned_base.endswith("/chat/completions")
        else f"{cleaned_base}/chat/completions"
    )
    models_url = (
        cleaned_base[: -len("/chat/completions")] + "/models"
        if cleaned_base.endswith("/chat/completions")
        else f"{cleaned_base}/models"
    )

    headers: dict[str, str] = {"Content-Type": "application/json"}
    effective_token = cleaned_key or ("ollama" if provider == "ollama" else "")
    if effective_token:
        headers["Authorization"] = f"Bearer {effective_token}"

    chat_body = json.dumps(
        {
            "model": cleaned_model,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 8,
            "temperature": 0,
        },
        ensure_ascii=False,
    ).encode("utf-8")

    try:
        status_code, _, resp_bytes = safe_http_request(
            completions_url,
            method="POST",
            headers=headers,
            body=chat_body,
            timeout_seconds=clamped_timeout,
            max_response_bytes=MAX_SAFE_HTTP_RESPONSE_BYTES,
        )
        if 200 <= status_code < 300:
            try:
                parsed = json.loads(resp_bytes.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                return LlmConfigTestResponse(
                    ok=False,
                    latency_ms=_elapsed(),
                    provider=provider,
                    model=cleaned_model,
                    status_code=status_code,
                    message="接口返回了非 JSON 响应体，请确认 Base URL 指向 OpenAI 兼容接口。",
                )
            if isinstance(parsed, dict) and ("choices" in parsed or "id" in parsed or "data" in parsed):
                return LlmConfigTestResponse(
                    ok=True,
                    latency_ms=_elapsed(),
                    provider=provider,
                    model=cleaned_model,
                    status_code=status_code,
                    message=f"探活成功：模型 {cleaned_model} 响应正常。",
                )
            return LlmConfigTestResponse(
                ok=False,
                latency_ms=_elapsed(),
                provider=provider,
                model=cleaned_model,
                status_code=status_code,
                message="接口返回结构不符合 OpenAI 兼容规范（缺少 choices 字段）。",
            )

        # Fallback to GET /models when endpoint doesn't expose /chat/completions
        if status_code in (404, 405):
            get_headers = {"Authorization": headers["Authorization"]} if "Authorization" in headers else {}
            m_status, _, m_bytes = safe_http_request(
                models_url,
                method="GET",
                headers=get_headers,
                timeout_seconds=clamped_timeout,
                max_response_bytes=MAX_SAFE_HTTP_RESPONSE_BYTES,
            )
            if 200 <= m_status < 300:
                try:
                    m_parsed = json.loads(m_bytes.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    m_parsed = None
                if isinstance(m_parsed, dict) and ("data" in m_parsed or "models" in m_parsed):
                    return LlmConfigTestResponse(
                        ok=True,
                        latency_ms=_elapsed(),
                        provider=provider,
                        model=cleaned_model,
                        status_code=m_status,
                        message="探活成功：已通过 /models 接口连通上游服务。",
                    )

        return LlmConfigTestResponse(
            ok=False,
            latency_ms=_elapsed(),
            provider=provider,
            model=cleaned_model,
            status_code=status_code,
            message=_format_probe_http_error(status_code),
        )
    except SsrfValidationError as exc:
        return LlmConfigTestResponse(
            ok=False,
            latency_ms=_elapsed(),
            provider=provider,
            model=cleaned_model,
            status_code=None,
            message=f"SSRF 安全防护拦截：{redact_secret(str(exc), cleaned_key)}",
        )
    except ResponseTooLargeError as exc:
        return LlmConfigTestResponse(
            ok=False,
            latency_ms=_elapsed(),
            provider=provider,
            model=cleaned_model,
            status_code=None,
            message=redact_secret(str(exc), cleaned_key),
        )
    except TimeoutError:
        return LlmConfigTestResponse(
            ok=False,
            latency_ms=_elapsed(),
            provider=provider,
            model=cleaned_model,
            status_code=None,
            message=f"连接超时：在 {clamped_timeout:.0f}s 内未收到模型服务响应。",
        )
    except urllib.error.URLError as exc:
        return LlmConfigTestResponse(
            ok=False,
            latency_ms=_elapsed(),
            provider=provider,
            model=cleaned_model,
            status_code=None,
            message=f"网络连接失败：{redact_secret(str(exc.reason), cleaned_key)}",
        )
    except (http.client.HTTPException, OSError, ValueError) as exc:
        return LlmConfigTestResponse(
            ok=False,
            latency_ms=_elapsed(),
            provider=provider,
            model=cleaned_model,
            status_code=None,
            message=f"请求失败：{redact_secret(str(exc), cleaned_key)}",
        )


class LlmRuntimeConfigService:
    """Manages encrypted runtime LLM config overrides with 0-second hot reload."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        settings: Settings,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings

    def _master_key(self) -> bytes:
        return resolve_master_key(
            secret_key=self._settings.secret_key,
            key_file=self._settings.local_key_path,
        )

    def resolve_effective(self) -> EffectiveLlmConfig:
        """Resolve effective LLM configuration: DB active override > .env > offline fallback."""
        with self._session_factory() as session:
            row = session.scalar(
                select(LlmRuntimeConfig).where(
                    LlmRuntimeConfig.config_id == DEFAULT_LLM_CONFIG_ID
                )
            )

        if row is not None:
            provider = cast(
                LlmProvider,
                row.provider
                if row.provider in ("deepseek", "qwen", "openai", "siliconflow", "ollama", "custom")
                else "custom",
            )
            decrypted_key = ""
            decrypt_failed = False
            if row.api_key_encrypted:
                try:
                    decrypted_key = decrypt_secret(
                        row.api_key_encrypted,
                        master_key=self._master_key(),
                    ).strip()
                except ValueError:
                    decrypted_key = ""
                    decrypt_failed = True
            has_key = bool(decrypted_key)
            key_mask = (
                ""
                if decrypt_failed or not has_key
                else (row.api_key_mask or mask_api_key(decrypted_key))
            )

            if not row.enabled:
                return EffectiveLlmConfig(
                    source="offline",
                    provider=provider,
                    base_url=row.base_url,
                    model=row.model,
                    api_key="",
                    has_api_key=has_key,
                    api_key_mask=key_mask,
                    timeout_seconds=_clamp_timeout(row.timeout_seconds),
                    enabled=False,
                    offline_fallback=True,
                    updated_by=row.updated_by,
                    updated_at=row.updated_at,
                )

            effective_key = decrypted_key or ("ollama" if provider == "ollama" else "")
            effective_source: LlmConfigSource = "custom" if effective_key else "offline"
            return EffectiveLlmConfig(
                source=effective_source,
                provider=provider,
                base_url=row.base_url,
                model=row.model,
                api_key=effective_key,
                has_api_key=has_key,
                api_key_mask=key_mask,
                timeout_seconds=_clamp_timeout(row.timeout_seconds),
                enabled=True,
                offline_fallback=bool(self._settings.offline_fallback),
                updated_by=row.updated_by,
                updated_at=row.updated_at,
            )

        # Fallback to .env Settings
        env_key = self._settings.llm_api_key.strip()
        env_provider = infer_provider_from_base_url(self._settings.llm_api_base)
        env_has_key = bool(env_key)
        env_source: LlmConfigSource = "env" if env_has_key else "offline"
        return EffectiveLlmConfig(
            source=env_source,
            provider=env_provider,
            base_url=self._settings.llm_api_base.strip(),
            model=self._settings.llm_model.strip(),
            api_key=env_key,
            has_api_key=env_has_key,
            api_key_mask=mask_api_key(env_key) if env_has_key else "",
            timeout_seconds=_clamp_timeout(self._settings.llm_timeout_seconds),
            enabled=True,
            offline_fallback=bool(self._settings.offline_fallback),
            updated_by=None,
            updated_at=None,
        )

    def get_public_config(self) -> LlmConfigResponse:
        """Return the safe, masked public LLM configuration view."""
        return self.resolve_effective().to_public_response()

    def build_client(self) -> OpenAICompatibleLlmClient:
        """Build a fresh ``OpenAICompatibleLlmClient`` reflecting live effective config."""
        eff = self.resolve_effective()
        return OpenAICompatibleLlmClient(
            settings=self._settings,
            api_key=eff.api_key if eff.enabled else "",
            base_url=eff.base_url,
            model=eff.model,
            timeout_seconds=eff.timeout_seconds,
            offline_fallback=True if not eff.enabled else eff.offline_fallback,
        )

    def update_config(
        self,
        payload: LlmConfigUpdateRequest,
        *,
        updated_by: str,
    ) -> tuple[LlmConfigResponse, bool]:
        """Persist encrypted runtime LLM config override (0-second hot reload).

        Returns ``(public_response, api_key_updated)``.
        Raises ``SsrfValidationError`` if ``base_url`` fails SSRF validation.
        """
        safe_url = validate_safe_http_url(payload.base_url, resolve_dns=True).rstrip("/")
        now = utc_now()
        raw_new_key = (payload.api_key or "").strip()
        api_key_updated = False

        with self._session_factory() as session:
            row = session.scalar(
                select(LlmRuntimeConfig).where(
                    LlmRuntimeConfig.config_id == DEFAULT_LLM_CONFIG_ID
                )
            )
            if row is None:
                encrypted: str | None = None
                mask = ""
                if payload.clear_api_key:
                    encrypted = None
                    mask = ""
                    api_key_updated = True
                elif raw_new_key:
                    encrypted = encrypt_secret(raw_new_key, master_key=self._master_key())
                    mask = mask_api_key(raw_new_key)
                    api_key_updated = True
                elif self._settings.has_llm_api_key:
                    # Preserve .env key only if user did not clear it? No: new custom row starts
                    # without copying env key unless explicitly entered so source separation is clear.
                    encrypted = None
                    mask = ""
                row = LlmRuntimeConfig(
                    config_id=DEFAULT_LLM_CONFIG_ID,
                    provider=payload.provider,
                    base_url=safe_url,
                    model=payload.model.strip(),
                    api_key_encrypted=encrypted,
                    api_key_mask=mask,
                    timeout_seconds=_clamp_timeout(payload.timeout_seconds),
                    enabled=bool(payload.enabled),
                    updated_by=updated_by,
                    updated_at=now,
                )
                session.add(row)
            else:
                row.provider = payload.provider
                row.base_url = safe_url
                row.model = payload.model.strip()
                row.timeout_seconds = _clamp_timeout(payload.timeout_seconds)
                row.enabled = bool(payload.enabled)
                row.updated_by = updated_by
                row.updated_at = now
                if payload.clear_api_key:
                    row.api_key_encrypted = None
                    row.api_key_mask = ""
                    api_key_updated = True
                elif raw_new_key:
                    row.api_key_encrypted = encrypt_secret(
                        raw_new_key,
                        master_key=self._master_key(),
                    )
                    row.api_key_mask = mask_api_key(raw_new_key)
                    api_key_updated = True
                # Else: keep existing row.api_key_encrypted & row.api_key_mask intact!
            session.commit()

        return self.get_public_config(), api_key_updated

    def reset_config(self) -> LlmConfigResponse:
        """Delete the custom DB override so runtime immediately falls back to ``.env``."""
        with self._session_factory() as session:
            row = session.scalar(
                select(LlmRuntimeConfig).where(
                    LlmRuntimeConfig.config_id == DEFAULT_LLM_CONFIG_ID
                )
            )
            if row is not None:
                session.delete(row)
                session.commit()
        return self.get_public_config()

    def test_config(self, payload: LlmConfigTestRequest | None = None) -> LlmConfigTestResponse:
        """Probe either unsaved form values (overlaying saved key if blank) or current config."""
        eff = self.resolve_effective()
        provider = payload.provider if (payload and payload.provider is not None) else eff.provider
        base_url = payload.base_url if (payload and payload.base_url is not None) else eff.base_url
        model = payload.model if (payload and payload.model is not None) else eff.model
        timeout_seconds = (
            payload.timeout_seconds
            if (payload and payload.timeout_seconds is not None)
            else min(eff.timeout_seconds, MAX_SAFE_HTTP_TIMEOUT_SECONDS)
        )

        # Validate URL against SSRF immediately so callers receive HTTP 422 on SSRF attempts
        safe_url = validate_safe_http_url(base_url, resolve_dns=True)

        # Use provided api_key if non-empty; otherwise fall back to currently saved decrypted key
        provided_key = (payload.api_key or "").strip() if payload else ""
        if provided_key:
            effective_key = provided_key
        else:
            # Even if currently disabled in DB, decrypt stored key so admin can test before enabling
            effective_key = eff.api_key
            if not effective_key:
                with self._session_factory() as session:
                    row = session.scalar(
                        select(LlmRuntimeConfig).where(
                            LlmRuntimeConfig.config_id == DEFAULT_LLM_CONFIG_ID
                        )
                    )
                if row is not None and row.api_key_encrypted:
                    try:
                        effective_key = decrypt_secret(
                            row.api_key_encrypted,
                            master_key=self._master_key(),
                        ).strip()
                    except ValueError:
                        effective_key = ""

        return probe_llm_endpoint(
            provider=provider,
            base_url=safe_url,
            model=model,
            api_key=effective_key,
            timeout_seconds=timeout_seconds,
        )


__all__ = [
    "DEFAULT_LLM_CONFIG_ID",
    "LLM_PROVIDER_PRESETS",
    "EffectiveLlmConfig",
    "LlmRuntimeConfigService",
    "infer_provider_from_base_url",
    "probe_llm_endpoint",
]
