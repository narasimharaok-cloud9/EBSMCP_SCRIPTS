"""Scenario 44: Detect late entries, reopened periods and accruals that never reversed."""
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import parse_dt, tool
from access_common import access, add_access_tool

mcp = MCPServer("ebs-post-44-late-entries")
ACCESS = access()
add_access_tool(mcp, ACCESS)

SQL = {
"late_journals": """
SELECT h.je_header_id, b.name AS batch, h.name AS journal, h.je_source AS source, h.je_category AS category, h.creation_date AS created,
       c.user_name AS created_by, h.posted_date, NVL(h.running_total_accounted_dr,0) AS total,
       CASE WHEN h.creation_date >= :closed_on THEN 'created and posted after close' ELSE 'created before, posted after close' END AS issue,
       COUNT(*) OVER () AS total_rows
FROM gl_je_headers h JOIN gl_je_batches b ON b.je_batch_id = h.je_batch_id
LEFT JOIN fnd_user c ON c.user_id = h.created_by
WHERE h.ledger_id = :ledger_id AND h.period_name = :period_name AND h.actual_flag = 'A' AND h.status = 'P' AND h.posted_date >= :closed_on
ORDER BY NVL(h.running_total_accounted_dr,0) DESC""",
"late_subledger": """
SELECT a.application_name AS subledger, h.event_type_code AS event_type, COUNT(DISTINCT h.ae_header_id) AS entries,
       SUM(NVL(l.accounted_dr,0)) AS total, MIN(h.creation_date) AS first_created, MAX(h.creation_date) AS last_created
FROM xla_ae_headers h
JOIN xla_ae_lines l ON l.application_id = h.application_id AND l.ae_header_id = h.ae_header_id
JOIN fnd_application_vl a ON a.application_id = h.application_id
WHERE h.ledger_id = :ledger_id AND h.period_name = :period_name AND h.balance_type_code = 'A' AND h.accounting_entry_status_code = 'F'
AND h.creation_date >= :closed_on
GROUP BY a.application_name, h.event_type_code ORDER BY total DESC""",
"old_open": """
SELECT a.application_name AS module, p.period_name, p.end_date, p.last_update_date AS status_changed, u.user_name AS changed_by
FROM gl_period_statuses p
JOIN fnd_application_vl a ON a.application_id = p.application_id
LEFT JOIN fnd_user u ON u.user_id = p.last_updated_by
WHERE p.ledger_id = :ledger_id AND p.application_id IN (101,200,201,222) AND p.closing_status = 'O' AND p.adjustment_period_flag = 'N'
AND p.effective_period_num < (SELECT MAX(x.effective_period_num) FROM gl_period_statuses x
                              WHERE x.application_id = p.application_id AND x.ledger_id = p.ledger_id AND x.closing_status = 'O'
                              AND x.adjustment_period_flag = 'N')
ORDER BY p.end_date, a.application_name""",
"late_status": """
SELECT a.application_name AS module, p.period_name, p.end_date, p.last_update_date AS status_changed, u.user_name AS changed_by,
       ROUND(p.last_update_date - p.end_date) AS days_after_period_end
FROM gl_period_statuses p
JOIN fnd_application_vl a ON a.application_id = p.application_id
LEFT JOIN fnd_user u ON u.user_id = p.last_updated_by
WHERE p.ledger_id = :ledger_id AND p.application_id IN (101,200,201,222) AND p.closing_status IN ('C','P') AND p.adjustment_period_flag = 'N'
AND p.end_date >= ADD_MONTHS(SYSDATE, -1 * :months) AND p.last_update_date > p.end_date + :days
ORDER BY p.end_date DESC, a.application_name""",
"unreversed": """
SELECT h.je_header_id, h.name AS journal, h.period_name, h.je_source AS source, h.je_category AS category,
       NVL(h.running_total_accounted_dr,0) AS total, h.accrual_rev_period_name AS reversal_period, c.user_name AS created_by,
       CASE WHEN h.accrual_rev_period_name IS NULL THEN 'accrual with no reversal set'
            WHEN h.accrual_rev_status = 'M' THEN 'marked for reversal, not done' ELSE 'reversal due, not done' END AS issue,
       COUNT(*) OVER () AS total_rows
FROM gl_je_headers h
JOIN gl_period_statuses p ON p.application_id = 101 AND p.ledger_id = h.ledger_id AND p.period_name = h.period_name
LEFT JOIN gl_period_statuses r ON r.application_id = 101 AND r.ledger_id = h.ledger_id AND r.period_name = h.accrual_rev_period_name
LEFT JOIN fnd_user c ON c.user_id = h.created_by
WHERE h.ledger_id = :ledger_id AND h.status = 'P' AND h.actual_flag = 'A' AND NVL(h.accrual_rev_status,'N') NOT IN ('R','U')
AND h.reversed_je_header_id IS NULL AND p.effective_period_num < :period_num AND p.end_date >= ADD_MONTHS(SYSDATE, -1 * :months)
AND (r.effective_period_num <= :period_num OR (h.accrual_rev_period_name IS NULL AND h.je_category = 'Accrual'))
ORDER BY NVL(h.running_total_accounted_dr,0) DESC""",
}


@tool(mcp, ACCESS)
def late_entries(db, period_name: str, closed_on: str, ledger_id: int | None = None) -> dict:
    """Journals and subledger entries added to a period after it was closed. closed_on is when your team finished the close
    ('YYYY-MM-DD HH:MM', database server time)."""
    led = db.ledger(ledger_id)
    scope = {"ledger_id": led, "period_name": period_name, "closed_on": parse_dt(closed_on, "closed_on")}
    per = db.period(led, period_name)
    if scope["closed_on"] < per["start_date"]:
        raise ToolError("closed_on is before the period started.")
    return {"ledger_id": led, "period": per, "journals": db.list(SQL["late_journals"], **scope),
            "subledger_entries": db.query(SQL["late_subledger"], limit=500, **scope)[0],
            "note": "Posting dates cannot show whether a late entry was approved. Subledger entries also arrive in GL as journals, so do not add the two lists together."}


@tool(mcp, ACCESS)
def reopened_periods(db, ledger_id: int | None = None, months: int = 12, days_after_end: int = 15) -> dict:
    """Older periods still open behind a newer open period, and closed periods whose status last changed more than
    days_after_end days after the period ended."""
    led = db.ledger(ledger_id)
    return {"ledger_id": led, "still_open": db.query(SQL["old_open"], limit=500, ledger_id=led)[0],
            "changed_late": db.query(SQL["late_status"], limit=500, ledger_id=led, months=months, days=days_after_end)[0],
            "note": "EBS keeps only the last status change, not a history. changed_late means closed late OR reopened and closed again; "
                    "use late_entries for that period to tell which. Covers GL, Payables, Purchasing and Receivables. "
                    "Closed inventory periods cannot be reopened."}


@tool(mcp, ACCESS)
def unreversed_accruals(db, period_name: str, ledger_id: int | None = None, months: int = 12) -> dict:
    """Posted journals from earlier periods whose reversal was due by this period but not done, and accrual journals with no reversal set."""
    led = db.ledger(ledger_id)
    per = db.period(led, period_name)
    return {"ledger_id": led, "period": per,
            "journals": db.list(SQL["unreversed"], ledger_id=led, period_num=per["effective_period_num"], months=months),
            "note": "An accrual reversed by a separate manual journal still appears here, because EBS has no link between the two."}


if __name__ == "__main__":
    mcp.run()
