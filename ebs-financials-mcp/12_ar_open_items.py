"""Scenario 12: AR - unapplied receipts, unposted credit memos and aging variances."""
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import parse_dt, tool
from fin_common import access, add_access_tool, date_range

mcp = MCPServer("ebs-fin-12-ar-open-items")
AR = access("AR")
add_access_tool(mcp, AR)

SQL = {
"unapplied": """
SELECT x.cash_receipt_id, x.receipt_number, x.org_id, x.receipt_date, x.currency, x.receipt_amount,
       x.unapplied, x.on_account, x.unidentified, c.account_number AS customer_number, p.party_name AS customer,
       COUNT(*) OVER () AS total_rows
FROM (
  SELECT r.cash_receipt_id, r.receipt_number, r.org_id, r.receipt_date, r.currency_code AS currency,
         r.amount AS receipt_amount, r.pay_from_customer,
         SUM(CASE WHEN a.status = 'UNAPP' THEN a.amount_applied ELSE 0 END) AS unapplied,
         SUM(CASE WHEN a.status = 'ACC' THEN a.amount_applied ELSE 0 END) AS on_account,
         SUM(CASE WHEN a.status = 'UNID' THEN a.amount_applied ELSE 0 END) AS unidentified
  FROM ar_receivable_applications_all a
  JOIN ar_cash_receipts_all r ON r.cash_receipt_id = a.cash_receipt_id
  WHERE a.org_id IN (:orgs) AND a.status IN ('UNAPP','ACC','UNID') AND a.gl_date < CAST(:as_of AS DATE) + 1
  GROUP BY r.cash_receipt_id, r.receipt_number, r.org_id, r.receipt_date, r.currency_code, r.amount, r.pay_from_customer
) x
LEFT JOIN hz_cust_accounts c ON c.cust_account_id = x.pay_from_customer
LEFT JOIN hz_parties p ON p.party_id = c.party_id
WHERE x.unapplied <> 0 OR x.on_account <> 0 OR x.unidentified <> 0
ORDER BY ABS(x.unapplied + x.on_account + x.unidentified) DESC""",
"credit_memos": """
SELECT t.customer_trx_id, t.trx_number, t.org_id, t.trx_date, t.invoice_currency_code AS currency,
       t.complete_flag, d.gl_date, d.amount,
       CASE WHEN t.complete_flag <> 'Y' THEN 'incomplete' ELSE 'complete, not accounted' END AS issue,
       COUNT(*) OVER () AS total_rows
FROM ra_customer_trx_all t
JOIN ra_cust_trx_types_all y ON y.cust_trx_type_id = t.cust_trx_type_id AND y.org_id = t.org_id
JOIN ra_cust_trx_line_gl_dist_all d ON d.customer_trx_id = t.customer_trx_id
     AND d.account_class = 'REC' AND d.latest_rec_flag = 'Y'
WHERE t.org_id IN (:orgs) AND y.type = 'CM' AND y.post_to_gl = 'Y'
AND NVL(d.gl_date, t.trx_date) >= :date_from AND NVL(d.gl_date, t.trx_date) < CAST(:date_to AS DATE) + 1
AND (t.complete_flag <> 'Y' OR d.posting_control_id = -3)
ORDER BY ABS(d.amount) DESC""",
# Open balance as of a date = balance today, plus applications and minus adjustments dated after it
"aging": """
SELECT x.currency, x.bucket, COUNT(*) AS items, SUM(x.open_amount) AS open_amount
FROM (
  SELECT s.invoice_currency_code AS currency,
         CASE WHEN s.due_date >= :as_of THEN '0 current'
              WHEN s.due_date >= CAST(:as_of AS DATE) - 30 THEN '1 to 30'
              WHEN s.due_date >= CAST(:as_of AS DATE) - 60 THEN '31 to 60'
              WHEN s.due_date >= CAST(:as_of AS DATE) - 90 THEN '61 to 90'
              ELSE 'over 90' END AS bucket,
         s.amount_due_remaining
           + NVL((SELECT SUM(a.amount_applied + NVL(a.earned_discount_taken,0) + NVL(a.unearned_discount_taken,0))
                  FROM ar_receivable_applications_all a
                  WHERE a.applied_payment_schedule_id = s.payment_schedule_id AND a.status = 'APP'
                  AND a.gl_date >= CAST(:as_of AS DATE) + 1), 0)
           - NVL((SELECT SUM(a.amount_applied) FROM ar_receivable_applications_all a
                  WHERE a.payment_schedule_id = s.payment_schedule_id AND a.application_type = 'CM'
                  AND a.status = 'APP' AND a.gl_date >= CAST(:as_of AS DATE) + 1), 0)
           - NVL((SELECT SUM(j.amount) FROM ar_adjustments_all j
                  WHERE j.payment_schedule_id = s.payment_schedule_id AND j.status = 'A'
                  AND j.gl_date >= CAST(:as_of AS DATE) + 1), 0) AS open_amount
  FROM ar_payment_schedules_all s
  WHERE s.org_id IN (:orgs) AND s.class IN ('INV','DM','CB','DEP','CM')
  AND s.gl_date < CAST(:as_of AS DATE) + 1 AND s.gl_date_closed >= CAST(:as_of AS DATE) + 1
) x
WHERE x.open_amount <> 0
GROUP BY x.currency, x.bucket""",
}
BUCKETS = ["0 current", "1 to 30", "31 to 60", "61 to 90", "over 90"]


