"""Scenario 29: SCP - plan versus actual on-hand and PO supply, late orders and expedites (Oracle ASCP).

If ASCP runs on its own database, set EBS_ASCP_DB_DSN, EBS_ASCP_DB_USER and EBS_ASCP_DB_PASSWORD.
"""
import os
from contextlib import contextmanager

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from ebs_common import max_rows, open_connection, tool
from scm_common import ScmDb, access, add_access_tool

mcp = MCPServer("ebs-scm-29-supply-planning")
ACCESS = access("PO")
add_access_tool(mcp, ACCESS)

# Planning tables: read from the ASCP database
SQL_PLAN = {
"instance": """
SELECT i.instance_id, i.instance_code FROM msc_apps_instances i
WHERE (:code IS NULL OR i.instance_code = :code)""",
"plans": """
SELECT p.plan_id, p.compile_designator AS plan_name, p.data_completion_date, p.plan_completion_date, p.cutoff_date,
       ROUND(SYSDATE - p.plan_completion_date, 1) AS plan_age_days
FROM msc_plans p
WHERE p.plan_id > 0 AND EXISTS (SELECT 1 FROM msc_plan_organizations o WHERE o.plan_id = p.plan_id
                                AND o.sr_instance_id = :instance_id AND o.organization_id IN (:orgs))
ORDER BY p.plan_completion_date DESC NULLS LAST""",
"plan_supply": """
SELECT i.sr_inventory_item_id AS item_id, i.item_name AS item,
       SUM(CASE WHEN s.order_type = 18 THEN s.new_order_quantity ELSE 0 END) AS on_hand,
       SUM(CASE WHEN s.order_type = 1 THEN s.new_order_quantity ELSE 0 END) AS open_po
FROM msc_supplies s
JOIN msc_system_items i ON i.plan_id = s.plan_id AND i.sr_instance_id = s.sr_instance_id
     AND i.organization_id = s.organization_id AND i.inventory_item_id = s.inventory_item_id
WHERE s.plan_id = :plan_id AND s.sr_instance_id = :instance_id AND s.organization_id = :org AND s.order_type IN (1,18)
GROUP BY i.sr_inventory_item_id, i.item_name""",
"reschedules": """
SELECT i.item_name AS item, i.planner_code,
       CASE s.order_type WHEN 1 THEN 'purchase order' WHEN 2 THEN 'requisition' ELSE 'work order' END AS order_type,
       s.order_number, s.new_order_quantity AS quantity, s.old_schedule_date AS current_due_date, s.new_schedule_date AS suggested_date,
       ROUND(s.new_schedule_date - s.old_schedule_date) AS days_change,
       CASE WHEN s.disposition_status_type = 2 THEN 'cancel'
            WHEN s.new_schedule_date < s.old_schedule_date THEN 'expedite' ELSE 'push out' END AS action,
       COUNT(*) OVER () AS total_rows
FROM msc_supplies s
JOIN msc_system_items i ON i.plan_id = s.plan_id AND i.sr_instance_id = s.sr_instance_id
     AND i.organization_id = s.organization_id AND i.inventory_item_id = s.inventory_item_id
WHERE s.plan_id = :plan_id AND s.sr_instance_id = :instance_id AND s.organization_id = :org AND s.order_type IN (1,2,3)
AND (s.disposition_status_type = 2 OR ABS(s.new_schedule_date - s.old_schedule_date) >= :days)
ORDER BY CASE WHEN s.disposition_status_type = 2 THEN 1 WHEN s.new_schedule_date < s.old_schedule_date THEN 0 ELSE 2 END,
         s.new_schedule_date""",
"late_demand": """
SELECT d.order_number, i.item_name AS item, i.planner_code, d.using_requirement_quantity AS quantity,
       d.using_assembly_demand_date AS demand_date, d.dmd_satisfied_date AS satisfied_date,
       ROUND(d.dmd_satisfied_date - d.using_assembly_demand_date) AS days_late, COUNT(*) OVER () AS total_rows
FROM msc_demands d
JOIN msc_system_items i ON i.plan_id = d.plan_id AND i.sr_instance_id = d.sr_instance_id
     AND i.organization_id = d.organization_id AND i.inventory_item_id = d.inventory_item_id
WHERE d.plan_id = :plan_id AND d.sr_instance_id = :instance_id AND d.organization_id = :org AND d.origination_type = 30
AND d.dmd_satisfied_date - d.using_assembly_demand_date >= :days
ORDER BY d.dmd_satisfied_date - d.using_assembly_demand_date DESC""",
}
# Execution tables: read from the EBS database
SQL = {
"on_hand": """
SELECT o.inventory_item_id AS item_id, SUM(o.primary_transaction_quantity) AS quantity
FROM mtl_onhand_quantities_detail o
JOIN mtl_secondary_inventories s ON s.organization_id = o.organization_id AND s.secondary_inventory_name = o.subinventory_code
WHERE o.organization_id = :org AND s.availability_type = 1
GROUP BY o.inventory_item_id""",
"open_po": """
SELECT m.item_id, SUM(m.to_org_primary_quantity) AS quantity
FROM mtl_supply m
WHERE m.supply_type_code = 'PO' AND m.to_organization_id = :org AND m.destination_type_code = 'INVENTORY' AND m.item_id IS NOT NULL
GROUP BY m.item_id""",
"items": """
SELECT k.concatenated_segments AS item FROM mtl_system_items_kfv k
WHERE k.organization_id = :org AND k.inventory_item_id = :item_id""",
"overdue_po": """
SELECT h.segment1 AS po_number, l.line_num, s.shipment_num, v.vendor_name AS supplier, k.concatenated_segments AS item,
       s.unit_meas_lookup_code AS uom, s.quantity - NVL(s.quantity_received,0) - NVL(s.quantity_cancelled,0) AS quantity_due,
       NVL(s.promised_date, s.need_by_date) AS due_date,
       ROUND(SYSDATE - NVL(s.promised_date, s.need_by_date)) AS days_late, COUNT(*) OVER () AS total_rows
FROM po_line_locations_all s
JOIN po_headers_all h ON h.po_header_id = s.po_header_id
JOIN po_lines_all l ON l.po_line_id = s.po_line_id
LEFT JOIN ap_suppliers v ON v.vendor_id = h.vendor_id
LEFT JOIN mtl_system_items_kfv k ON k.inventory_item_id = l.item_id AND k.organization_id = s.ship_to_organization_id
WHERE s.ship_to_organization_id = :org AND s.org_id IN (:units) AND s.approved_flag = 'Y' AND NVL(s.cancel_flag,'N') <> 'Y'
AND NVL(s.closed_code,'OPEN') = 'OPEN' AND s.shipment_type IN ('STANDARD','BLANKET','SCHEDULED')
AND s.quantity - NVL(s.quantity_received,0) - NVL(s.quantity_cancelled,0) > 0
AND NVL(s.promised_date, s.need_by_date) < SYSDATE - :days
ORDER BY NVL(s.promised_date, s.need_by_date)""",
}
BIG = 200000   # items compared in one organization


