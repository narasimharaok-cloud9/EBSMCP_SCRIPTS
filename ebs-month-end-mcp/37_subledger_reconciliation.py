"""Scenario 37: Reconcile subledgers to GL and list unaccounted or untransferred SLA events."""
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import tool
from close_common import SQL as COMMON, access, add_access_tool

mcp = MCPServer("ebs-close-37-reconciliation")
ACCESS = access()
add_access_tool(mcp, ACCESS)

SQL = {
"subledgers": """
SELECT s.application_id, s.je_source_name AS source, a.application_name AS subledger
FROM xla_subledgers s JOIN fnd_application_vl a ON a.application_id = s.application_id""",
# Net activity by account on both sides, then added up by journal source
"summary": """
WITH both_sides AS (
  SELECT s.je_source_name AS source, l.code_combination_id AS ccid, NVL(l.accounted_dr,0) - NVL(l.accounted_cr,0) AS sla_net,
         CASE WHEN h.gl_transfer_status_code = 'Y' THEN 0 ELSE NVL(l.accounted_dr,0) - NVL(l.accounted_cr,0) END AS waiting_net,
         0 AS gl_net, 0 AS unposted_net
  FROM xla_ae_headers h
  JOIN xla_ae_lines l ON l.application_id = h.application_id AND l.ae_header_id = h.ae_header_id
  JOIN xla_subledgers s ON s.application_id = h.application_id
  WHERE h.ledger_id = :ledger_id AND h.period_name = :period_name AND h.accounting_entry_status_code = 'F' AND h.balance_type_code = 'A'
  UNION ALL
  SELECT h.je_source, l.code_combination_id, 0, 0,
         CASE WHEN h.status = 'P' THEN NVL(l.accounted_dr,0) - NVL(l.accounted_cr,0) ELSE 0 END,
         CASE WHEN h.status = 'P' THEN 0 ELSE NVL(l.accounted_dr,0) - NVL(l.accounted_cr,0) END
  FROM gl_je_headers h JOIN gl_je_lines l ON l.je_header_id = h.je_header_id
  WHERE h.ledger_id = :ledger_id AND h.period_name = :period_name AND h.actual_flag = 'A'
  AND h.je_source IN (SELECT x.je_source_name FROM xla_subledgers x)
), by_account AS (
  SELECT b.source, b.ccid, SUM(b.sla_net) AS sla_net, SUM(b.waiting_net) AS waiting_net, SUM(b.gl_net) AS gl_net, SUM(b.unposted_net) AS unposted_net
  FROM both_sides b GROUP BY b.source, b.ccid
)
SELECT a.source, COUNT(*) AS accounts, SUM(CASE WHEN ABS(a.sla_net - a.gl_net) >= 0.01 THEN 1 ELSE 0 END) AS accounts_different,
       SUM(ABS(a.sla_net - a.gl_net)) AS total_difference, SUM(ABS(a.waiting_net)) AS not_transferred, SUM(ABS(a.unposted_net)) AS not_posted
FROM by_account a GROUP BY a.source ORDER BY total_difference DESC""",
"events": """
SELECT a.application_name AS subledger, e.application_id, t.entity_code AS document_type, e.event_status_code, e.process_status_code,
       COUNT(*) AS events, MIN(e.event_date) AS oldest
FROM xla_events e
JOIN xla_transaction_entities_upg t ON t.application_id = e.application_id AND t.entity_id = e.entity_id
JOIN fnd_application_vl a ON a.application_id = e.application_id
WHERE t.ledger_id = :ledger_id AND e.event_date >= :date_from AND e.event_date < CAST(:date_to AS DATE) + 1 AND e.event_status_code IN ('U','I')
GROUP BY a.application_name, e.application_id, t.entity_code, e.event_status_code, e.process_status_code
ORDER BY events DESC""",
"event_list": """
SELECT e.event_id, t.entity_code AS document_type, t.transaction_number AS document_number, e.event_type_code AS event_type, e.event_date,
       CASE e.event_status_code WHEN 'I' THEN 'incomplete' ELSE 'unprocessed' END AS state, e.process_status_code,
       (SELECT MIN(x.encoded_msg) FROM xla_accounting_errors x WHERE x.event_id = e.event_id AND x.application_id = e.application_id) AS detail,
       COUNT(*) OVER () AS total_rows
FROM xla_events e JOIN xla_transaction_entities_upg t ON t.application_id = e.application_id AND t.entity_id = e.entity_id
WHERE e.application_id = :app_id AND t.ledger_id = :ledger_id AND e.event_status_code IN ('U','I')
AND e.event_date >= :date_from AND e.event_date < CAST(:date_to AS DATE) + 1
ORDER BY e.event_date, e.event_id""",
"untransferred": """
SELECT h.ae_header_id, t.entity_code AS document_type, t.transaction_number AS document_number, h.event_type_code AS event_type,
       h.accounting_date, h.accounting_entry_status_code AS entry_status, h.gl_transfer_status_code AS transfer_status,
       (SELECT SUM(NVL(l.accounted_dr,0)) FROM xla_ae_lines l WHERE l.application_id = h.application_id AND l.ae_header_id = h.ae_header_id) AS amount,
       COUNT(*) OVER () AS total_rows
FROM xla_ae_headers h JOIN xla_transaction_entities_upg t ON t.application_id = h.application_id AND t.entity_id = h.entity_id
WHERE h.application_id = :app_id AND h.ledger_id = :ledger_id AND h.period_name = :period_name AND h.balance_type_code = 'A'
AND (h.accounting_entry_status_code <> 'F' OR h.gl_transfer_status_code IN ('N','E'))
ORDER BY h.accounting_date, h.ae_header_id""",
}


