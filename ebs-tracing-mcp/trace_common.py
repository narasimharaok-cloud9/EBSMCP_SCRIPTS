"""EBS security context for the cross-module tracing scripts.

Every call runs as one EBS user and responsibility (EBS_APP_USER, EBS_RESPONSIBILITY_KEY).
Results are limited to the operating units, ledgers and inventory organizations that responsibility can access.
"""
import os
from contextlib import contextmanager

import oracledb
from mcp.server.mcpserver.exceptions import ToolError

from ebs_common import IDENTITY_SQL, Db, max_rows, open_connection, tool

SQL = {
"user_responsibility": """
SELECT u.user_id, r.responsibility_id, r.application_id
FROM fnd_user u
JOIN fnd_user_resp_groups g ON g.user_id = u.user_id
     AND SYSDATE BETWEEN NVL(g.start_date, SYSDATE) AND NVL(g.end_date, SYSDATE)
JOIN fnd_responsibility r ON r.responsibility_id = g.responsibility_id
     AND r.application_id = g.responsibility_application_id
     AND SYSDATE BETWEEN r.start_date AND NVL(r.end_date, SYSDATE)
WHERE u.user_name = :user_name AND r.responsibility_key = :responsibility_key
AND SYSDATE BETWEEN u.start_date AND NVL(u.end_date, SYSDATE)""",
"operating_units": """
SELECT h.organization_id AS org_id, h.name, h.set_of_books_id AS ledger_id
FROM mo_glob_org_access_tmp t JOIN hr_operating_units h ON h.organization_id = t.organization_id
ORDER BY h.name""",
"access_set_ledgers": """
SELECT s.name AS access_set, s.security_segment_code, g.ledger_id, g.name, g.currency_code
FROM gl_access_sets s
JOIN gl_access_set_ledgers l ON l.access_set_id = s.access_set_id
JOIN gl_ledgers g ON g.ledger_id = l.ledger_id
WHERE s.access_set_id = :access_set_id AND g.object_type_code = 'L'
ORDER BY g.name""",
"profile_ledger": """
SELECT g.ledger_id, g.name, g.currency_code FROM gl_ledgers g WHERE g.ledger_id = :ledger_id""",
"period": """
SELECT p.period_name, p.start_date, p.end_date, p.closing_status, p.effective_period_num
FROM gl_period_statuses p
WHERE p.application_id = 101 AND p.ledger_id = :ledger_id AND p.period_name = :period_name""",
"inventory_orgs": """
SELECT o.organization_id, o.organization_code, o.organization_name
FROM org_access_view o
WHERE o.responsibility_id = :resp_id AND o.resp_application_id = :resp_appl_id AND o.inventory_enabled_flag = 'Y'
ORDER BY o.organization_code""",

# Accounting of source documents: subledger entry, transfer and GL journal
"accounting": """
SELECT t.source_id_int_1 AS source_id, h.ae_header_id, g.name AS ledger, h.event_type_code AS event_type, h.accounting_date,
       h.period_name, h.accounting_entry_status_code AS entry_status, h.gl_transfer_status_code AS transfer_status,
       SUM(NVL(l.accounted_dr,0)) AS accounted_total, MIN(j.name) AS gl_journal, MIN(j.status) AS gl_status
FROM xla_transaction_entities_upg t
JOIN xla_ae_headers h ON h.application_id = t.application_id AND h.entity_id = t.entity_id
JOIN gl_ledgers g ON g.ledger_id = h.ledger_id
JOIN xla_ae_lines l ON l.application_id = h.application_id AND l.ae_header_id = h.ae_header_id
LEFT JOIN gl_import_references r ON r.gl_sl_link_id = l.gl_sl_link_id AND r.gl_sl_link_table = l.gl_sl_link_table
LEFT JOIN gl_je_headers j ON j.je_header_id = r.je_header_id
WHERE t.application_id = :app_id AND t.entity_code = :entity_code AND t.ledger_id IN (:ledgers)
AND NVL(t.source_id_int_1,-99) IN (:ids) AND h.ledger_id IN (:ledgers) AND h.balance_type_code = 'A'
GROUP BY t.source_id_int_1, h.ae_header_id, g.name, h.event_type_code, h.accounting_date, h.period_name,
         h.accounting_entry_status_code, h.gl_transfer_status_code
ORDER BY h.accounting_date, h.ae_header_id""",
}

