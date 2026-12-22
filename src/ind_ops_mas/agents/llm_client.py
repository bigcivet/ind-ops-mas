"""OpenAI-compatible lightweight HTTP LLM client with deterministic offline fallback.

Uses Python standard library ``urllib.request`` (no heavy overseas SDKs and no hardcoded
API keys) and honors ``Settings.can_execute_llm_or_fallback`` semantics strictly.
"""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

from ind_ops_mas.config import Settings, get_settings
from ind_ops_mas.contracts.agents import RunMode

_CODE_FENCE_RE: Final[re.Pattern[str]] = re.compile(
    r"^\s*```(?:json)?\s*(.*?)\s*```\s*$",
    flags=re.DOTALL | re.IGNORECASE,
)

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
class LlmCompletionResult:
    """Result envelope tracking whether online LLM or deterministic offline fallback answered."""

    used_offline_fallback: bool
    text: str
    data: dict[str, Any] | None = None
    fallback_reason: str | None = None
    latency_ms: float = 0.0


def _default_urllib_transport(
    request: urllib.request.Request,
    timeout: float,
) -> tuple[int, str]:
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        status = getattr(resp, "status", 200)
        body = resp.read().decode("utf-8")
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


def _extract_json_object(raw_content: str) -> dict[str, Any]:
    """Parse a JSON object from raw LLM content, tolerating optional Markdown code fences."""
    cleaned = raw_content.strip()
    fence_match = _CODE_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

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
        self._transport: HttpTransport = transport or _default_urllib_transport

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

    def _post_chat_completions(
        self,
        messages: list[dict[str, str]],
        *,
        expect_json: bool,
        temperature: float = 0.0,
    ) -> str:
        if not self.is_configured:
            raise LlmUnavailableError("LLM API key is missing; cannot send online request.")
        if not self.completions_url.startswith(("http://", "https://")):
            raise LlmRequestError(
                f"Unsupported LLM endpoint scheme in URL: {self.completions_url!r}"
            )

        body_dict: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        if expect_json:
            body_dict["response_format"] = {"type": "json_object"}

        raw_body = _strict_json_dumps(body_dict).encode("utf-8")
        request = urllib.request.Request(
            url=self.completions_url,
            data=raw_body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )

        try:
            status_code, response_text = self._transport(request, self.timeout_seconds)
        except urllib.error.HTTPError as exc:
            raise LlmRequestError(
                f"LLM endpoint returned HTTP {exc.code}: {exc.reason}"
            ) from exc
        except urllib.error.URLError as exc:
            raise LlmRequestError(f"LLM endpoint unreachable: {exc.reason}") from exc
        except http.client.HTTPException as exc:
            raise LlmRequestError(
                f"LLM HTTP protocol error ({type(exc).__name__}): {exc}"
            ) from exc
        except TimeoutError as exc:
            raise LlmRequestError(
                f"LLM request timed out after {self.timeout_seconds}s."
            ) from exc
        except OSError as exc:
            raise LlmRequestError(f"LLM network I/O error: {exc}") from exc
        except UnicodeDecodeError as exc:
            raise LlmResponseParseError(
                f"LLM response body is not valid UTF-8: {exc}"
            ) from exc

        if status_code < 200 or status_code >= 300:
            raise LlmRequestError(f"LLM endpoint returned unexpected status {status_code}.")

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
        return content.strip()

    def complete_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
    ) -> dict[str, Any]:
        """Call ``/chat/completions`` and return a parsed JSON object."""
        content = self._post_chat_completions(
            messages,
            expect_json=True,
            temperature=temperature,
        )
        return _extract_json_object(content)

    def complete_text(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
    ) -> str:
        """Call ``/chat/completions`` and return plain text content."""
        return self._post_chat_completions(
            messages,
            expect_json=False,
            temperature=temperature,
        )

    def complete_json_with_fallback(
        self,
        messages: list[dict[str, str]],
        *,
        fallback_fn: Callable[[], dict[str, Any]],
        force_offline: bool = False,
        allow_offline_fallback: bool = True,
        temperature: float = 0.0,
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
            return LlmCompletionResult(
                used_offline_fallback=True,
                text=_strict_json_dumps(data),
                data=data,
                fallback_reason="explicit_offline_mode" if force_offline else "missing_api_key",
                latency_ms=round(max(0.0, (time.perf_counter() - start) * 1000.0), 3),
            )

        try:
            data = self.complete_json(messages, temperature=temperature)
            return LlmCompletionResult(
                used_offline_fallback=False,
                text=_strict_json_dumps(data),
                data=data,
                fallback_reason=None,
                latency_ms=round(max(0.0, (time.perf_counter() - start) * 1000.0), 3),
            )
        except LlmClientError as exc:
            if not can_fallback:
                raise
            data = fallback_fn()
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
            return LlmCompletionResult(
                used_offline_fallback=True,
                text=text,
                data=None,
                fallback_reason="explicit_offline_mode" if force_offline else "missing_api_key",
                latency_ms=round(max(0.0, (time.perf_counter() - start) * 1000.0), 3),
            )

        try:
            text = self.complete_text(messages, temperature=temperature)
            return LlmCompletionResult(
                used_offline_fallback=False,
                text=text,
                data=None,
                fallback_reason=None,
                latency_ms=round(max(0.0, (time.perf_counter() - start) * 1000.0), 3),
            )
        except LlmClientError as exc:
            if not can_fallback:
                raise
            text = fallback_fn()
            return LlmCompletionResult(
                used_offline_fallback=True,
                text=text,
                data=None,
                fallback_reason=f"llm_error:{type(exc).__name__}",
                latency_ms=round(max(0.0, (time.perf_counter() - start) * 1000.0), 3),
            )


__all__ = [
    "HttpTransport",
    "LlmClientError",
    "LlmCompletionResult",
    "LlmRequestError",
    "LlmResponseParseError",
    "LlmUnavailableError",
    "OpenAICompatibleLlmClient",
]
