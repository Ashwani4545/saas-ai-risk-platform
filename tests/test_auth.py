"""Tests for authentication and security"""
import pytest
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from auth.security import (
    create_access_token,
    decode_access_token,
    authenticate_user,
    validate_api_key,
    AuthenticationError
)
from core.db import verify_password, _hash_password, get_user


class TestAuthentication:
    """Test authentication functions"""
    
    def test_create_and_decode_token(self):
        """Test JWT token creation and decoding"""
        token = create_access_token(
            username="testuser",
            tenant_id="tenant_1",
            roles=["user", "predict"]
        )
        
        assert token is not None
        
        payload = decode_access_token(token)
        assert payload.sub == "testuser"
        assert payload.tenant_id == "tenant_1"
        assert "user" in payload.roles
        assert payload.jti
    
    def test_authenticate_user_success(self):
        """Test successful user authentication"""
        user = authenticate_user("admin", "admin123")
        
        assert user is not None
        assert user["tenant_id"] == "admin"
        assert "admin" in user["roles"]
        # Successful login transparently upgrades old SHA-256 hashes.
        assert get_user("admin")["password_hash"].startswith("pbkdf2_sha256$")
    
    def test_authenticate_user_wrong_password(self):
        """Test authentication with wrong password"""
        user = authenticate_user("admin", "wrongpassword")
        
        assert user is None
    
    def test_authenticate_user_nonexistent(self):
        """Test authentication with non-existent user"""
        user = authenticate_user("nonexistent", "password")
        
        assert user is None
    
    def test_validate_api_key_success(self):
        """Test API key validation"""
        result = validate_api_key("demo-api-key-tenant1")
        
        assert result is not None
        assert result["tenant_id"] == "tenant_1"
    
    def test_validate_api_key_invalid(self):
        """Test invalid API key"""
        result = validate_api_key("invalid-key")
        
        assert result is None
    
    def test_verify_password_supports_salted_pbkdf2(self):
        password = "testpassword"
        hashed = _hash_password(password)

        assert hashed.startswith("pbkdf2_sha256$")
        assert verify_password(password, hashed) is True
        assert verify_password("wrong", hashed) is False

    def test_verify_password_supports_legacy_sha256_for_login_migration(self):
        import hashlib

        password = "testpassword"
        legacy_hash = hashlib.sha256(password.encode()).hexdigest()

        assert verify_password(password, legacy_hash) is True
        assert verify_password("wrong", legacy_hash) is False


class TestStrictJWTClaims:
    def test_legacy_token_without_persisted_session_id_is_rejected(self):
        import jwt
        from datetime import datetime, timedelta, timezone
        from core.config import JWT_SECRET_KEY, JWT_ALGORITHM

        token = jwt.encode(
            {
                "sub": "legacy-user",
                "tenant_id": "tenant_1",
                "roles": ["user"],
                "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
            },
            JWT_SECRET_KEY,
            algorithm=JWT_ALGORITHM,
        )
        with pytest.raises(AuthenticationError):
            decode_access_token(token)

    def test_token_with_unsafe_tenant_claim_is_rejected(self):
        import jwt
        from datetime import datetime, timedelta, timezone
        from core.config import JWT_SECRET_KEY, JWT_ALGORITHM

        token = jwt.encode(
            {
                "sub": "tenant-user",
                "tenant_id": "../other-tenant",
                "roles": ["user"],
                "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
                "jti": "untrusted-session-id",
            },
            JWT_SECRET_KEY,
            algorithm=JWT_ALGORITHM,
        )
        with pytest.raises(AuthenticationError, match="claims"):
            decode_access_token(token)


