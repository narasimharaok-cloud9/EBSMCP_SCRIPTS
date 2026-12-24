"""Scenario 38 (A): Draft accrual and reversal candidates. Creating a journal needs human approval.

This MCP script can only find candidates and PREPARE a journal. It has no write access.
A person creates the journal by running 38_approve_and_create_journal.py in a terminal."""
import json
import os
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import HERE, max_rows, tool
from close_common import access, add_access_tool, close_scope, pick_binds

mcp = MCPServer("ebs-close-38-accruals-reversals")
ACCESS = access("PO")
add_access_tool(mcp, ACCESS)

SQL = {
"receipts": """
SELECT h.segment1 AS po_number, l.line_num, s.shipment_num, d.distribution_num, v.vendor_name AS supplier, h.currency_code AS currency,
       s.quantity_received, s.quantity_billed, NVL(d.rate, NVL(h.rate,1)) AS rate,
       ROUND(CASE WHEN s.matching_basis = 'AMOUNT'
                  THEN (NVL(s.amount_received,0) - NVL(s.amount_billed,0)) * d.amount_ordered / NULLIF(s.amount,0)
                  ELSE (NVL(s.quantity_received,0) - NVL(s.quantity_billed,0)) * NVL(s.price_override,0) * d.quantity_ordered / NULLIF(s.quantity,0)
             END * NVL(d.rate, NVL(h.rate,1)), 2) AS ledger_amount,
       c.concatenated_segments AS charge_account, a.concatenated_segments AS accrual_account, COUNT(*) OVER () AS total_rows
FROM po_line_locations_all s
JOIN po_headers_all h ON h.po_header_id = s.po_header_id
JOIN po_lines_all l ON l.po_line_id = s.po_line_id
JOIN po_distributions_all d ON d.line_location_id = s.line_location_id
LEFT JOIN ap_suppliers v ON v.vendor_id = h.vendor_id
LEFT JOIN gl_code_combinations_kfv c ON c.code_combination_id = d.code_combination_id
LEFT JOIN gl_code_combinations_kfv a ON a.code_combination_id = d.accrual_account_id
WHERE s.org_id IN (:orgs) AND NVL(s.accrue_on_receipt_flag,'N') = 'N' AND NVL(d.accrued_flag,'N') <> 'Y'
AND NVL(s.closed_code,'OPEN') NOT IN ('CLOSED','FINALLY CLOSED')
AND (NVL(s.quantity_received,0) > NVL(s.quantity_billed,0) OR NVL(s.amount_received,0) > NVL(s.amount_billed,0))
AND EXISTS (SELECT 1 FROM rcv_transactions r WHERE r.po_line_location_id = s.line_location_id AND r.transaction_type = 'RECEIVE'
            AND r.transaction_date < CAST(:date_to AS DATE) + 1)
ORDER BY ledger_amount DESC""",
"recurring": """
WITH periods AS (
  SELECT period_name, start_date, end_date FROM (
    SELECT p.period_name, p.start_date, p.end_date, ROW_NUMBER() OVER (ORDER BY p.effective_period_num DESC) AS rn
    FROM gl_period_statuses p WHERE p.application_id = 101 AND p.ledger_id = :ledger_id AND p.adjustment_period_flag = 'N'
    AND p.effective_period_num < :period_num)
  WHERE rn <= :periods
)
SELECT v.vendor_name AS supplier, x.org_id, x.currency, x.average_per_period, x.last_invoice_date, COUNT(*) OVER () AS total_rows
FROM (
  SELECT i.vendor_id, i.org_id, i.invoice_currency_code AS currency, COUNT(DISTINCT p.period_name) AS periods_billed,
         ROUND(SUM(i.invoice_amount) / :periods, 2) AS average_per_period, MAX(i.invoice_date) AS last_invoice_date
  FROM ap_invoices_all i JOIN periods p ON i.gl_date >= p.start_date AND i.gl_date < p.end_date + 1
  WHERE i.org_id IN (:orgs) AND i.cancelled_date IS NULL AND i.invoice_type_lookup_code = 'STANDARD'
  GROUP BY i.vendor_id, i.org_id, i.invoice_currency_code
) x
JOIN ap_suppliers v ON v.vendor_id = x.vendor_id
WHERE x.periods_billed = :periods
AND NOT EXISTS (SELECT 1 FROM ap_invoices_all i WHERE i.vendor_id = x.vendor_id AND i.org_id = x.org_id AND i.cancelled_date IS NULL
                AND i.gl_date >= :date_from AND i.gl_date < CAST(:date_to AS DATE) + 1)
ORDER BY x.average_per_period DESC""",
"reversals_due": """
SELECT h.je_header_id, h.name AS journal, h.period_name, h.je_category AS category, h.je_source AS source, h.currency_code AS currency,
       h.running_total_accounted_dr AS total, h.accrual_rev_period_name AS reversal_period,
       CASE h.accrual_rev_status WHEN 'M' THEN 'marked for reversal' ELSE 'not reversed' END AS reversal_status, COUNT(*) OVER () AS total_rows
FROM gl_je_headers h JOIN gl_period_statuses p ON p.application_id = 101 AND p.ledger_id = h.ledger_id AND p.period_name = h.accrual_rev_period_name
WHERE h.ledger_id = :ledger_id AND h.status = 'P' AND h.actual_flag = 'A' AND p.effective_period_num <= :period_num
AND NVL(h.accrual_rev_status,'N') NOT IN ('R','U')
ORDER BY p.effective_period_num, h.running_total_accounted_dr DESC""",
"no_reversal": """
SELECT h.je_header_id, h.name AS journal, h.period_name, h.je_source AS source, h.currency_code AS currency,
       h.running_total_accounted_dr AS total, COUNT(*) OVER () AS total_rows
FROM gl_je_headers h
JOIN gl_period_statuses p ON p.application_id = 101 AND p.ledger_id = h.ledger_id AND p.period_name = h.period_name
WHERE h.ledger_id = :ledger_id AND h.status = 'P' AND h.actual_flag = 'A' AND h.je_category = 'Accrual'
AND p.effective_period_num < :period_num AND p.start_date >= ADD_MONTHS(CAST(:date_from AS DATE), -3)
AND h.accrual_rev_period_name IS NULL AND NVL(h.accrual_rev_status,'N') NOT IN ('R','U') AND h.reversed_je_header_id IS NULL
ORDER BY h.running_total_accounted_dr DESC""",
"ledger": "SELECT g.name, g.currency_code, g.enable_average_balances_flag FROM gl_ledgers g WHERE g.ledger_id = :ledger_id",
"source": "SELECT s.user_je_source_name AS name FROM gl_je_sources_vl s WHERE s.user_je_source_name = :name",
"category": "SELECT c.user_je_category_name AS name FROM gl_je_categories_vl c WHERE c.user_je_category_name = :name",
"account": """
SELECT k.code_combination_id, k.enabled_flag, k.detail_posting_allowed, k.end_date_active
FROM gl_code_combinations_kfv k JOIN gl_ledgers g ON g.chart_of_accounts_id = k.chart_of_accounts_id
WHERE g.ledger_id = :ledger_id AND k.concatenated_segments = :account AND k.summary_flag = 'N'""",
}