CONTEXT_BLOCK = """
BEGIN
  fnd_global.apps_initialize(:user_id, :resp_id, :resp_appl_id);
  IF :mo_app IS NOT NULL THEN mo_global.init(:mo_app); END IF;
  :access_set_id := fnd_profile.value('GL_ACCESS_SET_ID');
  :profile_ledger_id := fnd_profile.value('GL_SET_OF_BKS_ID');
END;"""


class TraceDb(Db):
    orgs = ()
    resp = None
    access_set_id = profile_ledger_id = None
    _ledgers = None

    def org_ids(self, org_id=None):
        """Operating units for a query: the one asked for, or all accessible ones."""
        allowed = [o["org_id"] for o in self.orgs]
        if not allowed:
            raise ToolError("This responsibility has no operating units. Check its MO: Security Profile and MO: Operating Unit.")
        if org_id is None:
            return allowed
        if org_id not in allowed:
            raise ToolError(f"Operating unit {org_id} is not accessible to this responsibility. Use my_access to see the list.")
        return [org_id]

    @property
    def ledgers(self):
        if self._ledgers is None:
            if self.access_set_id:
                rows = self.query(SQL["access_set_ledgers"], limit=1000, access_set_id=int(self.access_set_id))[0]
                if any(r["security_segment_code"] != "F" for r in rows):
                    raise ToolError(f"Data access set {rows[0]['access_set']!r} is limited to some segment values. "
                                    "These scripts support full-ledger access sets only.")
            elif self.profile_ledger_id:
                rows = self.query(SQL["profile_ledger"], ledger_id=int(self.profile_ledger_id))[0]
            else:
                rows = []
            self._ledgers = [{k: r[k] for k in ("ledger_id", "name", "currency_code")} for r in rows]
        return self._ledgers

    def inv_ids(self):
        rows = self.query(SQL["inventory_orgs"], limit=1000, **self.resp)[0]
        if not rows:
            raise ToolError("This responsibility has no inventory organizations. Check the Organization Access setup.")
        return [r["organization_id"] for r in rows]

    def ledger_ids(self):
        if not self.ledgers:
            raise ToolError("This responsibility has no ledger. Check its GL: Data Access Set or GL Ledger Name profile.")
        return [x["ledger_id"] for x in self.ledgers]

    def ledger(self, ledger_id=None):
        ids = self.ledger_ids()
        if ledger_id is None:
            if len(ids) > 1:
                raise ToolError("This responsibility can access several ledgers. Give ledger_id: "
                                + ", ".join(f"{x['ledger_id']} = {x['name']}" for x in self.ledgers[:30]))
            return ids[0]
        if ledger_id not in ids:
            raise ToolError(f"Ledger {ledger_id} is not accessible to this responsibility. Use my_access to see the list.")
        return ledger_id

    def period(self, ledger_id, period_name):
        rows = self.query(SQL["period"], ledger_id=ledger_id, period_name=period_name)[0]
        if not rows:
            raise ToolError(f"Period {period_name!r} does not exist in ledger {ledger_id}.")
        return rows[0]

    def list(self, sql, **binds):
        """Rows plus the true total, even when the list is cut at the row limit."""
        rows, cut = self.query(sql, **binds)
        total = rows[0].get("total_rows", len(rows)) if rows else 0
        for r in rows:
            r.pop("total_rows", None)
        out = {"total": total, "rows": rows}
        if cut:
            out["warning"] = f"Only the first {len(rows)} of {total} rows are shown." if total > len(rows) \
                else f"Only the first {len(rows)} rows are shown. More exist."
        return out


