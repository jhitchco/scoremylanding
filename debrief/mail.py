"""Sending email over SMTP (SendGrid on Railway: host smtp.sendgrid.net, user "apikey").

SMTP_HOST (default smtp.gmail.com), SMTP_PORT (465, implicit TLS), SMTP_USER, SMTP_PASS,
SMTP_FROM (defaults to SMTP_USER). Never logs an address.
"""

import os
import smtplib
from email.message import EmailMessage


def config(env=None):
    env = os.environ if env is None else env
    cfg = {"host": env.get("SMTP_HOST") or "smtp.gmail.com", "port": int(env.get("SMTP_PORT") or 465),
           "user": env.get("SMTP_USER"), "pass": env.get("SMTP_PASS")}
    cfg["from"] = env.get("SMTP_FROM") or cfg["user"]
    cfg["live"] = bool(cfg["user"] and cfg["pass"])
    return cfg


def send(parts, to, cfg, unsubscribe=None):
    """parts: {subject, text, html}. to: list of addresses. unsubscribe: a URL for the
    List-Unsubscribe header, so mail clients show their own unsubscribe button."""
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = parts["subject"], cfg["from"], ", ".join(to)
    if unsubscribe:
        m["List-Unsubscribe"] = f"<{unsubscribe}>"
        m["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    m.set_content(parts["text"])
    if parts.get("html"):
        m.add_alternative(parts["html"], subtype="html")
    with smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=30) as s:
        s.login(cfg["user"], cfg["pass"])
        s.send_message(m)