def draft_lines(receipts):
    """Debit the charge account, credit the PO accrual account, added up by account."""
    dr, cr, missing = {}, {}, 0
    for r in receipts:
        if not r["charge_account"] or not r["accrual_account"] or not r["ledger_amount"]:
            missing += 1
            continue
        amt = Decimal(str(r["ledger_amount"]))
        dr[r["charge_account"]] = dr.get(r["charge_account"], Decimal(0)) + amt
        cr[r["accrual_account"]] = cr.get(r["accrual_account"], Decimal(0)) + amt
    return ([{"account": a, "debit": str(v), "credit": "0"} for a, v in sorted(dr.items())]
            + [{"account": a, "debit": "0", "credit": str(v)} for a, v in sorted(cr.items())]), missing


def approval_dir():
    d = Path(os.environ.get("EBS_APPROVAL_DIR") or HERE / "approvals")
    d.mkdir(parents=True, exist_ok=True)
    return d


@tool(mcp, ACCESS)
def accrual_candidates(db, period_name: str, ledger_id: int | None = None, previous_periods: int = 3) -> dict:
    """Possible accruals: goods received but not billed on POs that accrue at period end, with draft journal lines, and suppliers
    billed in each of the previous periods but not in this one."""
    s = close_scope(db, period_name, ledger_id)
    rows, cut = db.query(SQL["receipts"], limit=20000, **pick_binds(SQL["receipts"], s["binds"]))
    if cut:
        raise ToolError("More than 20000 receipt lines; the draft would be incomplete. Use the Receipt Accruals - Period-End program.")
    lines, missing = draft_lines(rows)
    total = len(rows)
    for r in rows:
        r.pop("total_rows", None)
    return {"period": s["period"], "ledger_id": s["ledger_id"],
            "receipts_not_billed": {"total": total, "ledger_amount": round(sum(r["ledger_amount"] or 0 for r in rows), 2), "rows": rows[:max_rows()]},
            "draft_journal_lines": lines, "lines_left_out": missing,
            "suppliers_not_billed": db.list(SQL["recurring"], periods=previous_periods, **pick_binds(SQL["recurring"], s["binds"])),
            "warnings": s["warnings"],
            "important": "Oracle's Receipt Accruals - Period-End program creates the receipt accrual itself. Use that program OR a journal from this "
                         "draft, never both, or the accrual is counted twice.",
            "note": "Receipt amounts use current received and billed totals, before tax. suppliers_not_billed is only a hint: check each one with its buyer."}


