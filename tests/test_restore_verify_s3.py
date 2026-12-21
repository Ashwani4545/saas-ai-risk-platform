"""Tests for downloading and restoring a checksummed S3 backup."""
import hashlib
import os
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "restore_verify_s3.sh"


def _setup(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls.txt"
    aws = bin_dir / "aws"
    aws.write_text(
        """#!/usr/bin/env python3
import os, shutil, sys
args = sys.argv[1:]
with open(os.environ["MOCK_CALLS"], "a", encoding="utf-8") as out:
    out.write(" ".join(args) + "\\n")
if args[:2] != ["s3", "cp"]:
    raise SystemExit("unexpected AWS command")
source, destination = args[2], args[3]
name = source.rsplit("/", 1)[-1]
shutil.copyfile(os.path.join(os.environ["MOCK_OBJECTS"], name), destination)
""",
        encoding="utf-8",
    )
    aws.chmod(0o755)
    pg_restore = bin_dir / "pg_restore"
    pg_restore.write_text(
        """#!/usr/bin/env python3
import os, sys
with open(os.environ["MOCK_CALLS"], "a", encoding="utf-8") as out:
    out.write("pg_restore " + " ".join(sys.argv[1:]) + "\\n")
if "--list" in sys.argv:
    raise SystemExit(0)
raise SystemExit(0)
""",
        encoding="utf-8",
    )
    pg_restore.chmod(0o755)
    objects = tmp_path / "objects"
    objects.mkdir()
    dump = b"mock pg custom archive"
    (objects / "nightly.dump").write_bytes(dump)
    (objects / "nightly.dump.sha256").write_text(
        f"{hashlib.sha256(dump).hexdigest()}  nightly.dump\n", encoding="utf-8"
    )
    env = os.environ.copy()
    env.update(
        {
            "PATH": str(bin_dir) + os.pathsep + env.get("PATH", ""),
            "MOCK_CALLS": str(calls),
            "MOCK_OBJECTS": str(objects),
            "S3_BUCKET": "private-backups",
            "S3_OBJECT_KEY": "risk-platform/nightly.dump",
            "RESTORE_DATABASE_URL": "postgresql://localhost/disposable",
        }
    )
    return objects, calls, env


def test_downloads_both_objects_checks_checksum_and_restores(tmp_path):
    _, calls, env = _setup(tmp_path)
    result = subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    recorded = calls.read_text(encoding="utf-8")
    assert "s3://private-backups/risk-platform/nightly.dump" in recorded
    assert "s3://private-backups/risk-platform/nightly.dump.sha256" in recorded
    assert "pg_restore --exit-on-error" in recorded
    assert "restore completed" in result.stdout


def test_rejects_tampered_s3_backup_before_restore(tmp_path):
    objects, calls, env = _setup(tmp_path)
    (objects / "nightly.dump").write_bytes(b"tampered archive")
    result = subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert "FAILED" in result.stdout
    assert "pg_restore --exit-on-error" not in calls.read_text(encoding="utf-8")


def test_rejects_unsafe_object_key(tmp_path):
    _, calls, env = _setup(tmp_path)
    env["S3_OBJECT_KEY"] = "../nightly.dump"
    result = subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    recorded = calls.read_text(encoding="utf-8") if calls.exists() else ""
    assert "aws " not in recorded