def find_subledger(db, name):
    rows = db.query(SQL["subledgers"], limit=500)[0]
    hits = [r for r in rows if name.strip().lower() in (str(r["application_id"]), r["source"].lower(), r["subledger"].lower())]
    if len(hits) != 1:
        raise ToolError(f"Subledger {name!r} was not found. Use one of these: " + ", ".join(sorted(r["subledger"] for r in rows)))
    return hits[0]


def scope(db, period_name, ledger_id):
    led = db.ledger(ledger_id)
    return led, db.period(led, period_name)


@tool(mcp, ACCESS)
def reconcile_subledgers(db, period_name: str, ledger_id: int | None = None) -> dict:
    """Compare every subledger's accounting with GL for a period: accounts that differ, amounts not transferred or not posted,
    and events not accounted."""
    led, per = scope(db, period_name, ledger_id)
    rows = db.query(SQL["summary"], limit=500, ledger_id=led, period_name=period_name)[0]
    for r in rows:
        r["result"] = "different" if r["accounts_different"] else "agrees"
    out = {"ledger_id": led, "period": per, "subledgers": rows,
           "events_not_accounted": db.query(SQL["events"], limit=500, ledger_id=led, date_from=per["start_date"], date_to=per["end_date"])[0],
           "note": "Compares the period's activity by account, not ending balances. Differences are added up without their sign, so they cannot "
                   "cancel out. Next: account_differences and accounting_exceptions. Agree control account balances with the Payables and "
                   "Receivables trial balance reports."}
    if not rows:
        out["warning"] = "No subledger accounting or subledger journals were found for this period, so nothing was compared."
    return out


@tool(mcp, ACCESS)
def account_differences(db, subledger: str, period_name: str, ledger_id: int | None = None) -> dict:
    """Accounts where one subledger's accounting does not agree with GL, and other journals on the same accounts."""
    led, per = scope(db, period_name, ledger_id)
    s = find_subledger(db, subledger)
    # Several subledgers can share one journal source, so they are compared together
    same = [r for r in db.query(SQL["subledgers"], limit=500)[0] if r["source"] == s["source"]]
    return {"subledgers": [r["subledger"] for r in same], "ledger_id": led, "period": per,
            "accounts": db.list(COMMON["sla_to_gl"], app_ids=[r["application_id"] for r in same], sources=[s["source"]], ledger_id=led,
                                period_name=period_name, all_classes="Y", classes=["-"]),
            "note": "difference = subledger accounting minus posted journals from the subledger (debit positive). "
                    "gl_from_other_sources shows manual or other journals on the same accounts. A posted journal on an account "
                    "that the subledger did not use in the period shows only in reconcile_subledgers."}


@tool(mcp, ACCESS)
def accounting_exceptions(db, subledger: str, period_name: str, ledger_id: int | None = None) -> dict:
    """Events not accounted, and accounting entries not final or not transferred to GL, for one subledger and period."""
    led, per = scope(db, period_name, ledger_id)
    s = find_subledger(db, subledger)
    return {"subledger": s["subledger"], "ledger_id": led, "period": per,
            "events_not_accounted": db.list(SQL["event_list"], app_id=s["application_id"], ledger_id=led,
                                            date_from=per["start_date"], date_to=per["end_date"]),
            "entries_not_in_gl": db.list(SQL["untransferred"], app_id=s["application_id"], ledger_id=led, period_name=period_name),
            "note": "Incomplete events usually need the document finished first, for example an invoice validated. "
                    "Unprocessed events need Create Accounting."}


if __name__ == "__main__":
    mcp.run()
