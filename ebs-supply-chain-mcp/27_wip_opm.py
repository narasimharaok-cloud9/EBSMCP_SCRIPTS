"""Scenario 27: WIP/OPM - open job or batch variances."""
from mcp.server import MCPServer
from ebs_common import tool
from scm_common import access, add_access_tool

mcp = MCPServer("ebs-scm-27-wip-opm")
ACCESS = access()
add_access_tool(mcp, ACCESS)

def _sum(*cols):
    return " + ".join(f"NVL(b.{c},0)" for c in cols)


# Cost elements held on WIP_PERIOD_BALANCES: this level (tl_) and previous level (pl_)
_PL = ["pl_material", "pl_material_overhead", "pl_resource", "pl_overhead", "pl_outside_processing"]
_TL = ["tl_resource", "tl_overhead", "tl_outside_processing"]
_TLM = ["tl_material", "tl_material_overhead"]
COSTS_IN = _sum(*[c + "_in" for c in _PL + _TL])
COSTS_OUT = _sum(*[c + "_out" for c in _PL + _TL + _TLM])
COSTS_VAR = _sum(*[c + "_var" for c in _PL + _TL + _TLM])

SQL = {
"jobs": f"""
SELECT p.organization_code, e.wip_entity_name AS job, k.concatenated_segments AS assembly, j.class_code,
       NVL(l.meaning, TO_CHAR(j.status_type)) AS status, j.scheduled_completion_date, j.date_completed,
       j.start_quantity, j.quantity_completed, j.quantity_scrapped, x.costs_in, x.costs_out, x.variances_posted,
       x.costs_in - x.costs_out - x.variances_posted AS open_balance, COUNT(*) OVER () AS total_rows
FROM wip_discrete_jobs j
JOIN wip_entities e ON e.wip_entity_id = j.wip_entity_id AND e.organization_id = j.organization_id
JOIN mtl_parameters p ON p.organization_id = j.organization_id
JOIN (SELECT b.wip_entity_id, b.organization_id,
             SUM({COSTS_IN}) AS costs_in,
             SUM({COSTS_OUT}) AS costs_out,
             SUM({COSTS_VAR}) AS variances_posted
      FROM wip_period_balances b WHERE b.organization_id IN (:orgs)
      GROUP BY b.wip_entity_id, b.organization_id) x ON x.wip_entity_id = j.wip_entity_id AND x.organization_id = j.organization_id
LEFT JOIN mtl_system_items_kfv k ON k.inventory_item_id = j.primary_item_id AND k.organization_id = j.organization_id
LEFT JOIN mfg_lookups l ON l.lookup_type = 'WIP_JOB_STATUS' AND l.lookup_code = j.status_type
WHERE j.organization_id IN (:orgs) AND j.status_type <> 12
AND ABS(x.costs_in - x.costs_out - x.variances_posted) >= :min_amount
AND (:only_complete = 'N' OR j.status_type IN (4,5,7,14,15))
ORDER BY ABS(x.costs_in - x.costs_out - x.variances_posted) DESC""",
"batches": """
SELECT p.organization_code, h.batch_no,
       CASE h.batch_status WHEN 2 THEN 'in process' WHEN 3 THEN 'completed, not closed' END AS status,
       h.actual_start_date, h.plan_cmplt_date, h.actual_cmplt_date,
       CASE d.line_type WHEN -1 THEN 'ingredient' WHEN 1 THEN 'product' WHEN 2 THEN 'by-product' END AS line_type,
       k.concatenated_segments AS item, d.dtl_um AS uom, d.plan_qty, d.actual_qty, d.actual_qty - d.plan_qty AS variance,
       ROUND((d.actual_qty - d.plan_qty) / NULLIF(d.plan_qty,0) * 100, 1) AS variance_percent, COUNT(*) OVER () AS total_rows
FROM gme_batch_header h
JOIN gme_material_details d ON d.batch_id = h.batch_id
JOIN mtl_parameters p ON p.organization_id = h.organization_id
LEFT JOIN mtl_system_items_kfv k ON k.inventory_item_id = d.inventory_item_id AND k.organization_id = h.organization_id
WHERE h.organization_id IN (:orgs) AND h.batch_type = 0
AND (h.batch_status = 3 OR (h.batch_status = 2 AND h.plan_cmplt_date < SYSDATE))
AND ABS(d.actual_qty - d.plan_qty) >= ABS(d.plan_qty) * :percent / 100 AND d.actual_qty <> d.plan_qty
ORDER BY h.actual_cmplt_date, h.batch_no, d.line_type""",
}


@tool(mcp, ACCESS)
def job_balances(db, organization_code: str = "", min_amount: float = 1, only_complete: bool = False) -> dict:
    """Discrete jobs not closed that still hold a WIP balance: costs in, less costs out and variances posted.
    For a completed job, that balance becomes the variance when the job is closed. only_complete=True shows completed jobs only."""
    return {"jobs": db.list(SQL["jobs"], orgs=db.inv_ids(organization_code), min_amount=min_amount,
                            only_complete="Y" if only_complete else "N"),
            "note": "For jobs still running, the balance is normal work in process. Estimated scrap accounting is not included. "
                    "Repetitive schedules and flow schedules are not covered."}


@tool(mcp, ACCESS)
def batch_variances(db, organization_code: str = "", min_variance_percent: float = 5) -> dict:
    """OPM batches completed but not closed, or in process past their planned completion, with material lines whose
    actual quantity differs from plan by at least min_variance_percent."""
    return {"lines": db.list(SQL["batches"], orgs=db.inv_ids(organization_code), percent=min_variance_percent),
            "note": "Quantity variances only, not cost variances."}


if __name__ == "__main__":
    mcp.run()
