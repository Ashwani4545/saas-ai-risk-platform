"""SMTP delivery worker for the tenant-scoped product-alert outbox.

Run separately from the API with: python -m notifications.worker
"""
import argparse
import smtplib
import ssl
import time
from email.message import EmailMessage
from typing import Callable, Dict, Any

from core import db
from core.config import (
    SMTP_FROM_EMAIL,
    SMTP_HOST,
    SMTP_PASSWORD,
    SMTP_PORT,
    SMTP_TIMEOUT_SECONDS,
    SMTP_USE_TLS,
    SMTP_USERNAME,
)


def send_alert_email(recipient: str, payload: Dict[str, Any]) -> None:
    """Send one alert email using operator-managed SMTP configuration."""
    if not SMTP_HOST or not SMTP_FROM_EMAIL:
        raise RuntimeError("SMTP_HOST and SMTP_FROM_EMAIL must be configured")
    if not SMTP_USE_TLS:
        raise RuntimeError("SMTP_USE_TLS must be true; plaintext SMTP is not supported")
    if SMTP_PASSWORD and not SMTP_USERNAME:
        raise RuntimeError("SMTP_USERNAME is required when SMTP_PASSWORD is set")
    if SMTP_USERNAME and not SMTP_USE_TLS:
        raise RuntimeError("SMTP authentication requires SMTP_USE_TLS=true")

    message = EmailMessage()
    message["Subject"] = (
        f"[{str(payload.get('severity', 'high')).upper()}] "
        f"Product authenticity alert: {payload.get('serial', 'unknown serial')}"
    )
    message["From"] = SMTP_FROM_EMAIL
    message["To"] = recipient
    message.set_content(
        "A product authenticity risk alert requires review.\n\n"
        f"Serial: {payload.get('serial', 'N/A')}\n"
        f"Alert type: {payload.get('alert_type', 'N/A')}\n"
        f"Severity: {payload.get('severity', 'N/A')}\n"
        f"Risk score: {payload.get('risk_score', 'N/A')}\n"
        f"Message: {payload.get('message', 'N/A')}\n"
        f"Occurrences: {payload.get('occurrence_count', 1)}\n"
        f"Alert ID: {payload.get('alert_id', 'N/A')}\n"
    )

    with smtplib.SMTP(
        SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT_SECONDS
    ) as client:
        client.starttls(context=ssl.create_default_context())
        if SMTP_USERNAME:
            client.login(SMTP_USERNAME, SMTP_PASSWORD)
        client.send_message(message)


def process_notification_batch(
    sender: Callable[[str, Dict[str, Any]], None] = send_alert_email,
    batch_size: int = 20,
) -> int:
    """Deliver one batch and persist success/retry/dead-letter outcomes."""
    claimed = db.claim_pending_product_alert_notifications(limit=batch_size)
    for item in claimed:
        try:
            recipient = item.get("email_recipient")
            if not recipient:
                raise RuntimeError("No email_recipient configured for this tenant")
            sender(recipient, item["payload"])
        except Exception as exc:
            db.mark_product_alert_notification_failed(
                item["id"], item["attempts"], str(exc)
            )
        else:
            db.mark_product_alert_notification_sent(item["id"], item["attempts"])
    return len(claimed)


def run_worker(poll_interval: float = 5.0, batch_size: int = 20) -> None:
    """Poll indefinitely; use a process supervisor to restart unexpected exits."""
    if poll_interval < 0.5:
        raise ValueError("poll_interval must be at least 0.5 seconds")
    db.init_db()
    while True:
        processed = process_notification_batch(batch_size=batch_size)
        if processed == 0:
            time.sleep(poll_interval)


def main() -> None:
    parser = argparse.ArgumentParser(description="Product alert email delivery worker")
    parser.add_argument("--poll-interval", type=float, default=5.0)
    parser.add_argument("--batch-size", type=int, default=20)
    args = parser.parse_args()
    run_worker(poll_interval=args.poll_interval, batch_size=args.batch_size)


if __name__ == "__main__":
    main()
