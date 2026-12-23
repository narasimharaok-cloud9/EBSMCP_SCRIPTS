"""Scenario 16: GL - revaluation and translation differences."""
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import parse_dt, tool
from fin_common import access, add_access_tool

mcp = MCPServer("ebs-fin-16-revaluation-translation")
GL = access()
add_access_tool(mcp, GL)

SQL = {
"rate_type": "SELECT conversion_type FROM gl_daily_conversion_types WHERE user_conversion_type = :rate_type",
"revaluation": """
SELECT x.account, x.account_type, x.currency, x.entered_balance, x.booked_balance, x.rate,
       ROUND(x.entered_balance * x.rate, 2) AS revalued_balance,
       ROUND(x.entered_balance * x.rate - x.booked_balance, 2) AS difference,
       COUNT(*) OVER () AS total_rows
FROM (
  SELECT k.concatenated_segments AS account, k.gl_account_type AS account_type, b.currency_code AS currency,
         NVL(b.begin_balance_dr,0) - NVL(b.begin_balance_cr,0) + NVL(b.period_net_dr,0) - NVL(b.period_net_cr,0) AS entered_balance,
         NVL(b.begin_balance_dr_beq,0) - NVL(b.begin_balance_cr_beq,0)
           + NVL(b.period_net_dr_beq,0) - NVL(b.period_net_cr_beq,0) AS booked_balance,
         r.conversion_rate AS rate
  FROM gl_balances b
  JOIN gl_ledgers g ON g.ledger_id = b.ledger_id
  JOIN gl_code_combinations_kfv k ON k.code_combination_id = b.code_combination_id
  LEFT JOIN gl_daily_rates r ON r.from_currency = b.currency_code AND r.to_currency = g.currency_code
       AND r.conversion_type = :conversion_type AND r.conversion_date = :rate_date
  WHERE b.ledger_id = :ledger_id AND b.period_name = :period_name AND b.actual_flag = 'A'
  AND b.translated_flag = 'R' AND b.template_id IS NULL AND b.currency_code <> 'STAT'
  AND k.gl_account_type IN ('A','L')
) x
WHERE (x.rate IS NULL AND x.entered_balance <> 0)
   OR ABS(x.entered_balance * x.rate - x.booked_balance) >= :tolerance
ORDER BY ABS(x.entered_balance * x.rate - x.booked_balance) DESC NULLS FIRST""",
"reval_journals": """
SELECT h.je_header_id, h.name AS journal, h.currency_code AS currency, h.status, h.posted_date,
       h.accrual_rev_status AS reversal_status, h.accrual_rev_period_name AS reversal_period, COUNT(*) OVER () AS total_rows
FROM gl_je_headers h
WHERE h.ledger_id = :ledger_id AND h.period_name = :period_name AND h.actual_flag = 'A' AND h.je_source = 'Revaluation'
ORDER BY h.je_header_id""",
"translation": """
WITH periods AS (
  SELECT period_name, effective_period_num FROM (
    SELECT p.period_name, p.effective_period_num,
           ROW_NUMBER() OVER (ORDER BY p.effective_period_num DESC) AS rn
    FROM gl_period_statuses p
    WHERE p.application_id = 101 AND p.ledger_id = :ledger_id AND p.effective_period_num <= :period_num)
  WHERE rn <= 2
)
SELECT b.currency_code AS currency, p.period_name, p.effective_period_num,
       COUNT(*) AS accounts, SUM(CASE WHEN b.translated_flag = 'N' THEN 1 ELSE 0 END) AS accounts_out_of_date,
       ROUND(SUM(NVL(b.begin_balance_dr,0) - NVL(b.begin_balance_cr,0) + NVL(b.period_net_dr,0) - NVL(b.period_net_cr,0)),2) AS out_of_balance,
       ROUND(SUM(CASE WHEN b.code_combination_id = g.cum_trans_code_combination_id THEN
            NVL(b.begin_balance_dr,0) - NVL(b.begin_balance_cr,0) + NVL(b.period_net_dr,0) - NVL(b.period_net_cr,0) END),2) AS cta_balance
FROM gl_balances b
JOIN periods p ON p.period_name = b.period_name
JOIN gl_ledgers g ON g.ledger_id = b.ledger_id
WHERE b.ledger_id = :ledger_id AND b.actual_flag = 'A' AND b.translated_flag IN ('Y','N') AND b.template_id IS NULL
GROUP BY b.currency_code, p.period_name, p.effective_period_num
ORDER BY b.currency_code, p.effective_period_num DESC""",
}


@tool(mcp, GL)
def revaluation_differences(db, period_name: str, rate_type: str, ledger_id: int | None = None,
                            rate_date: str = "", tolerance: float = 1.0) -> dict:
    """Foreign currency balances on asset and liability accounts whose booked ledger-currency amount differs from
    entered balance x rate. rate_type is the user name of the conversion type. rate_date defaults to the period end."""
    led = db.ledger(ledger_id)
    per = db.period(led, period_name)
    ctype = db.query(SQL["rate_type"], rate_type=rate_type)[0]
    if not ctype:
        raise ToolError(f"Conversion rate type {rate_type!r} does not exist.")
    when = parse_dt(rate_date, "rate_date") if rate_date else per["end_date"]
    res = db.list(SQL["revaluation"], ledger_id=led, period_name=period_name, conversion_type=ctype[0]["conversion_type"],
                  rate_date=when, tolerance=tolerance)
    return {"period": per, "rate_type": rate_type, "rate_date": when, "differences": res,
            "currencies_without_rate": sorted({r["currency"] for r in res["rows"] if r["rate"] is None}),
            "revaluation_journals": db.list(SQL["reval_journals"], ledger_id=led, period_name=period_name),
            "note": "Not every account is meant to be revalued; compare with your revaluation definition. "
                    "Unposted revaluation journals are not in the booked balance."}


@tool(mcp, GL)
def translation_check(db, period_name: str, ledger_id: int | None = None) -> dict:
    """Translated balances for a period and the one before: accounts needing retranslation,
    out-of-balance amount, and the cumulative translation adjustment (CTA) movement."""
    led = db.ledger(ledger_id)
    per = db.period(led, period_name)
    rows = db.query(SQL["translation"], ledger_id=led, period_num=per["effective_period_num"])[0]
    prev = {r["currency"]: r["cta_balance"] for r in rows if r["period_name"] != period_name}
    now = [r for r in rows if r["period_name"] == period_name]
    for r in now:
        r["previous_cta_balance"] = prev.get(r["currency"])
        r["cta_movement"] = None if r["cta_balance"] is None or prev.get(r["currency"]) is None \
            else round(r["cta_balance"] - prev[r["currency"]], 2)
    out = {"period": per, "translations": now, "not_translated_since_previous": sorted(set(prev) - {r["currency"] for r in now})}
    if not now:
        out["warning"] = "No translated balances exist for this period in this ledger."
    return out


if __name__ == "__main__":
    mcp.run()
