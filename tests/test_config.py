"""Production configuration safety checks."""
import os
import subprocess
import sys


def test_production_environment_name_is_normalized_before_secret_validation():
    environment = os.environ.copy()
    environment["APP_ENV"] = " Production "
    environment.pop("JWT_SECRET_KEY", None)
    environment.pop("PRODUCT_QR_SIGNING_KEY", None)

    result = subprocess.run(
        [sys.executable, "-c", "import core.config"],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )

    assert result.returncode != 0
    assert "JWT_SECRET_KEY environment variable must be set in production" in result.stderr