class TestTokenExpiry:
    """Test token expiration"""
    
    def test_expired_token(self):
        """Test that expired tokens raise error"""
        from datetime import timedelta
        
        # Create token with negative expiry (already expired)
        token = create_access_token(
            username="test",
            tenant_id="test",
            roles=["user"],
            expires_delta=timedelta(seconds=-1)
        )
        
        with pytest.raises(AuthenticationError):
            decode_access_token(token)


    def test_revoked_session_cannot_decode_token(self):
        token = create_access_token(
            username="session-user",
            tenant_id="tenant_1",
            roles=["user"],
        )
        payload = decode_access_token(token)
        from core import db

        assert payload.jti
        assert db.revoke_auth_session(payload.jti, payload.sub, payload.tenant_id)
        with pytest.raises(AuthenticationError, match="revoked"):
            decode_access_token(token)

    def test_session_is_bound_to_username_and_tenant(self):
        token = create_access_token(
            username="session-user",
            tenant_id="tenant_1",
            roles=["user"],
        )
        payload = decode_access_token(token)
        from core import db

        assert db.is_auth_session_active(payload.jti, "session-user", "tenant_1")
        assert not db.is_auth_session_active(payload.jti, "other-user", "tenant_1")
        assert not db.is_auth_session_active(payload.jti, "session-user", "tenant_2")

    def test_logout_endpoint_revokes_current_bearer_session(self):
        from fastapi.testclient import TestClient
        from api.main import app

        token = create_access_token(
            username="admin",
            tenant_id="admin",
            roles=["admin", "user"],
        )
        client = TestClient(app)
        response = client.post(
            "/auth/logout",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200
        assert response.json()["status"] == "logged_out"
        protected = client.get(
            "/auth/audit-events",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert protected.status_code == 401


    def test_session_store_failure_rejects_token_with_service_unavailable(self, monkeypatch):
        from fastapi import HTTPException
        from core import db

        token = create_access_token(
            username="session-user",
            tenant_id="tenant_1",
            roles=["user"],
        )
        monkeypatch.setattr(
            db, "is_auth_session_active",
            lambda *args: (_ for _ in ()).throw(RuntimeError("database unavailable")),
        )
        with pytest.raises(HTTPException) as error:
            decode_access_token(token)
        assert error.value.status_code == 503


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


class TestActiveSessionManagement:
    def _token(self, username="session-manager", tenant_id="tenant_1"):
        from core import db

        if db.get_user(username) is None:
            db.create_user(username, "session-test-password", tenant_id, ["user"])
        return create_access_token(username, tenant_id, ["user"])

    def test_list_active_sessions_is_scoped_and_marks_current(self):
        from fastapi.testclient import TestClient
        from api.main import app
        current, other = self._token(), self._token()
        response = TestClient(app).get("/auth/sessions", headers={"Authorization": f"Bearer {current}"})
        assert response.status_code == 200
        sessions = response.json()["sessions"]
        assert len(sessions) >= 2
        assert any(item["is_current"] for item in sessions)
        assert all({"created_at", "expires_at"} <= item.keys() for item in sessions)
        assert current not in str(response.json()) and other not in str(response.json())

    def test_revoke_selected_session_only_for_same_user_and_tenant(self):
        from fastapi.testclient import TestClient
        from api.main import app
        current, target = self._token(), self._token()
        target_id = decode_access_token(target).jti
        response = TestClient(app).delete(
            f"/auth/sessions/{target_id}", headers={"Authorization": f"Bearer {current}"})
        assert response.status_code == 200
        assert decode_access_token(current).jti
        with pytest.raises(AuthenticationError):
            decode_access_token(target)

    def test_cannot_revoke_another_users_or_tenants_session(self):
        from fastapi.testclient import TestClient
        from api.main import app
        owner = self._token(username="owner")
        foreign = self._token(username="foreign", tenant_id="tenant_2")
        foreign_id = decode_access_token(foreign).jti
        response = TestClient(app).delete(
            f"/auth/sessions/{foreign_id}", headers={"Authorization": f"Bearer {owner}"})
        assert response.status_code == 404
        assert decode_access_token(foreign).jti == foreign_id

    def test_revoke_others_preserves_current_and_invalidates_other_sessions(self):
        from fastapi.testclient import TestClient
        from api.main import app
        current = self._token(username="revoke-others")
        other = self._token(username="revoke-others")
        response = TestClient(app).post(
            "/auth/sessions/revoke-others", headers={"Authorization": f"Bearer {current}"})
        assert response.status_code == 200 and response.json()["revoked_count"] >= 1
        assert decode_access_token(current).jti
        with pytest.raises(AuthenticationError):
            decode_access_token(other)

    def test_revoke_all_invalidates_current_and_all_other_sessions(self):
        from fastapi.testclient import TestClient
        from api.main import app
        current = self._token(username="revoke-all")
        other = self._token(username="revoke-all")
        response = TestClient(app).post(
            "/auth/sessions/revoke-all", headers={"Authorization": f"Bearer {current}"})
        assert response.status_code == 200 and response.json()["revoked_count"] >= 2
        with pytest.raises(AuthenticationError):
            decode_access_token(current)
        with pytest.raises(AuthenticationError):
            decode_access_token(other)

    def test_api_key_cannot_manage_jwt_sessions(self):
        from fastapi.testclient import TestClient
        from api.main import app
        response = TestClient(app).get("/auth/sessions", headers={"X-API-Key": "demo-api-key-tenant1"})
        assert response.status_code == 400



class TestLiveJWTAuthorization:
    def test_role_changes_take_effect_without_reissuing_token(self):
        from uuid import uuid4
        from fastapi.testclient import TestClient
        from api.main import app
        from core import db

        suffix = uuid4().hex[:12]
        username = f"live-role-{suffix}"
        tenant_id = f"live_role_{suffix}"
        db.create_user(username, "live-role-password", tenant_id, ["user"])
        login = TestClient(app).post(
            "/auth/login",
            json={"username": username, "password": "live-role-password"},
        )
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        with db.get_conn() as conn:
            conn.execute("UPDATE users SET roles = ? WHERE username = ?", ("admin", username))
        promoted = TestClient(app).get("/auth/api-keys", headers=headers)
        assert promoted.status_code == 200

        with db.get_conn() as conn:
            conn.execute("UPDATE users SET roles = ? WHERE username = ?", ("user", username))
        demoted = TestClient(app).get("/auth/api-keys", headers=headers)
        assert demoted.status_code == 403

    def test_deactivated_account_cannot_use_existing_token(self):
        from uuid import uuid4
        from fastapi.testclient import TestClient
        from api.main import app
        from core import db

        suffix = uuid4().hex[:12]
        username = f"live-disabled-{suffix}"
        tenant_id = f"live_disabled_{suffix}"
        db.create_user(username, "disabled-password", tenant_id, ["user"])
        client = TestClient(app)
        login = client.post(
            "/auth/login",
            json={"username": username, "password": "disabled-password"},
        )
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        with db.get_conn() as conn:
            conn.execute("UPDATE users SET is_active = 0 WHERE username = ?", (username,))
        response = client.get("/ab/stats", headers=headers)
        assert response.status_code == 401
