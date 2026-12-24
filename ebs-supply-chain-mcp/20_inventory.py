"""Scenario 20: INV - stuck interface rows, negative on-hand and in-transit discrepancies."""
from mcp.server import MCPServer
from ebs_common import tool
from scm_common import access, add_access_tool

mcp = MCPServer("ebs-scm-20-inventory")
ACCESS = access()
add_access_tool(mcp, ACCESS)

SQL = {
"interface": """
SELECT t.transaction_interface_id, p.organization_code, k.concatenated_segments AS item, t.source_code,
       y.transaction_type_name AS transaction_type, t.transaction_quantity, t.transaction_uom, t.subinventory_code,
       t.transaction_date, t.process_flag, t.lock_flag, t.error_code, t.error_explanation, t.creation_date,
       COUNT(*) OVER () AS total_rows
FROM mtl_transactions_interface t
JOIN mtl_parameters p ON p.organization_id = t.organization_id
LEFT JOIN mtl_system_items_kfv k ON k.inventory_item_id = t.inventory_item_id AND k.organization_id = t.organization_id
LEFT JOIN mtl_transaction_types y ON y.transaction_type_id = t.transaction_type_id
WHERE t.organization_id IN (:orgs) AND (t.process_flag = 3 OR t.creation_date < SYSDATE - :hours/24)
ORDER BY CASE t.process_flag WHEN 3 THEN 0 ELSE 1 END, t.creation_date""",
"pending": """
SELECT t.transaction_temp_id, p.organization_code, k.concatenated_segments AS item,
       y.transaction_type_name AS transaction_type, t.primary_quantity, t.subinventory_code, t.transaction_date,
       t.process_flag, t.lock_flag, t.error_code, t.error_explanation, t.creation_date, COUNT(*) OVER () AS total_rows
FROM mtl_material_transactions_temp t
JOIN mtl_parameters p ON p.organization_id = t.organization_id
LEFT JOIN mtl_system_items_kfv k ON k.inventory_item_id = t.inventory_item_id AND k.organization_id = t.organization_id
LEFT JOIN mtl_transaction_types y ON y.transaction_type_id = t.transaction_type_id
WHERE t.organization_id IN (:orgs) AND NVL(t.transaction_status,1) <> 2
AND (t.process_flag = 'E' OR t.creation_date < SYSDATE - :hours/24)
ORDER BY CASE t.process_flag WHEN 'E' THEN 0 ELSE 1 END, t.creation_date""",
"negative": """
SELECT p.organization_code, k.concatenated_segments AS item, q.subinventory_code, q.locator_id, q.revision, q.lot_number,
       q.on_hand, k.primary_uom_code AS uom, COUNT(*) OVER () AS total_rows
FROM (SELECT o.organization_id, o.inventory_item_id, o.subinventory_code, o.locator_id, o.revision, o.lot_number,
             SUM(o.primary_transaction_quantity) AS on_hand
      FROM mtl_onhand_quantities_detail o WHERE o.organization_id IN (:orgs)
      GROUP BY o.organization_id, o.inventory_item_id, o.subinventory_code, o.locator_id, o.revision, o.lot_number
      HAVING SUM(o.primary_transaction_quantity) < 0) q
JOIN mtl_parameters p ON p.organization_id = q.organization_id
JOIN mtl_system_items_kfv k ON k.inventory_item_id = q.inventory_item_id AND k.organization_id = q.organization_id
ORDER BY q.on_hand""",
"in_transit": """
SELECT h.shipment_num, h.receipt_source_code, pf.organization_code AS from_org, pt.organization_code AS to_org,
       k.concatenated_segments AS item, l.unit_of_measure, h.shipped_date, l.quantity_shipped, l.quantity_received,
       l.quantity_shipped - NVL(l.quantity_received,0) AS expected_in_transit, NVL(s.quantity,0) AS in_transit_supply,
       NVL(s.quantity,0) - (l.quantity_shipped - NVL(l.quantity_received,0)) AS difference, COUNT(*) OVER () AS total_rows
FROM rcv_shipment_lines l
JOIN rcv_shipment_headers h ON h.shipment_header_id = l.shipment_header_id
JOIN mtl_parameters pf ON pf.organization_id = l.from_organization_id
JOIN mtl_parameters pt ON pt.organization_id = l.to_organization_id
LEFT JOIN mtl_system_items_kfv k ON k.inventory_item_id = l.item_id AND k.organization_id = l.to_organization_id
LEFT JOIN (SELECT m.shipment_line_id, SUM(m.quantity) AS quantity FROM mtl_supply m
           WHERE m.supply_type_code = 'SHIPMENT' GROUP BY m.shipment_line_id) s ON s.shipment_line_id = l.shipment_line_id
WHERE h.receipt_source_code IN ('INVENTORY','INTERNAL ORDER')
AND (l.from_organization_id IN (:orgs) OR l.to_organization_id IN (:orgs))
AND h.shipped_date >= SYSDATE - :days
AND NVL(l.shipment_line_status_code,'EXPECTED') IN ('EXPECTED','PARTIALLY RECEIVED')
AND ABS(NVL(s.quantity,0) - (l.quantity_shipped - NVL(l.quantity_received,0))) > 0.00001
ORDER BY h.shipped_date""",
}


@tool(mcp, ACCESS)
def stuck_transactions(db, organization_code: str = "", older_than_hours: float = 24) -> dict:
    """Material transactions in error, or waiting longer than older_than_hours, in the open interface and the pending table."""
    scope = {"orgs": db.inv_ids(organization_code), "hours": older_than_hours}
    return {"open_interface": db.list(SQL["interface"], **scope), "pending_transactions": db.list(SQL["pending"], **scope),
            "note": "Interface process_flag: 1 = ready, 2 = not ready, 3 = error. Allocated but untransacted move order lines are left out."}


@tool(mcp, ACCESS)
def negative_on_hand(db, organization_code: str = "") -> dict:
    """Negative on-hand by item, subinventory, locator, revision and lot, in primary unit of measure."""
    return {"negative": db.list(SQL["negative"], orgs=db.inv_ids(organization_code))}


@tool(mcp, ACCESS)
def in_transit_discrepancies(db, organization_code: str = "", shipped_within_days: int = 365) -> dict:
    """Open inter-organization shipment lines where the in-transit supply differs from quantity shipped less received."""
    return {"discrepancies": db.list(SQL["in_transit"], orgs=db.inv_ids(organization_code), days=shipped_within_days)}


if __name__ == "__main__":
    mcp.run()