def compare_aging(now, before):
    a = {(r["currency"], r["bucket"]): r for r in now}
    b = {(r["currency"], r["bucket"]): r for r in before}
    out = []
    for cur in sorted({k[0] for k in a} | {k[0] for k in b}):
        tot = [0, 0]
        for bucket in BUCKETS:
            x = float(a.get((cur, bucket), {}).get("open_amount") or 0)
            y = float(b.get((cur, bucket), {}).get("open_amount") or 0)
            tot[0] += x
            tot[1] += y
            out.append({"currency": cur, "bucket": bucket, "open_amount": round(x, 2), "previous": round(y, 2),
                        "change": round(x - y, 2), "change_percent": round((x - y) / abs(y) * 100, 1) if y else None})
        out.append({"currency": cur, "bucket": "TOTAL", "open_amount": round(tot[0], 2), "previous": round(tot[1], 2),
                    "change": round(tot[0] - tot[1], 2),
                    "change_percent": round((tot[0] - tot[1]) / abs(tot[1]) * 100, 1) if tot[1] else None})
    return out


@tool(mcp, AR)
def unapplied_receipts(db, as_of: str, org_id: int | None = None) -> dict:
    """Receipts with unapplied, on-account or unidentified amounts as of a GL date ('YYYY-MM-DD')."""
    return {"receipts": db.list(SQL["unapplied"], orgs=db.org_ids(org_id), as_of=parse_dt(as_of, "as_of"))}


@tool(mcp, AR)
def unposted_credit_memos(db, date_from: str, date_to: str, org_id: int | None = None) -> dict:
    """Credit memos with a GL date in the range that are incomplete or not yet accounted."""
    return {"credit_memos": db.list(SQL["credit_memos"], orgs=db.org_ids(org_id), **date_range(date_from, date_to))}


@tool(mcp, AR)
def aging_variance(db, as_of: str, compare_to: str, org_id: int | None = None) -> dict:
    """Open receivables by aging bucket and currency as of one date, compared with an earlier date ('YYYY-MM-DD')."""
    a, b = parse_dt(as_of, "as_of"), parse_dt(compare_to, "compare_to")
    if b >= a:
        raise ToolError("compare_to must be before as_of.")
    orgs = db.org_ids(org_id)
    return {"aging": compare_aging(db.query(SQL["aging"], limit=5000, orgs=orgs, as_of=a)[0],
                                   db.query(SQL["aging"], limit=5000, orgs=orgs, as_of=b)[0]),
            "note": "Invoices, debit memos, chargebacks, deposits and credit memos, by due date, in transaction currency. "
                    "Unapplied receipts are not netted; see unapplied_receipts. "
                    "Agree the totals with your Aged Trial Balance report before relying on them."}


if __name__ == "__main__":
    mcp.run()
