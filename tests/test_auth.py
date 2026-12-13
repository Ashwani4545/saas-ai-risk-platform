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
