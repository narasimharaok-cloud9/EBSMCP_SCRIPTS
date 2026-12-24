"""Scenario 46: Review days to close, repeat blockers and their causes."""
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import tool
from access_common import access, add_access_tool

mcp = MCPServer("ebs-post-46-close-review")
ACCESS = access("SQLAP")
add_access_tool(mcp, ACCESS)

SQL = {
"periods": """
SELECT period_name, start_date, end_date FROM (
  SELECT p.period_name, p.start_date, p.end_date, ROW_NUMBER() OVER (ORDER BY p.effective_period_num DESC) AS rn
  FROM gl_period_statuses p
  WHERE p.application_id = 101 AND p.ledger_id = :ledger_id AND p.adjustment_period_flag = 'N' AND p.end_date < TRUNC(SYSDATE)
  AND p.closing_status <> 'N')
WHERE rn <= :n ORDER BY end_date""",
"statuses": """
SELECT p.period_name, a.application_short_name AS app, p.closing_status, p.last_update_date AS changed
FROM gl_period_statuses p JOIN fnd_application a ON a.application_id = p.application_id
WHERE p.ledger_id = :ledger_id AND p.application_id IN (101,200,201,222) AND p.period_name IN (:periods)""",
"inventory": """
SELECT a.period_name, COUNT(*) AS organizations, SUM(CASE WHEN a.open_flag = 'N' THEN 0 ELSE 1 END) AS still_open, MAX(a.period_close_date) AS last_closed
FROM org_acct_periods a JOIN org_organization_definitions d ON d.organization_id = a.organization_id
WHERE d.set_of_books_id = :ledger_id AND a.organization_id IN (:inv) AND a.period_name IN (:periods)
GROUP BY a.period_name""",
"assets": """
SELECT p.period_name, COUNT(*) AS books, SUM(CASE WHEN p.period_close_date IS NULL THEN 1 ELSE 0 END) AS still_open, MAX(p.period_close_date) AS last_closed
FROM fa_deprn_periods p JOIN fa_book_controls c ON c.book_type_code = p.book_type_code
WHERE c.set_of_books_id = :ledger_id AND c.book_class = 'CORPORATE' AND p.period_name IN (:periods)
GROUP BY p.period_name""",
"journals": """
SELECT h.period_name, s.user_je_source_name AS source, c.user_je_category_name AS category, COUNT(*) AS journals,
       SUM(CASE WHEN h.posted_date >= p.end_date + 1 + :target THEN 1 ELSE 0 END) AS late, MAX(h.posted_date) AS last_posted
FROM gl_je_headers h
JOIN gl_period_statuses p ON p.application_id = 101 AND p.ledger_id = h.ledger_id AND p.period_name = h.period_name
LEFT JOIN gl_je_sources_vl s ON s.je_source_name = h.je_source
LEFT JOIN gl_je_categories_vl c ON c.je_category_name = h.je_category
WHERE h.ledger_id = :ledger_id AND h.period_name IN (:periods) AND h.status = 'P' AND h.actual_flag = 'A'
GROUP BY h.period_name, s.user_je_source_name, c.user_je_category_name""",
"holds": """
SELECT p.period_name, h.hold_lookup_code AS hold, COUNT(*) AS holds, ROUND(AVG(h.last_update_date - h.hold_date),1) AS average_days_to_release
FROM ap_holds_all h
JOIN ap_invoices_all i ON i.invoice_id = h.invoice_id
JOIN gl_period_statuses p ON p.application_id = 101 AND p.ledger_id = :ledger_id AND p.period_name IN (:periods)
     AND i.gl_date >= p.start_date AND i.gl_date < p.end_date + 1
WHERE i.org_id IN (:orgs) AND h.release_lookup_code IS NOT NULL AND h.last_update_date >= p.end_date + 1
GROUP BY p.period_name, h.hold_lookup_code""",
"late_accounting": """
SELECT h.period_name, a.application_name AS subledger, COUNT(*) AS entries
FROM xla_ae_headers h
JOIN fnd_application_vl a ON a.application_id = h.application_id
JOIN gl_period_statuses p ON p.application_id = 101 AND p.ledger_id = h.ledger_id AND p.period_name = h.period_name
WHERE h.ledger_id = :ledger_id AND h.period_name IN (:periods) AND h.balance_type_code = 'A' AND h.accounting_entry_status_code = 'F'
AND h.creation_date >= p.end_date + 1 + :target
GROUP BY h.period_name, a.application_name""",
}
STATUS = {"O": "open", "C": "closed", "P": "permanently closed", "F": "future", "N": "never opened", "W": "close pending"}


