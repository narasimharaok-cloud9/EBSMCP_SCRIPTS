"""Scenario 45: Draft flux commentary with supporting journal lines."""
import re
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import max_rows, tool
from access_common import access, add_access_tool

mcp = MCPServer("ebs-post-45-flux-commentary")
ACCESS = access()
add_access_tool(mcp, ACCESS)

# SEGMENT1 stands for the natural account segment. It is replaced by the segment set up in the chart of accounts,
# after checking that the name is SEGMENT plus a number.
SQL = {
"segment": """
SELECT s.application_column_name AS segment, s.flex_value_set_id
FROM gl_ledgers g
JOIN fnd_segment_attribute_values v ON v.application_id = 101 AND v.id_flex_code = 'GL#' AND v.id_flex_num = g.chart_of_accounts_id
     AND v.segment_attribute_type = 'GL_ACCOUNT' AND v.attribute_value = 'Y'
JOIN fnd_id_flex_segments s ON s.application_id = v.application_id AND s.id_flex_code = v.id_flex_code AND s.id_flex_num = v.id_flex_num
     AND s.application_column_name = v.application_column_name
WHERE g.ledger_id = :ledger_id""",
"balances": """
SELECT c.SEGMENT1 AS account, MIN(f.description) AS account_name, c.account_type, b.period_name,
       SUM(NVL(b.period_net_dr,0) - NVL(b.period_net_cr,0)) AS movement,
       SUM(NVL(b.begin_balance_dr,0) - NVL(b.begin_balance_cr,0) + NVL(b.period_net_dr,0) - NVL(b.period_net_cr,0)) AS ending
FROM gl_balances b
JOIN gl_ledgers g ON g.ledger_id = b.ledger_id AND g.currency_code = b.currency_code
JOIN gl_code_combinations c ON c.code_combination_id = b.code_combination_id
LEFT JOIN fnd_flex_values_vl f ON f.flex_value_set_id = :value_set AND f.flex_value = c.SEGMENT1
WHERE b.ledger_id = :ledger_id AND b.period_name IN (:periods) AND b.actual_flag = 'A' AND b.translated_flag IS NULL
AND b.template_id IS NULL AND c.account_type IN ('A','L','O','R','E')
GROUP BY c.SEGMENT1, c.account_type, b.period_name""",
"by_source": """
SELECT h.period_name, s.user_je_source_name AS source, t.user_je_category_name AS category, COUNT(DISTINCT h.je_header_id) AS journals,
       SUM(NVL(l.accounted_dr,0) - NVL(l.accounted_cr,0)) AS net
FROM gl_je_lines l JOIN gl_je_headers h ON h.je_header_id = l.je_header_id
JOIN gl_code_combinations c ON c.code_combination_id = l.code_combination_id
LEFT JOIN gl_je_sources_vl s ON s.je_source_name = h.je_source
LEFT JOIN gl_je_categories_vl t ON t.je_category_name = h.je_category
WHERE h.ledger_id = :ledger_id AND h.period_name IN (:periods) AND h.status = 'P' AND h.actual_flag = 'A' AND c.SEGMENT1 = :account
GROUP BY h.period_name, s.user_je_source_name, t.user_je_category_name""",
"lines": """
SELECT h.name AS journal, l.je_line_num AS line, h.je_source AS source, h.je_category AS category, k.concatenated_segments AS full_account,
       NVL(l.accounted_dr,0) - NVL(l.accounted_cr,0) AS net, l.description, h.posted_date, COUNT(*) OVER () AS total_rows
FROM gl_je_lines l JOIN gl_je_headers h ON h.je_header_id = l.je_header_id
JOIN gl_code_combinations c ON c.code_combination_id = l.code_combination_id
JOIN gl_code_combinations_kfv k ON k.code_combination_id = l.code_combination_id
WHERE h.ledger_id = :ledger_id AND h.period_name = :period_name AND h.status = 'P' AND h.actual_flag = 'A' AND c.SEGMENT1 = :account
ORDER BY ABS(NVL(l.accounted_dr,0) - NVL(l.accounted_cr,0)) DESC""",
}
TYPES = {"A": "asset", "L": "liability", "O": "equity", "R": "revenue", "E": "expense"}


def with_segment(name, segment):
    if not re.fullmatch(r"SEGMENT\d{1,2}", segment):
        raise ToolError("The natural account segment could not be read from the chart of accounts.")
    return re.sub(r"\bSEGMENT1\b", segment, SQL[name])


def natural(v, account_type):
    """Show revenue, liabilities and equity as positive numbers."""
    v = float(v or 0)
    return round(-v if account_type in "LOR" else v, 2)


def find_flux(rows, now, before, min_amount, min_percent, statement):
    accounts = {}
    for r in rows:
        accounts.setdefault((r["account"], r["account_type"]), {"name": r["account_name"]})[r["period_name"]] = r
    out = []
    for (acc, typ), a in accounts.items():
        pl = typ in "RE"
        if (statement == "profit_and_loss" and not pl) or (statement == "balance_sheet" and pl):
            continue
        key = "movement" if pl else "ending"
        x, y = (natural(a[p][key], typ) if p in a else 0 for p in (now, before))
        change = round(x - y, 2)
        pct = round(change / abs(y) * 100, 1) if y else None
        if abs(change) >= min_amount and (pct is None or abs(pct) >= min_percent) and change:
            out.append({"account": acc, "account_name": a["name"], "type": TYPES[typ], "basis": "movement in the period" if pl else "ending balance",
                        "current": x, "previous": y, "change": change, "change_percent": pct})
    return sorted(out, key=lambda r: -abs(r["change"]))


