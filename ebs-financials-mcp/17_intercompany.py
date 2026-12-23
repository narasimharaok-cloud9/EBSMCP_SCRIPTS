"""Scenario 17: Intercompany - unmatched or unapproved AGIS batches."""
from mcp.server import MCPServer
from ebs_common import tool
from fin_common import access, add_access_tool, date_range

mcp = MCPServer("ebs-fin-17-intercompany")
GL = access()
add_access_tool(mcp, GL)

BASE = """
SELECT b.batch_number, b.status AS batch_status, t.trx_number, t.status AS transaction_status, b.gl_date,
       i.party_name AS initiator, r.party_name AS recipient, b.from_ledger_id, t.to_ledger_id,
       b.currency_code AS currency,
       NVL(t.init_amount_dr,0) - NVL(t.init_amount_cr,0) AS initiator_net,
       NVL(t.reci_amount_dr,0) - NVL(t.reci_amount_cr,0) AS recipient_net,
       NVL(t.init_amount_dr,0) - NVL(t.init_amount_cr,0)
         + NVL(t.reci_amount_dr,0) - NVL(t.reci_amount_cr,0) AS mismatch,
       COUNT(*) OVER () AS total_rows
FROM fun_trx_headers t
JOIN fun_trx_batches b ON b.batch_id = t.batch_id
LEFT JOIN hz_parties i ON i.party_id = b.initiator_id
LEFT JOIN hz_parties r ON r.party_id = t.recipient_id
WHERE (b.from_ledger_id IN (:ledgers) OR t.to_ledger_id IN (:ledgers))
AND b.gl_date >= :date_from AND b.gl_date < CAST(:date_to AS DATE) + 1
"""
SQL = {
"unfinished": BASE + "AND t.status <> 'COMPLETE'\nORDER BY b.gl_date, b.batch_number",
"mismatched": BASE + """AND ABS(NVL(t.init_amount_dr,0) - NVL(t.init_amount_cr,0)
      + NVL(t.reci_amount_dr,0) - NVL(t.reci_amount_cr,0)) >= 0.01
ORDER BY b.gl_date, b.batch_number""",
}


@tool(mcp, GL)
def intercompany_exceptions(db, date_from: str, date_to: str, ledger_id: int | None = None) -> dict:
    """AGIS transactions with a GL date in the range ('YYYY-MM-DD') that are not complete, for example not approved or
    not transferred, and those where initiator and recipient amounts do not offset."""
    scope = {"ledgers": [db.ledger(ledger_id)] if ledger_id is not None else db.ledger_ids(), **date_range(date_from, date_to)}
    return {"not_complete": db.list(SQL["unfinished"], **scope), "amount_mismatch": db.list(SQL["mismatched"], **scope),
            "note": "Shows a transaction when either side's ledger is accessible. "
                    "Covers AGIS only, not intercompany journals entered directly in GL."}


if __name__ == "__main__":
    mcp.run()