def last_periods(db, led, n):
    if not 1 <= n <= 24:
        raise ToolError("periods must be between 1 and 24.")
    rows = db.query(SQL["periods"], ledger_id=led, n=n)[0]
    if not rows:
        raise ToolError("No finished periods were found for this ledger.")
    return rows


def days_after(when, end):
    return None if when is None else round((when - end).total_seconds() / 86400 - 1, 1)


def repeats(rows, key, count, minimum):
    """Things that happen in at least `minimum` periods, most frequent first."""
    out = {}
    for r in rows:
        if r[count]:
            x = out.setdefault(tuple(r[k] for k in key), {"periods": [], "total": 0})
            x["periods"].append(r["period_name"])
            x["total"] += r[count]
    return sorted(({**dict(zip(key, k)), "in_periods": len(v["periods"]), "periods": v["periods"], "total": v["total"]}
                   for k, v in out.items() if len(v["periods"]) >= minimum), key=lambda x: (-x["in_periods"], -x["total"]))


@tool(mcp, ACCESS)
def days_to_close(db, periods: int = 6, ledger_id: int | None = None) -> dict:
    """Days from period end to close, by module, for the last finished periods, and when the last journal was posted."""
    led = db.ledger(ledger_id)
    pers = last_periods(db, led, periods)
    names = [p["period_name"] for p in pers]
    st = {(r["period_name"], r["app"]): r for r in db.query(SQL["statuses"], limit=500, ledger_id=led, periods=names)[0]}
    last = {}
    for r in db.query(SQL["journals"], limit=20000, ledger_id=led, periods=names, target=0)[0]:
        last[r["period_name"]] = max(filter(None, (last.get(r["period_name"]), r["last_posted"])), default=None)
    fa = {r["period_name"]: r for r in db.query(SQL["assets"], ledger_id=led, periods=names)[0]}
    warnings = []
    try:
        inv = {r["period_name"]: r for r in db.query(SQL["inventory"], ledger_id=led, periods=names, inv=db.inv_ids())[0]}
    except ToolError as e:
        inv = {}
        warnings.append(f"Inventory was not included: {e}")
    out = []
    for p in pers:
        n, row = p["period_name"], {"period": p["period_name"], "period_end": p["end_date"]}
        for app, label in (("SQLAP", "payables"), ("PO", "purchasing"), ("AR", "receivables"), ("SQLGL", "general_ledger")):
            s = st.get((n, app))
            row[label] = "no status" if not s else days_after(s["changed"], p["end_date"]) if s["closing_status"] in "CP" else STATUS.get(s["closing_status"], s["closing_status"])
        for src, label in ((inv, "inventory"), (fa, "assets")):
            s = src.get(n)
            row[label] = "no periods" if not s else f"{s['still_open']} still open" if s["still_open"] else days_after(s["last_closed"], p["end_date"])
        row["last_journal_posted"] = days_after(last.get(n), p["end_date"])
        out.append(row)
    return {"ledger_id": led, "days_after_period_end": out, "warnings": warnings,
            "note": "For Payables, Purchasing, Receivables and GL, EBS keeps only the last status change, so a reopened period shows its final close. "
                    "Inventory shows the last accessible organization to close, and Assets the last corporate book."}


@tool(mcp, ACCESS)
def repeat_blockers(db, periods: int = 6, target_days: int = 3, at_least: int = 2, ledger_id: int | None = None) -> dict:
    """What keeps delaying the close: journal sources posted, and subledgers accounted, more than target_days after period end, and invoice
    hold types released after period end, in at_least or more of the last periods."""
    led = db.ledger(ledger_id)
    names = [p["period_name"] for p in last_periods(db, led, periods)]
    scope, warnings = {"ledger_id": led, "periods": names}, []
    try:
        holds = db.query(SQL["holds"], limit=5000, orgs=db.org_ids(), **scope)[0]
    except ToolError as e:
        holds = []
        warnings.append(f"Invoice holds were not included: {e}")
    return {"ledger_id": led, "periods": names, "target_days": target_days,
            "late_journals": repeats(db.query(SQL["journals"], limit=20000, target=target_days, **scope)[0], ("source", "category"), "late", at_least),
            "late_subledger_accounting": repeats(db.query(SQL["late_accounting"], limit=5000, target=target_days, **scope)[0], ("subledger",), "entries", at_least),
            "invoice_holds": repeats(holds, ("hold",), "holds", at_least), "warnings": warnings,
            "note": "These are patterns in EBS dates. The cause behind each one still needs to be confirmed with the team. "
                    "Problems that were fixed before period end, or left no trace in EBS, are not shown."}


if __name__ == "__main__":
    mcp.run()
