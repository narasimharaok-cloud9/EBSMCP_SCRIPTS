"""Scenario 30: Procure to pay - requisition, PO, receipt, invoice, payment, bank and GL."""
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import tool
from trace_common import access, accounting, add_access_tool, by_ids, stage

mcp = MCPServer("ebs-trace-30-procure-to-pay")
ACCESS = access("PO")
add_access_tool(mcp, ACCESS)

SQL = {
"find_requisition": """
SELECT DISTINCT d.po_header_id AS po_id
FROM po_requisition_headers_all h
JOIN po_requisition_lines_all l ON l.requisition_header_id = h.requisition_header_id
JOIN po_req_distributions_all q ON q.requisition_line_id = l.requisition_line_id
JOIN po_distributions_all d ON d.req_distribution_id = q.distribution_id
WHERE h.segment1 = :num AND h.org_id IN (:orgs) AND h.type_lookup_code = 'PURCHASE'""",
"find_po": "SELECT h.po_header_id AS po_id FROM po_headers_all h WHERE h.segment1 = :num AND h.org_id IN (:orgs) AND h.type_lookup_code <> 'RFQ' AND h.type_lookup_code <> 'QUOTATION'",
"find_invoice": """
SELECT i.invoice_id, i.invoice_num, s.vendor_name AS supplier, i.invoice_date
FROM ap_invoices_all i LEFT JOIN ap_suppliers s ON s.vendor_id = i.vendor_id
WHERE i.invoice_num = :num AND i.org_id IN (:orgs) AND i.invoice_type_lookup_code <> 'EXPENSE REPORT'""",
"find_payment": """
SELECT DISTINCT p.invoice_id FROM ap_checks_all c JOIN ap_invoice_payments_all p ON p.check_id = c.check_id
JOIN ap_invoices_all i ON i.invoice_id = p.invoice_id
WHERE c.check_number = :num AND c.org_id IN (:orgs) AND i.invoice_type_lookup_code <> 'EXPENSE REPORT'""",
"invoice_pos": """
SELECT DISTINCT pd.po_header_id AS po_id FROM ap_invoice_distributions_all d
JOIN po_distributions_all pd ON pd.po_distribution_id = d.po_distribution_id
WHERE d.invoice_id IN (:ids) AND pd.org_id IN (:orgs)""",
"requisitions": """
SELECT h.requisition_header_id, h.segment1 AS requisition, h.authorization_status AS status, h.approved_date, h.creation_date,
       ph.segment1 AS po_number, COUNT(DISTINCT l.requisition_line_id) AS lines
FROM po_distributions_all d
JOIN po_headers_all ph ON ph.po_header_id = d.po_header_id
JOIN po_req_distributions_all q ON q.distribution_id = d.req_distribution_id
JOIN po_requisition_lines_all l ON l.requisition_line_id = q.requisition_line_id
JOIN po_requisition_headers_all h ON h.requisition_header_id = l.requisition_header_id
WHERE d.po_header_id IN (:ids) AND d.org_id IN (:orgs) AND h.org_id IN (:orgs)
GROUP BY h.requisition_header_id, h.segment1, h.authorization_status, h.approved_date, h.creation_date, ph.segment1
ORDER BY h.segment1""",
"pos": """
SELECT h.po_header_id, h.segment1 AS po_number, h.org_id, h.type_lookup_code AS type, s.vendor_name AS supplier,
       h.authorization_status AS status, h.approved_date, h.closed_code, h.cancel_flag, h.currency_code AS currency,
       x.shipments, x.quantity_ordered, x.quantity_received, x.quantity_billed
FROM po_headers_all h
LEFT JOIN ap_suppliers s ON s.vendor_id = h.vendor_id
LEFT JOIN (SELECT l.po_header_id, COUNT(*) AS shipments, SUM(NVL(l.quantity,0) - NVL(l.quantity_cancelled,0)) AS quantity_ordered,
                  SUM(NVL(l.quantity_received,0)) AS quantity_received, SUM(NVL(l.quantity_billed,0)) AS quantity_billed
           FROM po_line_locations_all l WHERE l.po_header_id IN (:ids) AND l.shipment_type IN ('STANDARD','BLANKET','SCHEDULED')
           GROUP BY l.po_header_id) x ON x.po_header_id = h.po_header_id
WHERE h.po_header_id IN (:ids) AND h.org_id IN (:orgs)
ORDER BY h.segment1""",
"receipts": """
SELECT t.transaction_id, sh.receipt_num, t.transaction_type, t.transaction_date, h.segment1 AS po_number, l.line_num,
       t.quantity, t.unit_of_measure
FROM rcv_transactions t
JOIN po_headers_all h ON h.po_header_id = t.po_header_id
LEFT JOIN po_lines_all l ON l.po_line_id = t.po_line_id
LEFT JOIN rcv_shipment_headers sh ON sh.shipment_header_id = t.shipment_header_id
WHERE t.po_header_id IN (:ids) AND h.org_id IN (:orgs)
ORDER BY t.transaction_date, t.transaction_id""",
"po_invoices": """
SELECT DISTINCT d.invoice_id FROM ap_invoice_distributions_all d
JOIN po_distributions_all pd ON pd.po_distribution_id = d.po_distribution_id
WHERE pd.po_header_id IN (:ids) AND pd.org_id IN (:orgs)""",
"invoices": """
SELECT i.invoice_id, i.invoice_num, s.vendor_name AS supplier, i.org_id, i.invoice_date, i.gl_date, i.invoice_currency_code AS currency,
       i.invoice_amount, NVL(i.amount_paid,0) AS amount_paid, i.payment_status_flag, i.cancelled_date, i.wfapproval_status AS approval_status,
       (SELECT COUNT(*) FROM ap_holds_all h WHERE h.invoice_id = i.invoice_id AND h.release_lookup_code IS NULL) AS open_holds
FROM ap_invoices_all i LEFT JOIN ap_suppliers s ON s.vendor_id = i.vendor_id
WHERE i.invoice_id IN (:ids) AND i.org_id IN (:orgs)
ORDER BY i.invoice_date, i.invoice_num""",
"payments": """
SELECT c.check_id, c.check_number AS payment_number, c.check_date AS payment_date, c.status_lookup_code AS status, c.currency_code AS currency,
       c.amount AS payment_amount, i.invoice_num, SUM(p.amount) AS paid_on_invoice, c.cleared_date
FROM ap_invoice_payments_all p
JOIN ap_checks_all c ON c.check_id = p.check_id
JOIN ap_invoices_all i ON i.invoice_id = p.invoice_id
WHERE p.invoice_id IN (:ids) AND c.org_id IN (:orgs)
GROUP BY c.check_id, c.check_number, c.check_date, c.status_lookup_code, c.currency_code, c.amount, i.invoice_num, c.cleared_date
ORDER BY c.check_date, c.check_number""",
"bank": """
SELECT r.reference_id AS check_id, b.bank_account_name, h.statement_number, h.statement_date, l.line_number, l.trx_date, l.amount, l.status
FROM ce_statement_reconcils_all r
JOIN ce_statement_lines l ON l.statement_line_id = r.statement_line_id
JOIN ce_statement_headers h ON h.statement_header_id = l.statement_header_id
JOIN ce_bank_accounts b ON b.bank_account_id = h.bank_account_id
WHERE r.reference_type = 'PAYMENT' AND r.current_record_flag = 'Y' AND r.status_flag = 'M' AND r.reference_id IN (:ids)
ORDER BY h.statement_date""",
}


