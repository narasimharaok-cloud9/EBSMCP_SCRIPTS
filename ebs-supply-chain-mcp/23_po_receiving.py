"""Scenario 23: PO - receiving, ASN and drop-ship mismatches."""
from mcp.server import MCPServer
from ebs_common import tool
from scm_common import access, add_access_tool

mcp = MCPServer("ebs-scm-23-po-receiving")
ACCESS = access("PO")
add_access_tool(mcp, ACCESS)

SQL = {
"receiving": """
SELECT t.interface_transaction_id, p.organization_code, t.transaction_type, h.segment1 AS po_number, k.concatenated_segments AS item,
       t.quantity, t.unit_of_measure, t.transaction_date, t.processing_status_code, t.transaction_status_code, t.creation_date,
       e.column_name, e.error_message, COUNT(*) OVER () AS total_rows
FROM rcv_transactions_interface t
JOIN mtl_parameters p ON p.organization_id = t.to_organization_id
LEFT JOIN po_headers_all h ON h.po_header_id = t.po_header_id
LEFT JOIN mtl_system_items_kfv k ON k.inventory_item_id = t.item_id AND k.organization_id = t.to_organization_id
LEFT JOIN po_interface_errors e ON e.interface_line_id = t.interface_transaction_id
WHERE t.to_organization_id IN (:orgs)
AND (t.processing_status_code = 'ERROR' OR t.transaction_status_code = 'ERROR' OR t.creation_date < SYSDATE - :hours/24)
ORDER BY t.creation_date""",
"asn": """
SELECT h.shipment_num, h.asn_type, v.vendor_name AS supplier, p.organization_code, po.segment1 AS po_number,
       k.concatenated_segments AS item, l.unit_of_measure, l.quantity_shipped, l.quantity_received,
       l.quantity_shipped - NVL(l.quantity_received,0) AS difference, h.shipped_date, h.expected_receipt_date,
       l.shipment_line_status_code AS line_status, COUNT(*) OVER () AS total_rows
FROM rcv_shipment_headers h
JOIN rcv_shipment_lines l ON l.shipment_header_id = h.shipment_header_id
JOIN mtl_parameters p ON p.organization_id = l.to_organization_id
LEFT JOIN ap_suppliers v ON v.vendor_id = h.vendor_id
LEFT JOIN po_headers_all po ON po.po_header_id = l.po_header_id
LEFT JOIN mtl_system_items_kfv k ON k.inventory_item_id = l.item_id AND k.organization_id = l.to_organization_id
WHERE h.asn_type IN ('ASN','ASBN') AND l.to_organization_id IN (:orgs)
AND NVL(l.shipment_line_status_code,'EXPECTED') <> 'CANCELLED'
AND h.expected_receipt_date < SYSDATE AND h.expected_receipt_date >= SYSDATE - :days
AND l.quantity_shipped <> NVL(l.quantity_received,0)
ORDER BY h.expected_receipt_date""",
"drop_ship": """
SELECT o.order_number, l.line_number, l.org_id, l.flow_status_code, l.ordered_quantity, l.order_quantity_uom AS order_uom,
       l.shipped_quantity, h.segment1 AS po_number, s.quantity AS po_quantity, s.unit_meas_lookup_code AS po_uom,
       s.quantity_received,
       CASE WHEN NVL(l.cancelled_flag,'N') = 'Y' THEN 'order line cancelled, PO still open'
            WHEN NVL(s.cancel_flag,'N') = 'Y' THEN 'PO shipment cancelled, order line still open'
            WHEN l.ordered_quantity <> s.quantity - NVL(s.quantity_cancelled,0) THEN 'ordered and PO quantities differ'
            ELSE 'received on PO, not shipped on the order' END AS issue, COUNT(*) OVER () AS total_rows
FROM oe_drop_ship_sources d
JOIN oe_order_lines_all l ON l.line_id = d.line_id
JOIN oe_order_headers_all o ON o.header_id = l.header_id
JOIN po_line_locations_all s ON s.line_location_id = d.line_location_id
JOIN po_headers_all h ON h.po_header_id = s.po_header_id
WHERE l.org_id IN (:units)
AND ((NVL(l.cancelled_flag,'N') = 'Y' AND NVL(s.cancel_flag,'N') <> 'Y' AND NVL(s.closed_code,'OPEN') = 'OPEN')
  OR (l.open_flag = 'Y' AND NVL(l.cancelled_flag,'N') <> 'Y'
      AND (NVL(s.cancel_flag,'N') = 'Y' OR l.ordered_quantity <> s.quantity - NVL(s.quantity_cancelled,0)
           OR (NVL(s.quantity_received,0) > 0 AND NVL(l.shipped_quantity,0) = 0))))
ORDER BY o.order_number, l.line_number""",
}


@tool(mcp, ACCESS)
def receiving_errors(db, organization_code: str = "", older_than_hours: float = 24) -> dict:
    """Receiving interface transactions in error, or waiting longer than older_than_hours, with their error messages."""
    return {"transactions": db.list(SQL["receiving"], orgs=db.inv_ids(organization_code), hours=older_than_hours),
            "note": "One row per error message. Rows with no destination organization are not shown, because access cannot be checked."}


@tool(mcp, ACCESS)
def asn_mismatches(db, organization_code: str = "", due_within_days: int = 90) -> dict:
    """Supplier ASN lines past their expected receipt date, due in the last due_within_days days, where received differs from shipped."""
    return {"asn_lines": db.list(SQL["asn"], orgs=db.inv_ids(organization_code), days=due_within_days)}


@tool(mcp, ACCESS)
def drop_ship_mismatches(db, org_id: int | None = None) -> dict:
    """Drop-ship sales order lines that do not agree with their purchase order: cancellation, quantity or receipt status."""
    return {"lines": db.list(SQL["drop_ship"], units=db.org_ids(org_id)),
            "note": "Quantities are compared as entered. If order_uom and po_uom differ, or the line was split, check before raising it."}


if __name__ == "__main__":
    mcp.run()
