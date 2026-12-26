"""Active HTTP Pull telemetry poller with strict SSRF, no-redirect, and 64 KiB stream guards.

Periodically polls devices configured with ``protocol='http_pull'`` on each device's
``http_pull_interval_sec`` cadence, supports on-demand manual pull via ``pull_device_once``,
validates DNS resolutions in real time before every TCP connection (preventing DNS Rebinding),
enforces ``follow_redirects=False`` and a 65,536-byte streaming body ceiling, and feeds parsed
telemetry into the unified SQLite ingestion and anomaly-alerting pipeline.
"""

from __future__ import annotations

import http.client
import json
import logging
import socket
import ssl
import threading
import time
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ind_ops_mas.config import Settings
from ind_ops_mas.contracts.api import HttpTelemetryIngestRequest
from ind_ops_mas.contracts.common import DeviceStatus, utc_now
from ind_ops_mas.db.models import Device
from ind_ops_mas.db.session import begin_sqlite_immediate_if_needed
from ind_ops_mas.mqtt.ingestor import MqttTelemetryIngestor
from ind_ops_mas.mqtt.live_stream import (
    DEFAULT_MAX_RECORDS_PER_DEVICE,
    IngestStats,
    prune_telemetry_history,
)
from ind_ops_mas.security import (
    SsrfValidationError,
    decrypt_headers_dict,
    is_sensitive_header_name,
    redact_secret,
    resolve_and_validate_http_url_ips,
    resolve_master_key,
    validate_custom_http_headers,
)
from ind_ops_mas.thing_model import BUILTIN_METRIC_KEYS

logger = logging.getLogger(__name__)

HTTP_PULL_MAX_RESPONSE_BYTES: Final[int] = 65_536
HTTP_PULL_CONNECT_TIMEOUT_SECONDS: Final[float] = 3.0
HTTP_PULL_READ_TIMEOUT_SECONDS: Final[float] = 5.0
HTTP_PULL_MIN_INTERVAL_SECONDS: Final[int] = 2
HTTP_PULL_MAX_INTERVAL_SECONDS: Final[int] = 3600
HTTP_PULL_DEFAULT_INTERVAL_SECONDS: Final[int] = 5
_STREAM_CHUNK_BYTES: Final[int] = 4096
_SCHEDULER_TICK_SECONDS: Final[float] = 0.5


@dataclass(frozen=True)
class HttpPullDeviceStatus:
    """Thread-safe sanitized last-pull status snapshot for an HTTP Pull device."""

    device_id: str
    last_pull_at: datetime | None = None
    last_status_code: int | None = None
    last_latency_ms: float | None = None
    last_ok: bool | None = None
    last_error: str | None = None
    pull_count: int = 0


