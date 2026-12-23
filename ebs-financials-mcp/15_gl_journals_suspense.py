"""Scenario 15: GL - out-of-balance or unposted journals and suspense account spikes."""
from mcp.server import MCPServer
from ebs_common import tool
from fin_common import access, add_access_tool

mcp = MCPServer("ebs-fin-15-gl-journals-suspense")
GL = access()
add_access_tool(mcp, GL)

SQL = {
"unposted": """
SELECT b.name AS batch, h.je_header_id, h.name AS journal, h.je_source, h.je_category, h.currency_code AS currency,
       h.status AS journal_status, b.status AS batch_status, b.approval_status_code, h.creation_date,
       x.total_dr, x.total_cr, NVL(x.total_dr,0) - NVL(x.total_cr,0) AS out_of_balance, COUNT(*) OVER () AS total_rows
FROM gl_je_headers h
JOIN gl_je_batches b ON b.je_batch_id = h.je_batch_id
LEFT JOIN (SELECT l.je_header_id, SUM(NVL(l.accounted_dr,0)) AS total_dr, SUM(NVL(l.accounted_cr,0)) AS total_cr
           FROM gl_je_lines l JOIN gl_je_headers h2 ON h2.je_header_id = l.je_header_id
           WHERE h2.ledger_id = :ledger_id AND h2.period_name = :period_name AND h2.status <> 'P'
           GROUP BY l.je_header_id) x ON x.je_header_id = h.je_header_id
WHERE h.ledger_id = :ledger_id AND h.period_name = :period_name AND h.status <> 'P'
AND h.actual_flag = 'A' AND h.currency_code <> 'STAT'
AND (:only_unbalanced = 'N' OR ABS(NVL(x.total_dr,0) - NVL(x.total_cr,0)) >= 0.01)
ORDER BY ABS(NVL(x.total_dr,0) - NVL(x.total_cr,0)) DESC, x.total_dr DESC""",
"suspense": """
WITH periods AS (
  SELECT period_name, effective_period_num FROM (
    SELECT p.period_name, p.effective_period_num,
           ROW_NUMBER() OVER (ORDER BY p.effective_period_num DESC) AS rn
    FROM gl_period_statuses p
    WHERE p.application_id = 101 AND p.ledger_id = :ledger_id AND p.effective_period_num <= :period_num)
  WHERE rn <= :periods
)
SELECT k.concatenated_segments AS account, p.period_name, p.effective_period_num,
       NVL(b.period_net_dr,0) - NVL(b.period_net_cr,0) AS period_net,
       NVL(b.begin_balance_dr,0) - NVL(b.begin_balance_cr,0)
         + NVL(b.period_net_dr,0) - NVL(b.period_net_cr,0) AS ending_balance
FROM (SELECT DISTINCT s.code_combination_id FROM gl_suspense_accounts s WHERE s.ledger_id = :ledger_id) a
JOIN gl_code_combinations_kfv k ON k.code_combination_id = a.code_combination_id
CROSS JOIN periods p
JOIN gl_ledgers g ON g.ledger_id = :ledger_id
LEFT JOIN gl_balances b ON b.ledger_id = g.ledger_id AND b.code_combination_id = a.code_combination_id
     AND b.period_name = p.period_name AND b.currency_code = g.currency_code
     AND b.actual_flag = 'A' AND b.translated_flag IS NULL
ORDER BY k.concatenated_segments, p.effective_period_num DESC""",
}


def spikes(rows, period_name, multiplier):
    out = {}
    for r in rows:
        a = out.setdefault(r["account"], {"account": r["account"], "history": []})
        if r["period_name"] == period_name:
            a.update(period_net=r["period_net"], ending_balance=r["ending_balance"])
        else:
            a["history"].append({"period": r["period_name"], "net": r["period_net"]})
    for a in out.values():
        h = [abs(x["net"]) for x in a["history"]]
        a["usual_movement"] = round(sum(h) / len(h), 2) if h else None
        a["spike"] = None if a["usual_movement"] is None else \
            a["period_net"] != 0 and abs(a["period_net"]) > multiplier * a["usual_movement"]
    return sorted(out.values(), key=lambda a: -abs(a["ending_balance"]))


@tool(mcp, GL)
def unposted_journals(db, period_name: str, ledger_id: int | None = None, only_out_of_balance: bool = False) -> dict:
    """Unposted actual journals in a period, with the out-of-balance amount in ledger currency."""
    led = db.ledger(ledger_id)
    per = db.period(led, period_name)
    return {"period": per, "journals": db.list(SQL["unposted"], ledger_id=led, period_name=period_name,
                                               only_unbalanced="Y" if only_out_of_balance else "N"),
            "note": "Status U = unposted, S = selected for posting, I = posting in progress; other codes are posting errors "
                    "(meanings are in the lookup MJE_BATCH_STATUS)."}


@tool(mcp, GL)
def suspense_accounts(db, period_name: str, ledger_id: int | None = None, previous_periods: int = 6,
                      multiplier: float = 2.0) -> dict:
    """Suspense account balances in a period. spike = true when the movement is more than multiplier x
    the average movement of the previous periods."""
    led = db.ledger(ledger_id)
    per = db.period(led, period_name)
    rows, cut = db.query(SQL["suspense"], limit=5000, ledger_id=led, period_num=per["effective_period_num"],
                         periods=previous_periods + 1)
    out = {"period": per, "accounts": spikes(rows, period_name, multiplier),
           "note": "Covers accounts set up as suspense accounts for the ledger. Balances exclude unposted journals."}
    if not rows:
        out["warning"] = "No suspense accounts are set up for this ledger, so nothing was checked."
    if cut:
        out["warning"] = "Too many suspense accounts; the list is incomplete."
    return out


if __name__ == "__main__":
    mcp.run()
