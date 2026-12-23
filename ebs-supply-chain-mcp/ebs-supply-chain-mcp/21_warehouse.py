"""Scenario 21: WMS - LPN errors, open tasks and cycle-count variances."""
from mcp.server import MCPServer
from ebs_common import tool
from scm_common import access, add_access_tool, date_range

mcp = MCPServer("ebs-scm-21-warehouse")
ACCESS = access()
add_access_tool(mcp, ACCESS)

SQL = {
"lpn_mismatch": """
SELECT p.organization_code, n.license_plate_number AS lpn, c.meaning AS lpn_context, n.subinventory_code,
       k.concatenated_segments AS item, x.lpn_quantity, x.on_hand_quantity, x.lpn_quantity - x.on_hand_quantity AS difference,
       CASE WHEN x.lpn_quantity < 0 THEN 'negative LPN contents'
            WHEN x.on_hand_quantity < 0 THEN 'negative on-hand in LPN'
            ELSE 'contents differ from on-hand' END AS issue, COUNT(*) OVER () AS total_rows
FROM (
  SELECT u.organization_id, u.lpn_id, u.inventory_item_id, SUM(u.lpn_qty) AS lpn_quantity, SUM(u.onhand_qty) AS on_hand_quantity
  FROM (
    SELECT w.organization_id, w.parent_lpn_id AS lpn_id, w.inventory_item_id, w.primary_quantity AS lpn_qty, 0 AS onhand_qty
    FROM wms_lpn_contents w WHERE w.organization_id IN (:orgs) AND w.inventory_item_id IS NOT NULL
    UNION ALL
    SELECT o.organization_id, o.lpn_id, o.inventory_item_id, 0, o.primary_transaction_quantity
    FROM mtl_onhand_quantities_detail o WHERE o.organization_id IN (:orgs) AND o.lpn_id IS NOT NULL
  ) u GROUP BY u.organization_id, u.lpn_id, u.inventory_item_id
) x
JOIN wms_license_plate_numbers n ON n.lpn_id = x.lpn_id AND n.organization_id = x.organization_id
JOIN mtl_parameters p ON p.organization_id = x.organization_id
LEFT JOIN mtl_system_items_kfv k ON k.inventory_item_id = x.inventory_item_id AND k.organization_id = x.organization_id
LEFT JOIN mfg_lookups c ON c.lookup_type = 'WMS_LPN_CONTEXT' AND c.lookup_code = n.lpn_context
WHERE n.lpn_context IN (1,11)
AND (ABS(x.lpn_quantity - x.on_hand_quantity) > 0.00001 OR x.lpn_quantity < 0 OR x.on_hand_quantity < 0)
ORDER BY ABS(x.lpn_quantity - x.on_hand_quantity) DESC""",
"task_summary": """
SELECT p.organization_code, NVL(l.meaning, TO_CHAR(NVL(d.status, t.wms_task_status))) AS task_status,
       COUNT(*) AS tasks, MIN(t.creation_date) AS oldest
FROM mtl_material_transactions_temp t
JOIN mtl_parameters p ON p.organization_id = t.organization_id
LEFT JOIN wms_dispatched_tasks d ON d.transaction_temp_id = t.transaction_temp_id
LEFT JOIN mfg_lookups l ON l.lookup_type = 'WMS_TASK_STATUS' AND l.lookup_code = NVL(d.status, t.wms_task_status)
WHERE t.organization_id IN (:orgs) AND t.wms_task_type IS NOT NULL
GROUP BY p.organization_code, NVL(l.meaning, TO_CHAR(NVL(d.status, t.wms_task_status)))
ORDER BY tasks DESC""",
"old_tasks": """
SELECT t.transaction_temp_id AS task, p.organization_code, NVL(l.meaning, TO_CHAR(NVL(d.status, t.wms_task_status))) AS task_status,
       k.concatenated_segments AS item, t.primary_quantity, t.subinventory_code, t.creation_date, d.loaded_time,
       ROUND((SYSDATE - t.creation_date)*24,1) AS hours_open, COUNT(*) OVER () AS total_rows
FROM mtl_material_transactions_temp t
JOIN mtl_parameters p ON p.organization_id = t.organization_id
LEFT JOIN wms_dispatched_tasks d ON d.transaction_temp_id = t.transaction_temp_id
LEFT JOIN mfg_lookups l ON l.lookup_type = 'WMS_TASK_STATUS' AND l.lookup_code = NVL(d.status, t.wms_task_status)
LEFT JOIN mtl_system_items_kfv k ON k.inventory_item_id = t.inventory_item_id AND k.organization_id = t.organization_id
WHERE t.organization_id IN (:orgs) AND t.wms_task_type IS NOT NULL AND t.creation_date < SYSDATE - :hours/24
ORDER BY t.creation_date""",
"cycle_counts": """
SELECT p.organization_code, h.cycle_count_header_name AS cycle_count, k.concatenated_segments AS item, e.subinventory,
       e.lot_number, NVL(l.meaning, TO_CHAR(e.entry_status_code)) AS entry_status, e.count_date_current AS count_date,
       e.system_quantity_current AS system_quantity, e.count_quantity_current AS count_quantity,
       e.count_quantity_current - e.system_quantity_current AS variance, e.adjustment_quantity, e.adjustment_amount,
       COUNT(*) OVER () AS total_rows
FROM mtl_cycle_count_entries e
JOIN mtl_cycle_count_headers h ON h.cycle_count_header_id = e.cycle_count_header_id
JOIN mtl_parameters p ON p.organization_id = e.organization_id
LEFT JOIN mtl_system_items_kfv k ON k.inventory_item_id = e.inventory_item_id AND k.organization_id = e.organization_id
LEFT JOIN mfg_lookups l ON l.lookup_type = 'MTL_CC_ENTRY_STATUSES' AND l.lookup_code = e.entry_status_code
WHERE e.organization_id IN (:orgs) AND e.count_date_current >= :date_from AND e.count_date_current < CAST(:date_to AS DATE) + 1
AND (e.entry_status_code IN (2,3) OR NVL(e.adjustment_quantity,0) <> 0
     OR ABS(e.count_quantity_current - e.system_quantity_current) > 0.00001)
ORDER BY ABS(NVL(e.adjustment_amount,0)) DESC, ABS(e.count_quantity_current - e.system_quantity_current) DESC""",
}


@tool(mcp, ACCESS)
def lpn_errors(db, organization_code: str = "") -> dict:
    """LPNs in inventory or picked whose contents are negative or differ from on-hand, in primary unit of measure."""
    return {"lpns": db.list(SQL["lpn_mismatch"], orgs=db.inv_ids(organization_code)),
            "note": "A transaction being processed right now can show briefly as a difference. Check again before raising it."}


@tool(mcp, ACCESS)
def open_tasks(db, organization_code: str = "", older_than_hours: float = 24) -> dict:
    """Open warehouse tasks: counts by status, and the tasks open longer than older_than_hours."""
    orgs = db.inv_ids(organization_code)
    return {"summary": db.query(SQL["task_summary"], orgs=orgs)[0],
            "older_tasks": db.list(SQL["old_tasks"], orgs=orgs, hours=older_than_hours)}


@tool(mcp, ACCESS)
def cycle_count_variances(db, date_from: str, date_to: str, organization_code: str = "") -> dict:
    """Cycle count entries counted in the date range ('YYYY-MM-DD') with a variance, an adjustment, or waiting for approval or recount."""
    return {"entries": db.list(SQL["cycle_counts"], orgs=db.inv_ids(organization_code), **date_range(date_from, date_to))}


if __name__ == "__main__":
    mcp.run()