def access(mo_app=None):
    """Opener for tool(): read-only session in the configured EBS user and responsibility."""
    @contextmanager
    def open_it():
        db_user = os.environ.get("EBS_DB_USER", "")
        ebs_user = os.environ.get("EBS_APP_USER", "").strip().upper()
        resp = os.environ.get("EBS_RESPONSIBILITY_KEY", "").strip()
        if db_user.upper() in ("APPS", "SYS", "SYSTEM", "APPLSYS"):
            raise ToolError(f"Refusing to connect as {db_user.upper()}. Use the read-only account from grants_tracing.sql.")
        if not ebs_user or not resp:
            raise ToolError("Set EBS_APP_USER and EBS_RESPONSIBILITY_KEY.")
        conn = open_connection(db_user, os.environ.get("EBS_DB_PASSWORD"))
        try:
            db = TraceDb(conn)
            held = db.query(SQL["user_responsibility"], user_name=ebs_user, responsibility_key=resp)[0]
            if not held:
                raise ToolError(f"{ebs_user} is not active or does not hold responsibility {resp}.")
            with conn.cursor() as cur:
                acc, led = cur.var(str, 240), cur.var(str, 240)
                cur.execute(CONTEXT_BLOCK, {"user_id": held[0]["user_id"], "resp_id": held[0]["responsibility_id"],
                                            "resp_appl_id": held[0]["application_id"], "mo_app": mo_app,
                                            "access_set_id": acc, "profile_ledger_id": led})
                db.access_set_id, db.profile_ledger_id = acc.getvalue(), led.getvalue()
            conn.commit()                       # end the setup transaction; everything after this is read-only
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
            db.resp = {"resp_id": held[0]["responsibility_id"], "resp_appl_id": held[0]["application_id"]}
            db.identity = {**db.query(IDENTITY_SQL)[0][0], "ebs_user": ebs_user, "responsibility": resp}
            if mo_app:
                db.orgs = db.query(SQL["operating_units"], limit=1000)[0]
            yield db
        finally:
            conn.close()
    return open_it


def add_access_tool(mcp, opener):
    @tool(mcp, opener)
    def my_access(db) -> dict:
        """Operating units, ledgers and inventory organizations this script can read, based on the configured EBS user and responsibility."""
        try:
            ledgers = db.ledgers
        except ToolError as e:
            ledgers = str(e)
        try:
            invs = db.query(SQL["inventory_orgs"], limit=1000, **db.resp)[0]
        except oracledb.Error as e:
            invs = str(e)
        return {"operating_units": list(db.orgs), "ledgers": ledgers, "inventory_organizations": invs}


def by_ids(db, sql, ids, name="ids", **binds):
    """Run a query for any number of IDs, in batches."""
    out, ids = [], sorted(set(ids))
    for i in range(0, len(ids), 900):
        rows, cut = db.query(sql, limit=20000, **{name: ids[i:i + 900]}, **binds)
        if cut:
            raise ToolError("This document has too many related records to trace completely.")
        out += rows
    return out


def stage(rows):
    """One stage of a trace, cut at the row limit but with the true total."""
    n = max_rows()
    return {"total": len(rows), "rows": rows[:n], **({"warning": f"Only the first {n} rows are shown."} if len(rows) > n else {})}


def accounting(db, sources):
    """sources: {label: (application_id, entity_code, {id: document name})}. Returns (stage, gaps)."""
    try:
        ledgers = db.ledger_ids()
    except ToolError as e:
        return {"not_checked": str(e)}, [f"Accounting was not checked: {e}"]
    rows, gaps = [], []
    for label, (app_id, entity, docs) in sources.items():
        found = by_ids(db, SQL["accounting"], docs, app_id=app_id, entity_code=entity, ledgers=ledgers)
        for r in found:
            r["document"] = f"{label} {docs[r.pop('source_id')]}"
        rows += found
        have = {r["document"] for r in found}
        for name in docs.values():
            doc = f"{label} {name}"
            if doc not in have:
                gaps.append(f"{doc} has no accounting entries in the accessible ledgers.")
        for r in found:
            if r["entry_status"] != "F":
                gaps.append(f"{r['document']}: {r['event_type']} accounting is not final (status {r['entry_status']}).")
            elif r["transfer_status"] == "N":
                gaps.append(f"{r['document']}: {r['event_type']} accounting is not transferred to GL.")
            elif r["transfer_status"] == "Y" and r["gl_journal"] and r["gl_status"] != "P":
                gaps.append(f"{r['document']}: GL journal {r['gl_journal']} is not posted.")
            elif r["transfer_status"] == "Y" and not r["gl_journal"]:
                gaps.append(f"{r['document']}: {r['event_type']} accounting is transferred, but no GL journal was found. Check Journal Import.")
    return stage(rows), gaps
