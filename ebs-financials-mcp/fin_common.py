"""EBS security context for the Financials scripts.

Every call runs as one EBS user and responsibility (EBS_APP_USER, EBS_RESPONSIBILITY_KEY).
Results are limited to the operating units and ledgers that responsibility can access.
"""
import os
from contextlib import contextmanager

import oracledb
from mcp.server.mcpserver.exceptions import ToolError

from ebs_common import IDENTITY_SQL, Db, max_rows, open_connection, parse_dt, tool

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

# Subledger accounting against GL, by account, for one ledger and period
"sla_to_gl": """
WITH sla AS (
  SELECT l.code_combination_id,
         SUM(NVL(l.accounted_dr,0) - NVL(l.accounted_cr,0)) AS subledger_net,
         SUM(CASE WHEN h.gl_transfer_status_code = 'Y' THEN 0
                  ELSE NVL(l.accounted_dr,0) - NVL(l.accounted_cr,0) END) AS not_transferred_net
  FROM xla_ae_headers h
  JOIN xla_ae_lines l ON l.application_id = h.application_id AND l.ae_header_id = h.ae_header_id
  WHERE h.application_id IN (:app_ids) AND h.ledger_id = :ledger_id AND h.period_name = :period_name
  AND h.accounting_entry_status_code = 'F' AND h.balance_type_code = 'A'
  AND (:all_classes = 'Y' OR l.accounting_class_code IN (:classes))
  GROUP BY l.code_combination_id
), gl AS (
  SELECT l.code_combination_id,
         SUM(CASE WHEN h.status = 'P' AND h.je_source IN (:sources)
                  THEN NVL(l.accounted_dr,0) - NVL(l.accounted_cr,0) ELSE 0 END) AS gl_from_subledger,
         SUM(CASE WHEN h.status <> 'P' AND h.je_source IN (:sources)
                  THEN NVL(l.accounted_dr,0) - NVL(l.accounted_cr,0) ELSE 0 END) AS gl_unposted,
         SUM(CASE WHEN h.status = 'P' AND h.je_source NOT IN (:sources)
                  THEN NVL(l.accounted_dr,0) - NVL(l.accounted_cr,0) ELSE 0 END) AS gl_from_other_sources
  FROM gl_je_headers h
  JOIN gl_je_lines l ON l.je_header_id = h.je_header_id
  WHERE h.ledger_id = :ledger_id AND h.period_name = :period_name AND h.actual_flag = 'A'
  AND l.code_combination_id IN (SELECT code_combination_id FROM sla)
  GROUP BY l.code_combination_id
), joined AS (
  SELECT s.code_combination_id, s.subledger_net, s.not_transferred_net,
         NVL(g.gl_from_subledger,0) AS gl_from_subledger, NVL(g.gl_unposted,0) AS gl_unposted,
         NVL(g.gl_from_other_sources,0) AS gl_from_other_sources,
         s.subledger_net - NVL(g.gl_from_subledger,0) AS difference
  FROM sla s LEFT JOIN gl g ON g.code_combination_id = s.code_combination_id
)
SELECT k.concatenated_segments AS account, k.gl_account_type AS account_type, j.subledger_net, j.gl_from_subledger,
       j.difference, j.not_transferred_net, j.gl_unposted, j.gl_from_other_sources,
       COUNT(*) OVER () AS total_rows
FROM joined j JOIN gl_code_combinations_kfv k ON k.code_combination_id = j.code_combination_id
WHERE ABS(j.difference) >= 0.01 OR ABS(j.gl_from_other_sources) >= 0.01
ORDER BY ABS(j.difference) DESC, ABS(j.gl_from_other_sources) DESC""",
"sla_line_count": """
SELECT COUNT(*) AS n
FROM xla_ae_headers h
JOIN xla_ae_lines l ON l.application_id = h.application_id AND l.ae_header_id = h.ae_header_id
WHERE h.application_id IN (:app_ids) AND h.ledger_id = :ledger_id AND h.period_name = :period_name
AND h.accounting_entry_status_code = 'F' AND h.balance_type_code = 'A'
AND (:all_classes = 'Y' OR l.accounting_class_code IN (:classes))""",
"unaccounted_events": """
SELECT e.application_id, e.event_status_code, COUNT(*) AS events, MIN(e.event_date) AS oldest
FROM xla_events e
JOIN xla_transaction_entities_upg t ON t.application_id = e.application_id AND t.entity_id = e.entity_id
WHERE e.application_id IN (:app_ids) AND t.ledger_id = :ledger_id
AND e.event_date >= :date_from AND e.event_date < CAST(:date_to AS DATE) + 1
AND e.event_status_code IN ('U','I')
GROUP BY e.application_id, e.event_status_code""",
}

CONTEXT_BLOCK = """
BEGIN
  fnd_global.apps_initialize(:user_id, :resp_id, :resp_appl_id);
  IF :mo_app IS NOT NULL THEN mo_global.init(:mo_app); END IF;
  :access_set_id := fnd_profile.value('GL_ACCESS_SET_ID');
  :profile_ledger_id := fnd_profile.value('GL_SET_OF_BKS_ID');
END;"""


class FinDb(Db):
    orgs = ()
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
            raise ToolError(f"Refusing to connect as {db_user.upper()}. Use the read-only account from grants_financials.sql.")
        if not ebs_user or not resp:
            raise ToolError("Set EBS_APP_USER and EBS_RESPONSIBILITY_KEY.")
        conn = open_connection(db_user, os.environ.get("EBS_DB_PASSWORD"))
        try:
            db = FinDb(conn)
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
            db.identity = {**db.query(IDENTITY_SQL)[0][0], "ebs_user": ebs_user, "responsibility": resp}
            if mo_app:
                db.orgs = db.query(SQL["operating_units"], limit=1000)[0]
            yield db
        finally:
            conn.close()
    return open_it


def date_range(date_from, date_to):
    a, b = parse_dt(date_from, "date_from"), parse_dt(date_to, "date_to")
    if b < a:
        raise ToolError("date_to must not be before date_from.")
    return {"date_from": a, "date_to": b}


def add_access_tool(mcp, opener):
    @tool(mcp, opener)
    def my_access(db) -> dict:
        """Operating units and ledgers this script can read, based on the configured EBS user and responsibility."""
        try:
            ledgers = db.ledgers
        except ToolError as e:
            ledgers = str(e)
        return {"operating_units": list(db.orgs), "ledgers": ledgers}


def sla_to_gl(db, app_ids, sources, ledger_id, period_name, classes=None):
    led = db.ledger(ledger_id)
    per = db.period(led, period_name)
    scope = {"app_ids": app_ids, "ledger_id": led, "period_name": period_name,
             "all_classes": "N" if classes else "Y", "classes": classes or ["-"]}
    n = db.query(SQL["sla_line_count"], **scope)[0][0]["n"]
    out = {"ledger_id": led, "period": per, "subledger_accounting_lines": n,
           "accounts": db.list(SQL["sla_to_gl"], sources=sources, **scope),
           "events_not_accounted": db.query(SQL["unaccounted_events"], app_ids=app_ids, ledger_id=led,
                                            date_from=per["start_date"], date_to=per["end_date"])[0],
           "note": "difference = subledger accounting minus posted GL journals from the subledger, for the period's activity (debit positive). "
                   "gl_from_other_sources shows manual or other journals on the same accounts; it is not always an error. "
                   "events_not_accounted (U = unprocessed, I = incomplete) are in neither side."}
    if not n:
        out["warning"] = "No final subledger accounting was found for this ledger and period, so nothing was compared."
    return out
