"""Scenario 32: Drill back from a GL movement through SLA to the source transactions."""
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import tool
from trace_common import access, add_access_tool

mcp = MCPServer("ebs-trace-32-gl-drill-back")
ACCESS = access()
add_access_tool(mcp, ACCESS)

SQL = {
"account": """
SELECT k.code_combination_id, k.gl_account_type AS account_type
FROM gl_code_combinations_kfv k JOIN gl_ledgers g ON g.chart_of_accounts_id = k.chart_of_accounts_id
WHERE g.ledger_id = :ledger_id AND k.concatenated_segments = :account AND k.summary_flag = 'N'""",
"previous": """
SELECT period_name FROM (
  SELECT p.period_name FROM gl_period_statuses p
  WHERE p.application_id = 101 AND p.ledger_id = :ledger_id AND p.effective_period_num < :period_num
  ORDER BY p.effective_period_num DESC)
WHERE ROWNUM = 1""",
"balance": """
SELECT b.period_name, NVL(b.begin_balance_dr,0) - NVL(b.begin_balance_cr,0) AS opening,
       NVL(b.period_net_dr,0) - NVL(b.period_net_cr,0) AS movement
FROM gl_balances b JOIN gl_ledgers g ON g.ledger_id = b.ledger_id
WHERE b.ledger_id = :ledger_id AND b.code_combination_id = :ccid AND b.period_name IN (:periods)
AND b.currency_code = g.currency_code AND b.actual_flag = 'A' AND b.translated_flag IS NULL""",
"by_source": """
SELECT h.period_name, s.user_je_source_name AS source, c.user_je_category_name AS category, COUNT(DISTINCT h.je_header_id) AS journals,
       SUM(NVL(l.accounted_dr,0) - NVL(l.accounted_cr,0)) AS net
FROM gl_je_lines l JOIN gl_je_headers h ON h.je_header_id = l.je_header_id
LEFT JOIN gl_je_sources_vl s ON s.je_source_name = h.je_source
LEFT JOIN gl_je_categories_vl c ON c.je_category_name = h.je_category
WHERE l.code_combination_id = :ccid AND h.ledger_id = :ledger_id AND h.period_name IN (:periods)
AND h.status = 'P' AND h.actual_flag = 'A'
GROUP BY h.period_name, s.user_je_source_name, c.user_je_category_name""",
"journals": """
SELECT h.je_header_id, h.name AS journal, s.user_je_source_name AS source, c.user_je_category_name AS category, h.posted_date,
       SUM(NVL(l.accounted_dr,0) - NVL(l.accounted_cr,0)) AS net, COUNT(*) OVER () AS total_rows
FROM gl_je_lines l JOIN gl_je_headers h ON h.je_header_id = l.je_header_id
LEFT JOIN gl_je_sources_vl s ON s.je_source_name = h.je_source
LEFT JOIN gl_je_categories_vl c ON c.je_category_name = h.je_category
WHERE l.code_combination_id = :ccid AND h.ledger_id = :ledger_id AND h.period_name = :period_name
AND h.status = 'P' AND h.actual_flag = 'A'
GROUP BY h.je_header_id, h.name, s.user_je_source_name, c.user_je_category_name, h.posted_date
ORDER BY ABS(SUM(NVL(l.accounted_dr,0) - NVL(l.accounted_cr,0))) DESC""",
# One row per subledger line, so a summarised GL line is never counted twice
"sources": """
SELECT x.source_application, x.document_type, x.document_number, x.document_id, x.event_type, x.journal,
       x.net, x.lines, COUNT(*) OVER () AS total_rows, SUM(x.net) OVER () AS total_net
FROM (
  SELECT a.application_name AS source_application, t.entity_code AS document_type, t.transaction_number AS document_number,
         t.source_id_int_1 AS document_id, h.event_type_code AS event_type, j.name AS journal,
         SUM(NVL(l.accounted_dr,0) - NVL(l.accounted_cr,0)) AS net, COUNT(*) AS lines
  FROM gl_je_headers j
  JOIN gl_je_lines g ON g.je_header_id = j.je_header_id
  JOIN gl_import_references r ON r.je_header_id = g.je_header_id AND r.je_line_num = g.je_line_num
  JOIN xla_ae_lines l ON l.gl_sl_link_id = r.gl_sl_link_id AND l.gl_sl_link_table = r.gl_sl_link_table
  JOIN xla_ae_headers h ON h.application_id = l.application_id AND h.ae_header_id = l.ae_header_id
  JOIN xla_transaction_entities_upg t ON t.application_id = h.application_id AND t.entity_id = h.entity_id
  LEFT JOIN fnd_application_vl a ON a.application_id = t.application_id
  WHERE j.ledger_id = :ledger_id AND j.period_name = :period_name AND j.status = 'P' AND j.actual_flag = 'A'
  AND g.code_combination_id = :ccid AND (:je_header_id IS NULL OR j.je_header_id = :je_header_id)
  GROUP BY a.application_name, t.entity_code, t.transaction_number, t.source_id_int_1, h.event_type_code, j.name
) x ORDER BY ABS(x.net) DESC""",
"journal_total": """
SELECT NVL(SUM(NVL(l.accounted_dr,0) - NVL(l.accounted_cr,0)),0) AS net
FROM gl_je_lines l JOIN gl_je_headers h ON h.je_header_id = l.je_header_id
WHERE l.code_combination_id = :ccid AND h.ledger_id = :ledger_id AND h.period_name = :period_name
AND h.status = 'P' AND h.actual_flag = 'A' AND (:je_header_id IS NULL OR h.je_header_id = :je_header_id)""",
}


