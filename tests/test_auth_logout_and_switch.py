"""Regression tests for auth logout, account switching, anti-cache headers, and HTTPS proxy support."""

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
    # Works with httpx.Headers (case-insensitive mapping)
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


@pytest.mark.parametrize(
    ("base_url", "proxy_headers"),
    [
        ("http://127.0.0.1:8000", {}),
        (
            "http://127.0.0.1:8000",
            {
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "mas.aisort.cc.cd",
            },
        ),
    ],
    ids=["local-http", "https-reverse-proxy"],
)
def test_login_logout_revoke_and_switch_roles_http_and_https_proxy(
    tmp_path: Path,
    base_url: str,
    proxy_headers: dict[str, str],
) -> None:
    app = create_app(
        db_url=_sqlite_url(tmp_path / "auth_lifecycle.db"),
        settings=Settings(_env_file=None, auth_required=True, live_telemetry=False),
        mount_frontend=False,
    )

    with TestClient(app, base_url=base_url) as client:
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

        # Verify external URL honors X-Forwarded-Proto/Host under HTTPS proxy vs plain HTTP
        conn_resp = client.get("/api/devices/cnc-01/connection", headers=admin_hdrs)
        assert conn_resp.status_code == 200
        conn = DeviceConnectionResponse.model_validate(conn_resp.json())
        if proxy_headers.get("X-Forwarded-Proto") == "https":
            assert conn.http_ingest_url == "https://mas.aisort.cc.cd/api/ingest/http/cnc-01"
        else:
            assert conn.http_ingest_url == "http://127.0.0.1:8000/api/ingest/http/cnc-01"

        # 3. Logout revokes admin session immediately in DB and rejects reuse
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
        # Anonymous probe reports auth_required=False with no-store headers
        anon_me_resp = client.get("/api/auth/me")
        assert anon_me_resp.status_code == 200
        _assert_no_store_auth_headers(anon_me_resp.headers)
        anon_me = AuthMeResponse.model_validate(anon_me_resp.json())
        assert anon_me.auth_required is False
        assert anon_me.authenticated is False
        assert anon_me.user is None

        # Login as admin, then logout -> old token is strictly rejected with 401
        admin_login = LoginResponse.model_validate(
            client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()
        )
        admin_hdrs = {"Authorization": f"Bearer {admin_login.token}"}
        assert client.get("/api/auth/me", headers=admin_hdrs).json()["user"]["username"] == "admin"

        logout_resp = client.post("/api/auth/logout", headers=admin_hdrs)
        assert logout_resp.status_code == 200
        _assert_no_store_auth_headers(logout_resp.headers)
        assert client.get("/api/auth/me", headers=admin_hdrs).status_code == 401

        # Switch to viewer -> RBAC is still enforced even when auth_required=False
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


def test_auth_vary_preserves_cors_origin_and_spa_html_sets_no_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_dist = tmp_path / "dist"
    fake_dist.mkdir()
    (fake_dist / "index.html").write_text("<!doctype html><html><body>ok</body></html>", encoding="utf-8")
    monkeypatch.setattr(app_module, "_resolve_frontend_dist_dir", lambda: fake_dist)

    app = create_app(
        db_url=_sqlite_url(tmp_path / "spa_headers.db"),
        settings=Settings(_env_file=None, auth_required=False, live_telemetry=False),
        mount_frontend=True,
    )

    with TestClient(app) as client:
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

        # Malformed X-Forwarded-Host is ignored safely
        conn_resp = client.get(
            "/api/devices/cnc-01/connection",
            headers={
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "evil.example/../../bad",
            },
        )
        assert conn_resp.status_code == 200
        conn = DeviceConnectionResponse.model_validate(conn_resp.json())
        assert conn.http_ingest_url == "https://127.0.0.1:8000/api/ingest/http/cnc-01"
