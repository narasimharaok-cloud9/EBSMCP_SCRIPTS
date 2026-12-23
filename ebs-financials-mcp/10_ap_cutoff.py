"""Scenario 10: AP - unvalidated invoices, holds, unmatched receipts and unbilled liabilities."""
from mcp.server import MCPServer
from ebs_common import tool
from fin_common import access, add_access_tool, date_range

mcp = MCPServer("ebs-fin-10-ap-cutoff")
AP = access("SQLAP")
add_access_tool(mcp, AP)

SQL = {
# N or null = never validated, S = stopped, T = tested (counts as validated only without encumbrance), A = validated
"unvalidated": """
SELECT i.invoice_id, i.invoice_num, i.org_id,
       CASE WHEN i.invoice_type_lookup_code = 'EXPENSE REPORT' THEN '(employee, hidden)' ELSE s.vendor_name END AS supplier,
       i.invoice_type_lookup_code AS invoice_type, i.invoice_date, i.gl_date,
       i.invoice_currency_code AS currency, i.invoice_amount, v.state, COUNT(*) OVER () AS total_rows
FROM ap_invoices_all i
JOIN (SELECT i2.invoice_id,
             CASE WHEN COUNT(d.invoice_distribution_id) = 0 THEN 'no distributions'
                  WHEN SUM(CASE WHEN NVL(d.match_status_flag,'N') = 'N' THEN 0 ELSE 1 END) = 0 THEN 'never validated'
                  WHEN SUM(CASE WHEN NVL(d.match_status_flag,'N') IN ('N','S')
                                  OR (d.match_status_flag = 'T' AND f.purch_encumbrance_flag = 'Y')
                                THEN 1 ELSE 0 END) > 0 THEN 'needs revalidation'
                  ELSE 'validated' END AS state
      FROM ap_invoices_all i2
      LEFT JOIN ap_invoice_distributions_all d ON d.invoice_id = i2.invoice_id
      LEFT JOIN financials_system_params_all f ON f.org_id = i2.org_id
      WHERE i2.org_id IN (:orgs) AND i2.cancelled_date IS NULL
      AND i2.gl_date >= :date_from AND i2.gl_date < CAST(:date_to AS DATE) + 1
      GROUP BY i2.invoice_id) v ON v.invoice_id = i.invoice_id
LEFT JOIN ap_suppliers s ON s.vendor_id = i.vendor_id
WHERE v.state <> 'validated'
ORDER BY ABS(i.invoice_amount) DESC""",
"holds": """
SELECT i.invoice_id, i.invoice_num, i.org_id,
       CASE WHEN i.invoice_type_lookup_code = 'EXPENSE REPORT' THEN '(employee, hidden)' ELSE s.vendor_name END AS supplier,
       i.gl_date, i.invoice_currency_code AS currency, i.invoice_amount,
       h.hold_lookup_code AS hold, h.hold_reason, h.hold_date, COUNT(*) OVER () AS total_rows
FROM ap_holds_all h
JOIN ap_invoices_all i ON i.invoice_id = h.invoice_id
LEFT JOIN ap_suppliers s ON s.vendor_id = i.vendor_id
WHERE h.release_lookup_code IS NULL AND i.cancelled_date IS NULL
AND i.org_id IN (:orgs) AND i.gl_date >= :date_from AND i.gl_date < CAST(:date_to AS DATE) + 1
ORDER BY ABS(i.invoice_amount) DESC, h.hold_date""",
"uninvoiced_receipts": """
SELECT x.po_number, x.release_num, x.line_num, x.shipment_num, x.org_id, x.supplier, x.currency,
       x.quantity_received, x.quantity_billed, x.amount_not_billed, x.accrue_on_receipt, x.last_receipt,
       COUNT(*) OVER () AS total_rows,
       SUM(x.amount_not_billed) OVER (PARTITION BY x.currency) AS currency_total
FROM (
  SELECT h.segment1 AS po_number, r.release_num, l.line_num, s.shipment_num, s.org_id, v.vendor_name AS supplier,
         h.currency_code AS currency, s.quantity_received, s.quantity_billed,
         CASE WHEN s.matching_basis = 'AMOUNT' THEN NVL(s.amount_received,0) - NVL(s.amount_billed,0)
              ELSE (NVL(s.quantity_received,0) - NVL(s.quantity_billed,0)) * NVL(s.price_override,0) END AS amount_not_billed,
         s.accrue_on_receipt_flag AS accrue_on_receipt, t.last_receipt
  FROM po_line_locations_all s
  JOIN (SELECT rt.po_line_location_id, MAX(rt.transaction_date) AS last_receipt
        FROM rcv_transactions rt
        WHERE rt.transaction_type = 'RECEIVE' AND rt.transaction_date >= :date_from AND rt.transaction_date < CAST(:date_to AS DATE) + 1
        GROUP BY rt.po_line_location_id) t ON t.po_line_location_id = s.line_location_id
  JOIN po_lines_all l ON l.po_line_id = s.po_line_id
  JOIN po_headers_all h ON h.po_header_id = s.po_header_id
  LEFT JOIN po_releases_all r ON r.po_release_id = s.po_release_id
  LEFT JOIN ap_suppliers v ON v.vendor_id = h.vendor_id
  WHERE s.org_id IN (:orgs) AND NVL(s.closed_code,'OPEN') <> 'FINALLY CLOSED'
) x
WHERE x.amount_not_billed > 0
ORDER BY x.amount_not_billed DESC""",
}


@tool(mcp, AP)
def unvalidated_invoices(db, date_from: str, date_to: str, org_id: int | None = None) -> dict:
    """AP invoices with a GL date in the range ('YYYY-MM-DD') that are not validated or need revalidation."""
    return {"invoices": db.list(SQL["unvalidated"], orgs=db.org_ids(org_id), **date_range(date_from, date_to)),
            "note": "Invoices that are validated but still on hold are listed by invoice_holds."}


@tool(mcp, AP)
def invoice_holds(db, date_from: str, date_to: str, org_id: int | None = None) -> dict:
    """Unreleased holds on AP invoices with a GL date in the range. One row per hold."""
    return {"holds": db.list(SQL["holds"], orgs=db.org_ids(org_id), **date_range(date_from, date_to))}


@tool(mcp, AP)
def uninvoiced_receipts(db, date_from: str, date_to: str, org_id: int | None = None) -> dict:
    """PO shipments received in the date range where more has been received than billed: unmatched receipts and
    the liability not yet billed. accrue_on_receipt = Y means it accrues at receipt, N at period end."""
    return {"receipts": db.list(SQL["uninvoiced_receipts"], orgs=db.org_ids(org_id), **date_range(date_from, date_to)),
            "note": "Received and billed figures are the current totals, not as of date_to. Amounts are in PO currency, before tax. "
                    "This supports the accrual review; it does not replace the Uninvoiced Receipts or Accrual Reconciliation report."}


if __name__ == "__main__":
    mcp.run()
