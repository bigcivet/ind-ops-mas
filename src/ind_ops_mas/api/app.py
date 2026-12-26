"""FastAPI application factory, unified ApiErrorResponse handlers, CORS, and static UI mount."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import uuid4

import anyio
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ind_ops_mas import __version__
from ind_ops_mas.api.audit_routes import audit_router
from ind_ops_mas.api.extended_routes import extended_router
from ind_ops_mas.api.extensions_routes import extensions_router
from ind_ops_mas.api.knowledge_routes import knowledge_router
from ind_ops_mas.api.metrics_routes import metrics_router
from ind_ops_mas.api.routes import router
from ind_ops_mas.api.runtime import ApiServiceError, build_runtime
from ind_ops_mas.api.workorder_routes import workorder_router
from ind_ops_mas.config import Settings
from ind_ops_mas.contracts.agents import MaxStepsExceededError
from ind_ops_mas.contracts.api import ApiErrorResponse
from ind_ops_mas.mqtt.broker import ThreadedMqttBroker, probe_tcp_port
from ind_ops_mas.mqtt.live_stream import LiveTelemetryStream, MqttBrokerIngestSubscriber
from ind_ops_mas.mqtt.watchdog import (
    DEFAULT_OFFLINE_SWEEP_INTERVAL_SECONDS,
    sweep_stale_devices_to_db,
)

logger = logging.getLogger(__name__)

_LOCAL_CORS_ORIGINS: list[str] = [
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:4173",
    "http://localhost:4173",
]

_FRONTEND_IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"
_FRONTEND_HTML_CACHE_CONTROL = "no-cache"
_GZIP_EXCLUDED_CONTENT_TYPES: tuple[str, ...] = (
    "text/event-stream",
    "application/grpc",
    "application/gzip",
    "application/x-gzip",
    "application/zip",
    "font/woff",
    "font/woff2",
    "image/*",
    "audio/*",
    "video/*",
)
_PRECOMPRESSED_EXTENSIONS: tuple[str, ...] = (
    ".woff2",
    ".woff",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".avif",
    ".gz",
    ".br",
    ".zip",
)
_GZIP_SUPPORTS_EXCLUDE_CONTENT_TYPES = (
    "exclude_content_types" in inspect.signature(GZipMiddleware.__init__).parameters
)


class _StreamingSafeGZipMiddleware:
    """Apply GZip compression (>= minimum_size) while never buffering SSE streams or re-compressing binary assets."""

    def __init__(
        self,
        app: ASGIApp,
        minimum_size: int = 500,
        compresslevel: int = 6,
    ) -> None:
        self.app = app
        if _GZIP_SUPPORTS_EXCLUDE_CONTENT_TYPES:
            self._gzip_app: ASGIApp = GZipMiddleware(
                app,
                minimum_size=minimum_size,
                compresslevel=compresslevel,
                exclude_content_types=_GZIP_EXCLUDED_CONTENT_TYPES,
            )
        else:
            self._gzip_app = GZipMiddleware(
                app,
                minimum_size=minimum_size,
                compresslevel=compresslevel,
            )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path") or "").lower()
        headers = Headers(scope=scope)
        accept = headers.get("accept", "").lower()
        if "text/event-stream" in accept or path.endswith(_PRECOMPRESSED_EXTENSIONS):
            await self.app(scope, receive, send)
            return

        await self._gzip_app(scope, receive, send)


class _FrontendStaticFiles(StaticFiles):
    """Serve Vite hashed /assets/* with immutable 1-year caching and HTML shell with no-cache."""

    def __init__(self, *, directory: str, html: bool = True) -> None:
        super().__init__(directory=directory, html=html)
        self._assets_dir = (Path(directory).resolve() / "assets").resolve()

    def file_response(
        self,
        full_path: str | os.PathLike[str],
        stat_result: os.stat_result,
        scope: Scope,
        status_code: int = 200,
    ) -> Response:
        response = super().file_response(
            full_path,
            stat_result,
            scope,
            status_code=status_code,
        )
        if response.status_code in (200, 206, 304):
            resolved = Path(full_path).resolve()
            content_type = response.headers.get("content-type", "").lower()
            if resolved.is_relative_to(self._assets_dir):
                response.headers["Cache-Control"] = _FRONTEND_IMMUTABLE_CACHE_CONTROL
            elif resolved.name == "index.html" or content_type.startswith("text/html"):
                response.headers["Cache-Control"] = _FRONTEND_HTML_CACHE_CONTROL
        return response


def _append_vary_headers(headers: MutableHeaders, tokens: tuple[str, ...]) -> None:
    existing_raw = headers.getlist("vary")
    existing_items: list[str] = []
    seen_lower: set[str] = set()
    for raw in existing_raw:
        for part in raw.split(","):
            cleaned = part.strip()
            if cleaned and cleaned.lower() not in seen_lower:
                existing_items.append(cleaned)
                seen_lower.add(cleaned.lower())
    for token in tokens:
        if token.lower() not in seen_lower:
            existing_items.append(token)
            seen_lower.add(token.lower())
    if existing_items:
        headers["Vary"] = ", ".join(existing_items)


def _is_sensitive_no_store_route(path: str, method: str) -> bool:
    if path == "/api/auth" or path.startswith("/api/auth/"):
        return True
    if path == "/api/ingest/public-endpoints":
        return True
    if path == "/api/devices" and method in ("GET", "POST"):
        return True
    if path.startswith("/api/devices/") and method == "PATCH":
        return True
    return path.startswith("/api/devices/") and path.endswith(
        ("/connection", "/rotate-token", "/pull-now")
    )


def _apply_no_store_headers(headers: MutableHeaders) -> None:
    headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
    headers["Pragma"] = "no-cache"
    headers["Expires"] = "0"
    _append_vary_headers(headers, ("Authorization", "Cookie"))


class _AuthNoStoreMiddleware:
    """Enforce no-store caching on auth/credential routes and no-cache on SPA HTML shell."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path") or "")
        method = str(scope.get("method") or "GET").upper()
        is_no_store_route = _is_sensitive_no_store_route(path, method)
        is_html_shell = path in ("/", "/index.html")
        if not is_no_store_route and not is_html_shell:
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message.get("type") == "http.response.start":
                headers = MutableHeaders(scope=message)
                if is_no_store_route:
                    _apply_no_store_headers(headers)
                elif is_html_shell:
                    content_type = headers.get("content-type", "").lower()
                    if content_type.startswith("text/html") and "cache-control" not in headers:
                        headers["Cache-Control"] = "no-cache"
            await send(message)

        await self.app(scope, receive, send_wrapper)


def _sanitize_validation_errors(errors: list[Any]) -> list[dict[str, Any]]:
    sanitized: list[dict[str, Any]] = []
    for err in errors:
        if not isinstance(err, dict):
            sanitized.append({"msg": str(err)})
            continue
        item: dict[str, Any] = {
            "loc": [str(part) for part in err.get("loc", ())],
            "msg": str(err.get("msg", "Validation error")),
            "type": str(err.get("type", "value_error")),
        }
        ctx = err.get("ctx")
        if isinstance(ctx, dict):
            item["ctx"] = {str(k): str(v) for k, v in ctx.items()}
        sanitized.append(item)
    return sanitized


def _error_response(
    *,
    status_code: int,
    error_code: str,
    message: str,
    detail: dict[str, Any] | None = None,
    trace_id: str | None = None,
) -> JSONResponse:
    envelope = ApiErrorResponse(
        error_code=error_code,
        message=message[:1000],
        detail=detail,
        trace_id=trace_id or f"trace-{uuid4().hex[:12]}",
    )
    return JSONResponse(status_code=status_code, content=envelope.model_dump(mode="json"))


def _resolve_frontend_dist_dir() -> Path | None:
    repo_root = Path(__file__).resolve().parents[3]
    dist_dir = repo_root / "frontend" / "dist"
    if dist_dir.is_dir() and (dist_dir / "index.html").is_file():
        return dist_dir
    return None


def create_app(
    db_url: str | None = None,
    *,
    orchestrator: Any | None = None,
    mcp_manager: Any | None = None,
    settings: Settings | None = None,
    seed_demo_data: bool = True,
    mount_frontend: bool = True,
) -> FastAPI:
    """Create and configure the ind-ops-mas FastAPI application."""
    runtime = build_runtime(
        db_url=db_url,
        orchestrator=orchestrator,
        mcp_manager=mcp_manager,
        settings=settings,
        seed_demo_data=seed_demo_data,
    )

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        embedded_broker: ThreadedMqttBroker | None = None
        mqtt_subscriber: MqttBrokerIngestSubscriber | None = None
        stream: LiveTelemetryStream | None = None

        mqtt_host = runtime.settings.mqtt_host
        mqtt_port = runtime.settings.mqtt_port
        broker_mode = "disabled"

        if runtime.settings.embedded_mqtt_broker:
            if probe_tcp_port(mqtt_host, mqtt_port):
                broker_mode = "external"
                logger.info(
                    "Detected existing external MQTT broker at %s:%d; reusing it.",
                    mqtt_host,
                    mqtt_port,
                )
            else:
                try:
                    embedded_broker = ThreadedMqttBroker(
                        host=mqtt_host,
                        port=mqtt_port,
                        username=runtime.settings.mqtt_username,
                        password=runtime.settings.mqtt_password,
                    )
                    embedded_broker.start()
                    mqtt_port = embedded_broker.bound_port
                    broker_mode = "embedded"
                    runtime.embedded_broker = embedded_broker
                except OSError as exc:
                    logger.warning(
                        "Failed to start embedded MQTT broker on %s:%d (%s); "
                        "checking if external broker is listening.",
                        mqtt_host,
                        mqtt_port,
                        exc,
                    )
                    embedded_broker = None
                    if probe_tcp_port(mqtt_host, mqtt_port):
                        broker_mode = "external"
        elif runtime.settings.mqtt_enabled and probe_tcp_port(mqtt_host, mqtt_port):
            broker_mode = "external"

        runtime.ingest_stats.set_broker_info(
            broker_mode=broker_mode,
            mqtt_host=mqtt_host,
            mqtt_port=mqtt_port,
        )

        if broker_mode in ("embedded", "external"):
            mqtt_subscriber = MqttBrokerIngestSubscriber(
                runtime.session_factory,
                host=mqtt_host,
                port=mqtt_port,
                topic_prefix=runtime.settings.mqtt_topic_prefix,
                client_id=f"{runtime.settings.mqtt_client_id}-ingestor",
                username=runtime.settings.mqtt_username,
                password=runtime.settings.mqtt_password,
                max_records_per_device=runtime.settings.live_telemetry_max_records_per_device,
                ingest_stats=runtime.ingest_stats,
                on_status_change=lambda connected: setattr(runtime, "mqtt_connected", connected),
            )
            if mqtt_subscriber.start():
                runtime.mqtt_subscriber = mqtt_subscriber
            else:
                mqtt_subscriber = None

        if runtime.settings.live_telemetry:
            api_host = runtime.settings.api_host
            if api_host in ("0.0.0.0", "::", ""):
                api_host = "127.0.0.1"
            http_base_url = f"http://{api_host}:{runtime.settings.api_port}"
            stream = LiveTelemetryStream(
                runtime.session_factory,
                interval_seconds=runtime.settings.live_telemetry_interval_seconds,
                max_records_per_device=runtime.settings.live_telemetry_max_records_per_device,
                topic_prefix=runtime.settings.mqtt_topic_prefix,
                mqtt_host=mqtt_host,
                mqtt_port=mqtt_port,
                mqtt_client_id=f"{runtime.settings.mqtt_client_id}-live",
                mqtt_username=runtime.settings.mqtt_username,
                mqtt_password=runtime.settings.mqtt_password,
                on_mqtt_status_change=(
                    None
                    if mqtt_subscriber is not None
                    else lambda connected: setattr(runtime, "mqtt_connected", connected)
                ),
                http_base_url=http_base_url,
                asgi_app=app_instance,
                ingest_stats=runtime.ingest_stats,
                manage_mqtt_subscriber=(mqtt_subscriber is None),
            )
            runtime.live_stream = stream
            stream.start()

        runtime.external_mqtt_manager.start()
        runtime.http_pull_poller.start()

        async def _offline_watchdog_loop() -> None:
            while True:
                await asyncio.sleep(DEFAULT_OFFLINE_SWEEP_INTERVAL_SECONDS)
                try:
                    await anyio.to_thread.run_sync(
                        lambda: sweep_stale_devices_to_db(
                            runtime.session_factory,
                            timeout_seconds=runtime.settings.device_offline_timeout_sec,
                            include_simulated=False,
                        )
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Unhandled error in device offline heartbeat watchdog sweep.")

        watchdog_task = asyncio.create_task(
            _offline_watchdog_loop(),
            name="ind-ops-device-offline-watchdog",
        )
        runtime.offline_watchdog_task = watchdog_task
        try:
            yield
        finally:
            watchdog_task.cancel()
            with suppress(asyncio.CancelledError):
                await watchdog_task
            runtime.offline_watchdog_task = None
            runtime.http_pull_poller.stop(timeout=3.0)
            runtime.external_mqtt_manager.stop(timeout=3.0)
            if stream is not None:
                stream.stop()
                runtime.live_stream = None
            if mqtt_subscriber is not None:
                mqtt_subscriber.stop()
                runtime.mqtt_subscriber = None
            if embedded_broker is not None:
                embedded_broker.stop()
                runtime.embedded_broker = None
            runtime.engine.dispose()

    application = FastAPI(
        title="用于工业设备运维的多智能体协同系统 (ind-ops-mas)",
        version=__version__,
        description="Industrial equipment O&M multi-agent collaboration REST API.",
        lifespan=lifespan,
    )
    application.state.runtime = runtime

    application.add_middleware(
        _StreamingSafeGZipMiddleware,
        minimum_size=500,
        compresslevel=6,
    )
    application.add_middleware(_AuthNoStoreMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=_LOCAL_CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.exception_handler(ApiServiceError)
    async def handle_api_service_error(
        _request: Request, exc: ApiServiceError
    ) -> JSONResponse:
        return _error_response(
            status_code=exc.status_code,
            error_code=exc.error_code,
            message=exc.message,
            detail=exc.detail,
            trace_id=exc.trace_id,
        )

    @application.exception_handler(RequestValidationError)
    async def handle_request_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        cleaned = _sanitize_validation_errors(list(exc.errors()))
        is_guardrail = any("max_steps" in err.get("loc", []) for err in cleaned)
        first_msg = cleaned[0]["msg"] if cleaned else "Request validation failed."
        return _error_response(
            status_code=422,
            error_code="GUARDRAIL_VIOLATION" if is_guardrail else "VALIDATION_ERROR",
            message=f"Request validation failed: {first_msg}",
            detail={"errors": cleaned},
        )

    @application.exception_handler(MaxStepsExceededError)
    async def handle_max_steps_error(
        _request: Request, exc: MaxStepsExceededError
    ) -> JSONResponse:
        return _error_response(
            status_code=422,
            error_code="GUARDRAIL_VIOLATION",
            message=str(exc) or "Multi-agent execution exceeded MAX_AGENT_STEPS guardrail.",
        )

    @application.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code_map = {
            400: "BAD_REQUEST",
            401: "UNAUTHORIZED",
            403: "FORBIDDEN",
            404: "RESOURCE_NOT_FOUND",
            405: "METHOD_NOT_ALLOWED",
            409: "CONFLICT",
            422: "VALIDATION_ERROR",
            503: "SERVICE_UNAVAILABLE",
        }
        error_code = code_map.get(exc.status_code, f"HTTP_{exc.status_code}")
        detail_obj = exc.detail if isinstance(exc.detail, dict) else None
        msg = exc.detail if isinstance(exc.detail, str) and exc.detail.strip() else error_code
        return _error_response(
            status_code=exc.status_code,
            error_code=error_code,
            message=msg,
            detail=detail_obj,
        )

    @application.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        exc_name = type(exc).__name__
        if exc_name == "McpServerDisabledError":
            server_name = getattr(exc, "server_name", None)
            server_label = (
                server_name.value if isinstance(server_name, Enum) else str(server_name)
            )
            detail = (
                {"server_name": server_label, "enabled": False}
                if server_name is not None
                else None
            )
            resp = _error_response(
                status_code=503,
                error_code="MCP_SERVER_DISABLED",
                message=str(exc) or "Dependent MCP server is currently disabled.",
                detail=detail,
            )
        elif exc_name == "LlmUnavailableError":
            resp = _error_response(
                status_code=503,
                error_code="LLM_UNAVAILABLE",
                message=str(exc) or "LLM provider is unavailable and offline fallback is disabled.",
            )
        else:
            resp = _error_response(
                status_code=500,
                error_code="INTERNAL_SERVER_ERROR",
                message="An unexpected internal server error occurred.",
            )
        if _is_sensitive_no_store_route(request.url.path, request.method.upper()):
            _apply_no_store_headers(MutableHeaders(raw=resp.raw_headers))
        return resp

    application.include_router(router)
    application.include_router(extended_router)
    application.include_router(knowledge_router)
    application.include_router(extensions_router)
    application.include_router(workorder_router)
    application.include_router(metrics_router)
    application.include_router(audit_router)

    if mount_frontend:
        dist_dir = _resolve_frontend_dist_dir()
        if dist_dir is not None:
            application.mount(
                "/",
                _FrontendStaticFiles(directory=str(dist_dir), html=True),
                name="web-ui",
            )

    return application


_default_app: FastAPI | None = None


def get_default_app() -> FastAPI:
    """Lazily build the default ASGI app for ``uvicorn ind_ops_mas.api.app:app``."""
    global _default_app
    if _default_app is None:
        _default_app = create_app()
    return _default_app


def __getattr__(name: str) -> Any:
    if name == "app":
        return get_default_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["create_app", "get_default_app"]
