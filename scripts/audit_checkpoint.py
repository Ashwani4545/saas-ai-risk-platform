#!/usr/bin/env python3
"""Create, verify, or compare HMAC-signed audit checkpoints.

Keep checkpoint files outside the database host and preferably in immutable,
versioned object storage. The HMAC key must be stored separately from both.
"""
import argparse
import json
import os
import tempfile
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import db
from core.audit_checkpoint import (
    compare_checkpoint_prefixes, create_signed_checkpoint, verify_signed_checkpoint,
)


def _signing_key():
    key = os.getenv("AUDIT_CHECKPOINT_HMAC_KEY", "")
    if len(key.encode("utf-8")) < 32:
        raise SystemExit(
            "Set AUDIT_CHECKPOINT_HMAC_KEY to a random secret of at least 32 bytes."
        )
    return key


def _read_checkpoint(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _write_checkpoint(path, document):
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(document, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=destination.name + ".", suffix=".tmp", dir=str(destination.parent)
    )
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, destination)
        os.chmod(destination, 0o600)
    finally:
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)


def _verify_database_chains(tenant_ids):
    """Recompute every retained event hash before trusting stored chain heads."""
    for tenant_id in sorted(set(tenant_ids)):
        result = db.verify_security_audit_chain(tenant_id)
        if not result.get("valid"):
            event_id = result.get("first_invalid_event_id")
            raise SystemExit(
                f"Audit chain integrity check failed for tenant {tenant_id!r}; "
                f"first invalid event id: {event_id}."
            )


def _database_heads():
    """Read all tenant heads in one statement/snapshot."""
    with db.get_conn() as conn:
        rows = conn.execute(
            """SELECT tenant_id, COUNT(*) AS event_count,
                      (SELECT latest.event_hash
                       FROM security_audit_events AS latest
                       WHERE latest.tenant_id = events.tenant_id
                       ORDER BY latest.id DESC LIMIT 1) AS head_hash
               FROM security_audit_events AS events
               GROUP BY tenant_id ORDER BY tenant_id"""
        ).fetchall()
    return {
        row["tenant_id"]: {
            "event_count": int(row["event_count"]),
            "head_hash": row["head_hash"],
        }
        for row in rows
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="sign current tenant audit-chain heads")
    create.add_argument("--output", required=True, help="checkpoint JSON output path")
    verify = commands.add_parser("verify", help="verify a checkpoint signature offline")
    verify.add_argument("--input", required=True, help="checkpoint JSON path")
    compare = commands.add_parser("compare", help="verify signature and compare checkpoint with DB")
    compare.add_argument("--input", required=True, help="checkpoint JSON path")
    args = parser.parse_args()
    key = _signing_key()

    if args.command == "create":
        tenant_heads = _database_heads()
        _verify_database_chains(tenant_heads.keys())
        document = create_signed_checkpoint(
            tenant_heads, datetime.now(timezone.utc).isoformat(), key
        )
        _write_checkpoint(args.output, document)
        print("Signed audit checkpoint created:", args.output)
        print("Copy it to independent immutable/off-host storage.")
        return 0

    payload = verify_signed_checkpoint(_read_checkpoint(args.input), key)
    print("Checkpoint signature: valid")
    print("Checkpoint timestamp:", payload["created_at"])
    print("Tenants covered:", len(payload["tenants"]))
    if args.command == "compare":
        with db.get_conn() as conn:
            rows = conn.execute(
                """SELECT tenant_id, event_hash
                   FROM security_audit_events
                   ORDER BY tenant_id ASC, id ASC"""
            ).fetchall()
        _verify_database_chains(
            set(payload["tenants"]) | {row["tenant_id"] for row in rows}
        )
        valid, failures = compare_checkpoint_prefixes(payload["tenants"], rows)
        if not valid:
            print(json.dumps({"database_match": False, "failures": failures}, indent=2))
            return 1
        print("Database comparison: valid; every checkpointed chain remains an exact prefix.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
