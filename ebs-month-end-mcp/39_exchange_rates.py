"""Scenario 39: Flag missing daily or period exchange rates."""
import datetime as dt
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import tool
from close_common import access, add_access_tool, close_scope, pick_binds

mcp = MCPServer("ebs-close-39-exchange-rates")
ACCESS = access("SQLAP")
add_access_tool(mcp, ACCESS)

SQL = {
"ledger": """
SELECT g.currency_code, g.period_end_rate_type, g.period_average_rate_type,
       e.user_conversion_type AS end_type_name, a.user_conversion_type AS average_type_name
FROM gl_ledgers g
LEFT JOIN gl_daily_conversion_types e ON e.conversion_type = g.period_end_rate_type
LEFT JOIN gl_daily_conversion_types a ON a.conversion_type = g.period_average_rate_type
WHERE g.ledger_id = :ledger_id""",
"rate_type": "SELECT t.conversion_type FROM gl_daily_conversion_types t WHERE t.user_conversion_type = :name",
"balances": """
SELECT b.currency_code AS currency, COUNT(*) AS accounts
FROM gl_balances b JOIN gl_code_combinations_kfv k ON k.code_combination_id = b.code_combination_id
WHERE b.ledger_id = :ledger_id AND b.period_name = :period_name AND b.actual_flag = 'A' AND b.translated_flag = 'R' AND b.template_id IS NULL
AND b.currency_code <> 'STAT' AND k.gl_account_type IN ('A','L')
AND NVL(b.begin_balance_dr,0) - NVL(b.begin_balance_cr,0) + NVL(b.period_net_dr,0) - NVL(b.period_net_cr,0) <> 0
GROUP BY b.currency_code""",
"transactions": """
SELECT x.currency, SUM(x.n) AS transactions FROM (
  SELECT i.invoice_currency_code AS currency, COUNT(*) AS n FROM ap_invoices_all i
  WHERE i.org_id IN (:orgs) AND i.cancelled_date IS NULL AND i.gl_date >= :date_from AND i.gl_date < CAST(:date_to AS DATE) + 1
  GROUP BY i.invoice_currency_code
  UNION ALL
  SELECT t.invoice_currency_code, COUNT(*) FROM ra_customer_trx_all t
  WHERE t.org_id IN (:orgs) AND t.trx_date >= :date_from AND t.trx_date < CAST(:date_to AS DATE) + 1
  GROUP BY t.invoice_currency_code
  UNION ALL
  SELECT r.currency_code, COUNT(*) FROM ar_cash_receipts_all r
  WHERE r.org_id IN (:orgs) AND r.receipt_date >= :date_from AND r.receipt_date < CAST(:date_to AS DATE) + 1
  GROUP BY r.currency_code
) x GROUP BY x.currency""",
"targets": """
SELECT DISTINCT b.currency_code AS currency FROM gl_balances b
JOIN gl_period_statuses p ON p.application_id = 101 AND p.ledger_id = b.ledger_id AND p.period_name = b.period_name
WHERE b.ledger_id = :ledger_id AND b.actual_flag = 'A' AND b.translated_flag IN ('Y','N') AND b.template_id IS NULL
AND p.effective_period_num <= :period_num AND p.start_date >= ADD_MONTHS(CAST(:date_from AS DATE), -3)""",
"rates": """
SELECT r.from_currency, r.to_currency, r.conversion_date, r.conversion_rate FROM gl_daily_rates r
WHERE r.conversion_type = :conversion_type AND r.from_currency IN (:from_list) AND r.to_currency IN (:to_list)
AND r.conversion_date >= :date_from AND r.conversion_date < CAST(:date_to AS DATE) + 1""",
"no_rate": """
SELECT x.module, x.document_number, x.org_id, x.document_date, x.currency, x.amount, COUNT(*) OVER () AS total_rows FROM (
  SELECT 'AP invoice' AS module, i.invoice_num AS document_number, i.org_id, i.invoice_date AS document_date, i.invoice_currency_code AS currency,
         i.invoice_amount AS amount
  FROM ap_invoices_all i
  WHERE i.org_id IN (:orgs) AND i.cancelled_date IS NULL AND i.exchange_rate IS NULL AND i.invoice_currency_code <> :base
  AND i.gl_date >= :date_from AND i.gl_date < CAST(:date_to AS DATE) + 1
  UNION ALL
  SELECT 'AR transaction', t.trx_number, t.org_id, t.trx_date, t.invoice_currency_code, TO_NUMBER(NULL)
  FROM ra_customer_trx_all t
  WHERE t.org_id IN (:orgs) AND t.exchange_rate IS NULL AND t.invoice_currency_code <> :base
  AND t.trx_date >= :date_from AND t.trx_date < CAST(:date_to AS DATE) + 1
  UNION ALL
  SELECT 'AR receipt', r.receipt_number, r.org_id, r.receipt_date, r.currency_code, r.amount
  FROM ar_cash_receipts_all r
  WHERE r.org_id IN (:orgs) AND r.exchange_rate IS NULL AND r.currency_code <> :base
  AND r.receipt_date >= :date_from AND r.receipt_date < CAST(:date_to AS DATE) + 1
) x ORDER BY x.document_date""",
}


def days(start, end):
    return [start + dt.timedelta(days=n) for n in range((end - start).days + 1)]


