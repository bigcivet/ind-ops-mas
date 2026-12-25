"""Regression tests for auth logout, account switching, anti-cache headers, and HTTPS proxy trust boundaries."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from ind_ops_mas.api import app as app_module
from ind_ops_mas.api import create_app
from ind_ops_mas.config import Settings
from ind_ops_mas.contracts import (
    AuthMeResponse,
    DeviceConnectionResponse,
    LoginResponse,
    LogoutResponse,
    UserRole,
)
from ind_ops_mas.db import UserSession
from ind_ops_mas.security import hash_session_token


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite:///{db_file.as_posix()}"


def _assert_no_store_auth_headers(headers: dict[str, str] | object) -> None:
    cache_control = str(headers.get("cache-control", "")).lower()  # type: ignore[union-attr]
    assert "no-store" in cache_control
    assert "no-cache" in cache_control
    assert "private" in cache_control
    assert str(headers.get("pragma", "")).lower() == "no-cache"  # type: ignore[union-attr]
    assert str(headers.get("expires", "")).strip() == "0"  # type: ignore[union-attr]
    vary_tokens = {
        tok.strip().lower()
        for tok in str(headers.get("vary", "")).split(",")  # type: ignore[union-attr]
        if tok.strip()
    }
    assert "authorization" in vary_tokens
    assert "cookie" in vary_tokens


@pytest.mark.parametrize(
    ("base_url", "client_addr", "proxy_headers"),
    [
        ("http://127.0.0.1:8000", ("127.0.0.1", 50000), {}),
        (
            "http://127.0.0.1:8000",
            ("127.0.0.1", 50000),
            {
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "mas.aisort.cc.cd",
            },
        ),
    ],
    ids=["local-http", "https-trusted-reverse-proxy"],
)
def test_login_logout_revoke_and_switch_roles_http_and_https_proxy(
    tmp_path: Path,
    base_url: str,
    client_addr: tuple[str, int],
    proxy_headers: dict[str, str],
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "auth_lifecycle.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app, base_url=base_url, client=client_addr) as client:
        # 1. Unauthenticated /api/auth/me returns 401 with strict no-store headers
        unauth_me = client.get("/api/auth/me", headers=proxy_headers)
        assert unauth_me.status_code == 401
        _assert_no_store_auth_headers(unauth_me.headers)

        # Invalid login also carries strict no-store headers
        bad_login = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "wrong-password"},
            headers=proxy_headers,
        )
        assert bad_login.status_code == 401
        _assert_no_store_auth_headers(bad_login.headers)

        # 2. Login as admin
        admin_login_resp = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin123"},
            headers=proxy_headers,
        )
        assert admin_login_resp.status_code == 200
        _assert_no_store_auth_headers(admin_login_resp.headers)
        admin_login = LoginResponse.model_validate(admin_login_resp.json())
        assert admin_login.user.username == "admin"
        assert admin_login.user.role == UserRole.ADMIN
        admin_hdrs = {**proxy_headers, "Authorization": f"Bearer {admin_login.token}"}

        me_admin_resp = client.get("/api/auth/me", headers=admin_hdrs)
        assert me_admin_resp.status_code == 200
        _assert_no_store_auth_headers(me_admin_resp.headers)
        me_admin = AuthMeResponse.model_validate(me_admin_resp.json())
        assert me_admin.auth_required is True
        assert me_admin.authenticated is True
        assert me_admin.user is not None and me_admin.user.username == "admin"
        assert "users:manage" in me_admin.permissions

        # Verify external URL honors trusted X-Forwarded-Proto/Host AND carries no-store headers
        conn_resp = client.get("/api/devices/cnc-01/connection", headers=admin_hdrs)
        assert conn_resp.status_code == 200
        _assert_no_store_auth_headers(conn_resp.headers)
        conn = DeviceConnectionResponse.model_validate(conn_resp.json())
        if proxy_headers.get("X-Forwarded-Proto") == "https":
            assert conn.http_ingest_url == "https://mas.aisort.cc.cd/api/ingest/http/cnc-01"
        else:
            assert conn.http_ingest_url == "http://127.0.0.1:8000/api/ingest/http/cnc-01"

        # Verify rotate-token & POST /api/devices (returning plaintext ingest_token) carry no-store
        rotate_resp = client.post("/api/devices/cnc-01/rotate-token", headers=admin_hdrs)
        assert rotate_resp.status_code == 200
        _assert_no_store_auth_headers(rotate_resp.headers)

        create_dev_resp = client.post(
            "/api/devices",
            json={
                "device_id": "no-store-dev-01",
                "name": "防缓存测试设备",
                "line_id": "line-a",
                "device_type": "cnc_machine",
                "protocol": "http",
                "simulator_enabled": False,
            },
            headers=admin_hdrs,
        )
        assert create_dev_resp.status_code == 201
        _assert_no_store_auth_headers(create_dev_resp.headers)

        # 3. Logout revokes admin session immediately in DB and rejects reuse across read & write APIs
        logout_resp = client.post("/api/auth/logout", headers=admin_hdrs)
        assert logout_resp.status_code == 200
        _assert_no_store_auth_headers(logout_resp.headers)
        assert LogoutResponse.model_validate(logout_resp.json()).ok is True

        with app.state.runtime.session_factory() as session:
            sess_row = session.scalar(
                select(UserSession).where(
                    UserSession.token_hash == hash_session_token(admin_login.token)
                )
            )
            assert sess_row is not None
            assert sess_row.revoked is True

        revoked_me = client.get("/api/auth/me", headers=admin_hdrs)
        assert revoked_me.status_code == 401
        _assert_no_store_auth_headers(revoked_me.headers)
        assert client.get("/api/users", headers=admin_hdrs).status_code == 401
        assert client.get("/api/devices", headers=admin_hdrs).status_code == 401
        assert (
            client.post(
                "/api/agents/collaborate",
                json={"query": "检查 cnc-01", "device_id": "cnc-01", "mode": "offline_rule"},
                headers=admin_hdrs,
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/api/approvals/appr-demo-001/decision",
                json={"decision": "approved", "reviewer": "admin"},
                headers=admin_hdrs,
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/api/workorders/wo-nonexistent/start",
                json={},
                headers=admin_hdrs,
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/api/mcp/servers/knowledge-mcp/toggle",
                json={"enabled": False},
                headers=admin_hdrs,
            ).status_code
            == 401
        )
        second_logout = client.post("/api/auth/logout", headers=admin_hdrs)
        assert second_logout.status_code == 401
        _assert_no_store_auth_headers(second_logout.headers)

        # 4. Switch to operator account -> fresh session token & operator RBAC
        op_login_resp = client.post(
            "/api/auth/login",
            json={"username": "operator", "password": "operator123"},
            headers=proxy_headers,
        )
        assert op_login_resp.status_code == 200
        _assert_no_store_auth_headers(op_login_resp.headers)
        op_login = LoginResponse.model_validate(op_login_resp.json())
        assert op_login.token != admin_login.token
        assert op_login.user.role == UserRole.OPERATOR
        op_hdrs = {**proxy_headers, "Authorization": f"Bearer {op_login.token}"}

        me_op = AuthMeResponse.model_validate(client.get("/api/auth/me", headers=op_hdrs).json())
        assert me_op.authenticated is True
        assert me_op.user is not None and me_op.user.username == "operator"
        assert client.get("/api/devices", headers=op_hdrs).status_code == 200
        assert client.get("/api/users", headers=op_hdrs).status_code == 403

        # 5. Logout operator and switch to viewer account
        assert client.post("/api/auth/logout", headers=op_hdrs).status_code == 200
        assert client.get("/api/auth/me", headers=op_hdrs).status_code == 401

        viewer_login_resp = client.post(
            "/api/auth/login",
            json={"username": "viewer", "password": "viewer123"},
            headers=proxy_headers,
        )
        assert viewer_login_resp.status_code == 200
        viewer_login = LoginResponse.model_validate(viewer_login_resp.json())
        assert viewer_login.user.role == UserRole.VIEWER
        viewer_hdrs = {**proxy_headers, "Authorization": f"Bearer {viewer_login.token}"}

        me_viewer = AuthMeResponse.model_validate(
            client.get("/api/auth/me", headers=viewer_hdrs).json()
        )
        assert me_viewer.authenticated is True
        assert me_viewer.user is not None and me_viewer.user.username == "viewer"
        assert client.get("/api/devices", headers=viewer_hdrs).status_code == 200
        assert (
            client.post(
                "/api/lines",
                json={"line_id": "line-denied", "name": "Denied"},
                headers=viewer_hdrs,
            ).status_code
            == 403
        )


def test_optional_auth_mode_supports_login_logout_and_role_switch_with_no_store(
    tmp_path: Path,
) -> None:
    """When IND_OPS_AUTH_REQUIRED=false, users can still log in, switch roles, and revoke tokens."""
    app = create_app(
        db_url=_sqlite_url(tmp_path / "auth_optional.db"),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app) as client:
        anon_me_resp = client.get("/api/auth/me")
        assert anon_me_resp.status_code == 200
        _assert_no_store_auth_headers(anon_me_resp.headers)
        anon_me = AuthMeResponse.model_validate(anon_me_resp.json())
        assert anon_me.auth_required is False
        assert anon_me.authenticated is False
        assert anon_me.user is None

        admin_login = LoginResponse.model_validate(
            client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()
        )
        admin_hdrs = {"Authorization": f"Bearer {admin_login.token}"}
        assert client.get("/api/auth/me", headers=admin_hdrs).json()["user"]["username"] == "admin"

        logout_resp = client.post("/api/auth/logout", headers=admin_hdrs)
        assert logout_resp.status_code == 200
        _assert_no_store_auth_headers(logout_resp.headers)
        assert client.get("/api/auth/me", headers=admin_hdrs).status_code == 401

        viewer_login = LoginResponse.model_validate(
            client.post(
                "/api/auth/login",
                json={"username": "viewer", "password": "viewer123"},
            ).json()
        )
        viewer_hdrs = {"Authorization": f"Bearer {viewer_login.token}"}
        me_viewer = AuthMeResponse.model_validate(
            client.get("/api/auth/me", headers=viewer_hdrs).json()
        )
        assert me_viewer.auth_required is False
        assert me_viewer.authenticated is True
        assert me_viewer.user is not None and me_viewer.user.username == "viewer"
        assert client.get("/api/users", headers=viewer_hdrs).status_code == 403


def test_proxy_trust_boundary_public_base_url_priority_and_strict_host_validation(
    tmp_path: Path,
) -> None:
    """Only trusted proxy peers may supply forwarded headers, and public_base_url always wins."""
    # 1. Explicit public_base_url has highest priority over proxy headers and request base_url
    app_public = create_app(
        db_url=_sqlite_url(tmp_path / "public_url.db"),
        settings=Settings(
            _env_file=None,
            auth_required=False,
            live_telemetry=False,
            public_base_url="https://mas.aisort.cc.cd/",
            trusted_proxy_hosts="127.0.0.1,::1",
        ),
        mount_frontend=False,
    )
    with TestClient(app_public, client=("127.0.0.1", 50000)) as client:
        resp = client.get(
            "/api/devices/cnc-01/connection",
            headers={
                "X-Forwarded-Proto": "http",
                "X-Forwarded-Host": "spoofed.example.com",
            },
        )
        assert resp.status_code == 200
        _assert_no_store_auth_headers(resp.headers)
        conn = DeviceConnectionResponse.model_validate(resp.json())
        assert conn.http_ingest_url == "https://mas.aisort.cc.cd/api/ingest/http/cnc-01"

    # 2. Untrusted client IPs (public IP or default testclient) MUST NOT be trusted for proxy headers
    app_default_trust = create_app(
        db_url=_sqlite_url(tmp_path / "untrusted_proxy.db"),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=False,
    )
    for untrusted_client in (("203.0.113.10", 50000), ("testclient", 50000)):
        with TestClient(
            app_default_trust,
            base_url="http://127.0.0.1:8000",
            client=untrusted_client,
        ) as client:
            resp = client.get(
                "/api/devices/cnc-01/connection",
                headers={
                    "X-Forwarded-Proto": "https",
                    "X-Forwarded-Host": "attacker.example.com",
                },
            )
            assert resp.status_code == 200
            conn = DeviceConnectionResponse.model_validate(resp.json())
            assert conn.http_ingest_url == "http://127.0.0.1:8000/api/ingest/http/cnc-01"

    # 3. Trusted proxy IP: valid hosts succeed, while malformed X-Forwarded-Host values fall back safely
    app_cidr = create_app(
        db_url=_sqlite_url(tmp_path / "trusted_cidr.db"),
        settings=Settings(
            _env_file=None,
            auth_required=False,
            live_telemetry=False,
            trusted_proxy_hosts="127.0.0.1,::1,10.20.0.0/24",
        ),
        mount_frontend=False,
    )
    with TestClient(app_cidr, base_url="http://127.0.0.1:8000", client=("10.20.0.5", 50000)) as client:
        ok_port = client.get(
            "/api/devices/cnc-01/connection",
            headers={
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "mas.aisort.cc.cd:8443",
            },
        )
        assert ok_port.status_code == 200
        assert (
            DeviceConnectionResponse.model_validate(ok_port.json()).http_ingest_url
            == "https://mas.aisort.cc.cd:8443/api/ingest/http/cnc-01"
        )

        malformed_hosts = (
            "evil.example?q=1",
            "evil.example#frag",
            "evil.example\tfoo",
            "evil.example:99999",
            "evil.example:0",
            "mas.aisort.cc.cd, evil.example",
            "user@evil.example",
            "evil.example/../../bad",
            "evil.example:",
            "bad host.example",
            "-leading-dash.example",
        )
        for bad_host in malformed_hosts:
            resp = client.get(
                "/api/devices/cnc-01/connection",
                headers={
                    "X-Forwarded-Proto": "https",
                    "X-Forwarded-Host": bad_host,
                },
            )
            assert resp.status_code == 200
            conn = DeviceConnectionResponse.model_validate(resp.json())
            assert conn.http_ingest_url == "https://127.0.0.1:8000/api/ingest/http/cnc-01", bad_host


def test_auth_5xx_and_cors_vary_and_spa_html_headers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_dist = tmp_path / "dist"
    fake_dist.mkdir()
    (fake_dist / "index.html").write_text(
        "<!doctype html><html><body>ok</body></html>",
        encoding="utf-8",
    )
    monkeypatch.setattr(app_module, "_resolve_frontend_dist_dir", lambda: fake_dist)

    app = create_app(
        db_url=_sqlite_url(tmp_path / "spa_and_5xx.db"),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=True,
    )

    with TestClient(app, raise_server_exceptions=False) as client:
        # CORS Vary: Origin is preserved alongside Vary: Authorization, Cookie
        cors_me = client.get("/api/auth/me", headers={"Origin": "http://127.0.0.1:5173"})
        assert cors_me.status_code == 200
        _assert_no_store_auth_headers(cors_me.headers)
        vary_tokens = {
            tok.strip().lower()
            for tok in str(cors_me.headers.get("vary", "")).split(",")
            if tok.strip()
        }
        assert {"origin", "authorization", "cookie"}.issubset(vary_tokens)

        # SPA HTML shell sets Cache-Control: no-cache
        index_resp = client.get("/")
        assert index_resp.status_code == 200
        assert "no-cache" in index_resp.headers.get("cache-control", "").lower()

        # Simulated 500 error on /api/auth/me MUST still carry strict no-store headers
        def _boom():
            raise RuntimeError("simulated DB failure")

        monkeypatch.setattr(app.state.runtime, "session_factory", _boom)
        err_500 = client.get(
            "/api/auth/me",
            headers={"Authorization": "Bearer any-token-triggers-db-lookup"},
        )
        assert err_500.status_code == 500
        _assert_no_store_auth_headers(err_500.headers)
