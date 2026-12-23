"""Scenario 26: Costing - uncosted or errored transactions, cost rollup and layer issues."""
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import tool
from scm_common import access, add_access_tool

mcp = MCPServer("ebs-scm-26-costing")
ACCESS = access()
add_access_tool(mcp, ACCESS)

SQL = {
"uncosted_summary": """
SELECT p.organization_code, CASE t.costed_flag WHEN 'E' THEN 'error' ELSE 'not costed' END AS state,
       COUNT(*) AS transactions, MIN(t.transaction_date) AS oldest
FROM mtl_material_transactions t JOIN mtl_parameters p ON p.organization_id = t.organization_id
WHERE t.costed_flag IN ('N','E') AND t.organization_id IN (:orgs)
GROUP BY p.organization_code, t.costed_flag ORDER BY transactions DESC""",
"uncosted": """
SELECT t.transaction_id, p.organization_code, k.concatenated_segments AS item, y.transaction_type_name AS transaction_type,
       t.primary_quantity, t.transaction_date, CASE t.costed_flag WHEN 'E' THEN 'error' ELSE 'not costed' END AS state,
       t.error_code, t.error_explanation, t.transaction_group_id, COUNT(*) OVER () AS total_rows
FROM mtl_material_transactions t
JOIN mtl_parameters p ON p.organization_id = t.organization_id
LEFT JOIN mtl_system_items_kfv k ON k.inventory_item_id = t.inventory_item_id AND k.organization_id = t.organization_id
LEFT JOIN mtl_transaction_types y ON y.transaction_type_id = t.transaction_type_id
WHERE t.costed_flag IN ('N','E') AND t.organization_id IN (:orgs)
AND (t.costed_flag = 'E' OR t.transaction_date < SYSDATE - :hours/24)
ORDER BY CASE t.costed_flag WHEN 'E' THEN 0 ELSE 1 END, t.transaction_id""",
"wip_cost": """
SELECT i.transaction_id, p.organization_code, w.wip_entity_name AS job, i.transaction_date, i.process_phase, i.process_status,
       e.error_message, COUNT(*) OVER () AS total_rows
FROM wip_cost_txn_interface i
JOIN mtl_parameters p ON p.organization_id = i.organization_id
LEFT JOIN wip_entities w ON w.wip_entity_id = i.wip_entity_id
LEFT JOIN wip_txn_interface_errors e ON e.transaction_id = i.transaction_id
WHERE i.organization_id IN (:orgs) AND (i.process_status = 3 OR i.transaction_date < SYSDATE - :hours/24)
ORDER BY i.transaction_date""",
"cost_type": """
SELECT c.cost_type_id FROM cst_cost_types c
WHERE UPPER(c.cost_type) = UPPER(:cost_type) AND (c.organization_id IS NULL OR c.organization_id = :org)""",
"rollup": """
SELECT k.concatenated_segments AS item, k.inventory_item_status_code AS item_status, f.item_cost AS frozen_cost, n.item_cost AS new_cost,
       n.item_cost - NVL(f.item_cost,0) AS change,
       CASE WHEN NVL(f.item_cost,0) <> 0 THEN ROUND((n.item_cost - f.item_cost) / f.item_cost * 100, 1) END AS change_percent,
       NVL(q.on_hand,0) AS on_hand, ROUND(NVL(q.on_hand,0) * (n.item_cost - NVL(f.item_cost,0)), 2) AS revaluation_effect,
       n.last_update_date AS rolled_up, COUNT(*) OVER () AS total_rows
FROM cst_item_costs n
JOIN mtl_system_items_kfv k ON k.inventory_item_id = n.inventory_item_id AND k.organization_id = n.organization_id
LEFT JOIN cst_item_costs f ON f.inventory_item_id = n.inventory_item_id AND f.organization_id = n.organization_id AND f.cost_type_id = 1
LEFT JOIN (SELECT o.inventory_item_id, SUM(o.primary_transaction_quantity) AS on_hand
           FROM mtl_onhand_quantities_detail o
           JOIN mtl_secondary_inventories s ON s.organization_id = o.organization_id AND s.secondary_inventory_name = o.subinventory_code
           WHERE o.organization_id = :org AND s.asset_inventory = 1 AND NVL(o.is_consigned,2) = 2
           GROUP BY o.inventory_item_id) q ON q.inventory_item_id = n.inventory_item_id
WHERE n.organization_id = :org AND n.cost_type_id = :cost_type_id
AND (NVL(n.item_cost,0) = 0 OR f.item_cost IS NULL OR ABS(n.item_cost - f.item_cost) >= ABS(f.item_cost) * :percent / 100)
AND NVL(n.item_cost,0) <> NVL(f.item_cost,-1)
ORDER BY ABS(NVL(q.on_hand,0) * (NVL(n.item_cost,0) - NVL(f.item_cost,0))) DESC""",
"zero_cost": """
SELECT p.organization_code, k.concatenated_segments AS item, q.on_hand, c.item_cost, COUNT(*) OVER () AS total_rows
FROM (SELECT o.organization_id, o.inventory_item_id, SUM(o.primary_transaction_quantity) AS on_hand
      FROM mtl_onhand_quantities_detail o
      JOIN mtl_secondary_inventories s ON s.organization_id = o.organization_id AND s.secondary_inventory_name = o.subinventory_code
      WHERE o.organization_id IN (:orgs) AND s.asset_inventory = 1 AND NVL(o.is_consigned,2) = 2
      GROUP BY o.organization_id, o.inventory_item_id HAVING SUM(o.primary_transaction_quantity) <> 0) q
JOIN mtl_parameters p ON p.organization_id = q.organization_id
JOIN mtl_system_items_kfv k ON k.inventory_item_id = q.inventory_item_id AND k.organization_id = q.organization_id
LEFT JOIN cst_item_costs c ON c.inventory_item_id = q.inventory_item_id AND c.organization_id = p.cost_organization_id
     AND c.cost_type_id = p.primary_cost_method
WHERE k.inventory_asset_flag = 'Y' AND p.primary_cost_method IN (1,2,5,6) AND NVL(p.process_enabled_flag,'N') <> 'Y'
AND NVL(c.item_cost,0) = 0
ORDER BY ABS(q.on_hand) DESC""",
"layers": """
SELECT p.organization_code, k.concatenated_segments AS item, x.cost_group_id, x.layer_quantity, x.on_hand,
       x.layer_quantity - x.on_hand AS difference,
       CASE WHEN x.layer_quantity < 0 THEN 'negative layer' ELSE 'layer differs from on-hand' END AS issue,
       COUNT(*) OVER () AS total_rows
FROM (
  SELECT u.organization_id, u.inventory_item_id, u.cost_group_id, SUM(u.layer_qty) AS layer_quantity, SUM(u.onhand_qty) AS on_hand
  FROM (
    SELECT l.organization_id, l.inventory_item_id, l.cost_group_id, l.layer_quantity AS layer_qty, 0 AS onhand_qty
    FROM cst_quantity_layers l WHERE l.organization_id IN (:orgs)
    UNION ALL
    SELECT o.organization_id, o.inventory_item_id, o.cost_group_id, 0, o.primary_transaction_quantity
    FROM mtl_onhand_quantities_detail o
    JOIN mtl_secondary_inventories s ON s.organization_id = o.organization_id AND s.secondary_inventory_name = o.subinventory_code
    WHERE o.organization_id IN (:orgs) AND s.asset_inventory = 1 AND NVL(o.is_consigned,2) = 2
  ) u GROUP BY u.organization_id, u.inventory_item_id, u.cost_group_id
) x
JOIN mtl_parameters p ON p.organization_id = x.organization_id
JOIN mtl_system_items_kfv k ON k.inventory_item_id = x.inventory_item_id AND k.organization_id = x.organization_id
WHERE p.primary_cost_method IN (2,5,6) AND k.inventory_asset_flag = 'Y' AND NVL(p.process_enabled_flag,'N') <> 'Y'
AND (x.layer_quantity < 0 OR ABS(x.layer_quantity - x.on_hand) > 0.00001)
ORDER BY ABS(x.layer_quantity - x.on_hand) DESC""",
}


