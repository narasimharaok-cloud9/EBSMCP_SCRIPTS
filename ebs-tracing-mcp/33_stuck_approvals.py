"""Scenario 33: Find who is holding an approval, for how long, and whether workflow has failed."""
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import tool
from trace_common import access, add_access_tool, by_ids

mcp = MCPServer("ebs-trace-33-stuck-approvals")
ACCESS = access("PO")
add_access_tool(mcp, ACCESS)

# Each query returns the document, its workflow item type, and the key that links it to workflow
SQL = {
"purchase_order": """
SELECT h.segment1 AS document_number, h.org_id, h.authorization_status AS status, h.currency_code AS currency, h.last_update_date AS updated,
       h.wf_item_type AS item_type, h.wf_item_key AS doc_key, COUNT(*) OVER () AS total_rows
FROM po_headers_all h
WHERE h.org_id IN (:orgs) AND h.authorization_status IN ('IN PROCESS','PRE-APPROVED') AND NVL(h.cancel_flag,'N') <> 'Y'
AND h.last_update_date < SYSDATE - :days
ORDER BY h.last_update_date""",
"po_release": """
SELECT h.segment1||'-'||r.release_num AS document_number, r.org_id, r.authorization_status AS status, h.currency_code AS currency,
       r.last_update_date AS updated, r.wf_item_type AS item_type, r.wf_item_key AS doc_key, COUNT(*) OVER () AS total_rows
FROM po_releases_all r JOIN po_headers_all h ON h.po_header_id = r.po_header_id
WHERE r.org_id IN (:orgs) AND r.authorization_status IN ('IN PROCESS','PRE-APPROVED') AND NVL(r.cancel_flag,'N') <> 'Y'
AND r.last_update_date < SYSDATE - :days
ORDER BY r.last_update_date""",
"requisition": """
SELECT h.segment1 AS document_number, h.org_id, h.authorization_status AS status, h.last_update_date AS updated,
       h.wf_item_type AS item_type, h.wf_item_key AS doc_key, COUNT(*) OVER () AS total_rows
FROM po_requisition_headers_all h
WHERE h.org_id IN (:orgs) AND h.authorization_status IN ('IN PROCESS','PRE-APPROVED')
AND h.last_update_date < SYSDATE - :days
ORDER BY h.last_update_date""",
"ap_invoice": """
SELECT i.invoice_num AS document_number, i.org_id, i.wfapproval_status AS status, i.invoice_currency_code AS currency,
       i.invoice_amount AS amount, i.last_update_date AS updated, 'APINVAPR' AS item_type, TO_CHAR(i.invoice_id) AS doc_key,
       COUNT(*) OVER () AS total_rows
FROM ap_invoices_all i
WHERE i.org_id IN (:orgs) AND i.wfapproval_status = 'INITIATED' AND i.cancelled_date IS NULL
AND i.last_update_date < SYSDATE - :days
ORDER BY i.last_update_date""",
"gl_batch": """
SELECT b.name AS document_number, b.default_period_name AS period_name, 'In process' AS status, b.last_update_date AS updated,
       'GLBATCH' AS item_type, TO_CHAR(b.je_batch_id) AS doc_key, COUNT(*) OVER () AS total_rows
FROM gl_je_batches b
WHERE b.approval_status_code = 'I' AND b.status <> 'P' AND b.last_update_date < SYSDATE - :days
AND EXISTS (SELECT 1 FROM gl_je_headers h WHERE h.je_batch_id = b.je_batch_id)
AND NOT EXISTS (SELECT 1 FROM gl_je_headers h WHERE h.je_batch_id = b.je_batch_id AND h.ledger_id NOT IN (:ledgers))
ORDER BY b.last_update_date""",

# Open workflow steps, on the document's own workflow item or one directly below it
"steps_exact": """
SELECT CASE WHEN i.item_key IN (:ids) THEN i.item_key ELSE i.parent_item_key END AS doc_key, s.activity_status, s.begin_date,
       s.error_message AS error, n.recipient_role, n.status AS notification_status, n.mail_status, n.begin_date AS sent
FROM wf_items i
JOIN wf_item_activity_statuses s ON s.item_type = i.item_type AND s.item_key = i.item_key
LEFT JOIN wf_notifications n ON n.group_id = s.notification_id AND n.status = 'OPEN'
WHERE i.end_date IS NULL AND s.activity_status IN ('ERROR','NOTIFIED','DEFERRED','SUSPENDED')
AND ((i.item_type = :item_type AND i.item_key IN (:ids)) OR (i.parent_item_type = :item_type AND i.parent_item_key IN (:ids)))""",
# AP invoices and GL batches: the workflow key starts with the document ID, then a separator
"steps_prefix": """
SELECT SUBSTR(i.item_key, 1, INSTR(i.item_key||:sep, :sep) - 1) AS doc_key, s.activity_status, s.begin_date,
       s.error_message AS error, n.recipient_role, n.status AS notification_status, n.mail_status, n.begin_date AS sent
FROM wf_items i
JOIN wf_item_activity_statuses s ON s.item_type = i.item_type AND s.item_key = i.item_key
LEFT JOIN wf_notifications n ON n.group_id = s.notification_id AND n.status = 'OPEN'
WHERE i.end_date IS NULL AND s.activity_status IN ('ERROR','NOTIFIED','DEFERRED','SUSPENDED')
AND i.item_type = :item_type AND SUBSTR(i.item_key, 1, INSTR(i.item_key||:sep, :sep) - 1) IN (:ids)""",
}
SEPARATOR = {"APINVAPR": "_", "GLBATCH": "*"}
TYPES = ["purchase_order", "po_release", "requisition", "ap_invoice", "gl_batch"]


