"""Scenario 22: PO - open POs needing accrual and unapproved change orders."""
from mcp.server import MCPServer
from ebs_common import tool
from scm_common import access, add_access_tool

mcp = MCPServer("ebs-scm-22-po-accruals-changes")
ACCESS = access("PO")
add_access_tool(mcp, ACCESS)

SQL = {
"accruals": """
SELECT x.po_number, x.release_num, x.line_num, x.shipment_num, x.org_id, x.supplier, x.currency, x.quantity_received,
       x.quantity_billed, x.amount_to_accrue, x.last_receipt, COUNT(*) OVER () AS total_rows,
       SUM(x.amount_to_accrue) OVER (PARTITION BY x.currency) AS currency_total
FROM (
  SELECT h.segment1 AS po_number, r.release_num, l.line_num, s.shipment_num, s.org_id, v.vendor_name AS supplier,
         h.currency_code AS currency, s.quantity_received, s.quantity_billed, t.last_receipt,
         CASE WHEN s.matching_basis = 'AMOUNT' THEN NVL(s.amount_received,0) - NVL(s.amount_billed,0)
              ELSE (NVL(s.quantity_received,0) - NVL(s.quantity_billed,0)) * NVL(s.price_override,0) END AS amount_to_accrue
  FROM po_line_locations_all s
  JOIN po_lines_all l ON l.po_line_id = s.po_line_id
  JOIN po_headers_all h ON h.po_header_id = s.po_header_id
  LEFT JOIN po_releases_all r ON r.po_release_id = s.po_release_id
  LEFT JOIN ap_suppliers v ON v.vendor_id = h.vendor_id
  LEFT JOIN (SELECT rt.po_line_location_id, MAX(rt.transaction_date) AS last_receipt FROM rcv_transactions rt
             WHERE rt.transaction_type = 'RECEIVE' GROUP BY rt.po_line_location_id) t ON t.po_line_location_id = s.line_location_id
  WHERE s.org_id IN (:orgs) AND NVL(s.accrue_on_receipt_flag,'N') = 'N'
  AND NVL(s.closed_code,'OPEN') NOT IN ('CLOSED','FINALLY CLOSED')
  AND (NVL(s.quantity_received,0) > NVL(s.quantity_billed,0) OR NVL(s.amount_received,0) > NVL(s.amount_billed,0))
) x
WHERE x.amount_to_accrue > 0
ORDER BY x.amount_to_accrue DESC""",
"changes": """
SELECT d.document_type, d.po_number, d.release_num, d.org_id, v.vendor_name AS supplier, d.revision_num, d.authorization_status,
       d.last_approved, d.last_update_date, COUNT(*) OVER () AS total_rows
FROM (
  SELECT 'PO' AS document_type, h.segment1 AS po_number, TO_NUMBER(NULL) AS release_num, h.org_id, h.vendor_id, h.revision_num,
         h.authorization_status, h.approved_date AS last_approved, h.last_update_date
  FROM po_headers_all h
  WHERE h.org_id IN (:orgs) AND h.type_lookup_code IN ('STANDARD','BLANKET','CONTRACT','PLANNED')
  AND NVL(h.authorization_status,'INCOMPLETE') <> 'APPROVED'
  AND (h.authorization_status = 'REQUIRES REAPPROVAL' OR h.revision_num > 0)
  AND NVL(h.cancel_flag,'N') <> 'Y' AND NVL(h.closed_code,'OPEN') <> 'FINALLY CLOSED'
  UNION ALL
  SELECT 'RELEASE', h.segment1, r.release_num, r.org_id, h.vendor_id, r.revision_num,
         r.authorization_status, r.approved_date, r.last_update_date
  FROM po_releases_all r JOIN po_headers_all h ON h.po_header_id = r.po_header_id
  WHERE r.org_id IN (:orgs) AND NVL(r.authorization_status,'INCOMPLETE') <> 'APPROVED'
  AND (r.authorization_status = 'REQUIRES REAPPROVAL' OR r.revision_num > 0)
  AND NVL(r.cancel_flag,'N') <> 'Y' AND NVL(r.closed_code,'OPEN') <> 'FINALLY CLOSED'
) d LEFT JOIN ap_suppliers v ON v.vendor_id = d.vendor_id
ORDER BY d.last_update_date""",
"requests": """
SELECT c.change_request_id, c.document_type, h.segment1 AS po_number, h.org_id, c.initiator, c.request_level, c.action_type,
       c.request_status, c.creation_date, COUNT(*) OVER () AS total_rows
FROM po_change_requests c JOIN po_headers_all h ON h.po_header_id = c.document_header_id
WHERE h.org_id IN (:orgs) AND c.document_type IN ('PO','RELEASE') AND c.request_status NOT IN ('ACCEPTED','REJECTED')
ORDER BY c.creation_date""",
}


@tool(mcp, ACCESS)
def period_end_accruals(db, org_id: int | None = None) -> dict:
    """Open PO shipments that accrue at period end and have been received but not fully billed."""
    return {"shipments": db.list(SQL["accruals"], orgs=db.org_ids(org_id)),
            "note": "Uses current received and billed totals, in PO currency before tax. "
                    "Shipments that accrue at receipt are left out because they are already accrued."}


@tool(mcp, ACCESS)
def unapproved_changes(db, org_id: int | None = None) -> dict:
    """POs and releases changed after approval and not approved again, and open PO change requests."""
    orgs = db.org_ids(org_id)
    return {"changed_documents": db.list(SQL["changes"], orgs=orgs), "change_requests": db.list(SQL["requests"], orgs=orgs)}


if __name__ == "__main__":
    mcp.run()
