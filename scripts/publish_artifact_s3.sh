#!/usr/bin/env bash
# Publish a checksummed backup or audit checkpoint to an encrypted S3 bucket.
set -Eeuo pipefail
umask 077

: "${ARTIFACT_FILE:?Set ARTIFACT_FILE to the backup or checkpoint file}"
: "${S3_BUCKET:?Set S3_BUCKET to the destination bucket name}"

command -v aws >/dev/null 2>&1 || { echo "AWS CLI v2 is required." >&2; exit 127; }
command -v sha256sum >/dev/null 2>&1 || { echo "sha256sum is required." >&2; exit 127; }
[[ -f "$ARTIFACT_FILE" && -s "$ARTIFACT_FILE" ]] || {
  echo "ARTIFACT_FILE must exist and be non-empty: $ARTIFACT_FILE" >&2
  exit 1
}

artifact_dir="$(cd "$(dirname "$ARTIFACT_FILE")" && pwd)"
artifact_name="$(basename "$ARTIFACT_FILE")"
checksum_name="$artifact_name.sha256"
checksum_file="$artifact_dir/$checksum_name"
[[ -f "$checksum_file" && -s "$checksum_file" ]] || {
  echo "Missing checksum sidecar: $checksum_file" >&2
  exit 1
}
(
  cd "$artifact_dir"
  sha256sum --check "$checksum_name"
)

sse="${S3_SSE:-AES256}"
case "$sse" in
  AES256|aws:kms) ;;
  *) echo "S3_SSE must be AES256 or aws:kms." >&2; exit 2 ;;
esac
kms_args=()
if [[ -n "${S3_KMS_KEY_ID:-}" ]]; then
  [[ "$sse" == "aws:kms" ]] || {
    echo "S3_KMS_KEY_ID can only be used with S3_SSE=aws:kms." >&2
    exit 2
  }
  kms_args=(--sse-kms-key-id "$S3_KMS_KEY_ID")
fi

prefix="${S3_PREFIX:-saas-ai-risk-platform}"
prefix="${prefix#/}"
prefix="${prefix%/}"
if [[ -n "$prefix" ]]; then
  artifact_key="$prefix/$artifact_name"
else
  artifact_key="$artifact_name"
fi

upload_and_verify() {
  local source_file="$1" object_key="$2"
  local digest size destination remote_digest remote_size
  digest="$(sha256sum "$source_file" | awk '{print $1}')"
  size="$(wc -c < "$source_file" | tr -d ' ')"
  destination="s3://$S3_BUCKET/$object_key"

  aws s3 cp "$source_file" "$destination" \
    --only-show-errors --sse "$sse" \
    --metadata "sha256=$digest" "${kms_args[@]}"

  remote_digest="$(aws s3api head-object --bucket "$S3_BUCKET" --key "$object_key" \
    --query 'Metadata.sha256' --output text)"
  remote_size="$(aws s3api head-object --bucket "$S3_BUCKET" --key "$object_key" \
    --query 'ContentLength' --output text)"

  [[ "$remote_digest" == "$digest" ]] || {
    echo "Remote SHA-256 metadata mismatch for $destination" >&2
    return 1
  }
  [[ "$remote_size" == "$size" ]] || {
    echo "Remote object size mismatch for $destination" >&2
    return 1
  }
  printf 'Published and verified: %s (sha256=%s, bytes=%s)\n' "$destination" "$digest" "$size"
}

upload_and_verify "$ARTIFACT_FILE" "$artifact_key"
upload_and_verify "$checksum_file" "$artifact_key.sha256"
