"""Multi-channel notification delivery for Fayaka PSS.

Delivers notifications via email (SMTP) and SMS (generic HTTP gateway),
with a persistent log in pss_notifications_sent. Never raises to callers.
"""
import json
import smtplib
import ssl
import sys
import urllib.parse
import urllib.request
from email.message import EmailMessage


def _integration_config(conn, tenant_id, provider):
    try:
        from db import q
        row = q(conn, "SELECT config_json FROM integrations WHERE tenant_id=? AND provider=? LIMIT 1",
                (tenant_id, provider), one=True)
        if not row:
            return {}
        cfg = row.get('config_json') or {}
        return json.loads(cfg) if isinstance(cfg, str) else dict(cfg)
    except Exception:
        return {}


def send_email(conn, tenant_id, recipient, subject, body, html=None, attachment=None, filename=None):
    cfg = _integration_config(conn, tenant_id, 'smtp')
    host = cfg.get('host') or cfg.get('smtp_host')
    port = int(cfg.get('port') or cfg.get('smtp_port') or 587)
    user = cfg.get('user') or cfg.get('username')
    password = cfg.get('password')
    from_email = cfg.get('from_email') or user
    if not host or not from_email or not recipient:
        return False, 'SMTP not configured'
    try:
        msg = EmailMessage()
        msg['Subject'] = subject or 'Notification'
        msg['From'] = from_email
        msg['To'] = recipient
        msg.set_content(body or '')
        if html:
            msg.add_alternative(html, subtype='html')
        if attachment:
            msg.add_attachment(attachment, maintype='application', subtype='pdf', filename=filename or 'document.pdf')
        with smtplib.SMTP(host, port, timeout=20) as server:
            server.starttls(context=ssl.create_default_context())
            if user and password:
                server.login(user, password)
            server.send_message(msg)
        return True, None
    except Exception as exc:
        print('SMTP error:', exc, file=sys.stderr)
        return False, str(exc)


def send_sms(conn, tenant_id, recipient, body):
    cfg = _integration_config(conn, tenant_id, 'sms')
    endpoint = cfg.get('endpoint') or cfg.get('api_url')
    if not endpoint or not recipient or not body:
        return False, 'SMS gateway not configured'
    # Generic JSON gateway: {"to": ..., "message": ...} with optional auth key header
    try:
        payload = json.dumps({
            'to': recipient,
            'message': body,
            'text': body,
            'phone': recipient,
        }).encode('utf-8')
        headers = {'Content-Type': 'application/json'}
        api_key = cfg.get('api_key') or cfg.get('token')
        if api_key:
            headers['Authorization'] = 'Bearer ' + api_key
        req = urllib.request.Request(endpoint, data=payload, headers=headers, method='POST')
        with urllib.request.urlopen(req, timeout=15) as resp:
            status = getattr(resp, 'status', 200)
            return (200 <= status < 300), None
    except Exception as exc:
        print('SMS error:', exc, file=sys.stderr)
        return False, str(exc)


def deliver(conn, tenant_id, channel, recipient, subject, body, html=None,
            attachment=None, filename=None, source='system', ref=None):
    """Deliver via channel, log result, return (ok, status, error)."""
    from db import q, now_iso
    channel = (channel or 'log').lower()
    error = None
    ok = False
    if channel == 'email':
        ok, error = send_email(conn, tenant_id, recipient, subject, body, html, attachment, filename)
    elif channel in ('sms', 'whatsapp'):
        ok, error = send_sms(conn, tenant_id, recipient, body)
    else:
        ok = True  # log-only
    status = 'sent' if ok else ('logged' if channel == 'log' else 'failed')
    try:
        conn.execute("""INSERT INTO pss_notifications_sent(tenant_id,channel,recipient,subject,body,status,created_at)
                        VALUES (?,?,?,?,?,?,?)""",
                     (tenant_id, channel, recipient, subject, body, status, now_iso()))
    except Exception:
        pass
    return ok, status, error


def deliver_best_effort(conn, tenant_id, contact_email, contact_phone, subject, body, **kwargs):
    """Try email then SMS based on available contacts; log either way."""
    if contact_email:
        return deliver(conn, tenant_id, 'email', contact_email, subject, body, **kwargs)
    if contact_phone:
        return deliver(conn, tenant_id, 'sms', contact_phone, subject, body, **kwargs)
    return deliver(conn, tenant_id, 'log', None, subject, body, **kwargs)