def diagnose(steps, now):
    """Turn the open workflow steps of one document into a plain answer."""
    errors = [s for s in steps if s["activity_status"] == "ERROR"]
    people = [s for s in steps if s["recipient_role"]]
    if errors:
        return {"diagnosis": "workflow error", "error": errors[0]["error"], "since": errors[0]["begin_date"]}
    if people:
        first = min(s["sent"] for s in people)
        out = {"diagnosis": "waiting for a person", "held_by": sorted({s["recipient_role"] for s in people}),
               "since": first, "days_waiting": (now - first).days}
        bad = sorted({s["mail_status"] for s in people if s["mail_status"] in ("FAILED", "ERROR")})
        if bad:
            out["warning"] = "The notification email failed, so the approver may not know about it."
        return out
    if any(s["activity_status"] == "SUSPENDED" for s in steps):
        return {"diagnosis": "workflow suspended"}
    if any(s["activity_status"] == "DEFERRED" for s in steps):
        return {"diagnosis": "waiting for the Workflow Background Process", "since": min(s["begin_date"] for s in steps)}
    if steps:
        return {"diagnosis": "waiting inside workflow, not on a person", "since": min(s["begin_date"] for s in steps)}
    return {"diagnosis": "no open workflow step found", "warning": "The document is in approval but nothing is moving it. It probably needs to be reset or resubmitted."}


@tool(mcp, ACCESS)
def pending_approvals(db, document_type: str = "all", older_than_days: float = 0, org_id: int | None = None) -> dict:
    """Documents in approval, oldest first: who holds each one, for how long, or whether workflow has failed.
    document_type: all, purchase_order, po_release, requisition, ap_invoice or gl_batch."""
    if document_type != "all" and document_type not in TYPES:
        raise ToolError(f"document_type must be all or one of: {', '.join(TYPES)}")
    now, out = db.identity["as_of"], {}
    for t in TYPES if document_type == "all" else [document_type]:
        try:
            scope = {"ledgers": db.ledger_ids()} if t == "gl_batch" else {"orgs": db.org_ids(org_id)}
        except ToolError as e:
            out[t] = {"not_checked": str(e)}
            continue
        docs = db.list(SQL[t], days=older_than_days, **scope)
        groups = {}
        for d in docs["rows"]:
            if d["doc_key"]:
                groups.setdefault(d["item_type"], []).append(d["doc_key"])
        steps = {}
        for item_type, keys in groups.items():
            sep = SEPARATOR.get(item_type)
            rows = by_ids(db, SQL["steps_prefix"], keys, item_type=item_type, sep=sep) if sep else \
                by_ids(db, SQL["steps_exact"], keys, item_type=item_type)
            for r in rows:
                steps.setdefault((item_type, r["doc_key"]), []).append(r)
        for d in docs["rows"]:
            d.update(diagnose(steps.get((d.pop("item_type"), d.pop("doc_key")), []), now))
        out[t] = docs
    return {"approvals": out, "note": "held_by is the EBS user or role that has the open notification. Time is counted from when it was sent. "
                                      "Expense reports are in script 11."}


if __name__ == "__main__":
    mcp.run()
