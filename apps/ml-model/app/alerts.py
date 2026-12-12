"""Alert dispatch: SMTP email and/or a Slack-compatible webhook, configured by environment."""
import html
import logging
import os
import smtplib
import ssl
import time
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import Optional

import requests

log = logging.getLogger("ml-engine.alerts")

SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "465"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
ALERT_EMAIL_TO = os.getenv("ALERT_EMAIL_TO", "")
ALERT_WEBHOOK_URL = os.getenv("ALERT_WEBHOOK_URL", "")
ALERT_MIN_SEVERITY = os.getenv("ALERT_MIN_SEVERITY", "high").lower()
DASHBOARD_URL = os.getenv("DASHBOARD_URL", "http://localhost:8501")

history: list = []  # recent dispatch attempts, newest first


def email_enabled() -> bool:
    return bool(SMTP_USER and SMTP_PASSWORD and ALERT_EMAIL_TO)


def status() -> dict:
    return {
        "email": {"enabled": email_enabled(), "to": ALERT_EMAIL_TO or None, "host": SMTP_HOST},
        "webhook": {"enabled": bool(ALERT_WEBHOOK_URL)},
        "min_severity": ALERT_MIN_SEVERITY,
        "recent": history[:20],
    }


def _record(channel: str, subject: str, ok: bool, error: Optional[str] = None) -> None:
    history.insert(0, {"time": time.time(), "channel": channel, "subject": subject, "ok": ok, "error": error})
    del history[50:]


def _send_email(subject: str, text: str, html_body: str) -> None:
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, SMTP_USER, ALERT_EMAIL_TO
    msg.set_content(text)
    msg.add_alternative(html_body, subtype="html")
    ctx = ssl.create_default_context()
    if SMTP_PORT == 465:
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ctx, timeout=10) as s:
            s.login(SMTP_USER, SMTP_PASSWORD)
            s.send_message(msg)
    else:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as s:
            s.starttls(context=ctx)
            s.login(SMTP_USER, SMTP_PASSWORD)
            s.send_message(msg)


def notify(incident: dict, kind: str = "opened") -> None:
    """Send an incident notification on every configured channel. Never raises."""
    sev = incident["severity"].upper()
    subject = f"[AIOps][{sev}] {incident['title']} ({kind})"
    when = datetime.fromtimestamp(incident["opened_at"], timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    lines = [
        f"Incident #{incident['id']}: {incident['title']}",
        f"Severity: {sev}   Confidence: {incident.get('confidence', 0):.0%}   Opened: {when}",
        "", "Evidence:", *[f"  - {e}" for e in incident.get("evidence", [])],
        "", f"Suggested action: {incident.get('action', '')}", "", f"Dashboard: {DASHBOARD_URL}",
    ]
    text = "\n".join(lines)
    colour = {"CRITICAL": "#dc2626", "HIGH": "#ea580c"}.get(sev, "#ca8a04")
    html_body = f"""<div style="font-family:system-ui,sans-serif;max-width:560px">
      <div style="border-left:4px solid {colour};padding:4px 12px">
        <div style="color:{colour};font-weight:600;font-size:12px">{sev} · incident #{incident['id']} {kind}</div>
        <h2 style="margin:4px 0 8px">{html.escape(incident['title'])}</h2>
        <div style="color:#555;font-size:13px">Confidence {incident.get('confidence', 0):.0%} · opened {when}</div>
      </div>
      <h4>Evidence</h4><ul>{''.join(f'<li>{html.escape(e)}</li>' for e in incident.get('evidence', []))}</ul>
      <h4>Suggested action</h4><p>{html.escape(incident.get('action', ''))}</p>
      <p><a href="{DASHBOARD_URL}">Open dashboard</a></p></div>"""

    if email_enabled():
        try:
            _send_email(subject, text, html_body)
            _record("email", subject, True)
        except Exception as exc:  # smtplib raises many unrelated types
            log.error("Email alert failed: %s", exc)
            _record("email", subject, False, str(exc))
    if ALERT_WEBHOOK_URL:
        try:
            requests.post(ALERT_WEBHOOK_URL, json={"text": f"*{subject}*\n{text}"}, timeout=5).raise_for_status()
            _record("webhook", subject, True)
        except requests.RequestException as exc:
            log.error("Webhook alert failed: %s", exc)
            _record("webhook", subject, False, str(exc))
    if not email_enabled() and not ALERT_WEBHOOK_URL:
        _record("none", subject, False, "No alert channel configured")
