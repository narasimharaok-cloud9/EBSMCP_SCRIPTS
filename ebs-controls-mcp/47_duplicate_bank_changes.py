"""Scenario 47: Find duplicate invoices, and supplier bank changes shortly before payment."""
import datetime as dt
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import max_rows, tool
from access_common import access, add_access_tool, date_range

mcp = MCPServer("ebs-audit-47-duplicates-bank")
ACCESS = access("SQLAP")
add_access_tool(mcp, ACCESS)

SQL = {
# key_number ignores case, punctuation, spaces and leading zeros
"invoices": """
WITH inv AS (
  SELECT i.invoice_id, i.invoice_num, i.org_id, i.vendor_id, s.vendor_name AS supplier, i.invoice_date, i.creation_date AS entered,
         i.invoice_currency_code AS currency, i.invoice_amount AS amount, NVL(i.amount_paid,0) AS amount_paid, u.user_name AS entered_by,
         LTRIM(REGEXP_REPLACE(UPPER(i.invoice_num), '[^A-Z0-9]', ''), '0') AS key_number
  FROM ap_invoices_all i
  LEFT JOIN ap_suppliers s ON s.vendor_id = i.vendor_id
  LEFT JOIN fnd_user u ON u.user_id = i.created_by
  WHERE i.org_id IN (:orgs) AND i.cancelled_date IS NULL AND i.invoice_amount > 0 AND i.invoice_type_lookup_code NOT IN ('EXPENSE REPORT','PREPAYMENT')
  AND i.creation_date >= CAST(:date_from AS DATE) - :lookback AND i.creation_date < CAST(:date_to AS DATE) + 1
), counted AS (
  SELECT inv.*, COUNT(*) OVER (PARTITION BY inv.vendor_id, inv.currency, inv.amount, inv.key_number) AS same_number,
         COUNT(*) OVER (PARTITION BY inv.vendor_id, inv.currency, inv.amount, TRUNC(inv.invoice_date)) AS same_date,
         COUNT(*) OVER (PARTITION BY inv.currency, inv.amount, inv.key_number) AS any_supplier
  FROM inv
)
SELECT c.* FROM counted c WHERE c.same_number > 1 OR c.same_date > 1 OR c.any_supplier > 1
ORDER BY c.amount DESC, c.invoice_id""",
"bank_changes": """
SELECT x.payment_number, x.payment_date, x.org_id, x.supplier, x.currency, x.amount, x.status, x.bank_account_id, x.account_created, x.account_changed,
       x.account_changed_by, x.assigned_to_supplier, x.assigned_by, x.payment_created_by, x.earlier_payments_to_account,
       x.earlier_payments_to_supplier, COUNT(*) OVER () AS total_rows
FROM (
  SELECT c.check_number AS payment_number, c.check_date AS payment_date, c.org_id,
         CASE WHEN s.employee_id IS NOT NULL OR s.vendor_id IS NULL THEN '(employee or other payee, hidden)' ELSE s.vendor_name END AS supplier,
         c.currency_code AS currency, c.amount, c.status_lookup_code AS status, c.external_bank_account_id AS bank_account_id,
         b.creation_date AS account_created, b.last_update_date AS account_changed, ub.user_name AS account_changed_by,
         a.assigned AS assigned_to_supplier, ua.user_name AS assigned_by, uc.user_name AS payment_created_by,
         (SELECT COUNT(*) FROM ap_checks_all p WHERE p.external_bank_account_id = c.external_bank_account_id AND p.check_date < c.check_date
          AND p.status_lookup_code <> 'VOIDED') AS earlier_payments_to_account,
         (SELECT COUNT(*) FROM ap_checks_all p WHERE p.vendor_id = c.vendor_id AND p.check_date < c.check_date
          AND p.status_lookup_code <> 'VOIDED') AS earlier_payments_to_supplier
  FROM ap_checks_all c
  JOIN iby_ext_bank_accounts b ON b.ext_bank_account_id = c.external_bank_account_id
  LEFT JOIN ap_suppliers s ON s.vendor_id = c.vendor_id
  LEFT JOIN (SELECT p.payee_party_id, i.instrument_id, MIN(i.creation_date) AS assigned, MIN(i.created_by) AS created_by
             FROM iby_pmt_instr_uses_all i JOIN iby_external_payees_all p ON p.ext_payee_id = i.ext_pmt_party_id
             WHERE i.instrument_type = 'BANKACCOUNT' AND i.payment_flow = 'DISBURSEMENTS'
             GROUP BY p.payee_party_id, i.instrument_id) a
       ON a.instrument_id = c.external_bank_account_id AND a.payee_party_id = c.party_id
  LEFT JOIN fnd_user ub ON ub.user_id = b.last_updated_by
  LEFT JOIN fnd_user ua ON ua.user_id = a.created_by
  LEFT JOIN fnd_user uc ON uc.user_id = c.created_by
  WHERE c.org_id IN (:orgs) AND c.check_date >= :date_from AND c.check_date < CAST(:date_to AS DATE) + 1 AND c.status_lookup_code <> 'VOIDED'
) x
WHERE (x.account_changed >= x.payment_date - :days AND x.account_changed < x.payment_date + 1)
   OR (x.account_created >= x.payment_date - :days AND x.account_created < x.payment_date + 1)
   OR (x.assigned_to_supplier >= x.payment_date - :days AND x.assigned_to_supplier < x.payment_date + 1)
ORDER BY x.amount DESC""",
"shared_accounts": """
SELECT c.external_bank_account_id AS bank_account_id, COUNT(DISTINCT c.vendor_id) AS suppliers, MIN(s.vendor_name) AS example_1,
       MAX(s.vendor_name) AS example_2, COUNT(*) AS payments, COUNT(*) OVER () AS total_rows
FROM ap_checks_all c JOIN ap_suppliers s ON s.vendor_id = c.vendor_id
WHERE c.org_id IN (:orgs) AND c.check_date >= :date_from AND c.check_date < CAST(:date_to AS DATE) + 1 AND c.status_lookup_code <> 'VOIDED'
AND c.external_bank_account_id IS NOT NULL AND s.employee_id IS NULL
GROUP BY c.external_bank_account_id HAVING COUNT(DISTINCT c.vendor_id) > 1
ORDER BY suppliers DESC""",
}
RULES = [("same supplier, amount and invoice number", "high", ("vendor_id", "currency", "amount", "key_number")),
         ("same supplier, amount and invoice date, different number", "medium", ("vendor_id", "currency", "amount", "invoice_day")),
         ("same invoice number and amount, different supplier", "medium", ("currency", "amount", "key_number"))]


