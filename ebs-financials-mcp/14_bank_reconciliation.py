"""Scenario 14: CM - unreconciled bank lines, timing differences and statement import rejections."""
from mcp.server import MCPServer
from ebs_common import parse_dt, tool
from fin_common import access, add_access_tool, date_range

mcp = MCPServer("ebs-fin-14-bank-reconciliation")
CE = access("CE")
add_access_tool(mcp, CE)

# Bank account numbers are never returned. Accounts are limited to those used by an accessible operating unit.
SQL = {
"unreconciled": """
SELECT b.bank_account_id, b.bank_account_name, h.statement_number, h.statement_date, l.line_number, l.trx_date,
       l.trx_type, l.status, NVL(l.currency_code, h.currency_code) AS currency, l.amount, l.trx_text AS bank_text,
       COUNT(*) OVER () AS total_rows
FROM ce_statement_lines l
JOIN ce_statement_headers h ON h.statement_header_id = l.statement_header_id
JOIN ce_bank_accounts b ON b.bank_account_id = h.bank_account_id
WHERE l.status IN ('UNRECONCILED','ERROR')
AND h.statement_date >= :date_from AND h.statement_date < CAST(:date_to AS DATE) + 1
AND EXISTS (SELECT 1 FROM ce_bank_acct_uses_all u WHERE u.bank_account_id = b.bank_account_id AND u.org_id IN (:orgs))
ORDER BY ABS(l.amount) DESC""",
"payments": """
SELECT c.check_id, c.check_number AS payment_number, c.org_id, c.check_date AS payment_date, c.status_lookup_code AS status,
       c.currency_code AS currency, c.amount, ROUND(CAST(:as_of AS DATE) - c.check_date) AS days_open, COUNT(*) OVER () AS total_rows
FROM ap_checks_all c
WHERE c.org_id IN (:orgs) AND c.check_date < CAST(:as_of AS DATE) + 1
AND c.status_lookup_code IN ('NEGOTIABLE','ISSUED','STOP INITIATED')
ORDER BY ABS(c.amount) DESC""",
"receipts": """
SELECT r.cash_receipt_id, r.receipt_number, h.org_id, r.receipt_date, h.gl_date AS remitted_gl_date,
       r.currency_code AS currency, h.amount, ROUND(CAST(:as_of AS DATE) - h.gl_date) AS days_open, COUNT(*) OVER () AS total_rows
FROM ar_cash_receipt_history_all h JOIN ar_cash_receipts_all r ON r.cash_receipt_id = h.cash_receipt_id
WHERE h.org_id IN (:orgs) AND h.current_record_flag = 'Y' AND h.status = 'REMITTED' AND h.gl_date < CAST(:as_of AS DATE) + 1
ORDER BY ABS(h.amount) DESC""",
"import_errors": """
SELECT e.statement_number, e.line_number, e.message_name, e.creation_date, b.bank_account_id, b.bank_account_name,
       COUNT(*) OVER () AS total_rows
FROM (SELECT statement_number, bank_account_num, TO_NUMBER(NULL) AS line_number, message_name, creation_date
      FROM ce_header_interface_errors
      UNION ALL
      SELECT statement_number, bank_account_num, line_number, message_name, creation_date
      FROM ce_line_interface_errors) e
JOIN ce_bank_accounts b ON b.bank_account_num = e.bank_account_num
WHERE EXISTS (SELECT 1 FROM ce_bank_acct_uses_all u WHERE u.bank_account_id = b.bank_account_id AND u.org_id IN (:orgs))
ORDER BY e.creation_date DESC, e.statement_number, e.line_number""",
"unknown_accounts": """
SELECT COUNT(DISTINCT e.statement_number) AS statements
FROM ce_header_interface_errors e
WHERE NOT EXISTS (SELECT 1 FROM ce_bank_accounts b WHERE b.bank_account_num = e.bank_account_num)""",
}


@tool(mcp, CE)
def unreconciled_bank_lines(db, date_from: str, date_to: str, org_id: int | None = None) -> dict:
    """Bank statement lines not reconciled, or in error, on statements dated in the range ('YYYY-MM-DD')."""
    return {"lines": db.list(SQL["unreconciled"], orgs=db.org_ids(org_id), **date_range(date_from, date_to))}


@tool(mcp, CE)
def timing_differences(db, as_of: str, org_id: int | None = None) -> dict:
    """AP payments issued and AR receipts remitted up to a date ('YYYY-MM-DD') that have not cleared the bank."""
    scope = {"orgs": db.org_ids(org_id), "as_of": parse_dt(as_of, "as_of")}
    return {"payments_not_cleared": db.list(SQL["payments"], **scope), "receipts_not_cleared": db.list(SQL["receipts"], **scope),
            "note": "Uses the status now: items that cleared after the date are not shown. "
                    "Payment methods and receipts that are not cleared through Cash Management will stay on this list."}


@tool(mcp, CE)
def statement_import_errors(db, org_id: int | None = None) -> dict:
    """Bank statement import errors, by statement and line, for accessible bank accounts."""
    return {"errors": db.list(SQL["import_errors"], orgs=db.org_ids(org_id)),
            "statements_with_unknown_account": db.query(SQL["unknown_accounts"])[0][0]["statements"],
            "note": "statements_with_unknown_account counts rejected statements whose account number matches no EBS bank account."}


if __name__ == "__main__":
    mcp.run()