@contextmanager
def planning(db):
    """The ASCP database: the same connection, or a separate one if configured."""
    dsn = os.environ.get("EBS_ASCP_DB_DSN")
    if not dsn:
        yield db
        return
    user = os.environ.get("EBS_ASCP_DB_USER", "")
    if user.upper() in ("APPS", "SYS", "SYSTEM", "APPLSYS"):
        raise ToolError(f"Refusing to connect to ASCP as {user.upper()}. Use a read-only account.")
    conn = open_connection(user, os.environ.get("EBS_ASCP_DB_PASSWORD"), dsn)
    try:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
        yield ScmDb(conn)
    finally:
        conn.close()


def instance_id(plan_db):
    code = os.environ.get("EBS_ASCP_INSTANCE_CODE") or None
    rows = plan_db.query(SQL_PLAN["instance"], code=code)[0]
    if len(rows) != 1:
        raise ToolError(f"Set EBS_ASCP_INSTANCE_CODE to the planning instance code of this EBS system. Found: {[r['instance_code'] for r in rows]}")
    return rows[0]["instance_id"]


def pick(db, plan_db, plan_name, organization_code):
    if not organization_code:
        raise ToolError("Give one organization_code.")
    org, inst = db.inv_ids(organization_code), instance_id(plan_db)
    plans = [p for p in plan_db.query(SQL_PLAN["plans"], limit=1000, instance_id=inst, orgs=org)[0]
             if p["plan_name"].upper() == plan_name.strip().upper()]
    if not plans:
        raise ToolError(f"Plan {plan_name!r} does not exist for organization {organization_code}. Use list_plans.")
    if not plans[0]["plan_completion_date"]:
        raise ToolError(f"Plan {plan_name!r} has not completed, so its results are not usable.")
    return org[0], inst, plans[0]


