"""Scenario 25: Inter-org - delayed or partly received transfers."""
from mcp.server import MCPServer
from ebs_common import tool
from scm_common import access, add_access_tool

mcp = MCPServer("ebs-scm-25-interorg-shipments")
ACCESS = access()
add_access_tool(mcp, ACCESS)

SQL = {
"transfers": """
SELECT h.shipment_num, CASE h.receipt_source_code WHEN 'INTERNAL ORDER' THEN 'internal order' ELSE 'inter-org transfer' END AS type,
       pf.organization_code AS from_org, pt.organization_code AS to_org, k.concatenated_segments AS item, l.unit_of_measure,
       l.quantity_shipped, NVL(l.quantity_received,0) AS quantity_received,
       l.quantity_shipped - NVL(l.quantity_received,0) AS outstanding, h.shipped_date, h.expected_receipt_date,
       ROUND(SYSDATE - h.shipped_date) AS days_since_shipped,
       CASE WHEN h.expected_receipt_date IS NULL THEN NULL
            WHEN h.expected_receipt_date < SYSDATE THEN ROUND(SYSDATE - h.expected_receipt_date) ELSE 0 END AS days_overdue,
       CASE WHEN NVL(l.quantity_received,0) > 0 THEN 'partly received' ELSE 'not received' END AS state,
       COUNT(*) OVER () AS total_rows
FROM rcv_shipment_lines l
JOIN rcv_shipment_headers h ON h.shipment_header_id = l.shipment_header_id
JOIN mtl_parameters pf ON pf.organization_id = l.from_organization_id
JOIN mtl_parameters pt ON pt.organization_id = l.to_organization_id
LEFT JOIN mtl_system_items_kfv k ON k.inventory_item_id = l.item_id AND k.organization_id = l.to_organization_id
WHERE h.receipt_source_code IN ('INVENTORY','INTERNAL ORDER')
AND (l.from_organization_id IN (:orgs) OR l.to_organization_id IN (:orgs))
AND NVL(l.shipment_line_status_code,'EXPECTED') IN ('EXPECTED','PARTIALLY RECEIVED')
AND l.quantity_shipped > NVL(l.quantity_received,0)
AND (h.expected_receipt_date < SYSDATE OR h.shipped_date < SYSDATE - :days OR NVL(l.quantity_received,0) > 0)
ORDER BY h.shipped_date""",
}


@tool(mcp, ACCESS)
def delayed_transfers(db, organization_code: str = "", shipped_days_ago: int = 7) -> dict:
    """In-transit inter-org transfers and internal orders that are overdue, partly received, or shipped more than shipped_days_ago days ago."""
    return {"transfers": db.list(SQL["transfers"], orgs=db.inv_ids(organization_code), days=shipped_days_ago),
            "note": "Shows a transfer when either organization is accessible. Direct transfers have no in-transit step and are not listed."}


if __name__ == "__main__":
    mcp.run()
