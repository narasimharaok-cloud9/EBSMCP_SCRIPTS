"""Scenario 11: AP - unsubmitted or unapproved expense reports."""
from mcp.server import MCPServer
from ebs_common import tool
from fin_common import access, add_access_tool, date_range

mcp = MCPServer("ebs-fin-11-expense-reports")
AP = access("SQLAP")
add_access_tool(mcp, AP)

SQL = {
"open_reports": """
SELECT e.report_header_id, e.invoice_num AS report_number, e.org_id, NVL(e.expense_status_code,'(none)') AS status_code,
       e.week_end_date AS report_date, e.report_submitted_date AS submitted_date,
       ROUND(SYSDATE - NVL(e.report_submitted_date, e.creation_date)) AS days_waiting,
       e.default_currency_code AS currency, e.total, COUNT(*) OVER () AS total_rows
FROM ap_expense_report_headers_all e
WHERE e.org_id IN (:orgs) AND e.week_end_date >= :date_from AND e.week_end_date < CAST(:date_to AS DATE) + 1
AND NVL(e.vouchno,0) = 0
AND NVL(e.expense_status_code,'(none)') NOT IN ('PAID','PARPAY','CANCELLED')
ORDER BY days_waiting DESC""",
"summary": """
SELECT NVL(e.expense_status_code,'(none)') AS status_code, e.default_currency_code AS currency,
       COUNT(*) AS reports, SUM(e.total) AS total
FROM ap_expense_report_headers_all e
WHERE e.org_id IN (:orgs) AND e.week_end_date >= :date_from AND e.week_end_date < CAST(:date_to AS DATE) + 1
AND NVL(e.vouchno,0) = 0
AND NVL(e.expense_status_code,'(none)') NOT IN ('PAID','PARPAY','CANCELLED')
GROUP BY NVL(e.expense_status_code,'(none)'), e.default_currency_code
ORDER BY reports DESC""",
}
GROUPS = {"SAVED": "not submitted", "INPROGRESS": "not submitted", "WITHDRAWN": "not submitted",
          "REJECTED": "returned to employee", "RETURNED": "returned to employee",
          "SUBMITTED": "waiting for approval", "PENDMGR": "waiting for approval",
          "PAYAPPR": "waiting for approval", "MGRAPPR": "waiting for Payables",
          "MGRPAYAPPR": "approved, not yet in AP", "INVOICED": "approved, not yet in AP",   # vouchno is 0 until it is exported
          "(none)": "no status recorded, usually saved or in progress"}


@tool(mcp, AP)
def open_expense_reports(db, date_from: str, date_to: str, org_id: int | None = None) -> dict:
    """Expense reports with a report date in the range ('YYYY-MM-DD') that are not yet AP invoices,
    summarised by status and listed oldest first. Employee details are not returned."""
    scope = {"orgs": db.org_ids(org_id), **date_range(date_from, date_to)}
    summary, reports = db.query(SQL["summary"], **scope)[0], db.list(SQL["open_reports"], **scope)
    for r in summary + reports["rows"]:
        r["stage"] = GROUPS.get(r["status_code"], "other (see status_code)")
    return {"summary": summary, "reports": reports,
            "note": "Expenses that employees have not yet entered in iExpenses are not visible."}


if __name__ == "__main__":
    mcp.run()
