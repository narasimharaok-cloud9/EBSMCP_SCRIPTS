"""Scenario 28: Projects - uncosted expenditures and unbilled revenue."""
from mcp.server import MCPServer
from ebs_common import tool
from scm_common import access, add_access_tool, date_range

mcp = MCPServer("ebs-scm-28-projects")
ACCESS = access("PA")
add_access_tool(mcp, ACCESS)

SQL = {
"uncosted_summary": """
SELECT e.org_id, e.system_linkage_function AS expenditure_class, e.cost_distributed_flag,
       NVL(e.cost_dist_rejection_code,'(none)') AS rejection_code, COUNT(*) AS items, MIN(e.expenditure_item_date) AS oldest
FROM pa_expenditure_items_all e
WHERE e.org_id IN (:orgs) AND e.cost_distributed_flag <> 'Y'
AND e.expenditure_item_date >= :date_from AND e.expenditure_item_date < CAST(:date_to AS DATE) + 1
GROUP BY e.org_id, e.system_linkage_function, e.cost_distributed_flag, NVL(e.cost_dist_rejection_code,'(none)')
ORDER BY items DESC""",
"uncosted": """
SELECT e.expenditure_item_id, p.segment1 AS project_number, t.task_number, e.org_id, e.expenditure_type,
       e.system_linkage_function AS expenditure_class, e.expenditure_item_date, e.quantity,
       e.cost_distributed_flag, e.cost_dist_rejection_code AS rejection_code, COUNT(*) OVER () AS total_rows
FROM pa_expenditure_items_all e
JOIN pa_tasks t ON t.task_id = e.task_id
JOIN pa_projects_all p ON p.project_id = t.project_id
WHERE e.org_id IN (:orgs) AND e.cost_distributed_flag <> 'Y'
AND e.expenditure_item_date >= :date_from AND e.expenditure_item_date < CAST(:date_to AS DATE) + 1
ORDER BY CASE WHEN e.cost_dist_rejection_code IS NULL THEN 1 ELSE 0 END, e.expenditure_item_date""",
"unbilled": """
SELECT x.project_number, x.project_name, x.org_id, x.currency, x.revenue_accrued, x.invoiced,
       x.revenue_accrued - x.invoiced AS unbilled_revenue, COUNT(*) OVER () AS total_rows
FROM (
  SELECT p.segment1 AS project_number, p.name AS project_name, p.org_id, p.projfunc_currency_code AS currency,
         SUM(NVL(f.projfunc_accrued_amount,0)) AS revenue_accrued, SUM(NVL(f.projfunc_billed_amount,0)) AS invoiced
  FROM pa_projects_all p JOIN pa_summary_project_fundings f ON f.project_id = p.project_id
  WHERE p.org_id IN (:orgs)
  GROUP BY p.segment1, p.name, p.org_id, p.projfunc_currency_code
) x
WHERE x.revenue_accrued - x.invoiced >= :min_amount
ORDER BY x.revenue_accrued - x.invoiced DESC""",
}


@tool(mcp, ACCESS)
def uncosted_expenditures(db, date_from: str, date_to: str, org_id: int | None = None) -> dict:
    """Project expenditure items dated in the range ('YYYY-MM-DD') that are not cost distributed, rejected ones first.
    Employee details are not returned."""
    scope = {"orgs": db.org_ids(org_id), **date_range(date_from, date_to)}
    return {"summary": db.query(SQL["uncosted_summary"], **scope)[0], "items": db.list(SQL["uncosted"], **scope)}


@tool(mcp, ACCESS)
def unbilled_revenue(db, org_id: int | None = None, min_amount: float = 1) -> dict:
    """Projects where revenue accrued is more than the amount invoiced, in project functional currency."""
    return {"projects": db.list(SQL["unbilled"], orgs=db.org_ids(org_id), min_amount=min_amount),
            "note": "Project-to-date totals as of now, whatever the revenue and invoice transfer status. "
                    "Agree with the unbilled receivable account before using it for an accrual."}


if __name__ == "__main__":
    mcp.run()
