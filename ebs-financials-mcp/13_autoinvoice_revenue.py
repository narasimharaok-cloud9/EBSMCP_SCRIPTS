"""Scenario 13: AR - AutoInvoice rejections and revenue-recognition exceptions."""
from mcp.server import MCPServer
from ebs_common import tool
from fin_common import access, add_access_tool, date_range

mcp = MCPServer("ebs-fin-13-autoinvoice-revenue")
AR = access("AR")
add_access_tool(mcp, AR)

SQL = {
"error_summary": """
SELECT e.message_text, COUNT(DISTINCT e.interface_line_id) AS lines
FROM ra_interface_errors_all e JOIN ra_interface_lines_all l ON l.interface_line_id = e.interface_line_id
WHERE l.org_id IN (:orgs) GROUP BY e.message_text ORDER BY lines DESC""",
"errors": """
SELECT l.interface_line_id, l.org_id, l.batch_source_name, l.interface_line_context, l.sales_order, l.trx_number,
       l.gl_date, l.currency_code AS currency, l.amount, e.message_text, e.invalid_value, l.creation_date,
       COUNT(*) OVER () AS total_rows
FROM ra_interface_errors_all e JOIN ra_interface_lines_all l ON l.interface_line_id = e.interface_line_id
WHERE l.org_id IN (:orgs) ORDER BY l.creation_date""",
"waiting": """
SELECT l.org_id, l.batch_source_name, l.currency_code AS currency, COUNT(*) AS lines, SUM(l.amount) AS amount,
       MIN(l.creation_date) AS oldest
FROM ra_interface_lines_all l
WHERE l.org_id IN (:orgs) AND NVL(l.interface_status,'~') <> 'P'
AND NOT EXISTS (SELECT 1 FROM ra_interface_errors_all e WHERE e.interface_line_id = l.interface_line_id)
GROUP BY l.org_id, l.batch_source_name, l.currency_code ORDER BY lines DESC""",
"revenue_not_run": """
SELECT t.customer_trx_id, t.trx_number, t.org_id, t.trx_date, t.invoice_currency_code AS currency,
       COUNT(*) AS lines, SUM(l.extended_amount) AS amount, COUNT(*) OVER () AS total_rows
FROM ra_customer_trx_lines_all l
JOIN ra_customer_trx_all t ON t.customer_trx_id = l.customer_trx_id
WHERE t.org_id IN (:orgs) AND t.complete_flag = 'Y' AND l.line_type = 'LINE'
AND l.accounting_rule_id IS NOT NULL AND l.autorule_complete_flag = 'N'
AND t.trx_date >= :date_from AND t.trx_date < CAST(:date_to AS DATE) + 1
GROUP BY t.customer_trx_id, t.trx_number, t.org_id, t.trx_date, t.invoice_currency_code
ORDER BY ABS(SUM(l.extended_amount)) DESC""",
"deferred": """
SELECT t.customer_trx_id, t.trx_number, t.org_id, t.trx_date, t.invoice_currency_code AS currency,
       SUM(d.amount_due_original) AS line_amount, SUM(NVL(d.amount_recognized,0)) AS recognized,
       SUM(d.amount_due_original - NVL(d.amount_recognized,0)) AS deferred, COUNT(*) OVER () AS total_rows
FROM ar_deferred_lines_all d JOIN ra_customer_trx_all t ON t.customer_trx_id = d.customer_trx_id
WHERE t.org_id IN (:orgs) AND t.trx_date >= :date_from AND t.trx_date < CAST(:date_to AS DATE) + 1
GROUP BY t.customer_trx_id, t.trx_number, t.org_id, t.trx_date, t.invoice_currency_code
HAVING SUM(d.amount_due_original - NVL(d.amount_recognized,0)) <> 0
ORDER BY ABS(SUM(d.amount_due_original - NVL(d.amount_recognized,0))) DESC""",
}


@tool(mcp, AR)
def autoinvoice_rejections(db, org_id: int | None = None) -> dict:
    """Rejected AutoInvoice lines: counts by error message, the lines, and lines still waiting without an error."""
    orgs = db.org_ids(org_id)
    return {"by_error": db.query(SQL["error_summary"], orgs=orgs)[0], "rejected": db.list(SQL["errors"], orgs=orgs),
            "waiting_without_error": db.query(SQL["waiting"], orgs=orgs)[0],
            "note": "Interface lines with no operating unit are not shown, because access to them cannot be checked."}


@tool(mcp, AR)
def revenue_exceptions(db, date_from: str, date_to: str, org_id: int | None = None) -> dict:
    """Transactions dated in the range ('YYYY-MM-DD') whose revenue recognition has not run,
    and revenue still deferred by a collectibility or other contingency."""
    scope = {"orgs": db.org_ids(org_id), **date_range(date_from, date_to)}
    return {"recognition_not_run": db.list(SQL["revenue_not_run"], **scope), "deferred": db.list(SQL["deferred"], **scope),
            "note": "Deferred revenue can be correct. Review the contingency on each transaction."}


if __name__ == "__main__":
    mcp.run()
