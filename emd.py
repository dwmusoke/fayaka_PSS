"""Electronic Miscellaneous Document (EMD) management for ancillary sales."""


def issue(conn, tenant_id, ancillary_sale_id, booking_id=None, pnr=None):
    """Issue an EMD for an ancillary sale. Returns (ok, emd_no or error)."""
    from db import q, now_iso
    sale = q(conn, "SELECT * FROM pss_ancillary_sales WHERE id=? AND tenant_id=?",
             (ancillary_sale_id, tenant_id), one=True)
    if not sale:
        return False, 'Ancillary sale not found'
    existing = q(conn, "SELECT id FROM emds WHERE tenant_id=? AND ancillary_sale_id=? AND status='issued'",
                 (tenant_id, ancillary_sale_id), one=True)
    if existing:
        return False, 'EMD already issued for this sale'
    n = q(conn, "SELECT COUNT(*) c FROM emds WHERE tenant_id=?", (tenant_id,), one=True)['c'] + 1
    emd_no = f"EMD-{tenant_id:03d}-{n:06d}"
    ts = now_iso()
    conn.execute("""INSERT INTO emds(tenant_id,emd_no,booking_id,pnr,ancillary_sale_id,ancillary_id,description,
                    amount,currency,status,issued_at,coupon_status,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,'issued',?,'open for use',?,?)""",
                 (tenant_id, emd_no, sale.get('booking_id') or booking_id,
                  pnr or (q(conn, "SELECT pnr FROM pss_bookings WHERE id=?", (sale.get('booking_id') or booking_id or 0,), one=True) or {}).get('pnr'),
                  sale['id'], sale.get('ancillary_id'), sale.get('description'),
                  float(sale.get('amount') or 0), sale.get('currency') or 'USD', ts, ts, ts))
    return True, emd_no


def void_emd(conn, tenant_id, emd_id, reason='Voided'):
    from db import now_iso
    row = q(conn, "SELECT * FROM emds WHERE id=? AND tenant_id=? AND status='issued'", (emd_id, tenant_id), one=True)
    if not row:
        return False, 'Issued EMD not found'
    conn.execute("UPDATE emds SET status='voided',coupon_status='void',voided_at=?,updated_at=? WHERE id=? AND tenant_id=?",
                 (now_iso(), now_iso(), emd_id, tenant_id))
    return True, 'Voided'


def refund_emd(conn, tenant_id, emd_id):
    from db import now_iso
    row = q(conn, "SELECT * FROM emds WHERE id=? AND tenant_id=? AND status IN ('issued','refunded')", (emd_id, tenant_id), one=True)
    if not row:
        return False, 'EMD not found'
    conn.execute("UPDATE emds SET status='refunded',coupon_status='refunded',refunded_at=?,updated_at=? WHERE id=? AND tenant_id=?",
                 (now_iso(), now_iso(), emd_id, tenant_id))
    return True, 'Refunded'