@dataclass(frozen=True)
class HttpPullOutcome:
    """Result returned by a single HTTP Pull execution (scheduled or manual ``pull-now``)."""

    ok: bool
    device_id: str
    status_code: int | None
    latency_ms: float
    pulled_at: datetime
    telemetry_record_id: int | None = None
    health_score: float | None = None
    is_anomaly: bool | None = None
    alerts_created: list[str] = field(default_factory=list)
    alerts_updated: list[str] = field(default_factory=list)
    device_status: DeviceStatus = DeviceStatus.RUNNING
    error: str | None = None
    truncated: bool = False


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection pinned to an already-SSRF-validated IP with split connect/read timeouts."""

    def __init__(
        self,
        *,
        connect_ip: str,
        port: int,
        connect_timeout: float,
        read_timeout: float,
    ) -> None:
        super().__init__(host=connect_ip, port=port, timeout=connect_timeout)
        self._connect_ip = connect_ip
        self._connect_timeout = connect_timeout
        self._read_timeout = read_timeout

    def connect(self) -> None:
        sock = socket.create_connection(
            (self._connect_ip, self.port),
            timeout=self._connect_timeout,
        )
        sock.settimeout(self._read_timeout)
        self.sock = sock


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection pinned to an SSRF-validated IP while verifying TLS SNI against hostname."""

    def __init__(
        self,
        *,
        connect_ip: str,
        server_hostname: str,
        port: int,
        connect_timeout: float,
        read_timeout: float,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        ctx = ssl_context or ssl.create_default_context()
        super().__init__(host=connect_ip, port=port, timeout=connect_timeout, context=ctx)
        self._connect_ip = connect_ip
        self._server_hostname = server_hostname
        self._connect_timeout = connect_timeout
        self._read_timeout = read_timeout

    def connect(self) -> None:
        raw_sock = socket.create_connection(
            (self._connect_ip, self.port),
            timeout=self._connect_timeout,
        )
        try:
            raw_sock.settimeout(self._connect_timeout)
            tls_sock = self._context.wrap_socket(
                raw_sock,
                server_hostname=self._server_hostname,
            )
            tls_sock.settimeout(self._read_timeout)
            self.sock = tls_sock
        except Exception:
            try:
                raw_sock.close()
            except OSError:
                pass
            raise


def _format_host_header(hostname: str, port: int, scheme: str) -> str:
    default_port = 443 if scheme == "https" else 80
    formatted_host = f"[{hostname}]" if ":" in hostname and not hostname.startswith("[") else hostname
    if port == default_port:
        return formatted_host
    return f"{formatted_host}:{port}"


def safe_http_pull_get(
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    allow_private_and_loopback: bool = False,
    connect_timeout: float = HTTP_PULL_CONNECT_TIMEOUT_SECONDS,
    read_timeout: float = HTTP_PULL_READ_TIMEOUT_SECONDS,
    max_bytes: int = HTTP_PULL_MAX_RESPONSE_BYTES,
    follow_redirects: bool = False,
) -> tuple[int, dict[str, str], bytes, bool]:
    """Execute a strict SSRF-checked, no-redirect, bounded-stream HTTP GET request.

    Returns ``(status_code, lowercased_headers, body_bytes, truncated)``.
    """
    if follow_redirects:
        raise ValueError("HTTP Pull strictly forbids follow_redirects=True.")

    parsed, port, resolved_ips = resolve_and_validate_http_url_ips(
        url,
        allow_private_and_loopback=allow_private_and_loopback,
        require_dns_resolution=True,
    )
    scheme = parsed.scheme.lower()
    hostname = parsed.hostname or ""
    connect_ip = resolved_ips[0]

    validated_headers = validate_custom_http_headers(headers) if headers else {}
    req_headers: dict[str, str] = {
        "Host": _format_host_header(hostname, port, scheme),
        "Accept": "application/json",
        "User-Agent": "ind-ops-mas-http-pull/1.0",
        "Connection": "close",
    }
    for k, v in validated_headers.items():
        req_headers[k] = v

    request_target = parsed.path or "/"
    if parsed.query:
        request_target = f"{request_target}?{parsed.query}"

    conn: http.client.HTTPConnection
    if scheme == "https":
        conn = _PinnedHTTPSConnection(
            connect_ip=connect_ip,
            server_hostname=hostname,
            port=port,
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
        )
    else:
        conn = _PinnedHTTPConnection(
            connect_ip=connect_ip,
            port=port,
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
        )

    try:
        conn.putrequest("GET", request_target, skip_host=True, skip_accept_encoding=False)
        for header_name, header_value in req_headers.items():
            conn.putheader(header_name, header_value)
        conn.endheaders()

        resp = conn.getresponse()
        status_code = int(resp.status)
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}

        # Strictly block all redirects (3xx) to prevent SSRF bypass & credential leakage
        if 300 <= status_code < 400:
            raise SsrfValidationError(
                f"目标接口返回 HTTP {status_code} 重定向，已按 SSRF 防护策略禁止自动跟随重定向。"
            )

        # Bounded streaming read with total wall-clock deadline (anti slow-drip DoS)
        chunks: list[bytes] = []
        total = 0
        truncated = False
        total_read_budget = max(0.2, float(read_timeout))
        read_deadline = time.monotonic() + total_read_budget
        while True:
            remaining = (max_bytes + 1) - total
            if remaining <= 0:
                truncated = True
                break
            time_left = read_deadline - time.monotonic()
            if time_left <= 0:
                raise TimeoutError(
                    f"目标接口响应流式读取超过总耗时上限（{total_read_budget:.1f}s），已中止连接。"
                )
            if conn.sock is not None:
                conn.sock.settimeout(min(total_read_budget, time_left))
            chunk = resp.read1(min(_STREAM_CHUNK_BYTES, remaining))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                keep = max_bytes - (total - len(chunk))
                if keep > 0:
                    chunks.append(chunk[:keep])
                truncated = True
                break
            chunks.append(chunk)

        body = b"".join(chunks)
        return status_code, resp_headers, body, truncated
    finally:
        try:
            conn.close()
        except Exception:
            logger.debug("Ignoring HTTP Pull connection close error", exc_info=True)


