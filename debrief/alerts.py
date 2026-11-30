"""Landing alerts people sign up for on the site (SML-11).

Double opt-in: the site stores a pending signup and emails a confirmation link; only a
confirmed signup gets post-flight emails, and every email carries its own unsubscribe link.
Everything lives in the private Bucket, never in the public files:

  alerts/pending/<token>.json   {tail, pid, email, at}       expires after PENDING_S
  alerts/subs/<token>.json      {tail, pid, email, at, confirmed}

The token is random and is the only handle on a signup, so a link can confirm or remove
exactly one subscription. Logs never print an address.
"""

import html
import json
import re
import secrets
import time

PENDING = "alerts/pending/"
SUBS = "alerts/subs/"
PENDING_S = 2 * 86400
EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")


def clean_email(email):
    """The address, trimmed and lowercased, or None if it isn't a plain address."""
    e = (email or "").strip()
    if len(e) > 254 or not EMAIL_RE.match(e):
        return None
    return e.lower()


def _put(s3, bucket, key, obj):
    s3.put_object(Bucket=bucket, Key=key, Body=json.dumps(obj).encode(), ContentType="application/json")


def _get(s3, bucket, key):
    try:
        return json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read())
    except Exception as e:
        code = getattr(e, "response", {}).get("Error", {}).get("Code")
        if code in ("NoSuchKey", "404", "NotFound"):
            return None
        raise


def _keys(s3, bucket, prefix):
    from .bucket import list_keys
    return list_keys(s3, bucket, prefix)


def subscriptions(s3, bucket):
    """Every confirmed signup: [{token, tail, pid, email}]."""
    out = []
    for key in _keys(s3, bucket, SUBS):
        rec = _get(s3, bucket, key)
        if rec:
            out.append({**rec, "token": key[len(SUBS):-len(".json")]})
    return out


def signup(s3, bucket, tail, pid, email, now=None):
    """Store a pending signup. Returns its token, or None if this address already gets
    this aircraft (no second confirmation email)."""
    now = time.time() if now is None else now
    if any(s["email"] == email and s["tail"] == tail for s in subscriptions(s3, bucket)):
        return None
    token = secrets.token_urlsafe(24)
    _put(s3, bucket, PENDING + token + ".json", {"tail": tail, "pid": pid, "email": email, "at": int(now)})
    return token


def confirm(s3, bucket, token, now=None):
    """Turn a pending signup into a subscription. Returns it, or None if the link is unknown
    or expired. Confirming twice is fine (returns the existing subscription)."""
    now = time.time() if now is None else now
    if not TOKEN_RE.match(token or ""):
        return None
    done = _get(s3, bucket, SUBS + token + ".json")
    if done:
        return done
    rec = _get(s3, bucket, PENDING + token + ".json")
    if not rec:
        return None
    s3.delete_object(Bucket=bucket, Key=PENDING + token + ".json")
    if now - rec["at"] > PENDING_S:
        return None
    sub = {**rec, "confirmed": int(now)}
    _put(s3, bucket, SUBS + token + ".json", sub)
    return {**sub, "new": True}


def unsubscribe(s3, bucket, token):
    """Remove one subscription (or a pending signup). Returns it, or None."""
    if not TOKEN_RE.match(token or ""):
        return None
    for prefix in (SUBS, PENDING):
        rec = _get(s3, bucket, prefix + token + ".json")
        if rec:
            s3.delete_object(Bucket=bucket, Key=prefix + token + ".json")
            return {**rec, "confirmed": rec.get("confirmed") if prefix == SUBS else None}
    return None


def owner_notice(event, sub, total, site):
    """The short email to the site owner when someone confirms or stops alerts."""
    verb = "signed up for" if event == "signup" else "unsubscribed from"
    line = f"{sub['email']} {verb} landing alerts for {sub['tail']}."
    text = (f"{line}\n\nConfirmed alert signups now: {total}.\n\n"
            f"{site}?ac={sub['tail']}\n\nScore My Landing")
    body = (f'<!doctype html><html><body style="font-family:-apple-system,\'Segoe UI\',Arial,sans-serif;color:#17212C">'
            f'<p style="font-size:15px">{html.escape(line)}</p>'
            f'<p style="font-size:14px;color:#4B5866">Confirmed alert signups now: {total}.</p>'
            f'<p><a href="{html.escape(site, quote=True)}?ac={html.escape(sub["tail"], quote=True)}">'
            f'Open {html.escape(sub["tail"])}</a></p></body></html>')
    subject = f"Score My Landing: {sub['email']} {verb} {sub['tail']} alerts"
    return {"subject": subject, "text": text, "html": body}


def confirm_email(tail, link, site):
    t, h = html.escape(tail), html.escape(link, quote=True)
    text = (f"Confirm landing alerts for {tail}\n\nOpen this link to get an email after each scored landing "
            f"of {tail}:\n{link}\n\nIf you didn't ask for this, ignore this email and nothing will be sent.\n\n"
            f"Score My Landing, {site}")
    body = (f'<!doctype html><html><body style="margin:0;background:#F5F7F6;font-family:-apple-system,\'Segoe UI\',Arial,sans-serif">'
            f'<table width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:20px 12px">'
            f'<table width="100%" cellpadding="0" cellspacing="0" style="max-width:560px;background:#FFFFFF;border:1px solid #D5DCE1">'
            f'<tr><td style="padding:20px 22px;color:#17212C">'
            f'<div style="font-size:13px;color:#4B5866;font-weight:600;letter-spacing:.04em">SCORE MY LANDING</div>'
            f'<h1 style="font-size:24px;margin:6px 0 10px">Confirm landing alerts for {t}</h1>'
            f'<p style="font-size:15px">You asked for an email after each scored landing of {t}.</p>'
            f'<p style="margin:18px 0"><a href="{h}" style="background:#17212C;color:#FFFFFF;padding:10px 16px;'
            f'text-decoration:none;font-weight:600">Confirm alerts</a></p>'
            f'<p style="font-size:13px;color:#4B5866">If you didn\'t ask for this, ignore this email and nothing will be sent.</p>'
            f'</td></tr></table></td></tr></table></body></html>')
    return {"subject": f"Confirm landing alerts for {tail}", "text": text, "html": body}
