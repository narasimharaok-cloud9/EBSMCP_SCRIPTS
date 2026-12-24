"""Scenario 48: Find split POs and reactivated dormant suppliers."""
import datetime as dt
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import max_rows, tool
from access_common import access, add_access_tool, date_range

mcp = MCPServer("ebs-audit-48-split-po-dormant")
ACCESS = access("PO")
add_access_tool(mcp, ACCESS)

SQL = {
"pos": """
SELECT h.po_header_id, h.segment1 AS po_number, h.org_id, h.vendor_id, s.vendor_name AS supplier, h.agent_id AS buyer_id, u.user_name AS created_by,
       h.creation_date AS created, h.authorization_status AS status, l.amount * NVL(h.rate,1) AS amount
FROM po_headers_all h
JOIN (SELECT x.po_header_id, SUM(NVL(x.amount, NVL(x.unit_price,0) * NVL(x.quantity,0))) AS amount FROM po_lines_all x
      WHERE NVL(x.cancel_flag,'N') <> 'Y' GROUP BY x.po_header_id) l ON l.po_header_id = h.po_header_id
LEFT JOIN ap_suppliers s ON s.vendor_id = h.vendor_id
LEFT JOIN fnd_user u ON u.user_id = h.created_by
WHERE h.org_id IN (:orgs) AND h.type_lookup_code = 'STANDARD' AND NVL(h.cancel_flag,'N') <> 'Y'
AND h.creation_date >= :date_from AND h.creation_date < CAST(:date_to AS DATE) + 1 AND l.amount * NVL(h.rate,1) > 0
AND l.amount * NVL(h.rate,1) < :limit_amount
ORDER BY h.org_id, h.vendor_id, h.created_by, h.creation_date""",
"dormant": """
SELECT s.segment1 AS supplier_number, s.vendor_name AS supplier, x.last_before, x.first_new, ROUND(MONTHS_BETWEEN(x.first_new, x.last_before),1) AS months_dormant,
       x.new_invoices, x.new_amount, s.last_update_date AS supplier_changed, u.user_name AS changed_by, COUNT(*) OVER () AS total_rows
FROM (
  SELECT i.vendor_id, MAX(CASE WHEN i.creation_date < :date_from THEN i.creation_date END) AS last_before,
         MIN(CASE WHEN i.creation_date >= :date_from THEN i.creation_date END) AS first_new,
         SUM(CASE WHEN i.creation_date >= :date_from THEN 1 ELSE 0 END) AS new_invoices,
         SUM(CASE WHEN i.creation_date >= :date_from THEN NVL(i.base_amount, i.invoice_amount) ELSE 0 END) AS new_amount
  FROM ap_invoices_all i
  WHERE i.org_id IN (:orgs) AND i.cancelled_date IS NULL AND i.creation_date < CAST(:date_to AS DATE) + 1
  GROUP BY i.vendor_id
) x JOIN ap_suppliers s ON s.vendor_id = x.vendor_id
LEFT JOIN fnd_user u ON u.user_id = s.last_updated_by
WHERE x.last_before IS NOT NULL AND x.first_new IS NOT NULL AND s.employee_id IS NULL
AND MONTHS_BETWEEN(x.first_new, x.last_before) >= :months
ORDER BY x.new_amount DESC""",
}


def find_splits(rows, limit, window_days):
    """POs below the limit, same supplier, unit and creator, created within the window, that together reach the limit."""
    groups, out = {}, []
    for r in rows:
        groups.setdefault((r["org_id"], r["vendor_id"], r["created_by"]), []).append(r)
    window = dt.timedelta(days=window_days)
    for g in groups.values():
        g.sort(key=lambda r: r["created"])
        i = 0
        while i < len(g):
            j = i
            while j + 1 < len(g) and g[j + 1]["created"] - g[i]["created"] <= window:
                j += 1
            part = g[i:j + 1]
            total = sum(r["amount"] for r in part)
            if len(part) > 1 and total >= limit:
                out.append({"supplier": part[0]["supplier"], "org_id": part[0]["org_id"], "created_by": part[0]["created_by"], "pos": len(part),
                            "total": round(total, 2), "largest_po": max(r["amount"] for r in part), "first": part[0]["created"], "last": part[-1]["created"],
                            "purchase_orders": [{k: r[k] for k in ("po_number", "amount", "created", "status")} for r in part]})
                i = j + 1
            else:
                i += 1
    return sorted(out, key=lambda x: -x["total"])


@tool(mcp, ACCESS)
def split_purchase_orders(db, approval_limit: float, date_from: str, date_to: str, org_id: int | None = None, window_days: int = 3) -> dict:
    """Standard POs each below approval_limit (ledger currency), from the same supplier and creator within window_days days, that add up to the
    limit or more. Run it once for each approval limit you use."""
    if approval_limit <= 0 or window_days < 0:
        raise ToolError("approval_limit must be more than zero and window_days zero or more.")
    rows, cut = db.query(SQL["pos"], limit=100000, orgs=db.org_ids(org_id), limit_amount=approval_limit, **date_range(date_from, date_to))
    if cut:
        raise ToolError("Too many POs to check completely. Use a shorter date range or one org_id.")
    found, n = find_splits(rows, approval_limit, window_days), max_rows()
    return {"approval_limit": approval_limit, "pos_checked": len(rows), "total": len(found), "possible_splits": found[:n],
            **({"warning": f"Only the first {n} are shown."} if len(found) > n else {}),
            "note": "Separate needs on nearby days can look the same, so check the items and delivery sites. Uses current PO amounts. "
                    "Blanket releases and requisitions are not covered."}


@tool(mcp, ACCESS)
def reactivated_suppliers(db, date_from: str, date_to: str, org_id: int | None = None, dormant_months: int = 12) -> dict:
    """Suppliers invoiced in the date range after at least dormant_months months with no invoices, and who last changed the supplier record."""
    return {"suppliers": db.list(SQL["dormant"], orgs=db.org_ids(org_id), months=dormant_months, **date_range(date_from, date_to)),
            "note": "Based on when invoices were entered in the accessible operating units; the supplier may have been active in others. "
                    "Use script 47 to check for bank changes before payment."}


if __name__ == "__main__":
    mcp.run()
