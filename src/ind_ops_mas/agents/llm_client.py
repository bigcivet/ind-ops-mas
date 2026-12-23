"""OpenAI-compatible lightweight HTTP LLM client with deterministic offline fallback.

Uses Python standard library ``urllib.request`` (no heavy overseas SDKs and no hardcoded
API keys) and honors ``Settings.can_execute_llm_or_fallback`` semantics strictly.
"""

from __future__ import annotations

import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

from ind_ops_mas.config import Settings, get_settings
from ind_ops_mas.contracts.agents import RunMode
from ind_ops_mas.security import (
    MAX_SAFE_HTTP_RESPONSE_BYTES,
    ResponseTooLargeError,
    SsrfValidationError,
    _NoRedirectHandler,
    read_bounded_bytes,
    redact_secret,
    validate_safe_http_url,
)

_CODE_FENCE_RE: Final[re.Pattern[str]] = re.compile(
    r"^\s*```(?:json)?\s*(.*?)\s*```\s*$",
    flags=re.DOTALL | re.IGNORECASE,
)
_CODE_FENCE_SEARCH_RE: Final[re.Pattern[str]] = re.compile(
    r"```(?:json)?\s*(.*?)\s*```",
    flags=re.DOTALL | re.IGNORECASE,
)
_RETRY_IN_SECONDS_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:retry\s+in\s+|请\s*)(\d+(?:\.\d+)?)\s*(?:s|sec|seconds|秒)",
    flags=re.IGNORECASE,
)
_RETRYABLE_HTTP_STATUSES: Final[frozenset[int]] = frozenset({429, 500, 502, 503, 504})
DEFAULT_MAX_TOKENS: Final[int] = 2048
DEFAULT_MAX_RETRIES: Final[int] = 2
MAX_ALLOWED_RETRIES: Final[int] = 10
DEFAULT_RETRY_BACKOFF_SECONDS: Final[float] = 0.5
DEFAULT_MAX_RETRY_WAIT_SECONDS: Final[float] = 35.0

HttpTransport = Callable[[urllib.request.Request, float], tuple[int, str]]


class LlmClientError(RuntimeError):
    """Base error raised by ``OpenAICompatibleLlmClient``."""


class LlmUnavailableError(LlmClientError):
    """Raised when online LLM credentials are absent and offline fallback is disallowed."""


class LlmRequestError(LlmClientError):
    """Raised when an HTTP request to the OpenAI-compatible endpoint fails or times out."""


class LlmResponseParseError(LlmClientError):
    """Raised when the LLM response cannot be parsed into expected JSON or text."""


