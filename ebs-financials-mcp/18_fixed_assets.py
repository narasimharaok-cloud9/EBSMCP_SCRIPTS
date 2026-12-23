"""Scenario 18: FA - unposted mass additions, uncapitalized CIP, depreciation errors and FA-to-GL differences."""
from mcp.server import MCPServer
from ebs_common import tool
from fin_common import access, add_access_tool, sla_to_gl

mcp = MCPServer("ebs-fin-18-fixed-assets")
FA = access()
add_access_tool(mcp, FA)

SQL = {
"mass_additions": """
SELECT m.book_type_code AS book, m.posting_status, m.queue_name, m.mass_addition_id, m.invoice_number, m.description,
       m.fixed_assets_cost AS cost, m.date_placed_in_service, m.create_batch_date,
       COUNT(*) OVER () AS total_rows, SUM(m.fixed_assets_cost) OVER (PARTITION BY m.book_type_code) AS book_total
FROM fa_mass_additions m JOIN fa_book_controls c ON c.book_type_code = m.book_type_code
WHERE c.set_of_books_id IN (:ledgers) AND m.posting_status NOT IN ('POSTED','DELETE','DELETED','SPLIT','MERGED')
ORDER BY ABS(m.fixed_assets_cost) DESC""",
"cip": """
SELECT b.book_type_code AS book, a.asset_number, a.description, b.cost, b.date_placed_in_service, a.creation_date AS added,
       ROUND(SYSDATE - a.creation_date) AS days_since_added, COUNT(*) OVER () AS total_rows
FROM fa_books b
JOIN fa_additions_vl a ON a.asset_id = b.asset_id
JOIN fa_book_controls c ON c.book_type_code = b.book_type_code
WHERE c.set_of_books_id IN (:ledgers) AND c.book_class = 'CORPORATE' AND a.asset_type = 'CIP'
AND b.transaction_header_id_out IS NULL AND b.cost <> 0 AND a.creation_date <= SYSDATE - :min_days
ORDER BY ABS(b.cost) DESC""",
"depreciation": """
SELECT c.book_type_code AS book, c.book_class, c.set_of_books_id AS ledger_id, p.period_name AS open_period,
       p.period_open_date, p.deprn_run AS depreciation_run, c.deprn_status, c.deprn_request_id, c.last_deprn_run_date
FROM fa_book_controls c
LEFT JOIN fa_deprn_periods p ON p.book_type_code = c.book_type_code AND p.period_close_date IS NULL
WHERE c.set_of_books_id IN (:ledgers) AND NVL(c.date_ineffective, SYSDATE + 1) > SYSDATE
ORDER BY c.book_type_code""",
}


def scope(db, ledger_id):
    return [db.ledger(ledger_id)] if ledger_id is not None else db.ledger_ids()


@tool(mcp, FA)
def unposted_mass_additions(db, ledger_id: int | None = None) -> dict:
    """Mass additions not yet posted to an asset book, with their queue and cost."""
    return {"mass_additions": db.list(SQL["mass_additions"], ledgers=scope(db, ledger_id))}


@tool(mcp, FA)
def uncapitalized_cip(db, ledger_id: int | None = None, min_days: int = 0) -> dict:
    """CIP assets with a cost that are not capitalized, added at least min_days ago."""
    return {"cip_assets": db.list(SQL["cip"], ledgers=scope(db, ledger_id), min_days=min_days)}


@tool(mcp, FA)
def depreciation_status(db, ledger_id: int | None = None) -> dict:
    """Open period and last depreciation run status of each asset book."""
    rows = db.query(SQL["depreciation"], ledgers=scope(db, ledger_id))[0]
    return {"books": rows, "books_in_error": [r["book"] for r in rows if r["deprn_status"] == "E"],
            "note": "deprn_status: C = completed, E = error, R = running, S = submitted. It describes the last run, so check open_period too."}


@tool(mcp, FA)
def fa_to_gl(db, period_name: str, ledger_id: int | None = None) -> dict:
    """Compare Assets subledger accounting with GL by account for a period and list the differences."""
    return sla_to_gl(db, [140], ["Assets"], ledger_id, period_name)


if __name__ == "__main__":
    mcp.run()
