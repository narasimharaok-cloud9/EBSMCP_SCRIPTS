"""Scenario 34: Show stuck transactions and interface errors across all modules."""
import oracledb
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import tool
from trace_common import access, add_access_tool

mcp = MCPServer("ebs-trace-34-stuck-transactions")
ACCESS = access("PO")
add_access_tool(mcp, ACCESS)

# Each check returns: reference, state, error, created. Its name shows the module.
# Scope: orgs = operating units, inv = inventory organizations, ledgers = ledgers
SQL = {
"inv_open_interface": """
SELECT TO_CHAR(t.transaction_interface_id) AS reference, CASE t.process_flag WHEN 3 THEN 'error' ELSE 'waiting' END AS state,
       NVL(t.error_explanation, t.error_code) AS error, t.creation_date AS created
FROM mtl_transactions_interface t WHERE t.organization_id IN (:inv) AND (t.process_flag = 3 OR t.creation_date < SYSDATE - :hours/24)""",
"inv_pending_transactions": """
SELECT TO_CHAR(t.transaction_temp_id) AS reference, CASE t.process_flag WHEN 'E' THEN 'error' ELSE 'waiting' END AS state,
       NVL(t.error_explanation, t.error_code) AS error, t.creation_date AS created
FROM mtl_material_transactions_temp t WHERE t.organization_id IN (:inv) AND NVL(t.transaction_status,1) <> 2
AND (t.process_flag = 'E' OR t.creation_date < SYSDATE - :hours/24)""",
"cost_uncosted_material": """
SELECT TO_CHAR(t.transaction_id) AS reference, CASE t.costed_flag WHEN 'E' THEN 'error' ELSE 'waiting' END AS state,
       NVL(t.error_explanation, t.error_code) AS error, t.creation_date AS created
FROM mtl_material_transactions t WHERE t.costed_flag IN ('N','E') AND t.organization_id IN (:inv)
AND (t.costed_flag = 'E' OR t.creation_date < SYSDATE - :hours/24)""",
"wip_cost_interface": """
SELECT TO_CHAR(i.transaction_id) AS reference, CASE i.process_status WHEN 3 THEN 'error' ELSE 'waiting' END AS state,
       (SELECT MIN(e.error_message) FROM wip_txn_interface_errors e WHERE e.transaction_id = i.transaction_id) AS error, i.creation_date AS created
FROM wip_cost_txn_interface i WHERE i.organization_id IN (:inv) AND (i.process_status = 3 OR i.creation_date < SYSDATE - :hours/24)""",
"wip_move_interface": """
SELECT TO_CHAR(i.transaction_id) AS reference, CASE i.process_status WHEN 3 THEN 'error' ELSE 'waiting' END AS state,
       (SELECT MIN(e.error_message) FROM wip_txn_interface_errors e WHERE e.transaction_id = i.transaction_id) AS error, i.creation_date AS created
FROM wip_move_txn_interface i WHERE i.organization_id IN (:inv) AND (i.process_status = 3 OR i.creation_date < SYSDATE - :hours/24)""",
"rcv_receiving_interface": """
SELECT TO_CHAR(t.interface_transaction_id) AS reference,
       CASE WHEN t.processing_status_code = 'ERROR' OR t.transaction_status_code = 'ERROR' THEN 'error' ELSE 'waiting' END AS state,
       (SELECT MIN(e.error_message) FROM po_interface_errors e WHERE e.interface_line_id = t.interface_transaction_id) AS error,
       t.creation_date AS created
FROM rcv_transactions_interface t WHERE t.to_organization_id IN (:inv)
AND (t.processing_status_code = 'ERROR' OR t.transaction_status_code = 'ERROR' OR t.creation_date < SYSDATE - :hours/24)""",
"po_requisition_interface": """
SELECT TO_CHAR(r.transaction_id) AS reference, CASE r.process_flag WHEN 'ERROR' THEN 'error' ELSE 'waiting' END AS state,
       (SELECT MIN(e.error_message) FROM po_interface_errors e WHERE e.interface_transaction_id = r.transaction_id) AS error,
       r.creation_date AS created
FROM po_requisitions_interface_all r WHERE r.org_id IN (:orgs) AND (r.process_flag = 'ERROR' OR r.creation_date < SYSDATE - :hours/24)""",
"po_document_interface": """
SELECT NVL(h.document_num, TO_CHAR(h.interface_header_id)) AS reference, CASE h.process_code WHEN 'REJECTED' THEN 'error' ELSE 'waiting' END AS state,
       (SELECT MIN(e.error_message) FROM po_interface_errors e WHERE e.interface_header_id = h.interface_header_id) AS error,
       h.creation_date AS created
FROM po_headers_interface h WHERE h.org_id IN (:orgs) AND NVL(h.process_code,'PENDING') <> 'ACCEPTED'
AND (h.process_code = 'REJECTED' OR h.creation_date < SYSDATE - :hours/24)""",
"ap_invoice_interface": """
SELECT i.invoice_num AS reference, CASE i.status WHEN 'REJECTED' THEN 'error' ELSE 'waiting' END AS state,
       NVL((SELECT MIN(r.reject_lookup_code) FROM ap_interface_rejections r
            WHERE r.parent_table = 'AP_INVOICES_INTERFACE' AND r.parent_id = i.invoice_id),
           (SELECT MIN(r.reject_lookup_code) FROM ap_interface_rejections r
            JOIN ap_invoice_lines_interface l ON l.invoice_line_id = r.parent_id
            WHERE r.parent_table = 'AP_INVOICE_LINES_INTERFACE' AND l.invoice_id = i.invoice_id)) AS error, i.creation_date AS created
FROM ap_invoices_interface i WHERE i.org_id IN (:orgs) AND NVL(i.status,'NEW') <> 'PROCESSED'
AND (i.status = 'REJECTED' OR i.creation_date < SYSDATE - :hours/24)""",
"ar_autoinvoice": """
SELECT TO_CHAR(l.interface_line_id) AS reference, CASE WHEN e.message_text IS NOT NULL THEN 'error' ELSE 'waiting' END AS state,
       e.message_text AS error, l.creation_date AS created
FROM ra_interface_lines_all l
LEFT JOIN (SELECT x.interface_line_id, MIN(x.message_text) AS message_text FROM ra_interface_errors_all x GROUP BY x.interface_line_id) e
     ON e.interface_line_id = l.interface_line_id
WHERE l.org_id IN (:orgs) AND NVL(l.interface_status,'~') <> 'P'
AND (e.message_text IS NOT NULL OR l.creation_date < SYSDATE - :hours/24)""",
"om_order_import": """
SELECT h.orig_sys_document_ref AS reference, CASE h.error_flag WHEN 'Y' THEN 'error' ELSE 'waiting' END AS state,
       CASE h.error_flag WHEN 'Y' THEN 'See the Order Import corrections window' END AS error, h.creation_date AS created
FROM oe_headers_iface_all h WHERE h.org_id IN (:orgs) AND (h.error_flag = 'Y' OR h.creation_date < SYSDATE - :hours/24)""",
"om_line_workflow": """
SELECT o.order_number||' line '||l.line_number||'.'||l.shipment_number AS reference, 'error' AS state,
       MIN(a.error_message) AS error, MIN(a.begin_date) AS created
FROM wf_item_activity_statuses a
JOIN oe_order_lines_all l ON TO_CHAR(l.line_id) = a.item_key
JOIN oe_order_headers_all o ON o.header_id = l.header_id
WHERE a.item_type = 'OEOL' AND a.activity_status = 'ERROR' AND l.open_flag = 'Y' AND l.org_id IN (:orgs)
GROUP BY o.order_number||' line '||l.line_number||'.'||l.shipment_number""",
"wsh_not_interfaced": """
SELECT 'delivery detail '||d.delivery_detail_id AS reference, 'waiting' AS state,
       CASE WHEN NVL(d.inv_interfaced_flag,'N') IN ('N','P') THEN 'Not interfaced to Inventory' ELSE 'Not interfaced to Order Management' END AS error,
       d.last_update_date AS created
FROM wsh_delivery_details d WHERE d.org_id IN (:orgs) AND d.source_code = 'OE' AND d.released_status = 'C'
AND (NVL(d.inv_interfaced_flag,'N') IN ('N','P') OR NVL(d.oe_interfaced_flag,'N') IN ('N','P'))
AND d.last_update_date < SYSDATE - :hours/24""",
"pa_transaction_interface": """
SELECT i.transaction_source||' '||i.orig_transaction_reference AS reference,
       CASE WHEN i.transaction_status_code LIKE '%R' THEN 'error' ELSE 'waiting' END AS state,
       i.transaction_rejection_code AS error, i.creation_date AS created
FROM pa_transaction_interface_all i WHERE i.org_id IN (:orgs) AND i.transaction_status_code <> 'A'
AND (i.transaction_status_code LIKE '%R' OR i.creation_date < SYSDATE - :hours/24)""",
"gl_journal_interface": """
SELECT g.user_je_source_name||' group '||NVL(TO_CHAR(g.group_id),'(none)') AS reference,
       CASE WHEN g.status = 'NEW' THEN 'waiting' ELSE 'error' END AS state,
       CASE WHEN g.status <> 'NEW' THEN 'Journal Import status '||g.status END AS error, g.date_created AS created
FROM gl_interface g WHERE g.ledger_id IN (:ledgers) AND NVL(g.status,'NEW') <> 'PROCESSED'
AND (g.status <> 'NEW' OR g.date_created < SYSDATE - :hours/24)""",
"sla_not_accounted": """
SELECT t.entity_code||' '||t.transaction_number AS reference, CASE e.process_status_code WHEN 'E' THEN 'error' WHEN 'I' THEN 'error' ELSE 'waiting' END AS state,
       (SELECT MIN(x.encoded_msg) FROM xla_accounting_errors x WHERE x.event_id = e.event_id AND x.application_id = e.application_id) AS error,
       e.creation_date AS created
FROM xla_events e JOIN xla_transaction_entities_upg t ON t.application_id = e.application_id AND t.entity_id = e.entity_id
WHERE t.ledger_id IN (:ledgers) AND e.event_status_code = 'U' AND e.process_status_code IN ('U','E','I','R')
AND (e.process_status_code IN ('E','I') OR e.creation_date < SYSDATE - :hours/24)""",
"sla_not_transferred": """
SELECT 'entry '||h.ae_header_id AS reference, 'waiting' AS state, 'Final accounting not transferred to GL' AS error, h.creation_date AS created
FROM xla_ae_headers h WHERE h.ledger_id IN (:ledgers) AND h.accounting_entry_status_code = 'F' AND h.gl_transfer_status_code IN ('N','E')
AND h.balance_type_code = 'A' AND h.creation_date < SYSDATE - :hours/24""",
}


