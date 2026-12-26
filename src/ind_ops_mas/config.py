"""Centralized application settings loaded from environment variables or .env.

Defaults are tailored for zero-key offline execution on Windows localhost (127.0.0.1).
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for ind-ops-mas."""

    model_config = SettingsConfigDict(
        env_prefix="IND_OPS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        allow_inf_nan=False,
    )

    # OpenAI-compatible LLM settings (zero-key safe defaults)
    llm_api_base: str = Field(
        default="https://api.openai.com/v1",
        description="OpenAI-compatible API base URL.",
    )
    llm_api_key: str = Field(
        default="",
        description="API key for LLM provider; empty triggers offline fallback if enabled.",
    )
    llm_model: str = Field(
        default="gpt-4o-mini",
        description="Model identifier for online LLM collaboration.",
    )
    llm_timeout_seconds: float = Field(default=30.0, gt=0.0, le=300.0)
    offline_fallback: bool = Field(
        default=True,
        description="Allow deterministic offline fallback when API key is missing or unreachable.",
    )

    # Database settings
    database_url: str = Field(
        default="sqlite:///./data/runtime/ind_ops_mas.db",
        description="SQLAlchemy 2.0 database URL (defaults to local SQLite file).",
    )

    # MQTT broker settings
    mqtt_enabled: bool = Field(
        default=False,
        description="Whether to connect to an external MQTT broker; False uses in-process/mock mode.",
    )
    embedded_mqtt_broker: bool = Field(
        default=False,
        description=(
            "Auto-start the embedded pure-Python MQTT 3.1.1 broker when mqtt_host:mqtt_port "
            "is free (reuses an external broker automatically if the port is already occupied)."
        ),
    )
    mqtt_host: str = Field(default="127.0.0.1")
    mqtt_port: int = Field(default=1883, ge=1, le=65535)
    mqtt_client_id: str = Field(default="ind-ops-mas-local", min_length=1, max_length=64)
    mqtt_username: str = Field(default="")
    mqtt_password: str = Field(default="")
    mqtt_topic_prefix: str = Field(default="factory", min_length=1, max_length=32)

    # Lightweight session authentication & RBAC settings
    auth_required: bool = Field(
        default=False,
        description=(
            "Enforce Bearer session authentication on protected /api/* routes "
            "(False by default for headless test compatibility; start_local.ps1 enables True)."
        ),
    )
    session_ttl_hours: float = Field(
        default=24.0,
        gt=0.0,
        le=720.0,
        description="Lifetime in hours for issued user session tokens.",
    )
    seed_admin_password: str = Field(
        default="admin123",
        description="Initial password for seeded local admin account when users table is empty.",
    )
    seed_operator_password: str = Field(
        default="operator123",
        description="Initial password for seeded local operator account when users table is empty.",
    )
    seed_viewer_password: str = Field(
        default="viewer123",
        description="Initial password for seeded local viewer account when users table is empty.",
    )

    # Live background telemetry stream (disabled by default for deterministic pytest isolation)
    live_telemetry: bool = Field(
        default=False,
        description=(
            "Enable continuous background live telemetry ingestion during FastAPI lifespan "
            "(set IND_OPS_LIVE_TELEMETRY=1 for live local demos)."
        ),
    )
    live_telemetry_interval_seconds: float = Field(
        default=2.5,
        ge=0.2,
        le=60.0,
        description="Sampling interval in seconds for the live telemetry stream loop.",
    )
    live_telemetry_max_records_per_device: int = Field(
        default=240,
        ge=20,
        le=5000,
        description="Rolling window cap on telemetry_records rows retained per device.",
    )
    device_offline_timeout_sec: int = Field(
        default=30,
        ge=10,
        le=3600,
        description=(
            "Heartbeat staleness timeout in seconds before a silent external device "
            "is automatically marked offline by the background watchdog."
        ),
    )

    # MCP server feature toggles (hot-plug)
    mcp_telemetry_enabled: bool = Field(default=True)
    mcp_knowledge_enabled: bool = Field(default=True)
    mcp_workorder_enabled: bool = Field(default=True)
    mcp_timeout_seconds: float = Field(default=10.0, gt=0.0, le=120.0)

    # Multi-agent guardrail ceiling (hard limit <= 6)
    agent_max_steps: int = Field(
        default=6,
        ge=1,
        le=6,
        description="Hard upper bound on multi-agent execution steps (<= 6).",
    )

    # Local credential encryption master key
    secret_key: str = Field(
        default="",
        description=(
            "Master secret key for local credential encryption (IND_OPS_SECRET_KEY). "
            "When empty, a random key is auto-generated once at local_key_path."
        ),
    )
    local_key_path: str = Field(
        default="./data/.local_key",
        description="Filesystem path for the auto-generated local master encryption key.",
    )

    # FastAPI server binding & reverse-proxy external URL trust boundary
    api_host: str = Field(default="127.0.0.1")
    api_port: int = Field(default=8000, ge=1, le=65535)
    public_base_url: str = Field(
        default="",
        description=(
            "Explicit canonical public base URL (e.g. https://mas.aisort.cc.cd). "
            "Takes highest priority over request host and reverse-proxy headers."
        ),
    )
    trusted_proxy_hosts: str = Field(
        default="127.0.0.1,::1,localhost",
        description=(
            "Comma-separated list of trusted reverse-proxy client hosts/IPs/CIDRs "
            "allowed to supply X-Forwarded-Proto and X-Forwarded-Host."
        ),
    )
    allow_private_pull_targets: bool = Field(
        default=False,
        description=(
            "Allow outbound HTTP Pull and custom external MQTT broker targets to resolve "
            "to private or loopback IP addresses. Keep False by default; enable only in "
            "controlled intranet testing."
        ),
    )

    @property
    def trusted_proxy_host_entries(self) -> tuple[str, ...]:
        """Return normalized non-empty trusted proxy host/IP/CIDR entries."""
        entries: list[str] = []
        for raw in self.trusted_proxy_hosts.split(","):
            cleaned = raw.strip().lower()
            if cleaned:
                entries.append(cleaned)
        return tuple(entries)

    @property
    def has_llm_api_key(self) -> bool:
        """Return True when a non-blank LLM API key is configured."""
        return bool(self.llm_api_key.strip())

    @property
    def is_offline_mode(self) -> bool:
        """Return True only when offline fallback is enabled and no LLM API key is configured.

        Semantics across all 4 combinations:
        - ``has_llm_api_key=True`` (any ``offline_fallback``): ``False`` (online LLM mode).
        - ``has_llm_api_key=False, offline_fallback=True``: ``True`` (zero-key offline fallback).
        - ``has_llm_api_key=False, offline_fallback=False``: ``False`` (offline fallback
          explicitly disabled; callers must check ``can_execute_llm_or_fallback`` and fail fast).
        """
        return self.offline_fallback and not self.has_llm_api_key

    @property
    def can_execute_llm_or_fallback(self) -> bool:
        """Return True if either online LLM credentials or offline fallback is available."""
        return self.has_llm_api_key or self.offline_fallback

    @property
    def mcp_server_flags(self) -> dict[str, bool]:
        """Return current enabled/disabled status for the 3 standard MCP servers."""
        return {
            "telemetry-mcp": self.mcp_telemetry_enabled,
            "knowledge-mcp": self.mcp_knowledge_enabled,
            "workorder-mcp": self.mcp_workorder_enabled,
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()


def clear_settings_cache() -> None:
    """Clear the cached Settings instance (useful for tests)."""
    get_settings.cache_clear()
