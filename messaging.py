import os
from datetime import datetime

from db import q


def _code(conn, tenant_id, flight=None):
    profile = q(conn, "SELECT iata_code FROM agency_profile WHERE tenant_id=?", (tenant_id,), one=True)
    return str((profile or {}).get('iata_code') or (flight or {}).get('airline_code') or 'UG').upper()[:3]


def _iata_name(name):
    parts = str(name or '').strip().split()
    if not parts:
        return '-'
    last = parts[-1]
    first = ' '.join(parts[:-1])
    return f"{last.upper()}/{first.upper()}" if first else last.upper()


def _flight(conn, tenant_id, flight_id):
    return q(conn, "SELECT * FROM pss_flights WHERE id=? AND tenant_id=?", (flight_id, tenant_id), one=True)


def _passengers(conn, tenant_id, flight_id):
    rows = q(conn, """SELECT c.checkin_no, c.pnr, c.passenger_name, c.seat_no, c.status, c.boarding_status,
                             b.doc_no, b.dob, b.gender, b.nationality, b.passport_no, b.passport_country,
                             b.passport_expiry, b.ticket_number, b.passenger_type, b.contact_email, b.contact_phone
                      FROM pss_checkins c
                      LEFT JOIN pss_bookings b ON b.id=c.booking_id AND b.tenant_id=c.tenant_id
                      WHERE c.tenant_id=? AND c.flight_id=?
                      ORDER BY c.id""", (tenant_id, flight_id))
    if rows:
        return rows
    return q(conn, """SELECT pnr, passenger_name, seat_no, ticket_status status, '' boarding_status,
                             doc_no, dob, gender, nationality, passport_no, passport_country,
                             passport_expiry, ticket_number, passenger_type, contact_email, contact_phone
                      FROM pss_bookings WHERE tenant_id=? AND flight_id=? ORDER BY id""", (tenant_id, flight_id))


def _reference(message_type, flight=None, date_from=None):
    stamp = (date_from or (flight or {}).get('flight_date') or datetime.utcnow().strftime('%Y-%m-%d')).replace('-', '')
    code = (flight or {}).get('flight_no') or 'SCH'
    token = os.urandom(2).hex().upper()
    return f"{message_type.upper()}-{code}-{stamp}-{token}"


def build_pnl(conn, tenant_id, flight_id, kind='pnl'):
    flight = _flight(conn, tenant_id, flight_id)
    if not flight:
        raise ValueError('Flight not found')
    ref = _reference(kind, flight)
    code = _code(conn, tenant_id, flight)
    pax = _passengers(conn, tenant_id, flight_id)
    head = f"{kind.upper()}/{flight['flight_no']}/{flight['flight_date']}/{flight['origin']}-{flight['destination']}"
    lines = [head, f"REF {ref}", f"AIRLINE {code}", f"PASSENGERS {len(pax)}"]
    for idx, p in enumerate(pax, 1):
        status = 'BOARDED' if str(p.get('boarding_status') or '').lower() in ('boarded', 'checked_in') else 'NOT_BOARDED'
        lines.append(
            f"{idx:03d} {_iata_name(p.get('passenger_name')):<24} {str(p.get('passenger_type') or 'ADT'):<4} "
            f"PNR {str(p.get('pnr') or '-'):<8} SEAT {str(p.get('seat_no') or '-'):<5} "
            f"DOC {str(p.get('passport_no') or p.get('doc_no') or '-'):<16} "
            f"NAT {str(p.get('nationality') or '-'):<4} TKT {str(p.get('ticket_number') or '-'):<16} {status}"
        )
    return {'reference': ref, 'flight_no': flight['flight_no'], 'flight_date': flight['flight_date'],
            'payload': '\n'.join(lines)}


def build_ssim(conn, tenant_id, date_from=None, date_to=None):
    flights = q(conn, """SELECT * FROM pss_flights WHERE tenant_id=?
                         AND (? IS NULL OR flight_date>=?)
                         AND (? IS NULL OR flight_date<=?)
                         ORDER BY flight_date, dep_time, flight_no LIMIT 1000""",
                (tenant_id, date_from, date_from, date_to, date_to))
    if not flights:
        raise ValueError('No flights in selected date range')
    ref = _reference('ssim', flights[0], date_from)
    code = _code(conn, tenant_id, flights[0])
    lines = [f"SSIM/{code}/{date_from or flights[0]['flight_date']}/{(date_to or flights[0]['flight_date'])}",
             f"REF {ref}", "FLIGHT       DATE       ORG DST DEP  ARR  ACFT     SEATS  STATUS"]
    for f in flights:
        lines.append(f"{str(f.get('flight_no') or '-'):<12} {str(f.get('flight_date') or '-'):<10} "
                     f"{str(f.get('origin') or '-'):<3} {str(f.get('destination') or '-'):<3} "
                     f"{str(f.get('dep_time') or '-'):<5} {str(f.get('arr_time') or '-'):<5} "
                     f"{str(f.get('aircraft') or '-'):<8} {int(f.get('total_seats') or 0):<6} "
                     f"{str(f.get('status') or 'scheduled')}")
    return {'reference': ref, 'flight_no': None, 'flight_date': date_from or flights[0]['flight_date'],
            'payload': '\n'.join(lines)}


def _authority_payload(conn, tenant_id, flight_id, kind):
    flight = _flight(conn, tenant_id, flight_id)
    if not flight:
        raise ValueError('Flight not found')
    ref = _reference(kind, flight)
    code = _code(conn, tenant_id, flight)
    pax = _passengers(conn, tenant_id, flight_id)
    lines = [f"{kind.upper()}/{code}/{flight['flight_no']}/{flight['flight_date']}",
             f"REF {ref}",
             "PNR,PASSENGER,DOB,GENDER,NATIONALITY,DOC_TYPE,DOC_NO,DOC_COUNTRY,FLIGHT,FLIGHT_DATE,ORIGIN,DESTINATION"]
    for p in pax:
        cells = [p.get('pnr'), _iata_name(p.get('passenger_name')), p.get('dob'), p.get('gender'),
                 p.get('nationality'), p.get('passport_no') and 'P' or 'ID',
                 p.get('passport_no') or p.get('doc_no'), p.get('passport_country'),
                 flight['flight_no'], flight['flight_date'], flight['origin'], flight['destination']]
        lines.append(','.join('' if c is None else str(c).replace(',', ' ') for c in cells))
    return {'reference': ref, 'flight_no': flight['flight_no'], 'flight_date': flight['flight_date'],
            'payload': '\n'.join(lines)}


def build_message(conn, tenant_id, message_type, flight_id=None, date_from=None, date_to=None, recipient=None):
    kind = str(message_type or '').lower()
    if kind == 'pnl':
        result = build_pnl(conn, tenant_id, flight_id, 'pnl')
    elif kind == 'adl':
        result = build_pnl(conn, tenant_id, flight_id, 'adl')
    elif kind == 'ssim':
        result = build_ssim(conn, tenant_id, date_from, date_to)
    elif kind in ('pnrgov', 'paxlst'):
        result = _authority_payload(conn, tenant_id, flight_id, kind)
    else:
        raise ValueError('Unsupported message type')
    result['message_type'] = kind
    result['recipient'] = recipient or ''
    return result