def parse_http_pull_payload(raw_body: bytes) -> HttpTelemetryIngestRequest:
    """Parse flat JSON or ``{data: {...}}`` wrapped telemetry payload strictly."""
    try:
        decoded_text = raw_body.decode("utf-8")
        parsed = json.loads(decoded_text)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"响应体不是合法的 UTF-8 JSON：{exc}") from exc

    if not isinstance(parsed, dict):
        raise TypeError("遥测响应 JSON 顶层必须为对象（JSON object）。")

    candidate: dict[str, Any] = dict(parsed)
    has_top_core = any(
        k in candidate and candidate[k] is not None for k in BUILTIN_METRIC_KEYS
    )
    if not has_top_core and isinstance(candidate.get("data"), dict):
        inner = dict(candidate["data"])
        if "timestamp" not in inner and "ts" not in inner:
            if "timestamp" in candidate:
                inner["timestamp"] = candidate["timestamp"]
            elif "ts" in candidate:
                inner["timestamp"] = candidate["ts"]
        candidate = inner

    if "ts" in candidate and "timestamp" not in candidate:
        candidate["timestamp"] = candidate.pop("ts")
    else:
        candidate.pop("ts", None)

    try:
        return HttpTelemetryIngestRequest.model_validate(candidate)
    except ValidationError as exc:
        first_err = exc.errors()[0]["msg"] if exc.errors() else str(exc)
        raise ValueError(f"遥测字段校验失败：{first_err}") from exc


