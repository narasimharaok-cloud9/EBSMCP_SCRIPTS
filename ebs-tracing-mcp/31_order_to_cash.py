"""Scenario 31: Order to cash - order, shipment, invoice, receipt and GL."""
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import tool
from trace_common import access, accounting, add_access_tool, by_ids, stage

mcp = MCPServer("ebs-trace-31-order-to-cash")
ACCESS = access("AR")
add_access_tool(mcp, ACCESS)

SQL = {
"find_order": """
SELECT h.header_id, h.order_number, t.name AS order_type FROM oe_order_headers_all h
LEFT JOIN oe_transaction_types_tl t ON t.transaction_type_id = h.order_type_id AND t.language = USERENV('LANG')
WHERE h.order_number = :num AND h.org_id IN (:orgs)""",
"find_invoice": "SELECT t.customer_trx_id FROM ra_customer_trx_all t WHERE t.trx_number = :num AND t.org_id IN (:orgs)",
"find_receipt": """
SELECT DISTINCT a.applied_customer_trx_id AS customer_trx_id FROM ar_cash_receipts_all r
JOIN ar_receivable_applications_all a ON a.cash_receipt_id = r.cash_receipt_id
WHERE r.receipt_number = :num AND r.org_id IN (:orgs) AND a.status = 'APP' AND a.display = 'Y'""",
"invoice_orders": """
SELECT DISTINCT o.header_id FROM ra_customer_trx_lines_all l
JOIN oe_order_lines_all o ON TO_CHAR(o.line_id) = l.interface_line_attribute6
WHERE l.customer_trx_id IN (:ids) AND l.interface_line_context = 'ORDER ENTRY' AND l.line_type = 'LINE' AND o.org_id IN (:orgs)""",
"orders": """
SELECT h.header_id, h.order_number, h.org_id, h.flow_status_code AS status, h.ordered_date, h.transactional_curr_code AS currency,
       p.party_name AS customer
FROM oe_order_headers_all h
LEFT JOIN hz_cust_accounts c ON c.cust_account_id = h.sold_to_org_id
LEFT JOIN hz_parties p ON p.party_id = c.party_id
WHERE h.header_id IN (:ids) AND h.org_id IN (:orgs)""",
"lines": """
SELECT l.line_id, l.header_id, l.line_number, l.shipment_number, l.ordered_item AS item, l.line_category_code AS category,
       l.flow_status_code AS status, l.open_flag, l.cancelled_flag, l.ordered_quantity, l.shipped_quantity, l.invoiced_quantity,
       l.shippable_flag, l.schedule_ship_date, l.actual_shipment_date, l.invoice_interface_status_code AS invoice_interface_status
FROM oe_order_lines_all l WHERE l.header_id IN (:ids) AND l.org_id IN (:orgs)
ORDER BY l.header_id, l.line_number, l.shipment_number""",
"shipments": """
SELECT d.delivery_detail_id, n.name AS delivery, d.source_line_id AS line_id, d.released_status, d.requested_quantity, d.shipped_quantity,
       n.confirm_date, d.inv_interfaced_flag, d.oe_interfaced_flag
FROM wsh_delivery_details d
LEFT JOIN wsh_delivery_assignments a ON a.delivery_detail_id = d.delivery_detail_id
LEFT JOIN wsh_new_deliveries n ON n.delivery_id = a.delivery_id
WHERE d.source_code = 'OE' AND d.source_header_id IN (:ids) AND d.org_id IN (:orgs)
ORDER BY n.confirm_date, d.delivery_detail_id""",
"order_invoices": """
SELECT DISTINCT l.customer_trx_id, l.interface_line_attribute6 AS line_key FROM ra_customer_trx_lines_all l
WHERE l.interface_line_context = 'ORDER ENTRY' AND l.line_type = 'LINE' AND l.interface_line_attribute6 IN (:keys) AND l.org_id IN (:orgs)""",
"invoices": """
SELECT t.customer_trx_id, t.trx_number, y.type AS class, t.org_id, t.trx_date, t.invoice_currency_code AS currency, t.complete_flag,
       s.amount_due_original, s.amount_due_remaining, s.due_date
FROM ra_customer_trx_all t
JOIN ra_cust_trx_types_all y ON y.cust_trx_type_id = t.cust_trx_type_id AND y.org_id = t.org_id
LEFT JOIN (SELECT p.customer_trx_id, SUM(p.amount_due_original) AS amount_due_original,
                  SUM(p.amount_due_remaining) AS amount_due_remaining, MAX(p.due_date) AS due_date
           FROM ar_payment_schedules_all p WHERE p.customer_trx_id IN (:ids) GROUP BY p.customer_trx_id) s
     ON s.customer_trx_id = t.customer_trx_id
WHERE t.customer_trx_id IN (:ids) AND t.org_id IN (:orgs)
ORDER BY t.trx_date, t.trx_number""",
"receipts": """
SELECT r.cash_receipt_id, r.receipt_number, r.receipt_date, r.currency_code AS currency, r.amount AS receipt_amount, t.trx_number AS applied_to,
       SUM(a.amount_applied) AS amount_applied, h.status AS receipt_status
FROM ar_receivable_applications_all a
JOIN ar_cash_receipts_all r ON r.cash_receipt_id = a.cash_receipt_id
JOIN ra_customer_trx_all t ON t.customer_trx_id = a.applied_customer_trx_id
LEFT JOIN ar_cash_receipt_history_all h ON h.cash_receipt_id = r.cash_receipt_id AND h.current_record_flag = 'Y'
WHERE a.applied_customer_trx_id IN (:ids) AND a.status = 'APP' AND a.application_type = 'CASH' AND a.org_id IN (:orgs)
GROUP BY r.cash_receipt_id, r.receipt_number, r.receipt_date, r.currency_code, r.amount, t.trx_number, h.status
HAVING SUM(a.amount_applied) <> 0
ORDER BY r.receipt_date""",
}
RELEASED = {"N": "not ready to release", "R": "ready to release", "S": "released to warehouse", "Y": "staged", "C": "shipped",
            "B": "backordered", "D": "cancelled", "X": "not applicable"}