@dataclass(frozen=True)
class LlmUsageStats:
    """Cumulative token and call-outcome statistics recorded by an LLM client."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    online_calls: int = 0
    fallback_calls: int = 0
    retry_count: int = 0


@dataclass(frozen=True)
class LlmCompletionResult:
    """Result envelope tracking whether online LLM or deterministic offline fallback answered."""

    used_offline_fallback: bool
    text: str
    data: dict[str, Any] | None = None
    fallback_reason: str | None = None
    latency_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


_MAX_LLM_RESPONSE_BYTES: Final[int] = MAX_SAFE_HTTP_RESPONSE_BYTES  # 1 MiB
_MAX_LLM_ERROR_BODY_BYTES: Final[int] = 65_536  # 64 KiB


def _default_urllib_transport(
    request: urllib.request.Request,
    timeout: float,
) -> tuple[int, str]:
    validate_safe_http_url(request.full_url, resolve_dns=True)
    opener = urllib.request.build_opener(_NoRedirectHandler())
    with opener.open(request, timeout=timeout) as resp:
        status = getattr(resp, "status", 200)
        raw_len = resp.headers.get("Content-Length") if resp.headers else None
        if raw_len is not None:
            try:
                if int(raw_len.strip()) > _MAX_LLM_RESPONSE_BYTES:
                    raise ResponseTooLargeError(
                        f"外部服务响应体超过安全上限（{_MAX_LLM_RESPONSE_BYTES} bytes），已中止读取。"
                    )
            except ValueError:
                pass
        body = read_bounded_bytes(resp, max_bytes=_MAX_LLM_RESPONSE_BYTES).decode("utf-8")
        return int(status), body


def _reject_non_standard_json_constant(token: str) -> Any:
    """Reject non-standard JSON constants (``NaN``, ``Infinity``, ``-Infinity``)."""
    raise LlmResponseParseError(f"Non-standard JSON constant is forbidden: {token}")


def _strict_json_loads(raw_text: str) -> Any:
    return json.loads(raw_text, parse_constant=_reject_non_standard_json_constant)


def _strict_json_dumps(data: Any) -> str:
    try:
        return json.dumps(data, ensure_ascii=False, allow_nan=False)
    except ValueError as exc:
        raise LlmResponseParseError(f"Failed to serialize strict JSON: {exc}") from exc


def _extract_usage(envelope: Any) -> tuple[int, int, int]:
    """Safely extract ``(prompt_tokens, completion_tokens, total_tokens)`` from response JSON."""
    if not isinstance(envelope, dict):
        return 0, 0, 0
    usage = envelope.get("usage")
    if not isinstance(usage, dict):
        return 0, 0, 0

    def _safe_nonneg_int(val: Any) -> int | None:
        if isinstance(val, bool):
            return None
        if isinstance(val, (int, float)) and val >= 0:
            return int(val)
        return None

    prompt = _safe_nonneg_int(usage.get("prompt_tokens"))
    completion = _safe_nonneg_int(usage.get("completion_tokens"))
    total = _safe_nonneg_int(usage.get("total_tokens"))
    details = usage.get("completion_tokens_details")
    reasoning = (
        _safe_nonneg_int(details.get("reasoning_tokens"))
        if isinstance(details, dict)
        else None
    )
    p_val = prompt or 0
    c_val = completion if completion is not None else (reasoning or 0)
    t_val = total if total is not None else (p_val + c_val)
    return p_val, c_val, t_val


def _parse_retry_after_seconds(
    *,
    headers: Any = None,
    error_body: str = "",
    max_wait_seconds: float = DEFAULT_MAX_RETRY_WAIT_SECONDS,
) -> float | None:
    """Extract an advisory retry delay (seconds) from HTTP 429 headers or response body."""
    if headers is not None:
        getter = getattr(headers, "get", None)
        raw_header = getter("Retry-After") if callable(getter) else None
        if isinstance(raw_header, str) and raw_header.strip():
            try:
                parsed = float(raw_header.strip())
                if parsed > 0:
                    return min(parsed, max_wait_seconds)
            except ValueError:
                pass
    if error_body:
        match = _RETRY_IN_SECONDS_RE.search(error_body)
        if match:
            try:
                parsed = float(match.group(1))
                if parsed > 0:
                    return min(parsed + 0.5, max_wait_seconds)
            except ValueError:
                pass
    return None


def _extract_json_object(raw_content: str) -> dict[str, Any]:
    """Parse a JSON object from raw LLM content, tolerating optional Markdown code fences."""
    cleaned = raw_content.strip()
    fence_match = _CODE_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    else:
        embedded_fence = _CODE_FENCE_SEARCH_RE.search(cleaned)
        if embedded_fence:
            cleaned = embedded_fence.group(1).strip()

    try:
        parsed = _strict_json_loads(cleaned)
    except json.JSONDecodeError as exc:
        # Attempt best-effort extraction of the outermost JSON object if wrapped in prose.
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = _strict_json_loads(cleaned[start : end + 1])
            except json.JSONDecodeError as nested_exc:
                raise LlmResponseParseError(
                    f"Failed to parse JSON from LLM content: {nested_exc}"
                ) from nested_exc
        else:
            raise LlmResponseParseError(
                f"Failed to parse JSON from LLM content: {exc}"
            ) from exc

    if not isinstance(parsed, dict):
        raise LlmResponseParseError(
            f"Expected JSON object from LLM response, got {type(parsed).__name__}."
        )
    return parsed


class OpenAICompatibleLlmClient:
    """Minimal OpenAI-compatible ``/chat/completions`` client with offline fallback."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout_seconds: float | None = None,
        offline_fallback: bool | None = None,
        transport: HttpTransport | None = None,
        max_tokens: int | None = DEFAULT_MAX_TOKENS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_backoff_seconds: float = DEFAULT_RETRY_BACKOFF_SECONDS,
        max_retry_wait_seconds: float = DEFAULT_MAX_RETRY_WAIT_SECONDS,
        rate_limiter: Callable[[], None] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        cfg = settings if settings is not None else get_settings()
        self.api_key: str = (api_key if api_key is not None else cfg.llm_api_key).strip()
        resolved_base = (base_url if base_url is not None else cfg.llm_api_base).strip()
        self.base_url: str = resolved_base.rstrip("/")
        self.model: str = (model if model is not None else cfg.llm_model).strip()
        self.timeout_seconds: float = (
            float(timeout_seconds) if timeout_seconds is not None else float(cfg.llm_timeout_seconds)
        )
        self.offline_fallback_enabled: bool = (
            bool(offline_fallback) if offline_fallback is not None else bool(cfg.offline_fallback)
        )
        self.max_tokens: int | None = (
            int(max_tokens) if max_tokens is not None and max_tokens > 0 else None
        )
        self.max_retries: int = min(max(0, int(max_retries)), MAX_ALLOWED_RETRIES)
        self.retry_backoff_seconds: float = max(0.0, float(retry_backoff_seconds))
        self.max_retry_wait_seconds: float = max(0.0, float(max_retry_wait_seconds))
        self._transport: HttpTransport = transport or _default_urllib_transport
        self._rate_limiter: Callable[[], None] | None = rate_limiter
        self._sleep_fn: Callable[[float], None] = sleep_fn
        self._usage_lock = threading.Lock()
        self._prompt_tokens: int = 0
        self._completion_tokens: int = 0
        self._total_tokens: int = 0
        self._online_calls: int = 0
        self._fallback_calls: int = 0
        self._retry_count: int = 0

    def snapshot_usage(self) -> LlmUsageStats:
        """Return an immutable snapshot of cumulative token & call counters."""
        with self._usage_lock:
            return LlmUsageStats(
                prompt_tokens=self._prompt_tokens,
                completion_tokens=self._completion_tokens,
                total_tokens=self._total_tokens,
                online_calls=self._online_calls,
                fallback_calls=self._fallback_calls,
                retry_count=self._retry_count,
            )

    def reset_usage(self) -> None:
        """Reset cumulative token & call counters."""
        with self._usage_lock:
            self._prompt_tokens = 0
            self._completion_tokens = 0
            self._total_tokens = 0
            self._online_calls = 0
            self._fallback_calls = 0
            self._retry_count = 0

    def _record_online_usage(self, prompt_tokens: int, completion_tokens: int, total_tokens: int) -> None:
        with self._usage_lock:
            self._online_calls += 1
            self._prompt_tokens += prompt_tokens
            self._completion_tokens += completion_tokens
            self._total_tokens += total_tokens

    def _record_fallback(self) -> None:
        with self._usage_lock:
            self._fallback_calls += 1

    def _record_retry(self) -> None:
        with self._usage_lock:
            self._retry_count += 1

    @property
    def is_configured(self) -> bool:
        """Return True when a non-blank API key is configured."""
        return bool(self.api_key)

    @property
    def can_execute_llm_or_fallback(self) -> bool:
        """Mirror ``Settings.can_execute_llm_or_fallback`` semantics."""
        return self.is_configured or self.offline_fallback_enabled

    @property
    def completions_url(self) -> str:
        """Return the resolved OpenAI-compatible ``/chat/completions`` endpoint."""
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return f"{self.base_url}/chat/completions"

    def resolve_execution_offline(
        self,
        *,
        mode: RunMode,
        allow_request_fallback: bool = True,
    ) -> bool:
        """Determine whether this run must start in deterministic offline mode.

        Returns ``True`` when the run should execute purely offline, ``False`` when
        online LLM calls should be attempted, and raises ``LlmUnavailableError``
        when no API key is present and offline fallback is disabled.
        """
        if mode == RunMode.OFFLINE_RULE:
            return True
        if self.is_configured:
            return False
        if self.offline_fallback_enabled and allow_request_fallback:
            return True
        raise LlmUnavailableError(
            "LLM API key is not configured and offline fallback is disabled "
            "(can_execute_llm_or_fallback=False)."
        )

    def _post_chat_completions_with_usage(
        self,
        messages: list[dict[str, str]],
        *,
        expect_json: bool,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> tuple[str, tuple[int, int, int]]:
        if not self.is_configured:
            raise LlmUnavailableError("LLM API key is missing; cannot send online request.")
        if not self.completions_url.startswith(("http://", "https://")):
            raise LlmRequestError(
                f"Unsupported LLM endpoint scheme in URL: {self.completions_url!r}"
            )

        resolved_max_tokens = max_tokens if max_tokens is not None else self.max_tokens
        body_dict: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        if resolved_max_tokens is not None and resolved_max_tokens > 0:
            body_dict["max_tokens"] = int(resolved_max_tokens)
        if expect_json:
            body_dict["response_format"] = {"type": "json_object"}

        raw_body = _strict_json_dumps(body_dict).encode("utf-8")
        status_code = 0
        response_text = ""

        for attempt in range(self.max_retries + 1):
            if self._rate_limiter is not None:
                self._rate_limiter()

            request = urllib.request.Request(
                url=self.completions_url,
                data=raw_body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                },
                method="POST",
            )
            retry_wait: float | None = None
            last_error: LlmClientError | None = None

            try:
                status_code, response_text = self._transport(request, self.timeout_seconds)
                if 200 <= status_code < 300:
                    break
                last_error = LlmRequestError(
                    f"LLM endpoint returned unexpected status {status_code}."
                )
                if status_code in _RETRYABLE_HTTP_STATUSES and attempt < self.max_retries:
                    retry_wait = (
                        _parse_retry_after_seconds(
                            error_body=response_text,
                            max_wait_seconds=self.max_retry_wait_seconds,
                        )
                        if status_code == 429
                        else None
                    )
                else:
                    raise last_error
            except (SsrfValidationError, ResponseTooLargeError) as exc:
                raise LlmRequestError(redact_secret(str(exc), self.api_key)) from exc
            except urllib.error.HTTPError as exc:
                err_body = ""
                if exc.fp is not None:
                    try:
                        err_bytes = read_bounded_bytes(
                            exc.fp,
                            max_bytes=_MAX_LLM_ERROR_BODY_BYTES,
                        )
                    except ResponseTooLargeError as size_exc:
                        err_bytes = size_exc.partial
                    except Exception:  # noqa: BLE001
                        err_bytes = b""
                    err_body = err_bytes.decode("utf-8", errors="replace")
                safe_reason = redact_secret(str(exc.reason), self.api_key)
                last_error = LlmRequestError(
                    f"LLM endpoint returned HTTP {exc.code}: {safe_reason}"
                )
                if exc.code in _RETRYABLE_HTTP_STATUSES and attempt < self.max_retries:
                    retry_wait = (
                        _parse_retry_after_seconds(
                            headers=exc.headers,
                            error_body=err_body,
                            max_wait_seconds=self.max_retry_wait_seconds,
                        )
                        if exc.code == 429
                        else None
                    )
                else:
                    raise last_error from exc
            except urllib.error.URLError as exc:
                safe_reason = redact_secret(str(exc.reason), self.api_key)
                last_error = LlmRequestError(f"LLM endpoint unreachable: {safe_reason}")
                if attempt >= self.max_retries:
                    raise last_error from exc
            except http.client.HTTPException as exc:
                safe_err = redact_secret(str(exc), self.api_key)
                last_error = LlmRequestError(
                    f"LLM HTTP protocol error ({type(exc).__name__}): {safe_err}"
                )
                if attempt >= self.max_retries:
                    raise last_error from exc
            except TimeoutError as exc:
                last_error = LlmRequestError(
                    f"LLM request timed out after {self.timeout_seconds}s."
                )
                if attempt >= self.max_retries:
                    raise last_error from exc
            except OSError as exc:
                safe_err = redact_secret(str(exc), self.api_key)
                last_error = LlmRequestError(f"LLM network I/O error: {safe_err}")
                if attempt >= self.max_retries:
                    raise last_error from exc
            except UnicodeDecodeError as exc:
                safe_err = redact_secret(str(exc), self.api_key)
                raise LlmResponseParseError(
                    f"LLM response body is not valid UTF-8: {safe_err}"
                ) from exc

            # Transient error eligible for capped exponential backoff retry
            self._record_retry()
            backoff = min(
                self.retry_backoff_seconds * (2**attempt),
                self.max_retry_wait_seconds,
            )
            wait_seconds = (
                min(retry_wait, self.max_retry_wait_seconds)
                if retry_wait is not None
                else backoff
            )
            if wait_seconds > 0:
                self._sleep_fn(wait_seconds)

        try:
            envelope = _strict_json_loads(response_text)
        except json.JSONDecodeError as exc:
            raise LlmResponseParseError(f"LLM HTTP response is not valid JSON: {exc}") from exc

        choices = envelope.get("choices") if isinstance(envelope, dict) else None
        if not isinstance(choices, list) or not choices:
            raise LlmResponseParseError("LLM response missing non-empty 'choices' array.")

        first_choice = choices[0]
        message = first_choice.get("message") if isinstance(first_choice, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise LlmResponseParseError("LLM response missing non-empty message content.")

        usage = _extract_usage(envelope)
        return content.strip(), usage

    def _post_chat_completions(
        self,
        messages: list[dict[str, str]],
        *,
        expect_json: bool,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> str:
        content, _ = self._post_chat_completions_with_usage(
            messages,
            expect_json=expect_json,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        return content

    def complete_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        """Call ``/chat/completions`` and return a parsed JSON object."""
        content, usage = self._post_chat_completions_with_usage(
            messages,
            expect_json=True,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        parsed = _extract_json_object(content)
        self._record_online_usage(*usage)
        return parsed

    def complete_text(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> str:
        """Call ``/chat/completions`` and return plain text content."""
        content, usage = self._post_chat_completions_with_usage(
            messages,
            expect_json=False,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        self._record_online_usage(*usage)
        return content

    def complete_json_with_fallback(
        self,
        messages: list[dict[str, str]],
        *,
        fallback_fn: Callable[[], dict[str, Any]],
        force_offline: bool = False,
        allow_offline_fallback: bool = True,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LlmCompletionResult:
        """Invoke online JSON completion or seamlessly fall back to local deterministic rules."""
        start = time.perf_counter()
        can_fallback = self.offline_fallback_enabled and allow_offline_fallback

        if force_offline or not self.is_configured:
            if not force_offline and not can_fallback:
                raise LlmUnavailableError(
                    "LLM API key is not configured and offline fallback is disabled."
                )
            data = fallback_fn()
            self._record_fallback()
            return LlmCompletionResult(
                used_offline_fallback=True,
                text=_strict_json_dumps(data),
                data=data,
                fallback_reason="explicit_offline_mode" if force_offline else "missing_api_key",
                latency_ms=round(max(0.0, (time.perf_counter() - start) * 1000.0), 3),
            )

        try:
            content, usage = self._post_chat_completions_with_usage(
                messages,
                expect_json=True,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            data = _extract_json_object(content)
            self._record_online_usage(*usage)
            return LlmCompletionResult(
                used_offline_fallback=False,
                text=_strict_json_dumps(data),
                data=data,
                fallback_reason=None,
                latency_ms=round(max(0.0, (time.perf_counter() - start) * 1000.0), 3),
                prompt_tokens=usage[0],
                completion_tokens=usage[1],
                total_tokens=usage[2],
            )
        except LlmClientError as exc:
            if not can_fallback:
                raise
            data = fallback_fn()
            self._record_fallback()
            return LlmCompletionResult(
                used_offline_fallback=True,
                text=_strict_json_dumps(data),
                data=data,
                fallback_reason=f"llm_error:{type(exc).__name__}",
                latency_ms=round(max(0.0, (time.perf_counter() - start) * 1000.0), 3),
            )

    def complete_text_with_fallback(
        self,
        messages: list[dict[str, str]],
        *,
        fallback_fn: Callable[[], str],
        force_offline: bool = False,
        allow_offline_fallback: bool = True,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LlmCompletionResult:
        """Invoke online text completion or seamlessly fall back to local deterministic rules."""
        start = time.perf_counter()
        can_fallback = self.offline_fallback_enabled and allow_offline_fallback

        if force_offline or not self.is_configured:
            if not force_offline and not can_fallback:
                raise LlmUnavailableError(
                    "LLM API key is not configured and offline fallback is disabled."
                )
            text = fallback_fn()
            self._record_fallback()
            return LlmCompletionResult(
                used_offline_fallback=True,
                text=text,
                data=None,
                fallback_reason="explicit_offline_mode" if force_offline else "missing_api_key",
                latency_ms=round(max(0.0, (time.perf_counter() - start) * 1000.0), 3),
            )

        try:
            text, usage = self._post_chat_completions_with_usage(
                messages,
                expect_json=False,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            self._record_online_usage(*usage)
            return LlmCompletionResult(
                used_offline_fallback=False,
                text=text,
                data=None,
                fallback_reason=None,
                latency_ms=round(max(0.0, (time.perf_counter() - start) * 1000.0), 3),
                prompt_tokens=usage[0],
                completion_tokens=usage[1],
                total_tokens=usage[2],
            )
        except LlmClientError as exc:
            if not can_fallback:
                raise
            text = fallback_fn()
            self._record_fallback()
            return LlmCompletionResult(
                used_offline_fallback=True,
                text=text,
                data=None,
                fallback_reason=f"llm_error:{type(exc).__name__}",
                latency_ms=round(max(0.0, (time.perf_counter() - start) * 1000.0), 3),
            )


__all__ = [
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_MAX_RETRY_WAIT_SECONDS",
    "DEFAULT_MAX_TOKENS",
    "DEFAULT_RETRY_BACKOFF_SECONDS",
    "MAX_ALLOWED_RETRIES",
    "HttpTransport",
    "LlmClientError",
    "LlmCompletionResult",
    "LlmRequestError",
    "LlmResponseParseError",
    "LlmUnavailableError",
    "LlmUsageStats",
    "OpenAICompatibleLlmClient",
]