def group_duplicates(rows, date_from):
    """Each invoice is reported once, under the strongest rule. Every group has at least one invoice entered in the period."""
    for r in rows:
        r["invoice_day"] = r["invoice_date"].date() if isinstance(r["invoice_date"], dt.datetime) else r["invoice_date"]
    used, out = set(), []
    for reason, strength, key in RULES:
        groups = {}
        for r in rows:
            number = r["key_number"] or ""
            if r["invoice_id"] in used or ("key_number" in key and not number) or (key[0] != "vendor_id" and len(number) < 4):
                continue
            groups.setdefault(tuple(r[k] for k in key), []).append(r)
        for g in groups.values():
            if len(g) < 2 or not any(r["entered"] >= date_from for r in g):
                continue
            if key[0] != "vendor_id" and len({r["vendor_id"] for r in g}) < 2:
                continue
            used |= {r["invoice_id"] for r in g}
            paid = [r for r in g if r["amount_paid"] > 0]
            out.append({"reason": reason, "strength": strength, "currency": g[0]["currency"], "amount": g[0]["amount"], "invoices_paid": len(paid),
                        "possible_overpayment": round(sum(r["amount_paid"] for r in paid) - max((r["amount_paid"] for r in paid), default=0), 2),
                        "invoices": [{k: r[k] for k in ("invoice_id", "invoice_num", "supplier", "org_id", "invoice_date", "entered", "entered_by", "amount_paid")} for r in g]})
    return sorted(out, key=lambda g: (g["strength"] != "high", -g["possible_overpayment"], -g["amount"]))


@tool(mcp, ACCESS)
def duplicate_invoices(db, date_from: str, date_to: str, org_id: int | None = None, lookback_days: int = 365) -> dict:
    """Possible duplicate supplier invoices entered in the date range ('YYYY-MM-DD'), also compared with invoices from lookback_days before it.
    Strongest matches first, with the amount that may have been paid twice."""
    scope = date_range(date_from, date_to)
    rows, cut = db.query(SQL["invoices"], limit=50000, orgs=db.org_ids(org_id), lookback=lookback_days, **scope)
    if cut:
        raise ToolError("Too many matches to group completely. Use a shorter date range or one org_id.")
    groups = group_duplicates(rows, scope["date_from"])
    n = max_rows()
    return {"total": len(groups), "groups": groups[:n], **({"warning": f"Only the first {n} groups are shown."} if len(groups) > n else {}),
            "note": "A match is a reason to check, not proof. Regular bills with equal amounts can match on date, and credits that already corrected "
                    "a duplicate are not taken into account."}


@tool(mcp, ACCESS)
def bank_changes_before_payment(db, date_from: str, date_to: str, org_id: int | None = None, days_before: int = 14) -> dict:
    """Payments in the date range where the supplier's bank account was created, changed or assigned within days_before days before the payment.
    Bank account numbers are not returned."""
    scope = {"orgs": db.org_ids(org_id), **date_range(date_from, date_to)}
    found = db.list(SQL["bank_changes"], days=days_before, **scope)
    for r in found["rows"]:
        flags = []
        if not r["earlier_payments_to_account"] and r["earlier_payments_to_supplier"]:
            flags.append("first payment to this account for a supplier paid before")
        if r["payment_created_by"] and r["payment_created_by"] in (r["account_changed_by"], r["assigned_by"]):
            flags.append("same user changed the bank account and created the payment")
        r["flags"] = flags
    found["rows"].sort(key=lambda r: (-len(r["flags"]), -r["amount"]))
    return {"payments": found, "accounts_shared_by_suppliers": db.list(SQL["shared_accounts"], **scope),
            "note": "Any update to the account record counts as a change, not only a new number. Confirm changes with the supplier through a known contact. "
                    "Related companies can share an account for good reasons."}


if __name__ == "__main__":
    mcp.run()