def scope(db, sql, hours):
    """The filters that a check needs: age, and the accessible organizations, operating units or ledgers."""
    out = {"hours": hours} if ":hours" in sql else {}
    if ":inv)" in sql:
        out["inv"] = db.inv_ids()
    if ":orgs)" in sql:
        out["orgs"] = db.org_ids()
    if ":ledgers)" in sql:
        out["ledgers"] = db.ledger_ids()
    return out


@tool(mcp, ACCESS)
def stuck_summary(db, older_than_hours: float = 24) -> dict:
    """Count stuck and errored transactions in every module's interfaces: errors, items waiting longer than older_than_hours, and the oldest."""
    found, clear, failed = [], [], {}
    for name, sql in SQL.items():
        try:
            r = db.query("SELECT COUNT(*) AS items, SUM(CASE WHEN q.state = 'error' THEN 1 ELSE 0 END) AS errors, MIN(q.created) AS oldest FROM ("
                         + sql + ") q", **scope(db, sql, older_than_hours))[0][0]
        except (oracledb.Error, ToolError) as e:
            failed[name] = str(e).splitlines()[0]
            continue
        if r["items"]:
            found.append({"check": name, "errors": r["errors"], "waiting": r["items"] - r["errors"], "oldest": r["oldest"]})
        else:
            clear.append(name)
    return {"overall": "STUCK_ITEMS_FOUND" if found else "INCOMPLETE" if failed else "CLEAR",
            "found": sorted(found, key=lambda r: (-r["errors"], -r["waiting"])), "clear": clear, "not_checked": failed,
            "next_step": "Use stuck_details with a check name to see the items.",
            "note": "Interface rows with no organization, operating unit or ledger are not counted, because access cannot be checked."}


@tool(mcp, ACCESS)
def stuck_details(db, check: str, older_than_hours: float = 24) -> dict:
    """The stuck items behind one check from stuck_summary: error groups, then the items with errors first and oldest first."""
    if check not in SQL:
        raise ToolError(f"check must be one of: {', '.join(SQL)}")
    s = scope(db, SQL[check], older_than_hours)
    groups = db.query("SELECT q.state, q.error, COUNT(*) AS items, MIN(q.created) AS oldest FROM (" + SQL[check]
                      + ") q GROUP BY q.state, q.error ORDER BY items DESC", limit=50, **s)[0]
    return {"check": check, "by_error": groups,
            "items": db.list("SELECT q.*, COUNT(*) OVER () AS total_rows FROM (" + SQL[check]
                             + ") q ORDER BY CASE q.state WHEN 'error' THEN 0 ELSE 1 END, q.created", **s)}


if __name__ == "__main__":
    mcp.run()