class HttpPullPoller:
    """Background active polling scheduler and manual pull executor for ``http_pull`` devices."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        settings: Settings,
        ingest_stats: IngestStats | None = None,
        max_records_per_device: int = DEFAULT_MAX_RECORDS_PER_DEVICE,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._ingest_stats = ingest_stats
        self._max_records_per_device = max(1, int(max_records_per_device))
        self._ingestor = MqttTelemetryIngestor(
            session_factory,
            topic_prefix=settings.mqtt_topic_prefix,
        )

        self._lock = threading.RLock()
        self._statuses: dict[str, HttpPullDeviceStatus] = {}
        self._next_due: dict[str, float] = {}
        self._in_flight: set[str] = set()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._executor: ThreadPoolExecutor | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _master_key(self) -> bytes:
        return resolve_master_key(
            secret_key=self._settings.secret_key,
            key_file=self._settings.local_key_path,
        )

    def _decrypt_device_headers(self, headers_json: str | None) -> dict[str, str]:
        if not headers_json:
            return {}
        try:
            raw_obj = json.loads(headers_json)
        except (ValueError, TypeError):
            return {}
        if not isinstance(raw_obj, dict):
            return {}
        return decrypt_headers_dict(raw_obj, master_key=self._master_key())

    def start(self) -> None:
        """Start the background HTTP Pull scheduler thread."""
        with self._lock:
            if self.is_running:
                return
            self._stop_event.clear()
            self._wake_event.clear()
            self._executor = ThreadPoolExecutor(
                max_workers=8,
                thread_name_prefix="http-pull-worker",
            )
            self._thread = threading.Thread(
                target=self._scheduler_loop,
                name="ind-ops-http-pull-poller",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        """Stop the scheduler thread and worker pool cleanly without leaking threads."""
        self._stop_event.set()
        self._wake_event.set()
        with self._lock:
            thread = self._thread
            self._thread = None
            executor = self._executor
            self._executor = None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=max(0.5, float(timeout)))
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)

    def sync_device(self, device_id: str) -> None:
        """Reset next schedule deadline for a created/updated HTTP Pull device."""
        with self._lock:
            self._next_due[device_id] = 0.0
        self._wake_event.set()

    def remove_device(self, device_id: str) -> None:
        """Remove cached schedule and pull status for a deleted or protocol-changed device."""
        with self._lock:
            self._next_due.pop(device_id, None)
            self._statuses.pop(device_id, None)

    def get_device_status(self, device_id: str) -> HttpPullDeviceStatus | None:
        with self._lock:
            return self._statuses.get(device_id)

    def get_all_statuses(self) -> dict[str, HttpPullDeviceStatus]:
        with self._lock:
            return dict(self._statuses)

    def _record_status(
        self,
        device_id: str,
        *,
        pulled_at: datetime,
        status_code: int | None,
        latency_ms: float,
        ok: bool,
        error: str | None,
    ) -> None:
        with self._lock:
            prev = self._statuses.get(device_id)
            count = (prev.pull_count if prev is not None else 0) + 1
            self._statuses[device_id] = HttpPullDeviceStatus(
                device_id=device_id,
                last_pull_at=pulled_at,
                last_status_code=status_code,
                last_latency_ms=latency_ms,
                last_ok=ok,
                last_error=error,
                pull_count=count,
            )

    def pull_device_once(self, device_id: str) -> HttpPullOutcome:
        """Execute a single SSRF-checked HTTP Pull for ``device_id`` and ingest into SQLite."""
        t0 = time.perf_counter()
        pulled_at = utc_now()

        with self._session_factory() as session:
            device = session.scalar(select(Device).where(Device.device_id == device_id))
            if device is None:
                raise LookupError(f"Device '{device_id}' not found.")
            if (device.protocol or "").strip().lower() != "http_pull":
                raise ValueError(
                    f"Device '{device_id}' protocol is '{device.protocol}', not 'http_pull'."
                )
            pull_url = (device.http_pull_url or "").strip()
            headers_json = device.http_pull_headers_json
            current_status = DeviceStatus(device.status)

        if not pull_url:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            err_msg = "设备未配置 HTTP Pull 目标 URL。"
            self._record_status(
                device_id,
                pulled_at=pulled_at,
                status_code=None,
                latency_ms=latency_ms,
                ok=False,
                error=err_msg,
            )
            return HttpPullOutcome(
                ok=False,
                device_id=device_id,
                status_code=None,
                latency_ms=latency_ms,
                pulled_at=pulled_at,
                device_status=current_status,
                error=err_msg,
            )

        sensitive_secrets: list[str] = []
        headers: dict[str, str] = {}
        try:
            headers = self._decrypt_device_headers(headers_json)
            for k, v in headers.items():
                if is_sensitive_header_name(k) and v:
                    sensitive_secrets.append(v)
        except LookupError:
            self.remove_device(device_id)
            raise
        except Exception as exc:  # noqa: BLE001
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            safe_err = f"拉取请求头解密失败：{redact_secret(str(exc))}"
            self._record_status(
                device_id,
                pulled_at=pulled_at,
                status_code=None,
                latency_ms=latency_ms,
                ok=False,
                error=safe_err[:300],
            )
            return HttpPullOutcome(
                ok=False,
                device_id=device_id,
                status_code=None,
                latency_ms=latency_ms,
                pulled_at=pulled_at,
                device_status=current_status,
                error=safe_err[:300],
            )

        status_code: int | None = None
        truncated = False
        try:
            status_code, _resp_headers, body, truncated = safe_http_pull_get(
                pull_url,
                headers=headers,
                allow_private_and_loopback=self._settings.allow_private_pull_targets,
                connect_timeout=HTTP_PULL_CONNECT_TIMEOUT_SECONDS,
                read_timeout=HTTP_PULL_READ_TIMEOUT_SECONDS,
                max_bytes=HTTP_PULL_MAX_RESPONSE_BYTES,
                follow_redirects=False,
            )
            if truncated:
                raise ValueError(
                    f"目标接口响应体超过 {HTTP_PULL_MAX_RESPONSE_BYTES} 字节（64 KiB）安全上限，"
                    "已流式截断并中止解析。"
                )
            if not (200 <= status_code < 300):
                raise RuntimeError(f"目标接口返回非 2xx HTTP 状态码：{status_code}。")

            parsed_payload = parse_http_pull_payload(body)
            ts = parsed_payload.timestamp or utc_now()

            with self._session_factory() as session:
                begin_sqlite_immediate_if_needed(session)
                dev_row = session.scalar(select(Device).where(Device.device_id == device_id))
                if dev_row is None:
                    raise LookupError(f"Device '{device_id}' no longer exists.")

                # Recover offline device back to running on valid pull (never override maintenance)
                if dev_row.status == DeviceStatus.OFFLINE.value:
                    dev_row.status = DeviceStatus.RUNNING.value
                    dev_row.updated_at = ts

                res = self._ingestor.ingest_http_telemetry(
                    session,
                    dev_row,
                    temperature=parsed_payload.temperature,
                    vibration=parsed_payload.vibration,
                    current=parsed_payload.current,
                    rpm=parsed_payload.rpm,
                    ts=ts,
                    extra=parsed_payload.resolved_extra_metrics(),
                    evaluated_core_metrics=parsed_payload.provided_core_metrics(),
                )
                prune_telemetry_history(
                    session,
                    [device_id],
                    max_records_per_device=self._max_records_per_device,
                )
                final_status = DeviceStatus(dev_row.status)
                session.commit()

            if self._ingest_stats is not None:
                self._ingest_stats.record_http_ingest(1)

            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            self._record_status(
                device_id,
                pulled_at=pulled_at,
                status_code=status_code,
                latency_ms=latency_ms,
                ok=True,
                error=None,
            )
            return HttpPullOutcome(
                ok=True,
                device_id=device_id,
                status_code=status_code,
                latency_ms=latency_ms,
                pulled_at=pulled_at,
                telemetry_record_id=int(res.telemetry_record_id or 0),
                health_score=float(res.health_score if res.health_score is not None else 100.0),
                is_anomaly=res.is_anomaly,
                alerts_created=list(res.alerts_created),
                alerts_updated=list(res.alerts_updated),
                device_status=final_status,
                error=None,
                truncated=False,
            )
        except LookupError:
            self.remove_device(device_id)
            raise
        except Exception as exc:  # noqa: BLE001
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            safe_err = redact_secret(
                str(exc) or type(exc).__name__,
                *sensitive_secrets,
            )[:300]
            logger.warning(
                "HTTP Pull failed for device %s (status=%s, truncated=%s): %s",
                device_id,
                status_code,
                truncated,
                safe_err,
            )
            self._record_status(
                device_id,
                pulled_at=pulled_at,
                status_code=status_code,
                latency_ms=latency_ms,
                ok=False,
                error=safe_err,
            )
            return HttpPullOutcome(
                ok=False,
                device_id=device_id,
                status_code=status_code,
                latency_ms=latency_ms,
                pulled_at=pulled_at,
                device_status=current_status,
                error=safe_err,
                truncated=truncated,
            )

    def _scheduler_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._schedule_due_devices()
            except Exception:
                logger.exception("Unhandled error in HttpPullPoller scheduler tick.")
            self._wake_event.wait(timeout=_SCHEDULER_TICK_SECONDS)
            self._wake_event.clear()

    def _schedule_due_devices(self) -> None:
        now_mono = time.monotonic()
        with self._session_factory() as session:
            pull_rows = list(
                session.execute(
                    select(
                        Device.device_id,
                        Device.http_pull_url,
                        Device.http_pull_interval_sec,
                    ).where(Device.protocol == "http_pull")
                ).all()
            )

        active_ids = {str(row[0]) for row in pull_rows}
        due_devices: list[str] = []

        with self._lock:
            for stale_id in list(self._next_due.keys()):
                if stale_id not in active_ids:
                    self._next_due.pop(stale_id, None)
                    self._statuses.pop(stale_id, None)

            executor = self._executor
            if executor is None or self._stop_event.is_set():
                return

            for dev_id_raw, raw_url, raw_interval in pull_rows:
                dev_id = str(dev_id_raw)
                if not raw_url or not str(raw_url).strip():
                    continue
                if dev_id in self._in_flight:
                    continue
                interval = max(
                    HTTP_PULL_MIN_INTERVAL_SECONDS,
                    min(HTTP_PULL_MAX_INTERVAL_SECONDS, int(raw_interval or HTTP_PULL_DEFAULT_INTERVAL_SECONDS)),
                )
                due_at = self._next_due.get(dev_id, 0.0)
                if now_mono >= due_at:
                    self._next_due[dev_id] = now_mono + interval
                    self._in_flight.add(dev_id)
                    due_devices.append(dev_id)

            for dev_id in due_devices:
                try:
                    executor.submit(self._run_scheduled_pull, dev_id)
                except RuntimeError:
                    self._in_flight.discard(dev_id)

    def _run_scheduled_pull(self, device_id: str) -> None:
        try:
            if not self._stop_event.is_set():
                self.pull_device_once(device_id)
        except LookupError:
            self.remove_device(device_id)
        except Exception:
            logger.exception("Unhandled error while polling HTTP Pull device %s.", device_id)
        finally:
            with self._lock:
                self._in_flight.discard(device_id)


__all__ = [
    "HTTP_PULL_CONNECT_TIMEOUT_SECONDS",
    "HTTP_PULL_DEFAULT_INTERVAL_SECONDS",
    "HTTP_PULL_MAX_INTERVAL_SECONDS",
    "HTTP_PULL_MAX_RESPONSE_BYTES",
    "HTTP_PULL_MIN_INTERVAL_SECONDS",
    "HTTP_PULL_READ_TIMEOUT_SECONDS",
    "HttpPullDeviceStatus",
    "HttpPullOutcome",
    "HttpPullPoller",
    "parse_http_pull_payload",
    "safe_http_pull_get",
]