def find_account(db, account, ledger_id, period_name):
    led = db.ledger(ledger_id)
    per = db.period(led, period_name)
    acc = db.query(SQL["account"], ledger_id=led, account=account.strip())[0]
    if not acc:
        raise ToolError(f"Account {account!r} does not exist in this ledger. Give the full account combination with its separators.")
    return led, per, acc[0]


def compare_sources(rows, current):
    out = {}
    for r in rows:
        d = out.setdefault((r["source"], r["category"]), {"source": r["source"], "category": r["category"], "journals": 0, "net": 0, "previous_net": 0})
        if r["period_name"] == current:
            d["net"], d["journals"] = r["net"], r["journals"]
        else:
            d["previous_net"] = r["net"]
    for d in out.values():
        d["change"] = round(d["net"] - d["previous_net"], 2)
    return sorted(out.values(), key=lambda d: -abs(d["change"]))


@tool(mcp, ACCESS)
def explain_account_movement(db, account: str, period_name: str, ledger_id: int | None = None) -> dict:
    """Why did an account move? Opening balance, movement and closing balance, movement by journal source and category
    compared with the previous period, and the largest journals. Debit is positive."""
    led, per, acc = find_account(db, account, ledger_id, period_name)
    prev = db.query(SQL["previous"], ledger_id=led, period_num=per["effective_period_num"])[0]
    periods = [period_name] + [p["period_name"] for p in prev]
    scope = {"ledger_id": led, "ccid": acc["code_combination_id"]}
    bal = {b["period_name"]: b for b in db.query(SQL["balance"], periods=periods, **scope)[0]}
    now = bal.get(period_name, {"opening": 0, "movement": 0})
    return {"account": account, "account_type": acc["account_type"], "period": per,
            "opening_balance": now["opening"], "movement": now["movement"], "closing_balance": round(now["opening"] + now["movement"], 2),
            "previous_period": periods[1] if prev else None,
            "previous_movement": bal.get(periods[1], {}).get("movement", 0) if prev else None,
            "by_source": compare_sources(db.query(SQL["by_source"], limit=5000, periods=periods, **scope)[0], period_name),
            "journals": db.list(SQL["journals"], period_name=period_name, **scope),
            "next_step": "Use drill_to_source with the same account and period, or one je_header_id."}


@tool(mcp, ACCESS)
def drill_to_source(db, account: str, period_name: str, ledger_id: int | None = None, je_header_id: int | None = None) -> dict:
    """Source transactions behind an account's posted movement in a period, or in one journal, largest first,
    with the amount that could not be linked to a subledger transaction."""
    led, per, acc = find_account(db, account, ledger_id, period_name)
    scope = {"ledger_id": led, "ccid": acc["code_combination_id"], "period_name": period_name, "je_header_id": je_header_id}
    res = db.list(SQL["sources"], **scope)
    linked = res["rows"][0]["total_net"] if res["rows"] else 0
    for r in res["rows"]:
        r.pop("total_net")
    total = db.query(SQL["journal_total"], **scope)[0][0]["net"]
    return {"account": account, "period": per, "gl_movement": total, "linked_to_source": linked,
            "not_linked": round(total - linked, 2), "transactions": res,
            "note": "not_linked is normally manual, recurring, revaluation or other journals entered in GL, or journals from systems outside "
                    "Subledger Accounting. To follow a document further, use the procure-to-pay (30) or order-to-cash (31) script."}


if __name__ == "__main__":
    mcp.run()