def find_gaps(orders, lines, shipments, invoiced_lines, invoices, receipts):
    gaps, order = [], {o["header_id"]: o["order_number"] for o in orders}
    ship = {}
    for s in shipments:
        ship.setdefault(s["line_id"], []).append(s)
    for l in lines:
        if l["cancelled_flag"] == "Y":
            continue
        n = f"Order {order.get(l['header_id'])} line {l['line_number']}.{l['shipment_number']}"
        details = ship.get(l["line_id"], [])
        if any(s["released_status"] == "C" and ((s["inv_interfaced_flag"] or "N") in "NP" or (s["oe_interfaced_flag"] or "N") in "NP")
               for s in details):
            gaps.append(f"{n} is shipped but not fully interfaced from Shipping.")
        elif l["shippable_flag"] == "Y" and not l["shipped_quantity"] and l["category"] != "RETURN":
            gaps.append(f"{n} is not shipped (order status {l['status']}).")
        elif l["line_id"] not in invoiced_lines and l["invoice_interface_status"] != "NOT_ELIGIBLE":
            if l["invoice_interface_status"] == "YES":
                gaps.append(f"{n} was sent to Receivables but has no invoice. Check AutoInvoice.")
            elif l["shipped_quantity"]:
                gaps.append(f"{n} is shipped but not invoiced (order status {l['status']}).")
    for i in invoices:
        n = f"{ {'CM': 'Credit memo'}.get(i['class'], 'Invoice') } {i['trx_number']}"
        if i["complete_flag"] != "Y":
            gaps.append(f"{n} is not complete.")
        elif i["amount_due_remaining"]:
            gaps.append(f"{n} has {i['amount_due_remaining']} {i['currency']} still open.")
    for r in {r["cash_receipt_id"]: r for r in receipts}.values():
        if r["receipt_status"] in ("CONFIRMED", "REMITTED"):
            gaps.append(f"Receipt {r['receipt_number']} has not cleared the bank.")
        elif r["receipt_status"] == "REVERSED":
            gaps.append(f"Receipt {r['receipt_number']} is reversed.")
    return gaps


@tool(mcp, ACCESS)
def trace_order_to_cash(db, order_number: str = "", invoice_number: str = "", receipt_number: str = "", org_id: int | None = None) -> dict:
    """Trace a sale from order to GL. Give exactly one starting number. Returns each stage and a list of gaps showing
    where the flow stops. Starting from an invoice or receipt shows its orders and only those invoices."""
    start = {k: v for k, v in {"order": order_number, "invoice": invoice_number, "receipt": receipt_number}.items() if v}
    if len(start) != 1:
        raise ToolError("Give exactly one of order_number, invoice_number or receipt_number.")
    (kind, num), orgs = next(iter(start.items())), db.org_ids(org_id)
    trx_ids = []
    if kind == "order":
        if not num.isdigit():
            raise ToolError("order_number must be a number.")
        headers = [r["header_id"] for r in db.query(SQL["find_order"], num=int(num), orgs=orgs)[0]]
    else:
        trx_ids = [r["customer_trx_id"] for r in db.query(SQL["find_" + kind], limit=5000, num=num, orgs=orgs)[0]]
        headers = [r["header_id"] for r in by_ids(db, SQL["invoice_orders"], trx_ids, orgs=orgs)]
    if not headers and not trx_ids:
        raise ToolError(f"No {kind} {num} was found in the accessible operating units, or it is not applied to an invoice.")
    orders = by_ids(db, SQL["orders"], headers, orgs=orgs)
    lines = by_ids(db, SQL["lines"], headers, orgs=orgs)
    ships = by_ids(db, SQL["shipments"], headers, orgs=orgs)
    for s in ships:
        s["shipping_status"] = RELEASED.get(s["released_status"], s["released_status"])
    links = by_ids(db, SQL["order_invoices"], [str(l["line_id"]) for l in lines], "keys", orgs=orgs)
    invoiced = {int(r["line_key"]) for r in links}
    if kind == "order":
        trx_ids = [r["customer_trx_id"] for r in links]
    invoices = by_ids(db, SQL["invoices"], trx_ids, orgs=orgs)
    receipts = by_ids(db, SQL["receipts"], trx_ids, orgs=orgs)
    acct, acct_gaps = accounting(db, {
        "Invoice": (222, "TRANSACTIONS", {i["customer_trx_id"]: i["trx_number"] for i in invoices if i["complete_flag"] == "Y"}),
        "Receipt": (222, "RECEIPTS", {r["cash_receipt_id"]: r["receipt_number"] for r in receipts})})
    return {"started_from": {kind: num}, "gaps": find_gaps(orders, lines, ships, invoiced, invoices, receipts) + acct_gaps,
            "1_orders": stage(orders), "2_order_lines": stage(lines), "3_shipments": stage(ships), "4_invoices": stage(invoices),
            "5_receipts": stage(receipts), "6_accounting": acct,
            "note": "Accounting covers invoices, credit memos and receipts. Cost of goods sold is not included. "
                    "An order number can exist under more than one order type; all are shown."}


if __name__ == "__main__":
    mcp.run()