def find_gaps(pos, receipts, invoices, payments, bank):
    gaps = []
    for p in pos:
        n = f"PO {p['po_number']}"
        if p["cancel_flag"] == "Y":
            gaps.append(f"{n} is cancelled.")
            continue
        if p["status"] != "APPROVED":
            gaps.append(f"{n} is not approved (status {p['status']}).")
        o, r, b = (p[k] or 0 for k in ("quantity_ordered", "quantity_received", "quantity_billed"))
        if o and not r:
            gaps.append(f"{n} has no receipts." + (f" {b} of {o} is already billed." if b else ""))
        elif r > b:
            gaps.append(f"{n}: received {r} but billed {b}.")
        elif b > r and r:
            gaps.append(f"{n}: billed {b} but received {r}.")
    for i in invoices:
        n = f"Invoice {i['invoice_num']}"
        if i["cancelled_date"]:
            gaps.append(f"{n} is cancelled.")
            continue
        if i["open_holds"]:
            gaps.append(f"{n} has {i['open_holds']} open hold(s).")
        if i["payment_status_flag"] == "N":
            gaps.append(f"{n} is not paid.")
        elif i["payment_status_flag"] == "P":
            gaps.append(f"{n} is partly paid.")
    seen, matched = set(), {b["check_id"] for b in bank}
    for p in payments:
        if p["check_id"] in seen:
            continue
        seen.add(p["check_id"])
        n = f"Payment {p['payment_number']}"
        if p["status"] == "VOIDED":
            gaps.append(f"{n} is voided.")
        elif p["check_id"] not in matched:
            gaps.append(f"{n} " + ("was cleared without a matched bank line." if p["cleared_date"] else "has not cleared the bank."))
    return gaps


