"""Fayaka loyalty engine: member management, accrual, tiers, redemption."""
import json
import sqlite3
from datetime import date, timedelta


def tier_for_points(points, rules):
    """Determine tier from points using tier-threshold rules."""
    tier_rules = [r for r in rules if str(r.get('rule_type') or '').lower() == 'tier']
    tier_rules.sort(key=lambda r: int(r.get('priority') or 100))
    current = 'member'
    for r in tier_rules:
        try:
            threshold = int(float(r.get('min_points') or r.get('min_spend') or 0))
        except Exception:
            threshold = 0
        if points >= threshold:
            current = r.get('tier') or current
    return current


def accrue(conn, tenant_id, member_id, spend, booking_id=None, reference=None):
    """Accrue points for a booking spend. Returns (points_awarded, new_balance, tier)."""
    from db import q, now_iso
    member = q(conn, "SELECT * FROM loyalty_members WHERE id=? AND tenant_id=?", (member_id, tenant_id), one=True)
    if not member or str(member.get('status') or 'active').lower() != 'active':
        return 0, 0, None
    rules = q(conn, "SELECT * FROM loyalty_rules WHERE tenant_id=? AND status='active' AND rule_type='accrual' ORDER BY priority, id", (tenant_id,))
    points = 0
    for r in rules:
        try:
            min_spend = float(r.get('min_spend') or 0)
        except Exception:
            min_spend = 0
        if spend < min_spend:
            continue
        try:
            rate = float(r.get('points_per_currency') or 1)
        except Exception:
            rate = 1
        points += int(round(spend * rate))
        break
    if points <= 0:
        return 0, int(member.get('points_balance') or 0), member.get('tier')
    expiry = (date.today() + timedelta(days=365)).isoformat()
    conn.execute("""INSERT INTO loyalty_transactions(tenant_id,member_id,tx_type,points,description,reference,booking_id,expires_at,created_at)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
                 (tenant_id, member_id, 'accrual', points, f'Accrual on booking {reference or booking_id or ""}',
                  reference, booking_id, expiry, now_iso()))
    new_balance = int(member.get('points_balance') or 0) + points
    lifetime = int(member.get('lifetime_points') or 0) + points
    all_rules = q(conn, "SELECT * FROM loyalty_rules WHERE tenant_id=? AND status='active'", (tenant_id,))
    tier = tier_for_points(lifetime, all_rules)
    conn.execute("UPDATE loyalty_members SET points_balance=?,lifetime_points=?,tier=?,updated_at=? WHERE id=? AND tenant_id=?",
                 (new_balance, lifetime, tier, now_iso(), member_id, tenant_id))
    return points, new_balance, tier


def redeem(conn, tenant_id, member_id, points, description='Redemption'):
    """Redeem points. Returns (ok, message, new_balance)."""
    from db import q, now_iso
    member = q(conn, "SELECT * FROM loyalty_members WHERE id=? AND tenant_id=?", (member_id, tenant_id), one=True)
    if not member:
        return False, 'Member not found', 0
    balance = int(member.get('points_balance') or 0)
    if int(points) <= 0 or int(points) > balance:
        return False, 'Invalid or insufficient points', balance
    new_balance = balance - int(points)
    conn.execute("""INSERT INTO loyalty_transactions(tenant_id,member_id,tx_type,points,description,created_at)
                    VALUES (?,?,?,?,?,?)""",
                 (tenant_id, member_id, 'redemption', -int(points), description, now_iso()))
    conn.execute("UPDATE loyalty_members SET points_balance=?,updated_at=? WHERE id=? AND tenant_id=?",
                 (new_balance, now_iso(), member_id, tenant_id))
    return True, 'Redeemed', new_balance


def member_for_booking(conn, tenant_id, booking):
    """Find a loyalty member matching a booking's customer_id or contact email."""
    from db import q
    if booking.get('customer_id'):
        m = q(conn, "SELECT * FROM loyalty_members WHERE tenant_id=? AND customer_id=? AND status='active' LIMIT 1",
              (tenant_id, booking.get('customer_id')), one=True)
        if m:
            return m
    email = booking.get('contact_email') or booking.get('email')
    if email:
        m = q(conn, "SELECT * FROM loyalty_members WHERE tenant_id=? AND lower(email)=lower(?) AND status='active' LIMIT 1",
              (tenant_id, email), one=True)
        if m:
            return m
    return None


def accrue_for_booking(conn, tenant_id, booking, total_amount):
    """Accrue points for a booking if a matching loyalty member exists."""
    member = member_for_booking(conn, tenant_id, booking)
    if not member:
        return None
    return accrue(conn, tenant_id, member['id'], float(total_amount or 0),
                  booking_id=booking.get('id'), reference=booking.get('pnr'))


def member_summary(conn, tenant_id, member_id):
    from db import q
    member = q(conn, "SELECT * FROM loyalty_members WHERE id=? AND tenant_id=?", (member_id, tenant_id), one=True)
    if not member:
        return None
    txns = q(conn, "SELECT * FROM loyalty_transactions WHERE tenant_id=? AND member_id=? ORDER BY id DESC LIMIT 50", (tenant_id, member_id))
    return {'member': member, 'transactions': txns}


def points_to_currency(conn, tenant_id, points):
    from db import q
    rules = q(conn, "SELECT redemption_rate FROM loyalty_rules WHERE tenant_id=? AND status='active' AND rule_type='redemption' ORDER BY priority, id LIMIT 1", (tenant_id,))
    rate = float(rules[0].get('redemption_rate') or 0.01) if rules else 0.01
    return round(float(points) * rate, 2)
