"""Scenario 24: OM/Shipping - stuck order lines, and shipments not interfaced to INV or AR."""
from mcp.server import MCPServer
from ebs_common import tool
from scm_common import access, add_access_tool

mcp = MCPServer("ebs-scm-24-order-shipping")
ACCESS = access("ONT")
add_access_tool(mcp, ACCESS)

SQL = {
"stuck": """
SELECT o.order_number, l.line_number, l.shipment_number, l.org_id, l.ordered_item AS item, l.ordered_quantity, l.flow_status_code,
       l.schedule_ship_date, ROUND(SYSDATE - l.schedule_ship_date) AS days_late,
       CASE WHEN EXISTS (SELECT 1 FROM oe_order_holds_all h WHERE h.header_id = l.header_id AND h.released_flag = 'N'
                         AND (h.line_id IS NULL OR h.line_id = l.line_id)) THEN 'Y' ELSE 'N' END AS on_hold,
       w.error_name AS workflow_error, w.error_message, COUNT(*) OVER () AS total_rows
FROM oe_order_lines_all l
JOIN oe_order_headers_all o ON o.header_id = l.header_id
LEFT JOIN (SELECT a.item_key, MIN(a.error_name) AS error_name, MIN(a.error_message) AS error_message
           FROM wf_item_activity_statuses a WHERE a.item_type = 'OEOL' AND a.activity_status = 'ERROR'
           GROUP BY a.item_key) w ON w.item_key = TO_CHAR(l.line_id)
WHERE l.org_id IN (:orgs) AND l.open_flag = 'Y' AND l.booked_flag = 'Y' AND NVL(l.cancelled_flag,'N') <> 'Y'
AND (l.schedule_ship_date < SYSDATE - :days OR w.item_key IS NOT NULL)
ORDER BY CASE WHEN w.item_key IS NOT NULL THEN 0 ELSE 1 END, l.schedule_ship_date""",
"not_interfaced": """
SELECT d.delivery_detail_id, n.name AS delivery, d.source_header_number AS order_number, d.org_id, p.organization_code,
       d.item_description, d.shipped_quantity, n.confirm_date,
       CASE WHEN NVL(d.inv_interfaced_flag,'N') IN ('N','P') THEN 'Y' ELSE 'N' END AS missing_in_inventory,
       CASE WHEN NVL(d.oe_interfaced_flag,'N') IN ('N','P') THEN 'Y' ELSE 'N' END AS missing_in_order_management,
       COUNT(*) OVER () AS total_rows
FROM wsh_delivery_details d
JOIN mtl_parameters p ON p.organization_id = d.organization_id
LEFT JOIN wsh_delivery_assignments a ON a.delivery_detail_id = d.delivery_detail_id
LEFT JOIN wsh_new_deliveries n ON n.delivery_id = a.delivery_id
WHERE d.org_id IN (:orgs) AND d.source_code = 'OE' AND d.released_status = 'C'
AND (NVL(d.inv_interfaced_flag,'N') IN ('N','P') OR NVL(d.oe_interfaced_flag,'N') IN ('N','P'))
ORDER BY n.confirm_date""",
"not_invoiced": """
SELECT o.order_number, l.line_number, l.shipment_number, l.org_id, l.ordered_item AS item, l.flow_status_code,
       NVL(l.invoice_interface_status_code,'(none)') AS invoice_interface_status, l.fulfilled_quantity,
       l.fulfilled_quantity * l.unit_selling_price AS amount, o.transactional_curr_code AS currency,
       l.actual_shipment_date, l.fulfillment_date, COUNT(*) OVER () AS total_rows
FROM oe_order_lines_all l JOIN oe_order_headers_all o ON o.header_id = l.header_id
WHERE l.org_id IN (:orgs) AND l.open_flag = 'Y' AND l.fulfilled_flag = 'Y' AND NVL(l.cancelled_flag,'N') <> 'Y'
AND NVL(l.invoice_interface_status_code,'(none)') NOT IN ('YES','NOT_ELIGIBLE')
ORDER BY ABS(l.fulfilled_quantity * l.unit_selling_price) DESC""",
}


@tool(mcp, ACCESS)
def stuck_order_lines(db, org_id: int | None = None, days_late: int = 7) -> dict:
    """Booked open order lines with a workflow error, or more than days_late days past their scheduled ship date."""
    return {"lines": db.list(SQL["stuck"], orgs=db.org_ids(org_id), days=days_late)}


@tool(mcp, ACCESS)
def shipments_not_interfaced(db, org_id: int | None = None) -> dict:
    """Shipped delivery lines not yet interfaced to Inventory or Order Management."""
    return {"delivery_lines": db.list(SQL["not_interfaced"], orgs=db.org_ids(org_id)),
            "note": "Lines missing in Inventory block the inventory period close. Run Interface Trip Stop, then check again."}


@tool(mcp, ACCESS)
def shipped_not_invoiced(db, org_id: int | None = None) -> dict:
    """Fulfilled order lines not yet interfaced to Receivables, with their selling value."""
    return {"lines": db.list(SQL["not_invoiced"], orgs=db.org_ids(org_id)),
            "note": "Lines already sent to AR but rejected there are in the AutoInvoice script (13)."}


if __name__ == "__main__":
    mcp.run()
