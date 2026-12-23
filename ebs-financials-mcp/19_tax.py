"""Scenario 19: Tax - EBTax exceptions and tax-to-GL differences."""
from mcp.server import MCPServer
from ebs_common import tool
from fin_common import access, add_access_tool, date_range, sla_to_gl

mcp = MCPServer("ebs-fin-19-tax")
TAX = access("SQLAP")
add_access_tool(mcp, TAX)

TAX_CLASSES = ["RTAX", "NRTAX", "SELF_ASSESSED_TAX", "TAX", "DEFERRED_TAX"]   # Payables and Receivables accounting classes
SQL = {
"exceptions": """
SELECT x.module, x.trx_id, x.trx_number, x.org_id, x.trx_date, x.tax_rate_code, x.tax_rate, x.currency,
       x.taxable_amt, x.tax_amt, x.expected_tax, x.manually_entered, x.overridden,
       CASE WHEN x.tax_rate_id IS NULL THEN 'no tax rate'
            WHEN ABS(x.expected_tax - x.tax_amt) > :tolerance THEN 'amount differs from taxable x rate'
            ELSE 'manual or overridden' END AS issue,
       COUNT(*) OVER () AS total_rows
FROM (
  SELECT CASE z.application_id WHEN 200 THEN 'AP' ELSE 'AR' END AS module, z.trx_id, z.trx_number,
         z.internal_organization_id AS org_id, z.trx_date, z.tax_rate_code, z.tax_rate, z.tax_rate_id,
         z.trx_currency_code AS currency, z.taxable_amt, z.tax_amt,
         CASE WHEN NVL(z.tax_only_line_flag,'N') = 'Y' THEN z.tax_amt
              ELSE ROUND(z.taxable_amt * z.tax_rate / 100, 2) END AS expected_tax,
         NVL(z.manually_entered_flag,'N') AS manually_entered, NVL(z.overridden_flag,'N') AS overridden
  FROM zx_lines z
  WHERE z.application_id IN (200,222) AND z.internal_organization_id IN (:orgs)
  AND z.trx_date >= :date_from AND z.trx_date < CAST(:date_to AS DATE) + 1 AND NVL(z.cancel_flag,'N') <> 'Y'
) x
WHERE x.tax_rate_id IS NULL OR ABS(x.expected_tax - x.tax_amt) > :tolerance
   OR (:include_manual = 'Y' AND (x.manually_entered = 'Y' OR x.overridden = 'Y'))
ORDER BY ABS(NVL(x.expected_tax,0) - x.tax_amt) DESC""",
}


@tool(mcp, TAX)
def tax_exceptions(db, date_from: str, date_to: str, org_id: int | None = None, tolerance: float = 1.0,
                   include_manual: bool = True) -> dict:
    """AP and AR tax lines dated in the range ('YYYY-MM-DD') with no tax rate, a tax amount that differs from
    taxable amount x rate by more than the tolerance, or a manual entry or override."""
    return {"tax_lines": db.list(SQL["exceptions"], orgs=db.org_ids(org_id), tolerance=tolerance,
                                 include_manual="Y" if include_manual else "N", **date_range(date_from, date_to)),
            "note": "Quantity-based taxes and special rounding or formula rules can differ from taxable x rate and still be correct."}


@tool(mcp, TAX)
def tax_to_gl(db, period_name: str, ledger_id: int | None = None) -> dict:
    """Compare Payables and Receivables tax accounting with GL by tax account for a period and list the differences."""
    out = sla_to_gl(db, [200, 222], ["Payables", "Receivables"], ledger_id, period_name, TAX_CLASSES)
    out["accounting_classes_used"] = TAX_CLASSES
    out["important"] = ("subledger_net holds tax lines only, while gl_from_subledger holds all Payables and Receivables journals on the "
                        "account. A tax account also used for non-tax lines will show a difference.")
    return out


if __name__ == "__main__":
    mcp.run()