def period_end_rate(pairs, rates, end):
    """For each currency pair: is there a rate on the last day, or only an earlier one?"""
    out = []
    for pair in pairs:
        have = sorted(d for f, t, d in rates if (f, t) == pair)
        out.append({"from": pair[0], "to": pair[1], "status": "ok" if have and have[-1] == end else "missing on the last day" if have else "missing",
                    "latest_rate_date": have[-1] if have else None})
    return out


def load(db, ctype, from_list, to_list, s):
    if not from_list or not to_list:
        return set()
    rows, cut = db.query(SQL["rates"], limit=100000, conversion_type=ctype, from_list=from_list, to_list=to_list,
                         date_from=s["binds"]["date_from"], date_to=s["binds"]["date_to"])
    if cut:
        raise ToolError("Too many rates to check in one call.")
    return {(r["from_currency"], r["to_currency"], r["conversion_date"].replace(hour=0, minute=0, second=0)) for r in rows}


@tool(mcp, ACCESS)
def missing_rates(db, period_name: str, daily_rate_type: str, ledger_id: int | None = None, revaluation_rate_type: str = "",
                  include_weekends: bool = True) -> dict:
    """Missing exchange rates for a period: daily rates for currencies used in AP and AR, the period-end rate for revaluation, and the
    period-end and average rates for translation (CTA). Rate types are the names shown in EBS.
    revaluation_rate_type defaults to daily_rate_type; translation uses the rate types set on the ledger."""
    s = close_scope(db, period_name, ledger_id)
    b, led = s["binds"], db.query(SQL["ledger"], ledger_id=s["ledger_id"])[0][0]
    base, start, end = led["currency_code"], b["date_from"], b["date_to"].replace(hour=0, minute=0, second=0)
    types = {}
    for name in {daily_rate_type, revaluation_rate_type or daily_rate_type}:
        t = db.query(SQL["rate_type"], name=name)[0]
        if not t:
            raise ToolError(f"Rate type {name!r} does not exist.")
        types[name] = t[0]["conversion_type"]
    checks, warnings = {}, list(s["warnings"])
    try:
        used = [r for r in db.query(SQL["transactions"], limit=500, **pick_binds(SQL["transactions"], b))[0] if r["currency"] != base]
    except ToolError as e:
        used = None
        warnings.append(f"Daily rates were not checked: {e}")
    if used is not None:
        until = min(end, db.identity["as_of"].replace(hour=0, minute=0, second=0))
        need = [d for d in days(start, until) if include_weekends or d.weekday() < 5] if until >= start else []
        rates = load(db, types[daily_rate_type], [r["currency"] for r in used], [base], s)
        gaps = []
        for r in used:
            miss = [d for d in need if (r["currency"], base, d) not in rates]
            if miss:
                gaps.append({"currency": r["currency"], "transactions": r["transactions"], "missing_days": len(miss),
                             "dates": [f"{d:%Y-%m-%d}" for d in miss[:31]]})
        checks["daily"] = {"rate_type": daily_rate_type, "to": base, "currencies": [r["currency"] for r in used], "checked_to": until, "missing": gaps}
    name = revaluation_rate_type or daily_rate_type
    cur = [r["currency"] for r in db.query(SQL["balances"], limit=500, ledger_id=s["ledger_id"], period_name=period_name)[0] if r["currency"] != base]
    checks["revaluation"] = {"rate_type": name, "period_end": period_end_rate([(c, base) for c in cur], load(db, types[name], cur, [base], s), end)}
    targets = [r["currency"] for r in db.query(SQL["targets"], limit=500, **pick_binds(SQL["targets"], b))[0] if r["currency"] != base]
    checks["translation"] = {}
    for label, code, shown in (("period_end", led["period_end_rate_type"], led["end_type_name"]),
                               ("average", led["period_average_rate_type"], led["average_type_name"])):
        if targets and not code:
            warnings.append(f"The ledger has no {label.replace('_', ' ')} rate type, so that translation rate was not checked.")
        elif targets:
            checks["translation"][label] = {"rate_type": shown, "rates": period_end_rate([(base, t) for t in targets],
                                                                                         load(db, code, [base], targets, s), end)}
    bad = bool(checks.get("daily", {}).get("missing")) or any(r["status"] != "ok" for r in checks["revaluation"]["period_end"]) \
        or any(r["status"] != "ok" for t in checks["translation"].values() for r in t["rates"])
    return {"overall": "RATES MISSING" if bad else "INCOMPLETE" if warnings else "NO MISSING RATES FOUND", "ledger_id": s["ledger_id"],
            "period": s["period"], "base_currency": base, **checks, "warnings": warnings,
            "note": "Translation target currencies are those translated in the last three months. When the last day has no rate, translation can use "
                    "an earlier rate in the period, so check that this is what you want."}


@tool(mcp, ACCESS)
def documents_without_rate(db, period_name: str, ledger_id: int | None = None) -> dict:
    """Foreign currency AP invoices, AR transactions and AR receipts in the period that have no exchange rate."""
    s = close_scope(db, period_name, ledger_id)
    base = db.query(SQL["ledger"], ledger_id=s["ledger_id"])[0][0]["currency_code"]
    return {"period": s["period"], "base_currency": base,
            "documents": db.list(SQL["no_rate"], base=base, **pick_binds(SQL["no_rate"], s["binds"])), "warnings": s["warnings"]}


if __name__ == "__main__":
    mcp.run()