@tool(mcp, ACCESS)
def trace_procure_to_pay(db, requisition_number: str = "", po_number: str = "", invoice_number: str = "", payment_number: str = "",
                         invoice_id: int | None = None, org_id: int | None = None) -> dict:
    """Trace a purchase from requisition to GL. Give exactly one starting number (or invoice_id). Returns each stage and
    a list of gaps showing where the flow stops. Starting from an invoice or payment shows only those invoices."""
    start = {k: v for k, v in {"requisition": requisition_number, "po": po_number, "invoice": invoice_number,
                               "payment": payment_number, "invoice_id": invoice_id}.items() if v}
    if len(start) != 1:
        raise ToolError("Give exactly one of requisition_number, po_number, invoice_number, payment_number or invoice_id.")
    (kind, num), orgs = next(iter(start.items())), db.org_ids(org_id)
    po_ids, inv_ids = [], []
    if kind in ("requisition", "po"):
        po_ids = [r["po_id"] for r in db.query(SQL["find_" + kind], num=num, orgs=orgs)[0]]
        if not po_ids:
            raise ToolError(f"No PO was found for {kind} {num} in the accessible operating units. "
                            + ("The requisition may not be on a PO yet." if kind == "requisition" else ""))
        inv_ids = [r["invoice_id"] for r in by_ids(db, SQL["po_invoices"], po_ids, orgs=orgs)]
    else:
        if kind == "invoice_id":
            inv_ids = [invoice_id]
        elif kind == "invoice":
            found = db.query(SQL["find_invoice"], num=num, orgs=orgs)[0]
            if len(found) > 1:
                raise ToolError(f"Several invoices have number {num}. Use invoice_id: "
                                + "; ".join(f"{r['invoice_id']} = {r['supplier']}, {r['invoice_date']:%Y-%m-%d}" for r in found[:20]))
            inv_ids = [r["invoice_id"] for r in found]
        else:
            if not num.isdigit():
                raise ToolError("payment_number must be a number.")
            inv_ids = [r["invoice_id"] for r in db.query(SQL["find_payment"], limit=5000, num=int(num), orgs=orgs)[0]]
        if inv_ids:
            po_ids = [r["po_id"] for r in by_ids(db, SQL["invoice_pos"], inv_ids, orgs=orgs)]
    invoices = by_ids(db, SQL["invoices"], inv_ids, orgs=orgs)
    if kind not in ("requisition", "po") and not invoices:
        raise ToolError(f"No invoice was found for {kind} {num} in the accessible operating units.")
    inv_ids = [i["invoice_id"] for i in invoices]
    reqs, pos, rcv = (by_ids(db, SQL[k], po_ids, orgs=orgs) for k in ("requisitions", "pos", "receipts"))
    pays = by_ids(db, SQL["payments"], inv_ids, orgs=orgs)
    checks = {p["check_id"]: p["payment_number"] for p in pays}
    bank = by_ids(db, SQL["bank"], checks)
    acct, acct_gaps = accounting(db, {
        "Invoice": (200, "AP_INVOICES", {i["invoice_id"]: i["invoice_num"] for i in invoices if not i["cancelled_date"]}),
        "Payment": (200, "AP_PAYMENTS", checks)})
    return {"started_from": {kind: num}, "gaps": find_gaps(pos, rcv, invoices, pays, bank) + acct_gaps,
            "1_requisitions": stage(reqs), "2_purchase_orders": stage(pos), "3_receipts": stage(rcv), "4_invoices": stage(invoices),
            "5_payments": stage(pays), "6_bank": stage(bank), "7_accounting": acct,
            "note": "Accounting covers invoices and payments. Receipt accruals are not included. PO quantities add up all lines, "
                    "so use them as a guide when lines have different units."}


if __name__ == "__main__":
    mcp.run()