@tool(mcp, ACCESS)
def uncosted_transactions(db, organization_code: str = "", older_than_hours: float = 24) -> dict:
    """Material transactions not costed or in cost error, and WIP resource cost transactions in error or waiting.
    The summary counts everything; the lists show errors and items older than older_than_hours."""
    orgs = db.inv_ids(organization_code)
    return {"summary": db.query(SQL["uncosted_summary"], orgs=orgs)[0],
            "material": db.list(SQL["uncosted"], orgs=orgs, hours=older_than_hours),
            "wip_resource": db.list(SQL["wip_cost"], orgs=orgs, hours=older_than_hours),
            "note": "One failed transaction can hold back the rest of its group, so start with the oldest error."}


@tool(mcp, ACCESS)
def cost_rollup_changes(db, organization_code: str, cost_type: str = "Pending", min_change_percent: float = 10) -> dict:
    """Standard costing: items in a rolled-up cost type whose cost is zero, new, or differs from Frozen by at least
    min_change_percent, with the effect on inventory value. Review it before a standard cost update."""
    org = db.inv_ids(organization_code)[0] if organization_code else None
    if org is None:
        raise ToolError("Give one organization_code.")
    ctype = db.query(SQL["cost_type"], cost_type=cost_type, org=org)[0]
    if not ctype:
        raise ToolError(f"Cost type {cost_type!r} does not exist for this organization.")
    return {"items": db.list(SQL["rollup"], org=org, cost_type_id=ctype[0]["cost_type_id"], percent=min_change_percent)}


@tool(mcp, ACCESS)
def cost_and_layer_issues(db, organization_code: str = "") -> dict:
    """Asset items on hand with zero cost, and average or layer cost quantities that are negative or differ from on-hand."""
    orgs = db.inv_ids(organization_code)
    return {"zero_cost": db.list(SQL["zero_cost"], orgs=orgs), "layers": db.list(SQL["layers"], orgs=orgs),
            "note": "Uncosted transactions cause layer differences, so clear those first. Some items are zero cost on purpose. "
                    "OPM (process) organizations are not covered."}


if __name__ == "__main__":
    mcp.run()