@tool(mcp, ACCESS)
def reversal_candidates(db, period_name: str, ledger_id: int | None = None) -> dict:
    """Posted journals whose reversal is due by this period but not done, and accrual journals from the last three months with no reversal set."""
    s = close_scope(db, period_name, ledger_id)
    return {"period": s["period"], "ledger_id": s["ledger_id"],
            "reversal_due": db.list(SQL["reversals_due"], **pick_binds(SQL["reversals_due"], s["binds"])),
            "accruals_without_reversal": db.list(SQL["no_reversal"], **pick_binds(SQL["no_reversal"], s["binds"])),
            "next_step": "A person reverses these in EBS (Generate Reversal Journals window or AutoReverse). This script does not reverse journals."}


def money(value, what):
    try:
        v = Decimal(str(value or 0))
    except InvalidOperation:
        raise ToolError(f"{what} is not a number: {value!r}") from None
    if not v.is_finite() or v < 0 or v != v.quantize(Decimal("0.01")):
        raise ToolError(f"{what} must be zero or more, with at most 2 decimals: {value!r}")
    return v


def check_lines(lines):
    if not 2 <= len(lines) <= 500:
        raise ToolError("A journal needs between 2 and 500 lines.")
    out = []
    for n, x in enumerate(lines, 1):
        if not str(x.get("account") or "").strip():
            raise ToolError(f"Line {n} has no account.")
        dr, cr = money(x.get("debit"), f"Line {n} debit"), money(x.get("credit"), f"Line {n} credit")
        if (dr > 0) == (cr > 0):
            raise ToolError(f"Line {n} must have a debit or a credit, not both.")
        out.append({"account": str(x["account"]).strip(), "debit": str(dr), "credit": str(cr), "description": str(x.get("description") or "")[:240]})
    dr, cr = sum(Decimal(x["debit"]) for x in out), sum(Decimal(x["credit"]) for x in out)
    if dr != cr:
        raise ToolError(f"The journal does not balance: debits {dr}, credits {cr}.")
    return out, str(dr)


@tool(mcp, ACCESS)
def prepare_accrual_journal(db, period_name: str, journal_name: str, reason: str, lines: list[dict], reversal_period: str,
                            ledger_id: int | None = None, category: str = "Accrual") -> dict:
    """Prepare an accrual journal that reverses in reversal_period. Each line: {"account", "debit", "credit", "description"}, in ledger currency.
    Nothing is created until a person approves it in a terminal."""
    source = os.environ.get("EBS_JOURNAL_SOURCE", "").strip()
    if not source:
        raise ToolError("Set EBS_JOURNAL_SOURCE to the journal source name to use. Until then no journal can be prepared.")
    if not reason.strip() or not journal_name.strip():
        raise ToolError("journal_name and reason are required.")
    led = db.ledger(ledger_id)
    per, rev = db.period(led, period_name), db.period(led, reversal_period)
    if per["closing_status"] != "O":
        raise ToolError(f"Period {period_name} is not open in GL (status {per['closing_status']}).")
    if rev["effective_period_num"] <= per["effective_period_num"]:
        raise ToolError("reversal_period must be after period_name.")
    ledger = db.query(SQL["ledger"], ledger_id=led)[0][0]
    if ledger["enable_average_balances_flag"] == "Y":
        raise ToolError("Ledgers with average balances need a reversal date instead of a period and are not supported.")
    if not db.query(SQL["source"], name=source)[0]:
        raise ToolError(f"Journal source {source!r} does not exist.")
    if not db.query(SQL["category"], name=category)[0]:
        raise ToolError(f"Journal category {category!r} does not exist.")
    checked, total = check_lines(lines)
    for x in checked:
        acc = db.query(SQL["account"], ledger_id=led, account=x["account"])[0]
        if not acc:
            raise ToolError(f"Account {x['account']} does not exist in this ledger.")
        a = acc[0]
        if a["enabled_flag"] != "Y" or a["detail_posting_allowed"] != "Y" or (a["end_date_active"] and a["end_date_active"] < per["end_date"]):
            raise ToolError(f"Account {x['account']} is disabled, expired or does not allow posting.")
        x["code_combination_id"] = a["code_combination_id"]
    pid = uuid.uuid4().hex[:8]
    item = {"id": pid, "created": str(db.identity["as_of"]), "prepared_as": db.identity["ebs_user"],
            "database": db.identity["database_name"], "container": db.identity["container"], "ledger_id": led, "ledger": ledger["name"],
            "currency": ledger["currency_code"], "period": period_name, "accounting_date": f"{per['end_date']:%Y-%m-%d}",
            "reversal_period": reversal_period, "source": source, "category": category, "journal_name": journal_name.strip()[:80],
            "reason": reason.strip()[:200], "total": total, "lines": checked}
    path = approval_dir() / f"{pid}.pending.json"
    path.write_text(json.dumps(item, indent=2), encoding="utf-8")
    os.chmod(path, 0o600)
    return {"result": "PREPARED, NOT CREATED", "approval_id": pid, "journal": item,
            "next_step": f"A person must run: python 38_approve_and_create_journal.py {pid}"}


if __name__ == "__main__":
    mcp.run()
