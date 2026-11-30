"""Fayaka fare engine: fare families, rules, dynamic pricing.

Computes a fare for a flight/date/POS/cabin using:
- base fare from pss_flights
- fare rules (advance purchase, load factor, POS, day of week)
- fare family multipliers
"""
from datetime import date, datetime


def _parse_date(value):
    try:
        return datetime.strptime(str(value)[:10], '%Y-%m-%d').date()
    except Exception:
        return None


def compute_fare(conn, tenant_id, flight, cabin='Y', pos='WEB', flight_date=None,
                 fare_family=None, members=None):
    """Return a fare quote dict with breakdown."""
    from db import q
    base = float(flight.get('base_fare') or 250)
    cur = flight.get('currency') or 'USD'
    fdate = _parse_date(flight_date or flight.get('flight_date'))
    days_to_departure = None
    if fdate:
        days_to_departure = (fdate - date.today()).days

    # Load factor from inventory
    cap = int(flight.get('total_seats') or 1)
    committed = 0
    try:
        r = q(conn, "SELECT COUNT(*) n FROM pss_bookings WHERE tenant_id=? AND flight_id=? AND COALESCE(booking_status,'confirmed') NOT IN ('cancelled','refunded','void')",
              (tenant_id, flight['id']), one=True)
        committed = int((r or {}).get('n') or 0)
    except Exception:
        pass
    load = min(1.0, committed / cap) if cap else 0

    # Fare family multiplier
    family_multiplier = 1.0
    family = fare_family
    if not family:
        fam_rules = q(conn, """SELECT * FROM fare_rules WHERE tenant_id=? AND status='active' AND rule_type='family'
                               AND (cabin IS NULL OR cabin=? OR cabin='ALL') ORDER BY priority, id""", (tenant_id, cabin))
        if fam_rules:
            family = fam_rules[0]
    if family:
        try:
            family_multiplier = float(family.get('multiplier') or 1)
        except Exception:
            family_multiplier = 1.0

    # Dynamic rules (advance purchase, load, POS, day of week)
    adjustment = 0.0
    applied = []
    rules = q(conn, """SELECT * FROM fare_rules WHERE tenant_id=? AND status='active' AND rule_type='adjustment'
                       ORDER BY priority, id""", (tenant_id,))
    for r in rules:
        rtype = str(r.get('condition') or '').lower()
        value = float(r.get('value') or 0)
        ok = False
        if rtype == 'advance_purchase' and days_to_departure is not None:
            op = str(r.get('operator') or '>=')
            threshold = float(r.get('threshold') or 0)
            ok = (days_to_departure >= threshold) if op == '>=' else (days_to_departure <= threshold)
        elif rtype == 'load_factor':
            op = str(r.get('operator') or '>=')
            threshold = float(r.get('threshold') or 0.7)
            ok = (load >= threshold) if op == '>=' else (load <= threshold)
        elif rtype == 'pos':
            ok = str(r.get('pos') or 'ALL').upper() in ('ALL', str(pos or '').upper())
        elif rtype == 'day_of_week' and fdate:
            ok = str(fdate.weekday()) in str(r.get('days') or '').split(',')
        if ok:
            mode = str(r.get('mode') or 'percent')
            if mode == 'percent':
                adjustment += base * value / 100
            else:
                adjustment += value
            applied.append({'rule': r.get('rule_name'), 'value': value, 'mode': mode})

    fare = max(0, round((base * family_multiplier) + adjustment, 2))
    taxes = round(fare * 0.10, 2)
    total = round(fare + taxes, 2)
    return {
        'flight_no': flight.get('flight_no'),
        'flight_date': flight.get('flight_date'),
        'origin': flight.get('origin'),
        'destination': flight.get('destination'),
        'cabin': cabin,
        'pos': pos,
        'currency': cur,
        'base_fare': base,
        'family': (family or {}).get('name') if isinstance(family, dict) else None,
        'family_multiplier': family_multiplier,
        'load_factor': round(load, 3),
        'days_to_departure': days_to_departure,
        'adjustments': applied,
        'fare': fare,
        'taxes': taxes,
        'total': total,
    }


def seed_rules(conn, tenant_id):
    from db import now_iso
    defaults = [
        ('Economy Saver', 'family', 1.0, None, 'Y', 100),
        ('Economy Flex', 'family', 1.25, None, 'Y', 90),
        ('Business', 'family', 3.0, None, 'J', 80),
        ('First', 'family', 5.0, None, 'F', 70),
        ('Early bird discount', 'adjustment', -10, 'advance_purchase', None, 100),
        ('High load premium', 'adjustment', 15, 'load_factor', None, 90),
    ]
    ts = now_iso()
    for name, rtype, value, condition, cabin, prio in defaults:
        if not conn.execute("SELECT 1 FROM fare_rules WHERE tenant_id=? AND rule_name=?", (tenant_id, name)).fetchone():
            conn.execute("""INSERT INTO fare_rules(tenant_id,rule_name,rule_type,condition,value,cabin,operator,threshold,priority,status,created_at,updated_at)
                            VALUES (?,?,?,?,?,?,?,?,?,'active',?,?)""",
                         (tenant_id, name, rtype, condition or '', value, cabin or 'ALL',
                          '>=' if condition == 'advance_purchase' else ('>=' if condition == 'load_factor' else ''),
                          14 if condition == 'advance_purchase' else (0.7 if condition == 'load_factor' else 0),
                          prio, ts, ts))
    return len(defaults)
