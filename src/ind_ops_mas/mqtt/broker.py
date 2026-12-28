"""Pure-Python asyncio MQTT 3.1.1 embedded broker and lightweight stdlib TCP client.

Zero third-party dependencies: interoperates over standard TCP with ``paho-mqtt``,
``mosquitto_pub``/``mosquitto_sub``, MQTTX, ESP32/edge gateways, and the built-in
``SimpleMqttClient``.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import socket
import ssl
import struct
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final
from uuid import uuid4

logger = logging.getLogger(__name__)

DEFAULT_MAX_PACKET_BYTES: Final[int] = 256 * 1024  # 256 KiB OOM guardrail
DEFAULT_MAX_CONNECTIONS: Final[int] = 128
DEFAULT_CONNECT_TIMEOUT_SECONDS: Final[float] = 10.0
DEFAULT_MIN_READ_TIMEOUT_SECONDS: Final[float] = 15.0
DEFAULT_IDLE_TIMEOUT_SECONDS: Final[float] = 90.0
DEFAULT_DRAIN_TIMEOUT_SECONDS: Final[float] = 2.0

# MQTT 3.1.1 Control Packet Types
_PKT_CONNECT: Final[int] = 1
_PKT_CONNACK: Final[int] = 2
_PKT_PUBLISH: Final[int] = 3
_PKT_PUBACK: Final[int] = 4
_PKT_PUBREC: Final[int] = 5
_PKT_PUBREL: Final[int] = 6
_PKT_PUBCOMP: Final[int] = 7
_PKT_SUBSCRIBE: Final[int] = 8
_PKT_SUBACK: Final[int] = 9
_PKT_UNSUBSCRIBE: Final[int] = 10
_PKT_UNSUBACK: Final[int] = 11
_PKT_PINGREQ: Final[int] = 12
_PKT_PINGRESP: Final[int] = 13
_PKT_DISCONNECT: Final[int] = 14


class MqttProtocolError(Exception):
    """Raised when an invalid or oversized MQTT 3.1.1 packet is encountered."""


def encode_remaining_length(length: int) -> bytes:
    """Encode an MQTT variable-length Remaining Length integer (0..268,435,455)."""
    if length < 0 or length > 268_435_455:
        raise MqttProtocolError(f"Invalid MQTT remaining length: {length}")
    out = bytearray()
    while True:
        encoded_byte = length % 128
        length //= 128
        if length > 0:
            encoded_byte |= 0x80
        out.append(encoded_byte)
        if length == 0:
            break
    return bytes(out)


def encode_utf8_string(value: str) -> bytes:
    """Encode a length-prefixed MQTT UTF-8 string."""
    raw = value.encode("utf-8")
    if len(raw) > 65535:
        raise MqttProtocolError("MQTT UTF-8 string exceeds 65535 bytes.")
    return struct.pack("!H", len(raw)) + raw


def decode_utf8_string(buf: memoryview | bytes, offset: int) -> tuple[str, int]:
    """Decode a length-prefixed MQTT UTF-8 string starting at ``offset``."""
    if offset + 2 > len(buf):
        raise MqttProtocolError("Truncated MQTT string length.")
    str_len = struct.unpack_from("!H", buf, offset)[0]
    offset += 2
    if offset + str_len > len(buf):
        raise MqttProtocolError("Truncated MQTT string payload.")
    raw = bytes(buf[offset : offset + str_len])
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MqttProtocolError("Invalid UTF-8 in MQTT packet.") from exc
    return text, offset + str_len


def build_packet(first_byte: int, payload: bytes = b"") -> bytes:
    """Assemble a complete MQTT 3.1.1 wire packet."""
    return bytes((first_byte,)) + encode_remaining_length(len(payload)) + payload


def build_connect_packet(
    client_id: str,
    *,
    keepalive: int = 30,
    clean_session: bool = True,
    username: str = "",
    password: str = "",
) -> bytes:
    """Build an MQTT 3.1.1 CONNECT packet."""
    flags = 0x02 if clean_session else 0x00
    payload_parts = [encode_utf8_string(client_id)]
    if username:
        flags |= 0x80
        payload_parts.append(encode_utf8_string(username))
        if password:
            flags |= 0x40
            payload_parts.append(encode_utf8_string(password))
    var_header = encode_utf8_string("MQTT") + struct.pack("!BBH", 4, flags, max(0, min(65535, keepalive)))
    return build_packet(0x10, var_header + b"".join(payload_parts))


def build_publish_packet(
    topic: str,
    payload: bytes | str,
    *,
    qos: int = 0,
    packet_id: int | None = None,
    retain: bool = False,
    dup: bool = False,
) -> bytes:
    """Build an MQTT 3.1.1 PUBLISH packet (QoS 0 or QoS 1)."""
    if qos not in (0, 1):
        raise ValueError(f"Unsupported publish QoS {qos}; expected 0 or 1.")
    raw_payload = payload.encode("utf-8") if isinstance(payload, str) else payload
    flags = ((1 if dup else 0) << 3) | (qos << 1) | (1 if retain else 0)
    first_byte = (_PKT_PUBLISH << 4) | flags
    body = bytearray(encode_utf8_string(topic))
    if qos > 0:
        if packet_id is None or not (1 <= packet_id <= 65535):
            raise ValueError("QoS 1 PUBLISH requires packet_id in 1..65535.")
        body.extend(struct.pack("!H", packet_id))
    body.extend(raw_payload)
    return build_packet(first_byte, bytes(body))


def build_subscribe_packet(packet_id: int, filters: list[tuple[str, int]]) -> bytes:
    """Build an MQTT 3.1.1 SUBSCRIBE packet."""
    body = bytearray(struct.pack("!H", packet_id))
    for topic_filter, qos in filters:
        body.extend(encode_utf8_string(topic_filter))
        body.append(qos & 0x03)
    return build_packet(0x82, bytes(body))


def build_unsubscribe_packet(packet_id: int, filters: list[str]) -> bytes:
    """Build an MQTT 3.1.1 UNSUBSCRIBE packet."""
    body = bytearray(struct.pack("!H", packet_id))
    for topic_filter in filters:
        body.extend(encode_utf8_string(topic_filter))
    return build_packet(0xA2, bytes(body))


def mqtt_topic_matches(topic_filter: str, topic_name: str) -> bool:
    """Match an MQTT topic name against an MQTT 3.1.1 subscription filter (``+`` and ``#``)."""
    if not topic_filter or not topic_name:
        return False
    # MQTT 3.1.1 §4.7.2: wildcards at root must not match $-prefixed server topics
    if topic_name.startswith("$") and topic_filter[0] in ("#", "+"):
        return False

    f_parts = topic_filter.split("/")
    t_parts = topic_name.split("/")

    for idx, f_level in enumerate(f_parts):
        if f_level == "#":
            # '#' is only valid as the final level of a filter
            return idx == len(f_parts) - 1
        if idx >= len(t_parts):
            return False
        if f_level != "+" and f_level != t_parts[idx]:
            return False

    if len(f_parts) == len(t_parts):
        return True
    # MQTT 3.1.1 §4.7.1.2: "sport/tennis/#" also matches parent "sport/tennis"
    return len(f_parts) == len(t_parts) + 1 and f_parts[-1] == "#"


async def _read_exact_packet(
    reader: asyncio.StreamReader,
    *,
    max_packet_bytes: int,
) -> tuple[int, bytes] | None:
    """Read one complete MQTT 3.1.1 packet from an ``asyncio.StreamReader``.

    Returns ``(first_byte, remaining_bytes)`` or ``None`` on clean EOF.
    """
    first = await reader.read(1)
    if not first:
        return None
    first_byte = first[0]

    multiplier = 1
    remaining_len = 0
    for _ in range(4):
        b = await reader.readexactly(1)
        encoded = b[0]
        remaining_len += (encoded & 0x7F) * multiplier
        if remaining_len > max_packet_bytes:
            raise MqttProtocolError(
                f"MQTT packet size {remaining_len} exceeds limit {max_packet_bytes}."
            )
        if (encoded & 0x80) == 0:
            break
        multiplier *= 128
    else:
        raise MqttProtocolError("Malformed MQTT Remaining Length (>4 bytes).")

    payload = await reader.readexactly(remaining_len) if remaining_len > 0 else b""
    return first_byte, payload


@dataclass
class _BrokerClient:
    """State for a single TCP client connected to ``EmbeddedMqttBroker``."""

    client_id: str
    writer: asyncio.StreamWriter
    subscriptions: dict[str, int] = field(default_factory=dict)
    next_packet_id: int = 1

    def alloc_packet_id(self) -> int:
        pid = self.next_packet_id
        self.next_packet_id = 1 if pid >= 65535 else pid + 1
        return pid


class EmbeddedMqttBroker:
    """Lightweight pure-Python asyncio MQTT 3.1.1 TCP broker with auth & anti-DoS guards."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 1883,
        *,
        max_packet_bytes: int = DEFAULT_MAX_PACKET_BYTES,
        max_connections: int = DEFAULT_MAX_CONNECTIONS,
        username: str = "",
        password: str = "",
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
        min_read_timeout: float = DEFAULT_MIN_READ_TIMEOUT_SECONDS,
        idle_timeout: float = DEFAULT_IDLE_TIMEOUT_SECONDS,
        drain_timeout: float = DEFAULT_DRAIN_TIMEOUT_SECONDS,
    ) -> None:
        self._host = host
        self._requested_port = int(port)
        self._max_packet_bytes = max(1024, int(max_packet_bytes))
        self._max_connections = max(1, int(max_connections))
        self._username = username
        self._password = password
        self._connect_timeout = max(0.05, float(connect_timeout))
        self._min_read_timeout = max(0.05, float(min_read_timeout))
        self._idle_timeout = max(0.05, float(idle_timeout))
        self._drain_timeout = max(0.05, float(drain_timeout))
        self._server: asyncio.AbstractServer | None = None
        self._clients: dict[asyncio.StreamWriter, _BrokerClient] = {}
        self._active_writers: set[asyncio.StreamWriter] = set()
        self._client_tasks: set[asyncio.Task[None]] = set()
        self._published_count = 0

    @property
    def host(self) -> str:
        return self._host

    @property
    def bound_port(self) -> int:
        if self._server is not None and self._server.sockets:
            return int(self._server.sockets[0].getsockname()[1])
        return self._requested_port

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._server.is_serving()

    @property
    def client_count(self) -> int:
        return len(self._clients)

    @property
    def published_count(self) -> int:
        return self._published_count

    async def start(self) -> None:
        if self._server is not None:
            return
        self._server = await asyncio.start_server(
            self._handle_connection,
            host=self._host,
            port=self._requested_port,
        )
        logger.info(
            "EmbeddedMqttBroker listening on %s:%d (MQTT 3.1.1, auth=%s, max_conn=%d).",
            self._host,
            self.bound_port,
            "enabled" if (self._username or self._password) else "open",
            self._max_connections,
        )

    async def stop(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            server.close()

        for writer in list(self._active_writers | set(self._clients.keys())):
            try:
                writer.close()
            except Exception:
                logger.debug("Ignoring writer close error during broker shutdown", exc_info=True)
        self._clients.clear()
        self._active_writers.clear()

        tasks = list(self._client_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._client_tasks.clear()

        if server is not None:
            try:
                await server.wait_closed()
            except (Exception, asyncio.CancelledError):
                logger.debug("Ignoring server wait_closed error during shutdown", exc_info=True)
        logger.info("EmbeddedMqttBroker stopped cleanly.")

    def _check_credentials(
        self,
        *,
        has_username: bool,
        username: str,
        has_password: bool,
        password: str,
    ) -> bool:
        if not self._username and not self._password:
            return True
        if self._username and not has_username:
            return False
        if self._password and not has_password:
            return False
        user_ok = hmac.compare_digest(username.encode("utf-8"), self._username.encode("utf-8"))
        pass_ok = hmac.compare_digest(password.encode("utf-8"), self._password.encode("utf-8"))
        return user_ok and pass_ok

    async def _handle_connection(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        if len(self._active_writers) >= self._max_connections:
            logger.warning(
                "EmbeddedMqttBroker connection limit (%d) reached; rejecting incoming connection.",
                self._max_connections,
            )
            try:
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
            except (Exception, asyncio.CancelledError):
                logger.debug("Ignoring rejected connection close error", exc_info=True)
            return

        task = asyncio.current_task()
        if task is not None:
            self._client_tasks.add(task)
        self._active_writers.add(writer)

        client: _BrokerClient | None = None
        try:
            # First packet MUST be CONNECT within connect_timeout
            first_pkt = await asyncio.wait_for(
                _read_exact_packet(reader, max_packet_bytes=self._max_packet_bytes),
                timeout=self._connect_timeout,
            )
            if first_pkt is None:
                return
            first_byte, payload = first_pkt
            if (first_byte >> 4) != _PKT_CONNECT:
                return

            client_id, keepalive, has_user, conn_user, has_pass, conn_pass = self._parse_connect(
                payload
            )
            if not self._check_credentials(
                has_username=has_user,
                username=conn_user,
                has_password=has_pass,
                password=conn_pass,
            ):
                logger.warning(
                    "EmbeddedMqttBroker rejected unauthorized CONNECT from client_id=%r.",
                    client_id,
                )
                # CONNACK: Session Present = 0, Return Code = 0x05 (Not Authorized)
                writer.write(b"\x20\x02\x00\x05")
                await asyncio.wait_for(writer.drain(), timeout=self._drain_timeout)
                return

            # MQTT 3.1.1 §3.1.4-2: replace any stale connection carrying the same ClientID
            for old_writer, old_client in list(self._clients.items()):
                if old_writer is not writer and old_client.client_id == client_id:
                    logger.info(
                        "EmbeddedMqttBroker replacing stale connection for duplicate client_id=%r.",
                        client_id,
                    )
                    self._clients.pop(old_writer, None)
                    self._active_writers.discard(old_writer)
                    try:
                        old_writer.close()
                    except Exception:
                        logger.debug("Ignoring stale duplicate client close error", exc_info=True)

            client = _BrokerClient(client_id=client_id, writer=writer)
            self._clients[writer] = client

            # CONNACK: Session Present = 0, Return Code = 0 (Connection Accepted)
            writer.write(b"\x20\x02\x00\x00")
            await asyncio.wait_for(writer.drain(), timeout=self._drain_timeout)

            read_timeout = (
                max(self._min_read_timeout, keepalive * 1.5)
                if keepalive > 0
                else self._idle_timeout
            )

            while True:
                pkt = await asyncio.wait_for(
                    _read_exact_packet(reader, max_packet_bytes=self._max_packet_bytes),
                    timeout=read_timeout,
                )
                if pkt is None:
                    break
                pkt_first, pkt_payload = pkt
                pkt_type = pkt_first >> 4
                flags = pkt_first & 0x0F

                if pkt_type == _PKT_PUBLISH:
                    await self._handle_publish(client, flags, pkt_payload)
                elif pkt_type == _PKT_PUBACK:
                    continue
                elif pkt_type == _PKT_PUBREL:
                    if len(pkt_payload) >= 2:
                        pid = struct.unpack_from("!H", pkt_payload, 0)[0]
                        writer.write(struct.pack("!BBH", (_PKT_PUBCOMP << 4), 2, pid))
                        await asyncio.wait_for(writer.drain(), timeout=self._drain_timeout)
                elif pkt_type == _PKT_SUBSCRIBE:
                    await self._handle_subscribe(client, pkt_payload)
                elif pkt_type == _PKT_UNSUBSCRIBE:
                    await self._handle_unsubscribe(client, pkt_payload)
                elif pkt_type == _PKT_PINGREQ:
                    writer.write(b"\xd0\x00")
                    await asyncio.wait_for(writer.drain(), timeout=self._drain_timeout)
                elif pkt_type == _PKT_DISCONNECT:
                    break
        except (asyncio.CancelledError, asyncio.IncompleteReadError, ConnectionError, TimeoutError):
            pass
        except MqttProtocolError as exc:
            logger.debug("Closing MQTT client due to protocol error: %s", exc)
        finally:
            self._clients.pop(writer, None)
            self._active_writers.discard(writer)
            try:
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
            except (Exception, asyncio.CancelledError):
                logger.debug("Ignoring client writer cleanup error", exc_info=True)
            if task is not None:
                self._client_tasks.discard(task)

    @staticmethod
    def _parse_connect(payload: bytes) -> tuple[str, int, bool, str, bool, str]:
        view = memoryview(payload)
        proto_name, offset = decode_utf8_string(view, 0)
        if proto_name not in ("MQTT", "MQIsdp"):
            raise MqttProtocolError(f"Unsupported MQTT protocol name: {proto_name!r}")
        if offset + 4 > len(view):
            raise MqttProtocolError("Truncated CONNECT variable header.")
        _proto_level, connect_flags, keepalive = struct.unpack_from("!BBH", view, offset)
        offset += 4
        client_id, offset = decode_utf8_string(view, offset)

        # Skip optional Will Topic + Will Message per MQTT 3.1.1 §3.1.3
        if connect_flags & 0x04:
            _, offset = decode_utf8_string(view, offset)
            if offset + 2 > len(view):
                raise MqttProtocolError("Truncated CONNECT will message length.")
            will_len = struct.unpack_from("!H", view, offset)[0]
            offset += 2 + will_len
            if offset > len(view):
                raise MqttProtocolError("Truncated CONNECT will message payload.")

        has_username = bool(connect_flags & 0x80)
        has_password = bool(connect_flags & 0x40)
        username = ""
        password = ""

        if has_username:
            username, offset = decode_utf8_string(view, offset)
        if has_password:
            if offset + 2 > len(view):
                raise MqttProtocolError("Truncated CONNECT password length.")
            pw_len = struct.unpack_from("!H", view, offset)[0]
            offset += 2
            if offset + pw_len > len(view):
                raise MqttProtocolError("Truncated CONNECT password payload.")
            try:
                password = bytes(view[offset : offset + pw_len]).decode("utf-8")
            except UnicodeDecodeError as exc:
                raise MqttProtocolError("Invalid UTF-8 in MQTT password.") from exc

        return (
            client_id or f"anon-{uuid4().hex[:8]}",
            int(keepalive),
            has_username,
            username,
            has_password,
            password,
        )

    async def _handle_publish(self, sender: _BrokerClient, flags: int, payload: bytes) -> None:
        qos = (flags >> 1) & 0x03
        if qos > 2:
            raise MqttProtocolError(f"Invalid PUBLISH QoS: {qos}")
        view = memoryview(payload)
        topic, offset = decode_utf8_string(view, 0)
        if "+" in topic or "#" in topic:
            raise MqttProtocolError(f"PUBLISH topic must not contain wildcards: {topic!r}")

        packet_id: int | None = None
        if qos > 0:
            if offset + 2 > len(view):
                raise MqttProtocolError("Missing packet_id in QoS>0 PUBLISH.")
            packet_id = struct.unpack_from("!H", view, offset)[0]
            offset += 2

        message_bytes = bytes(view[offset:])
        self._published_count += 1

        if qos == 1 and packet_id is not None:
            sender.writer.write(struct.pack("!BBH", (_PKT_PUBACK << 4), 2, packet_id))
            await asyncio.wait_for(sender.writer.drain(), timeout=self._drain_timeout)
        elif qos == 2 and packet_id is not None:
            sender.writer.write(struct.pack("!BBH", (_PKT_PUBREC << 4), 2, packet_id))
            await asyncio.wait_for(sender.writer.drain(), timeout=self._drain_timeout)

        # Fan out to every matching subscriber (at most once per client per publish)
        for target in list(self._clients.values()):
            matched_qos: int | None = None
            for topic_filter, granted_qos in target.subscriptions.items():
                if mqtt_topic_matches(topic_filter, topic) and (
                    matched_qos is None or granted_qos > matched_qos
                ):
                    matched_qos = granted_qos
            if matched_qos is None:
                continue

            out_qos = min(qos, matched_qos, 1)
            out_pid = target.alloc_packet_id() if out_qos == 1 else None
            out_pkt = build_publish_packet(topic, message_bytes, qos=out_qos, packet_id=out_pid)
            try:
                target.writer.write(out_pkt)
                await asyncio.wait_for(target.writer.drain(), timeout=self._drain_timeout)
            except (TimeoutError, OSError, ConnectionError):
                logger.warning(
                    "Evicting slow or disconnected MQTT subscriber client_id=%r.",
                    target.client_id,
                )
                self._clients.pop(target.writer, None)
                self._active_writers.discard(target.writer)
                try:
                    target.writer.close()
                except Exception:
                    logger.debug("Ignoring slow subscriber close error", exc_info=True)

    async def _handle_subscribe(self, client: _BrokerClient, payload: bytes) -> None:
        view = memoryview(payload)
        if len(view) < 2:
            raise MqttProtocolError("Truncated SUBSCRIBE packet.")
        packet_id = struct.unpack_from("!H", view, 0)[0]
        offset = 2
        granted_codes = bytearray()

        while offset < len(view):
            topic_filter, offset = decode_utf8_string(view, offset)
            if offset >= len(view):
                raise MqttProtocolError("Truncated SUBSCRIBE QoS byte.")
            req_qos = view[offset] & 0x03
            offset += 1
            granted = min(req_qos, 1)
            client.subscriptions[topic_filter] = granted
            granted_codes.append(granted)

        suback_body = struct.pack("!H", packet_id) + bytes(granted_codes)
        client.writer.write(build_packet(_PKT_SUBACK << 4, suback_body))
        await asyncio.wait_for(client.writer.drain(), timeout=self._drain_timeout)

    async def _handle_unsubscribe(self, client: _BrokerClient, payload: bytes) -> None:
        view = memoryview(payload)
        if len(view) < 2:
            raise MqttProtocolError("Truncated UNSUBSCRIBE packet.")
        packet_id = struct.unpack_from("!H", view, 0)[0]
        offset = 2
        while offset < len(view):
            topic_filter, offset = decode_utf8_string(view, offset)
            client.subscriptions.pop(topic_filter, None)

        client.writer.write(struct.pack("!BBH", (_PKT_UNSUBACK << 4), 2, packet_id))
        await asyncio.wait_for(client.writer.drain(), timeout=self._drain_timeout)


class ThreadedMqttBroker:
    """Synchronous lifecycle wrapper running ``EmbeddedMqttBroker`` on a background thread."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 1883,
        *,
        max_packet_bytes: int = DEFAULT_MAX_PACKET_BYTES,
        max_connections: int = DEFAULT_MAX_CONNECTIONS,
        username: str = "",
        password: str = "",
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
        min_read_timeout: float = DEFAULT_MIN_READ_TIMEOUT_SECONDS,
        idle_timeout: float = DEFAULT_IDLE_TIMEOUT_SECONDS,
        drain_timeout: float = DEFAULT_DRAIN_TIMEOUT_SECONDS,
    ) -> None:
        self._broker = EmbeddedMqttBroker(
            host=host,
            port=port,
            max_packet_bytes=max_packet_bytes,
            max_connections=max_connections,
            username=username,
            password=password,
            connect_timeout=connect_timeout,
            min_read_timeout=min_read_timeout,
            idle_timeout=idle_timeout,
            drain_timeout=drain_timeout,
        )
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._start_error: BaseException | None = None

    @property
    def host(self) -> str:
        return self._broker.host

    @property
    def bound_port(self) -> int:
        return self._broker.bound_port

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and self._broker.is_running

    @property
    def client_count(self) -> int:
        return self._broker.client_count

    @property
    def published_count(self) -> int:
        return self._broker.published_count

    def start(self, timeout: float = 5.0) -> None:
        if self.is_running:
            return
        self._ready.clear()
        self._start_error = None

        def _runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            try:
                loop.run_until_complete(self._broker.start())
            except BaseException as exc:  # noqa: BLE001
                self._start_error = exc
                self._ready.set()
                loop.close()
                self._loop = None
                return
            self._ready.set()
            try:
                loop.run_forever()
            finally:
                try:
                    loop.run_until_complete(self._broker.stop())
                except Exception:
                    logger.debug("Ignoring broker stop error in thread teardown", exc_info=True)
                loop.close()
                self._loop = None

        self._thread = threading.Thread(
            target=_runner,
            name="ind-ops-embedded-mqtt-broker",
            daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(timeout=timeout):
            self.stop()
            raise TimeoutError("Timed out starting EmbeddedMqttBroker.")
        if self._start_error is not None:
            err = self._start_error
            self._thread.join(timeout=2.0)
            self._thread = None
            raise err

    def stop(self, timeout: float = 5.0) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(loop.stop)
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None


def _recv_exact(
    sock: socket.socket,
    n: int,
    *,
    deadline: float | None = None,
) -> bytes:
    chunks = bytearray()
    while len(chunks) < n:
        try:
            chunk = sock.recv(n - len(chunks))
        except TimeoutError:
            if deadline is None or time.monotonic() >= deadline:
                raise
            continue
        if not chunk:
            raise EOFError("MQTT socket closed.")
        chunks.extend(chunk)
    return bytes(chunks)


def _recv_packet_sync(
    sock: socket.socket,
    *,
    max_packet_bytes: int = DEFAULT_MAX_PACKET_BYTES,
    packet_timeout: float = 5.0,
) -> tuple[int, bytes]:
    # Byte 0 may raise TimeoutError cleanly when the connection is idle.
    first_byte = _recv_exact(sock, 1)[0]
    # Once a packet header byte has been consumed, never silently ignore timeouts
    # mid-packet or the TCP stream framing will desynchronize.
    deadline = time.monotonic() + max(1.0, float(packet_timeout))
    multiplier = 1
    remaining_len = 0
    try:
        for _ in range(4):
            encoded = _recv_exact(sock, 1, deadline=deadline)[0]
            remaining_len += (encoded & 0x7F) * multiplier
            if remaining_len > max_packet_bytes:
                raise MqttProtocolError("Received MQTT packet exceeds max_packet_bytes.")
            if (encoded & 0x80) == 0:
                break
            multiplier *= 128
        else:
            raise MqttProtocolError("Malformed MQTT Remaining Length.")
        payload = (
            _recv_exact(sock, remaining_len, deadline=deadline)
            if remaining_len > 0
            else b""
        )
    except TimeoutError as exc:
        raise MqttProtocolError("Timed out reading partial MQTT packet.") from exc
    return first_byte, payload


class SimpleMqttClient:
    """Pure-Python stdlib MQTT 3.1.1 TCP client supporting QoS 0/1 publish & subscribe."""

    def __init__(
        self,
        *,
        client_id: str | None = None,
        username: str = "",
        password: str = "",
        keepalive: int = 30,
        on_message: Callable[[str, bytes], None] | None = None,
        on_disconnect: Callable[[str | None], None] | None = None,
    ) -> None:
        self._client_id = client_id or f"ind-ops-client-{uuid4().hex[:8]}"
        self._username = username
        self._password = password
        self._keepalive = max(5, int(keepalive))
        self.on_message = on_message
        self.on_disconnect = on_disconnect

        self._sock: socket.socket | None = None
        self._send_lock = threading.Lock()
        self._ack_lock = threading.Lock()
        self._disconnect_lock = threading.Lock()
        self._puback_events: dict[int, threading.Event] = {}
        self._suback_events: dict[int, threading.Event] = {}
        self._packet_id_counter = 0
        self._connected = False
        self._disconnect_notified = False
        self._last_rx_monotonic = 0.0
        self._stop_event = threading.Event()
        self._reader_thread: threading.Thread | None = None
        self._ping_thread: threading.Thread | None = None

    @property
    def is_connected(self) -> bool:
        return self._connected and self._sock is not None

    def _next_packet_id(self) -> int:
        with self._ack_lock:
            self._packet_id_counter = (self._packet_id_counter % 65535) + 1
            return self._packet_id_counter

    def connect(
        self,
        host: str,
        port: int,
        *,
        timeout: float = 3.0,
        use_tls: bool = False,
        tls_context: ssl.SSLContext | None = None,
        connect_ip: str | None = None,
    ) -> None:
        self.disconnect()
        target_addr = connect_ip or host
        sock: socket.socket = socket.create_connection((target_addr, int(port)), timeout=timeout)
        try:
            sock.settimeout(timeout)
            if use_tls:
                ctx = tls_context or ssl.create_default_context()
                sock = ctx.wrap_socket(sock, server_hostname=host)
                sock.settimeout(timeout)
            pkt = build_connect_packet(
                self._client_id,
                keepalive=self._keepalive,
                username=self._username,
                password=self._password,
            )
            sock.sendall(pkt)
            first_byte, payload = _recv_packet_sync(sock)
            if (first_byte >> 4) != _PKT_CONNACK or len(payload) < 2 or payload[1] != 0:
                code = payload[1] if len(payload) >= 2 else -1
                raise MqttProtocolError(f"MQTT broker rejected CONNECT (code={code}).")
            sock.settimeout(1.0)
        except Exception:
            try:
                sock.close()
            except OSError:
                pass
            raise

        self._sock = sock
        self._connected = True
        self._disconnect_notified = False
        self._last_rx_monotonic = time.monotonic()
        self._stop_event.clear()

        self._reader_thread = threading.Thread(
            target=self._reader_loop,
            name=f"mqtt-rx-{self._client_id}",
            daemon=True,
        )
        self._reader_thread.start()

        self._ping_thread = threading.Thread(
            target=self._ping_loop,
            name=f"mqtt-ping-{self._client_id}",
            daemon=True,
        )
        self._ping_thread.start()

    def _send_raw(self, data: bytes) -> None:
        sock = self._sock
        if sock is None or not self._connected:
            raise ConnectionError("SimpleMqttClient is not connected.")
        with self._send_lock:
            sock.sendall(data)

    def publish(
        self,
        topic: str,
        payload: bytes | str,
        *,
        qos: int = 1,
        timeout: float = 2.0,
    ) -> None:
        if qos == 0:
            self._send_raw(build_publish_packet(topic, payload, qos=0))
            return

        pid = self._next_packet_id()
        ev = threading.Event()
        with self._ack_lock:
            self._puback_events[pid] = ev
        try:
            self._send_raw(build_publish_packet(topic, payload, qos=1, packet_id=pid))
            if not ev.wait(timeout=timeout):
                raise TimeoutError(f"Timed out waiting for MQTT PUBACK (packet_id={pid}).")
        finally:
            with self._ack_lock:
                self._puback_events.pop(pid, None)

    def subscribe(self, topic_filter: str, *, qos: int = 1, timeout: float = 2.0) -> None:
        pid = self._next_packet_id()
        ev = threading.Event()
        with self._ack_lock:
            self._suback_events[pid] = ev
        try:
            self._send_raw(build_subscribe_packet(pid, [(topic_filter, qos)]))
            if not ev.wait(timeout=timeout):
                raise TimeoutError(f"Timed out waiting for MQTT SUBACK (packet_id={pid}).")
        finally:
            with self._ack_lock:
                self._suback_events.pop(pid, None)

    def _notify_unexpected_disconnect(self, reason: str) -> None:
        if self._stop_event.is_set():
            return
        with self._disconnect_lock:
            if self._disconnect_notified:
                return
            self._disconnect_notified = True
        cb = self.on_disconnect
        if cb is not None:
            try:
                cb(reason)
            except Exception:
                logger.debug("Ignoring on_disconnect callback error", exc_info=True)

    def _reader_loop(self) -> None:
        while not self._stop_event.is_set():
            sock = self._sock
            if sock is None:
                break
            try:
                first_byte, payload = _recv_packet_sync(sock)
            except TimeoutError:
                continue
            except (EOFError, OSError, MqttProtocolError) as exc:
                was_connected = self._connected
                self._connected = False
                if was_connected:
                    self._notify_unexpected_disconnect(str(exc) or type(exc).__name__)
                break

            self._last_rx_monotonic = time.monotonic()
            pkt_type = first_byte >> 4
            flags = first_byte & 0x0F

            if pkt_type == _PKT_PUBACK and len(payload) >= 2:
                pid = struct.unpack_from("!H", payload, 0)[0]
                with self._ack_lock:
                    ev = self._puback_events.get(pid)
                if ev is not None:
                    ev.set()
            elif pkt_type == _PKT_SUBACK and len(payload) >= 2:
                pid = struct.unpack_from("!H", payload, 0)[0]
                with self._ack_lock:
                    ev = self._suback_events.get(pid)
                if ev is not None:
                    ev.set()
            elif pkt_type == _PKT_PUBLISH:
                qos = (flags >> 1) & 0x03
                try:
                    view = memoryview(payload)
                    topic, offset = decode_utf8_string(view, 0)
                    if qos > 0:
                        pid = struct.unpack_from("!H", view, offset)[0]
                        offset += 2
                        if qos == 1:
                            try:
                                self._send_raw(struct.pack("!BBH", (_PKT_PUBACK << 4), 2, pid))
                            except OSError:
                                pass
                    msg_bytes = bytes(view[offset:])
                    cb = self.on_message
                    if cb is not None:
                        cb(topic, msg_bytes)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("SimpleMqttClient failed processing PUBLISH: %s", exc)
            elif pkt_type == _PKT_PINGRESP:
                continue

    def _ping_loop(self) -> None:
        interval = max(2.0, self._keepalive * 0.6)
        rx_timeout = max(10.0, self._keepalive * 2.2)
        while not self._stop_event.wait(interval):
            if not self._connected:
                break
            if (time.monotonic() - self._last_rx_monotonic) > rx_timeout:
                was_connected = self._connected
                self._connected = False
                sock = self._sock
                if sock is not None:
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    try:
                        sock.close()
                    except OSError:
                        pass
                if was_connected:
                    self._notify_unexpected_disconnect(
                        "MQTT keepalive timeout (no response from broker)"
                    )
                break
            try:
                self._send_raw(b"\xc0\x00")
            except OSError as exc:
                was_connected = self._connected
                self._connected = False
                if was_connected:
                    self._notify_unexpected_disconnect(str(exc) or type(exc).__name__)
                break

    def disconnect(self, *, join_threads: bool = True) -> None:
        self._stop_event.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            if self._connected:
                try:
                    with self._send_lock:
                        sock.sendall(b"\xe0\x00")
                except OSError:
                    pass
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        self._connected = False

        # Wake any waiting publish/subscribe callers
        with self._ack_lock:
            for ev in self._puback_events.values():
                ev.set()
            for ev in self._suback_events.values():
                ev.set()

        if join_threads:
            self.loop_stop(timeout=1.5)

    def loop_stop(self, *, timeout: float = 1.5) -> None:
        """Join background reader/ping threads cleanly within ``timeout`` seconds."""
        self._stop_event.set()
        deadline = time.monotonic() + max(0.05, float(timeout))
        for thread_attr in ("_reader_thread", "_ping_thread"):
            t = getattr(self, thread_attr, None)
            setattr(self, thread_attr, None)
            if t is not None and t.is_alive() and t is not threading.current_thread():
                remaining = max(0.05, deadline - time.monotonic())
                t.join(timeout=remaining)


def probe_tcp_port(host: str, port: int, timeout: float = 0.25) -> bool:
    """Return True if a TCP listener is currently accepting connections on ``host:port``."""
    start = time.monotonic()
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        _ = time.monotonic() - start
        return False


__all__ = [
    "DEFAULT_MAX_PACKET_BYTES",
    "EmbeddedMqttBroker",
    "MqttProtocolError",
    "SimpleMqttClient",
    "ThreadedMqttBroker",
    "build_connect_packet",
    "build_packet",
    "build_publish_packet",
    "build_subscribe_packet",
    "build_unsubscribe_packet",
    "decode_utf8_string",
    "encode_remaining_length",
    "encode_utf8_string",
    "mqtt_topic_matches",
    "probe_tcp_port",
]
