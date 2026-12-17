"""Production configuration safety checks."""
import os
from pathlib import Path
import subprocess
import sys


def test_production_environment_name_is_normalized_before_secret_validation():
    repository_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment["APP_ENV"] = " Production "
    environment.pop("JWT_SECRET_KEY", None)
    environment.pop("PRODUCT_QR_SIGNING_KEY", None)

    result = subprocess.run(
        [sys.executable, "-c", "import core.config"],
        capture_output=True,
        text=True,
        env=environment,
        cwd=repository_root,
        check=False,
    )

    assert result.returncode != 0
    assert "JWT_SECRET_KEY environment variable must be set in production" in result.stderr
