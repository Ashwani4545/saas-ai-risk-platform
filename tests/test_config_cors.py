"""Regression tests for production CORS configuration validation."""
import os
import subprocess
import sys


def _import_config_with_cors(origins, credentials="false"):
    env = os.environ.copy()
    env.update({
        "SEED_DEMO_DATA": "false",
        "APP_ENV": "production",
        "JWT_SECRET_KEY": "test-jwt-secret-that-is-long-enough-for-production",
        "PRODUCT_QR_SIGNING_KEY": "test-product-signing-key-at-least-32-chars",
        "PUBLIC_VERIFICATION_BASE_URL": "https://verify.example.com",
        "CORS_ORIGINS": origins,
        "CORS_ALLOW_CREDENTIALS": credentials,
    })
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return subprocess.run(
        [sys.executable, "-c", "import core.config"],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_production_cors_rejects_wildcard_origin():
    result = _import_config_with_cors("*")
    assert result.returncode != 0
    assert "explicit origins in production" in result.stderr


def test_production_cors_rejects_non_https_origin():
    result = _import_config_with_cors("http://app.example.com")
    assert result.returncode != 0
    assert "HTTPS origins only" in result.stderr


def test_cors_rejects_wildcard_with_credentials():
    result = _import_config_with_cors("*", credentials="true")
    assert result.returncode != 0
    assert "cannot be true" in result.stderr


def test_production_cors_accepts_explicit_https_origins():
    result = _import_config_with_cors(
        "https://app.example.com,https://admin.example.com",
        credentials="true",
    )
    assert result.returncode == 0, result.stderr