def draft(row, sources, now, before):
    """One factual sentence. Only figures from GL; the business reason is left for a person."""
    word = "increased" if row["change"] > 0 else "decreased"
    pct = f" ({abs(row['change_percent'])}%)" if row["change_percent"] is not None else ""
    text = f"{row['account_name'] or row['account']} {word} by {abs(row['change']):,.2f}{pct}, from {row['previous']:,.2f} in {before} to {row['current']:,.2f} in {now}."
    if sources:
        top = [s for s in sources if s["change"]][:2]
        if top:
            text += " Largest drivers: " + "; ".join(f"{s['source']} / {s['category']} {s['change']:+,.2f}" for s in top) + "."
    return text + " [Business reason to be confirmed]"


def setup(db, period_name, compare_to, ledger_id):
    led = db.ledger(ledger_id)
    db.period(led, period_name), db.period(led, compare_to)
    if period_name == compare_to:
        raise ToolError("compare_to must be a different period.")
    seg = db.query(SQL["segment"], ledger_id=led)[0]
    if len(seg) != 1:
        raise ToolError("The natural account segment could not be read from the chart of accounts.")
    return led, seg[0]


def load(db, led, seg, now, before):
    rows, cut = db.query(with_segment("balances", seg["segment"]), limit=50000, ledger_id=led, periods=[now, before], value_set=seg["flex_value_set_id"])
    if cut:
        raise ToolError("Too many accounts to compare in one call.")
    return rows


@tool(mcp, ACCESS)
def flux_accounts(db, period_name: str, compare_to: str, min_amount: float, min_percent: float = 10, statement: str = "all",
                  ledger_id: int | None = None) -> dict:
    """Natural accounts that changed by at least min_amount AND min_percent between two periods, largest first. Revenue and expense
    compare the period's movement; balance sheet accounts compare ending balances. statement: all, profit_and_loss or balance_sheet."""
    if statement not in ("all", "profit_and_loss", "balance_sheet"):
        raise ToolError("statement must be all, profit_and_loss or balance_sheet.")
    led, seg = setup(db, period_name, compare_to, ledger_id)
    found = find_flux(load(db, led, seg, period_name, compare_to), period_name, compare_to, min_amount, min_percent, statement)
    n = max_rows()
    return {"ledger_id": led, "period": period_name, "compare_to": compare_to, "total": len(found), "accounts": found[:n],
            **({"warning": f"Only the first {n} accounts are shown."} if len(found) > n else {}),
            "note": "Revenue, liability and equity are shown as positive when they have a credit balance. Unposted journals are not included.",
            "next_step": "Use flux_support for each account that needs commentary."}


@tool(mcp, ACCESS)
def flux_support(db, account: str, period_name: str, compare_to: str, ledger_id: int | None = None, lines: int = 20) -> dict:
    """Draft commentary for one natural account with its support: change by journal source and category, and the largest journal
    lines in both periods. The draft states only what GL shows; a person adds and confirms the business reason."""
    led, seg = setup(db, period_name, compare_to, ledger_id)
    rows = [r for r in load(db, led, seg, period_name, compare_to) if r["account"] == account.strip()]
    if not rows:
        raise ToolError(f"Natural account {account!r} has no balance in either period.")
    typ = rows[0]["account_type"]
    flux = find_flux(rows, period_name, compare_to, 0, 0, "all")
    scope = {"ledger_id": led, "account": account.strip()}
    src = {}
    for r in db.query(with_segment("by_source", seg["segment"]), limit=5000, periods=[period_name, compare_to], **scope)[0]:
        s = src.setdefault((r["source"], r["category"]), {"source": r["source"], "category": r["category"], "current": 0, "previous": 0})
        s["current" if r["period_name"] == period_name else "previous"] = natural(r["net"], typ)
    pl = typ in "RE"
    for s in src.values():
        # A balance sheet account changes by this period's journals; revenue and expense by the difference between the two periods
        s["change"] = round(s["current"] - (s["previous"] if pl else 0), 2)
    sources = sorted(src.values(), key=lambda s: -abs(s["change"]))
    top = {p: db.query(with_segment("lines", seg["segment"]), limit=max(1, min(lines, 100)), period_name=p, **scope)[0] for p in (period_name, compare_to)}
    totals = {p: r[0]["total_rows"] if r else 0 for p, r in top.items()}
    for r in top.values():
        for x in r:
            x.pop("total_rows")
            x["net"] = natural(x["net"], typ)
    out = {"account": account, "ledger_id": led, "flux": flux[0] if flux else "no change between the two periods", "by_source": sources,
           "journal_lines": top, "journal_line_totals": totals}
    if flux:
        out["draft_commentary"] = draft(flux[0], sources, period_name, compare_to)
    if not pl:
        out["note"] = "by_source covers journals of the current period only. If compare_to is not the period just before, journals in between also explain the change."
    return out


if __name__ == "__main__":
    mcp.run()
