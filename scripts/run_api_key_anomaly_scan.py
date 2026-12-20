"""Scheduled tenant-scoped API-key anomaly scan."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import db


def main() -> int:
    if not os.getenv("DATABASE_URL", "").startswith(("postgres://", "postgresql://")):
        raise RuntimeError("Scheduled anomaly scans require a PostgreSQL DATABASE_URL")
    db.init_db()
    with db.get_conn() as conn:
        tenants = conn.execute("SELECT tenant_id FROM tenants ORDER BY tenant_id").fetchall()
    all_alerts = []
    for row in tenants:
        all_alerts.extend(db.evaluate_api_key_anomalies(row["tenant_id"], window_minutes=60, limit=100))
    summary_lines = []
    for alert in all_alerts[:20]:
        summary_lines.append(
            "- {0}: {1} (tenant `{2}`, key fingerprint `{3}`)".format(
                alert["severity"].upper(), alert["alert_type"],
                alert["tenant_id"], alert["key_fingerprint"],
            )
        )
    summary = " | ".join(summary_lines) if summary_lines else "No new anomaly alerts."
    output_path = os.getenv("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output:
            output.write("new_alert_count={0}".format(len(all_alerts)) + chr(10))
            output.write("alert_summary<<EOF" + chr(10) + summary + chr(10) + "EOF" + chr(10))
    print(json.dumps({
        "status": "ok",
        "tenants_scanned": len(tenants),
        "new_alert_count": len(all_alerts),
        "alerts": [{
            "tenant_id": a["tenant_id"],
            "key_fingerprint": a["key_fingerprint"],
            "alert_type": a["alert_type"],
            "severity": a["severity"],
        } for a in all_alerts],
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print("Scheduled API-key anomaly scan failed: {0}".format(type(exc).__name__), file=sys.stderr)
        raise SystemExit(1)