def compare(plan_rows, on_hand, open_po, tolerance):
    actual = {}
    for key, rows in (("on_hand", on_hand), ("open_po", open_po)):
        for r in rows:
            actual.setdefault(r["item_id"], {})[key] = r["quantity"] or 0
    planned = {r["item_id"]: r for r in plan_rows}
    out = []
    for item_id in planned.keys() | actual.keys():
        p, a = planned.get(item_id, {}), actual.get(item_id, {})
        row = {"item_id": item_id, "item": p.get("item")}
        for key in ("on_hand", "open_po"):
            row["plan_" + key], row["actual_" + key] = p.get(key) or 0, a.get(key) or 0
            row[key + "_change"] = round(row["actual_" + key] - row["plan_" + key], 5)
        if max(abs(row["on_hand_change"]), abs(row["open_po_change"])) > tolerance:
            out.append(row)
    return sorted(out, key=lambda r: -max(abs(r["on_hand_change"]), abs(r["open_po_change"])))


@tool(mcp, ACCESS)
def list_plans(db, organization_code: str = "") -> dict:
    """ASCP plans that include the accessible organizations, with when they last completed."""
    with planning(db) as pdb:
        return {"plans": pdb.list(SQL_PLAN["plans"], instance_id=instance_id(pdb), orgs=db.inv_ids(organization_code)),
                "note": "data_completion_date is when the plan took its snapshot of EBS data."}


@tool(mcp, ACCESS)
def plan_vs_actual(db, plan_name: str, organization_code: str, tolerance: float = 0) -> dict:
    """Compare the on-hand and open PO quantities the plan used with EBS now, by item, for one organization."""
    with planning(db) as pdb:
        org, inst, plan = pick(db, pdb, plan_name, organization_code)
        planned, c1 = pdb.query(SQL_PLAN["plan_supply"], limit=BIG, plan_id=plan["plan_id"], instance_id=inst, org=org)
    on_hand, c2 = db.query(SQL["on_hand"], limit=BIG, org=org)
    open_po, c3 = db.query(SQL["open_po"], limit=BIG, org=org)
    if c1 or c2 or c3:
        raise ToolError(f"More than {BIG} items in this organization; the comparison would be incomplete.")
    rows = compare(planned, on_hand, open_po, tolerance)
    shown = rows[:max_rows()]
    for r in shown:
        if not r["item"]:
            name = db.query(SQL["items"], org=org, item_id=r["item_id"])[0]
            r["item"], r["in_plan"] = name[0]["item"] if name else None, False
    return {"plan": plan, "items_with_change": len(rows), "items": shown,
            "note": "Changes include normal receipts and issues since the plan snapshot. On-hand covers nettable subinventories; "
                    "open PO covers approved supply not yet received. Items with in_plan = false had no such supply in the plan."}


@tool(mcp, ACCESS)
def reschedule_actions(db, plan_name: str, organization_code: str, min_days: int = 1) -> dict:
    """Orders the plan suggests to expedite, push out or cancel, expedites first."""
    with planning(db) as pdb:
        org, inst, plan = pick(db, pdb, plan_name, organization_code)
        return {"plan": plan, "actions": pdb.list(SQL_PLAN["reschedules"], plan_id=plan["plan_id"], instance_id=inst, org=org, days=min_days)}


@tool(mcp, ACCESS)
def late_orders(db, plan_name: str, organization_code: str, min_days: int = 1) -> dict:
    """Sales orders the plan expects to satisfy late, and EBS purchase orders already overdue."""
    with planning(db) as pdb:
        org, inst, plan = pick(db, pdb, plan_name, organization_code)
        late = pdb.list(SQL_PLAN["late_demand"], plan_id=plan["plan_id"], instance_id=inst, org=org, days=min_days)
    return {"plan": plan, "late_sales_orders": late,
            "overdue_purchase_orders": db.list(SQL["overdue_po"], org=org, units=db.org_ids(), days=min_days),
            "note": "Late sales orders are as of the plan run. Overdue purchase orders are as of now."}


if __name__ == "__main__":
    mcp.run()
