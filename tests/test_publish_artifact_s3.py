"""Tests for the S3 artifact publishing helper using a mocked AWS CLI."""
import hashlib
import json
import os
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "publish_artifact_s3.sh"


def _prepare(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state_file = tmp_path / "aws-state.json"
    fake_aws = bin_dir / "aws"
    fake_aws.write_text(
        """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
state_path = os.environ["AWS_MOCK_STATE"]
try:
    with open(state_path, encoding="utf-8") as handle:
        state = json.load(handle)
except FileNotFoundError:
    state = {}
if args[:2] == ["s3", "cp"]:
    source, destination = args[2], args[3]
    metadata = args[args.index("--metadata") + 1]
    digest = metadata.split("=", 1)[1]
    with open(source, "rb") as handle:
        size = len(handle.read())
    state[destination] = {"digest": digest, "size": str(size)}
    with open(state_path, "w", encoding="utf-8") as handle:
        json.dump(state, handle)
elif args[:2] == ["s3api", "head-object"]:
    bucket = args[args.index("--bucket") + 1]
    key = args[args.index("--key") + 1]
    uri = "s3://" + bucket + "/" + key
    field = args[args.index("--query") + 1]
    value = state[uri]["digest" if field == "Metadata.sha256" else "size"]
    print(value)
else:
    raise SystemExit("unexpected AWS CLI invocation: " + repr(args))
""",
        encoding="utf-8",
    )
    fake_aws.chmod(0o755)
    artifact = tmp_path / "nightly.dump"
    artifact.write_bytes(b"mock postgres backup bytes")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    (tmp_path / "nightly.dump.sha256").write_text(
        f"{digest}  nightly.dump\n", encoding="utf-8"
    )
    env = os.environ.copy()
    env.update(
        {
            "PATH": str(bin_dir) + os.pathsep + env.get("PATH", ""),
            "AWS_MOCK_STATE": str(state_file),
            "ARTIFACT_FILE": str(artifact),
            "S3_BUCKET": "example-backups",
            "S3_PREFIX": "risk-platform/nightly",
        }
    )
    return artifact, state_file, env


def test_uploads_artifact_and_checksum_and_verifies_remote_metadata(tmp_path):
    _, state_file, env = _prepare(tmp_path)
    result = subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert set(state) == {
        "s3://example-backups/risk-platform/nightly/nightly.dump",
        "s3://example-backups/risk-platform/nightly/nightly.dump.sha256",
    }
    assert "Published and verified" in result.stdout


def test_rejects_artifact_when_checksum_does_not_match(tmp_path):
    artifact, state_file, env = _prepare(tmp_path)
    artifact.write_bytes(b"tampered backup bytes")
    result = subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert "FAILED" in result.stdout
    assert not state_file.exists()
