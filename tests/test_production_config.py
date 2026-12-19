"""Production configuration must never seed built-in demo credentials."""
import os
import subprocess
import sys


def _import_config_with_seed_setting(seed_demo_data):
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + os.pathsep + os.environ.get("PYTHONPATH", ""),
        "APP_ENV": "production",
        "JWT_SECRET_KEY": "test-jwt-secret-that-is-long-enough",
        "PRODUCT_QR_SIGNING_KEY": "test-product-qr-signing-key-that-is-long-enough",
        "PUBLIC_VERIFICATION_BASE_URL": "https://verify.example.com",
        "CORS_ORIGINS": "https://app.example.com",
        "SEED_DEMO_DATA": seed_demo_data,
    }
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return subprocess.run(
        [sys.executable, "-c", "import core.config"],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_production_rejects_demo_data_seeding():
    result = _import_config_with_seed_setting("true")

    assert result.returncode != 0
    assert "SEED_DEMO_DATA cannot be enabled in production" in result.stderr


def test_production_allows_demo_data_seeding_to_be_disabled():
    result = _import_config_with_seed_setting("false")

    assert result.returncode == 0, result.stderr
