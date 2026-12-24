"""The close checks shared by scripts 35 and 36.

Each check returns: reference, detail, item_date, created_by.
required = must be cleared before the module is closed; otherwise it is for review.
"""
import oracledb
from mcp.server.mcpserver.exceptions import ToolError

from close_common import pick_binds

# Close order published by Oracle for R12.2 (Period Close in Project Manufacturing)
MODULES = ["AP", "PO", "OM", "INV", "PA", "AR", "FA", "GL"]
NAMES = {"AP": "Payables", "PO": "Purchasing", "OM": "Order Management and Shipping", "INV": "Inventory, Costing and WIP",
         "PA": "Projects", "AR": "Receivables", "FA": "Assets", "GL": "General Ledger"}


def _events(app):
    return f"""
SELECT t.entity_code||' '||t.transaction_number AS reference, 'Not accounted: '||e.event_type_code AS detail,
       e.event_date AS item_date, e.created_by
FROM xla_events e JOIN xla_transaction_entities_upg t ON t.application_id = e.application_id AND t.entity_id = e.entity_id
WHERE e.application_id = {app} AND t.ledger_id = :ledger_id AND e.event_status_code IN ('U','I')
AND e.event_date >= :date_from AND e.event_date < CAST(:date_to AS DATE) + 1"""


def _transfer(app):
    return f"""
SELECT 'entry '||h.ae_header_id AS reference, 'Accounted but not transferred to GL: '||h.event_type_code AS detail,
       h.accounting_date AS item_date, h.created_by
FROM xla_ae_headers h
WHERE h.application_id = {app} AND h.ledger_id = :ledger_id AND h.period_name = :period_name
AND h.accounting_entry_status_code = 'F' AND h.gl_transfer_status_code IN ('N','E') AND h.balance_type_code = 'A'"""


