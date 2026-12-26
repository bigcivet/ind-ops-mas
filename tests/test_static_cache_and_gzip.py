"""Regression tests for static asset immutable caching, HTML no-cache, auth no-store, and streaming-safe GZip."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from ind_ops_mas.api import app as app_module
from ind_ops_mas.api import create_app
from ind_ops_mas.config import Settings


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite:///{db_file.as_posix()}"


def _make_fake_dist(tmp_path: Path) -> Path:
    dist_dir = tmp_path / "dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)

    # > 500 bytes so GZip compresses HTML, JS, and CSS
    html_padding = "<!-- ind-ops-mas shell -->" * 40
    (dist_dir / "index.html").write_text(
        f"<!doctype html><html><head><title>MAS</title></head><body>{html_padding}</body></html>",
        encoding="utf-8",
    )
    (assets_dir / "index-Abc12345.js").write_text(
        "export const boot = () => 'ind-ops-mas-bundle';\n" * 60,
        encoding="utf-8",
    )
    (assets_dir / "index-Def67890.css").write_text(
        ".liquid-glass { backdrop-filter: blur(22px); color: #fafafa; }\n" * 40,
        encoding="utf-8",
    )
    # Simulated pre-compressed WOFF2 binary payload (> 500 bytes)
    (assets_dir / "inter-latin-B1234567.woff2").write_bytes(b"wOF2" + (b"\x01\x02\x03\x04" * 300))
    return dist_dir


def test_static_assets_immutable_cache_html_no_cache_and_gzip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_dist = _make_fake_dist(tmp_path)
    monkeypatch.setattr(app_module, "_resolve_frontend_dist_dir", lambda: fake_dist)

    app = create_app(
        db_url=_sqlite_url(tmp_path / "static_cache_gzip.db"),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=True,
    )

    with TestClient(app) as client:
        # 1. Hashed JS asset: immutable 1-year Cache-Control + GZip compression
        js_resp = client.get(
            "/assets/index-Abc12345.js",
            headers={"Accept-Encoding": "gzip"},
        )
        assert js_resp.status_code == 200
        assert js_resp.headers.get("cache-control") == "public, max-age=31536000, immutable"
        assert js_resp.headers.get("content-encoding") == "gzip"
        assert "accept-encoding" in js_resp.headers.get("vary", "").lower()
        assert "ind-ops-mas-bundle" in js_resp.text

        # Conditional 304 on hashed asset preserves immutable Cache-Control
        etag = js_resp.headers.get("etag")
        assert etag
        js_304 = client.get(
            "/assets/index-Abc12345.js",
            headers={"If-None-Match": etag, "Accept-Encoding": "gzip"},
        )
        assert js_304.status_code == 304
        assert js_304.headers.get("cache-control") == "public, max-age=31536000, immutable"

        # 2. Hashed CSS asset: immutable 1-year Cache-Control + GZip compression
        css_resp = client.get(
            "/assets/index-Def67890.css",
            headers={"Accept-Encoding": "gzip"},
        )
        assert css_resp.status_code == 200
        assert css_resp.headers.get("cache-control") == "public, max-age=31536000, immutable"
        assert css_resp.headers.get("content-encoding") == "gzip"
        assert ".liquid-glass" in css_resp.text

        # 3. Pre-compressed WOFF2 font: immutable 1-year Cache-Control, NOT re-compressed by GZip
        font_resp = client.get(
            "/assets/inter-latin-B1234567.woff2",
            headers={"Accept-Encoding": "gzip"},
        )
        assert font_resp.status_code == 200
        assert font_resp.headers.get("cache-control") == "public, max-age=31536000, immutable"
        assert font_resp.headers.get("content-encoding") is None
        assert font_resp.content.startswith(b"wOF2")

        # 4. Nonexistent /assets/* 404 MUST NOT receive immutable cache header
        missing_resp = client.get("/assets/does-not-exist-000.js")
        assert missing_resp.status_code == 404
        assert "immutable" not in missing_resp.headers.get("cache-control", "").lower()

        # 5. SPA entrypoints / and /index.html stay strictly no-cache + GZip compressed
        #    and preserve Cache-Control: no-cache on conditional 304 Not Modified responses
        for entry_path in ("/", "/index.html"):
            html_resp = client.get(entry_path, headers={"Accept-Encoding": "gzip"})
            assert html_resp.status_code == 200
            cc = html_resp.headers.get("cache-control", "").lower()
            assert cc == "no-cache"
            assert "immutable" not in cc
            assert html_resp.headers.get("content-encoding") == "gzip"
            assert "<title>MAS</title>" in html_resp.text

            html_etag = html_resp.headers.get("etag")
            assert html_etag
            html_304 = client.get(
                entry_path,
                headers={"If-None-Match": html_etag, "Accept-Encoding": "gzip"},
            )
            assert html_304.status_code == 304
            cc_304 = html_304.headers.get("cache-control", "").lower()
            assert cc_304 == "no-cache"
            assert "immutable" not in cc_304

        # 6. Sensitive auth & credential routes strictly keep no-store + Vary: Authorization, Cookie
        auth_me = client.get(
            "/api/auth/me",
            headers={
                "Accept-Encoding": "gzip",
                "Origin": "http://127.0.0.1:5173",
            },
        )
        assert auth_me.status_code == 200
        auth_cc = auth_me.headers.get("cache-control", "").lower()
        assert "no-store" in auth_cc
        assert "no-cache" in auth_cc
        assert "private" in auth_cc
        assert auth_me.headers.get("pragma", "").lower() == "no-cache"
        assert auth_me.headers.get("expires", "").strip() == "0"
        vary_tokens = {
            tok.strip().lower()
            for tok in auth_me.headers.get("vary", "").split(",")
            if tok.strip()
        }
        assert {"authorization", "cookie", "origin"}.issubset(vary_tokens)

        conn_resp = client.get(
            "/api/devices/cnc-01/connection",
            headers={"Accept-Encoding": "gzip"},
        )
        assert conn_resp.status_code == 200
        assert "no-store" in conn_resp.headers.get("cache-control", "").lower()

        # 7. Standard JSON API payloads >= 500 bytes are GZip compressed
        devices_resp = client.get("/api/devices", headers={"Accept-Encoding": "gzip"})
        assert devices_resp.status_code == 200
        assert devices_resp.headers.get("content-encoding") == "gzip"
        assert "no-store" in devices_resp.headers.get("cache-control", "").lower()
        assert "devices" in devices_resp.json()


def test_gzip_middleware_does_not_buffer_or_compress_sse_streams(tmp_path: Path) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "sse_passthrough.db"),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=False,
    )

    @app.get("/api/_test/sse")
    async def _sse_endpoint() -> StreamingResponse:
        async def _events() -> AsyncIterator[bytes]:
            for idx in range(5):
                # Each event > 200 bytes so total stream exceeds GZip minimum_size=500
                yield f"data: event-{idx}-{'x' * 220}\n\n".encode()

        return StreamingResponse(_events(), media_type="text/event-stream")

    with TestClient(app) as client:
        for req_headers in (
            {"Accept-Encoding": "gzip", "Accept": "text/event-stream"},
            {"Accept-Encoding": "gzip"},
        ):
            with client.stream("GET", "/api/_test/sse", headers=req_headers) as resp:
                assert resp.status_code == 200
                assert resp.headers.get("content-type", "").startswith("text/event-stream")
                assert resp.headers.get("content-encoding") is None
                chunks = [chunk for chunk in resp.iter_text() if chunk]
                body = "".join(chunks)
                assert "event-0-" in body
                assert "event-4-" in body