# name: (module, required, what it means, sql)
CHECKS = {
"ap_not_accounted": ("AP", True, "Payables transactions not accounted", _events(200)),
"ap_not_transferred": ("AP", True, "Payables accounting not transferred to GL", _transfer(200)),
"ap_payment_runs": ("AP", True, "Payment process requests not finished", """
SELECT c.checkrun_name AS reference, 'Payment request status '||c.status AS detail, c.check_date AS item_date, c.created_by
FROM ap_inv_selection_criteria_all c
WHERE c.check_date >= :date_from AND c.check_date < CAST(:date_to AS DATE) + 1
AND c.status NOT IN ('CONFIRMED','CANCELED','CANCELLED','CANCELLED NO PAYMENTS','CANCELED NO PAYMENTS','QUICKCHECK','TERMINATED')
AND (c.org_id IN (:orgs) OR c.org_id IS NULL)"""),
"ap_not_validated": ("AP", False, "Invoices not validated", """
SELECT i.invoice_num AS reference, 'Not validated, '||i.invoice_amount||' '||i.invoice_currency_code AS detail, i.gl_date AS item_date, i.created_by
FROM ap_invoices_all i
WHERE i.org_id IN (:orgs) AND i.cancelled_date IS NULL AND i.gl_date >= :date_from AND i.gl_date < CAST(:date_to AS DATE) + 1
AND (EXISTS (SELECT 1 FROM ap_invoice_distributions_all d WHERE d.invoice_id = i.invoice_id AND NVL(d.match_status_flag,'N') IN ('N','S'))
  OR NOT EXISTS (SELECT 1 FROM ap_invoice_distributions_all d WHERE d.invoice_id = i.invoice_id))"""),
"ap_holds": ("AP", False, "Invoice holds not released", """
SELECT i.invoice_num AS reference, 'Hold '||h.hold_lookup_code||', '||i.invoice_amount||' '||i.invoice_currency_code AS detail,
       h.hold_date AS item_date, i.created_by
FROM ap_holds_all h JOIN ap_invoices_all i ON i.invoice_id = h.invoice_id
WHERE i.org_id IN (:orgs) AND h.release_lookup_code IS NULL AND i.cancelled_date IS NULL
AND i.gl_date >= :date_from AND i.gl_date < CAST(:date_to AS DATE) + 1"""),
"ap_interface": ("AP", False, "Invoices waiting or rejected in the open interface", """
SELECT i.invoice_num AS reference, 'Interface status '||NVL(i.status,'not imported')||', source '||i.source AS detail,
       NVL(i.gl_date, i.invoice_date) AS item_date, i.created_by
FROM ap_invoices_interface i
WHERE i.org_id IN (:orgs) AND NVL(i.status,'NEW') <> 'PROCESSED' AND NVL(i.gl_date, i.invoice_date) < CAST(:date_to AS DATE) + 1"""),

"po_receiving_interface": ("PO", False, "Receiving transactions pending or in error", """
SELECT 'interface '||t.interface_transaction_id AS reference, t.transaction_type||' '||t.processing_status_code AS detail,
       t.transaction_date AS item_date, t.created_by
FROM rcv_transactions_interface t WHERE t.to_organization_id IN (:inv) AND t.transaction_date < CAST(:date_to AS DATE) + 1"""),
"po_not_accrued": ("PO", False, "Period-end receipts not billed and not accrued", """
SELECT DISTINCT h.segment1||' line '||l.line_num||' shipment '||s.shipment_num AS reference,
       'Received '||s.quantity_received||', billed '||s.quantity_billed||': run Receipt Accruals - Period-End' AS detail,
       s.last_update_date AS item_date, h.created_by
FROM po_line_locations_all s
JOIN po_headers_all h ON h.po_header_id = s.po_header_id
JOIN po_lines_all l ON l.po_line_id = s.po_line_id
JOIN po_distributions_all d ON d.line_location_id = s.line_location_id
WHERE s.org_id IN (:orgs) AND NVL(s.accrue_on_receipt_flag,'N') = 'N' AND NVL(d.accrued_flag,'N') <> 'Y'
AND NVL(s.quantity_received,0) > NVL(s.quantity_billed,0) AND NVL(s.closed_code,'OPEN') NOT IN ('CLOSED','FINALLY CLOSED')
AND EXISTS (SELECT 1 FROM rcv_transactions r WHERE r.po_line_location_id = s.line_location_id AND r.transaction_type = 'RECEIVE'
            AND r.transaction_date < CAST(:date_to AS DATE) + 1)"""),

"om_not_interfaced": ("OM", True, "Shipments not interfaced to Inventory", """
SELECT 'order '||d.source_header_number||', detail '||d.delivery_detail_id AS reference, 'Shipped, not in Inventory' AS detail,
       d.last_update_date AS item_date, d.created_by
FROM wsh_delivery_details d
LEFT JOIN wsh_delivery_assignments a ON a.delivery_detail_id = d.delivery_detail_id
LEFT JOIN wsh_new_deliveries n ON n.delivery_id = a.delivery_id
WHERE d.organization_id IN (:inv) AND d.source_code = 'OE' AND d.released_status = 'C' AND NVL(d.inv_interfaced_flag,'N') IN ('N','P')
AND NVL(n.initial_pickup_date, NVL(n.confirm_date, d.last_update_date)) < CAST(:date_to AS DATE) + 1"""),
"om_not_invoiced": ("OM", False, "Shipped order lines not sent to Receivables", """
SELECT 'order '||o.order_number||' line '||l.line_number||'.'||l.shipment_number AS reference, 'Shipped, not invoiced: '||l.flow_status_code AS detail,
       l.actual_shipment_date AS item_date, l.created_by
FROM oe_order_lines_all l JOIN oe_order_headers_all o ON o.header_id = l.header_id
WHERE l.org_id IN (:orgs) AND l.open_flag = 'Y' AND NVL(l.cancelled_flag,'N') <> 'Y'
AND NVL(l.invoice_interface_status_code,'(none)') NOT IN ('YES','NOT_ELIGIBLE')
AND l.actual_shipment_date < CAST(:date_to AS DATE) + 1"""),

"inv_unprocessed_material": ("INV", True, "Unprocessed material transactions", """
SELECT 'transaction '||t.transaction_temp_id AS reference, NVL(t.error_explanation, NVL(t.error_code,'Waiting')) AS detail,
       t.transaction_date AS item_date, t.created_by
FROM mtl_material_transactions_temp t
WHERE t.organization_id IN (:inv) AND NVL(t.transaction_status,1) <> 2 AND t.transaction_date < CAST(:date_to AS DATE) + 1"""),
"inv_uncosted_material": ("INV", True, "Uncosted material transactions", """
SELECT 'transaction '||t.transaction_id AS reference, NVL(t.error_explanation, NVL(t.error_code,'Not costed')) AS detail,
       t.transaction_date AS item_date, t.created_by
FROM mtl_material_transactions t
WHERE t.costed_flag IN ('N','E') AND t.organization_id IN (:inv) AND t.transaction_date < CAST(:date_to AS DATE) + 1"""),
"inv_pending_wip_cost": ("INV", True, "Pending WIP costing transactions", """
SELECT 'transaction '||t.transaction_id AS reference, 'WIP cost status '||t.process_status AS detail, t.transaction_date AS item_date, t.created_by
FROM wip_cost_txn_interface t WHERE t.organization_id IN (:inv) AND t.transaction_date < CAST(:date_to AS DATE) + 1"""),
"inv_pending_interface": ("INV", False, "Pending material transactions in the open interface", """
SELECT 'interface '||t.transaction_interface_id AS reference, NVL(t.error_explanation, NVL(t.error_code,'Waiting')) AS detail,
       t.transaction_date AS item_date, t.created_by
FROM mtl_transactions_interface t WHERE t.organization_id IN (:inv) AND t.transaction_date < CAST(:date_to AS DATE) + 1"""),
"inv_pending_moves": ("INV", False, "Pending shop floor move transactions", """
SELECT 'transaction '||t.transaction_id AS reference, 'Move status '||t.process_status AS detail, t.transaction_date AS item_date, t.created_by
FROM wip_move_txn_interface t WHERE t.organization_id IN (:inv) AND t.transaction_date < CAST(:date_to AS DATE) + 1"""),
"inv_not_accounted": ("INV", False, "Cost and receiving transactions not accounted", _events(707)),
"inv_not_transferred": ("INV", False, "Cost and receiving accounting not transferred to GL", _transfer(707)),

"pa_not_costed": ("PA", False, "Project expenditure items not costed", """
SELECT 'item '||e.expenditure_item_id AS reference, 'Not cost distributed'||CASE WHEN e.cost_dist_rejection_code IS NOT NULL THEN ': '||e.cost_dist_rejection_code END AS detail,
       e.expenditure_item_date AS item_date, e.created_by
FROM pa_expenditure_items_all e
WHERE e.org_id IN (:orgs) AND e.cost_distributed_flag <> 'Y'
AND e.expenditure_item_date >= :date_from AND e.expenditure_item_date < CAST(:date_to AS DATE) + 1"""),
"pa_not_accounted": ("PA", False, "Project transactions not accounted", _events(275)),

"ar_not_accounted": ("AR", True, "Receivables transactions not accounted", _events(222)),
"ar_not_transferred": ("AR", True, "Receivables accounting not transferred to GL", _transfer(222)),
"ar_incomplete": ("AR", False, "Incomplete AR transactions", """
SELECT t.trx_number AS reference, 'Incomplete transaction' AS detail, t.trx_date AS item_date, t.created_by
FROM ra_customer_trx_all t
WHERE t.org_id IN (:orgs) AND t.complete_flag <> 'Y' AND t.trx_date >= :date_from AND t.trx_date < CAST(:date_to AS DATE) + 1"""),
"ar_autoinvoice": ("AR", False, "Lines waiting or rejected in AutoInvoice", """
SELECT 'interface line '||l.interface_line_id AS reference,
       NVL((SELECT MIN(e.message_text) FROM ra_interface_errors_all e WHERE e.interface_line_id = l.interface_line_id),'Waiting') AS detail,
       NVL(l.gl_date, l.creation_date) AS item_date, l.created_by
FROM ra_interface_lines_all l
WHERE l.org_id IN (:orgs) AND NVL(l.interface_status,'~') <> 'P' AND NVL(l.gl_date, l.creation_date) < CAST(:date_to AS DATE) + 1"""),

"fa_depreciation_error": ("FA", True, "Depreciation run in error", """
SELECT c.book_type_code AS reference, 'Last depreciation run failed, request '||c.deprn_request_id AS detail,
       c.last_deprn_run_date AS item_date, c.last_updated_by AS created_by
FROM fa_book_controls c
WHERE c.set_of_books_id = :ledger_id AND c.deprn_status = 'E' AND NVL(c.date_ineffective, SYSDATE + 1) > SYSDATE"""),
"fa_mass_additions": ("FA", False, "Mass additions not posted", """
SELECT 'mass addition '||m.mass_addition_id AS reference, m.book_type_code||', status '||m.posting_status||', cost '||m.fixed_assets_cost AS detail,
       m.create_batch_date AS item_date, m.created_by
FROM fa_mass_additions m JOIN fa_book_controls c ON c.book_type_code = m.book_type_code
WHERE c.set_of_books_id = :ledger_id AND m.posting_status NOT IN ('POSTED','DELETE','DELETED','SPLIT','MERGED')
AND m.create_batch_date < CAST(:date_to AS DATE) + 1"""),
"fa_not_accounted": ("FA", False, "Asset transactions not accounted", _events(140)),
"fa_not_transferred": ("FA", False, "Asset accounting not transferred to GL", _transfer(140)),

"gl_interface": ("GL", True, "Journals not imported from the GL interface", """
SELECT g.user_je_source_name||', group '||NVL(TO_CHAR(g.group_id),'none') AS reference, COUNT(*)||' lines, status '||g.status AS detail,
       MIN(g.accounting_date) AS item_date, MIN(g.created_by) AS created_by
FROM gl_interface g
WHERE g.ledger_id = :ledger_id AND NVL(g.status,'NEW') <> 'PROCESSED' AND g.accounting_date >= :date_from AND g.accounting_date < CAST(:date_to AS DATE) + 1
GROUP BY g.user_je_source_name, g.group_id, g.status"""),
"gl_unposted": ("GL", True, "Journals not posted", """
SELECT b.name||' / '||h.name AS reference, 'Status '||h.status||', source '||h.je_source||CASE WHEN b.approval_status_code IN ('R','I') THEN ', approval pending' END AS detail,
       h.default_effective_date AS item_date, h.created_by
FROM gl_je_headers h JOIN gl_je_batches b ON b.je_batch_id = h.je_batch_id
WHERE h.ledger_id = :ledger_id AND h.period_name = :period_name AND h.status <> 'P' AND h.actual_flag = 'A'"""),
"gl_intercompany": ("GL", False, "Intercompany (AGIS) transactions not complete", """
SELECT 'batch '||b.batch_number||' / '||t.trx_number AS reference, 'Status '||t.status AS detail, b.gl_date AS item_date, t.created_by
FROM fun_trx_headers t JOIN fun_trx_batches b ON b.batch_id = t.batch_id
WHERE (b.from_ledger_id = :ledger_id OR t.to_ledger_id = :ledger_id) AND t.status <> 'COMPLETE'
AND b.gl_date >= :date_from AND b.gl_date < CAST(:date_to AS DATE) + 1"""),
"gl_suspense": ("GL", False, "Suspense accounts with a balance", """
SELECT k.concatenated_segments AS reference,
       'Balance '||(NVL(b.begin_balance_dr,0) - NVL(b.begin_balance_cr,0) + NVL(b.period_net_dr,0) - NVL(b.period_net_cr,0)) AS detail,
       CAST(:date_to AS DATE) AS item_date, TO_NUMBER(NULL) AS created_by
FROM (SELECT DISTINCT s.code_combination_id FROM gl_suspense_accounts s WHERE s.ledger_id = :ledger_id) a
JOIN gl_balances b ON b.code_combination_id = a.code_combination_id AND b.ledger_id = :ledger_id AND b.period_name = :period_name
     AND b.actual_flag = 'A' AND b.translated_flag IS NULL
JOIN gl_ledgers g ON g.ledger_id = b.ledger_id AND g.currency_code = b.currency_code
JOIN gl_code_combinations_kfv k ON k.code_combination_id = a.code_combination_id
WHERE NVL(b.begin_balance_dr,0) - NVL(b.begin_balance_cr,0) + NVL(b.period_net_dr,0) - NVL(b.period_net_cr,0) <> 0"""),
}


def wrap(sql):
    return ("SELECT q.reference, q.detail, q.item_date, u.user_name AS entered_by, COUNT(*) OVER () AS total_rows FROM ("
            + sql + ") q LEFT JOIN fnd_user u ON u.user_id = q.created_by ORDER BY q.item_date, q.reference")


SQL = {name: wrap(c[3]) for name, c in CHECKS.items()}


def run_check(db, scope, name, examples=None):
    """One check: the count and the oldest items. A check that cannot run is reported, never treated as clear."""
    module, required, meaning, _ = CHECKS[name]
    out = {"check": name, "module": module, "meaning": meaning, "required": required}
    try:
        rows, _ = db.query(SQL[name], limit=examples, **pick_binds(SQL[name], scope["binds"]))
    except (oracledb.Error, ToolError) as e:
        return {**out, "not_checked": str(e).splitlines()[0]}
    out["count"] = rows[0]["total_rows"] if rows else 0
    for r in rows:
        r.pop("total_rows")
    return {**out, "items": rows}


def run_all(db, scope, examples=5, modules=MODULES):
    return [run_check(db, scope, n, examples) for n, c in CHECKS.items() if c[0] in modules]
