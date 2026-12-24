"""EBS security context for the supply chain, costing and planning scripts.

Every call runs as one EBS user and responsibility (EBS_APP_USER, EBS_RESPONSIBILITY_KEY).
Results are limited to the inventory organizations and operating units that responsibility can access.
"""
import os
from contextlib import contextmanager

from mcp.server.mcpserver.exceptions import ToolError

from ebs_common import IDENTITY_SQL, Db, open_connection, parse_dt, tool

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
# Organization Access setup. The view gives every organization to a responsibility that has no restriction.
"inventory_orgs": """
SELECT o.organization_id, o.organization_code, o.organization_name
FROM org_access_view o
WHERE o.responsibility_id = :resp_id AND o.resp_application_id = :resp_appl_id AND o.inventory_enabled_flag = 'Y'
ORDER BY o.organization_code""",
}

CONTEXT_BLOCK = """
BEGIN
  fnd_global.apps_initialize(:user_id, :resp_id, :resp_appl_id);
  IF :mo_app IS NOT NULL THEN mo_global.init(:mo_app); END IF;
END;"""


class ScmDb(Db):
    units = ()
    inv_orgs = ()

    def org_ids(self, org_id=None):
        """Operating units for a query: the one asked for, or all accessible ones."""
        allowed = [o["org_id"] for o in self.units]
        if not allowed:
            raise ToolError("This responsibility has no operating units. Check its MO: Security Profile and MO: Operating Unit.")
        if org_id is None:
            return allowed
        if org_id not in allowed:
            raise ToolError(f"Operating unit {org_id} is not accessible to this responsibility. Use my_access to see the list.")
        return [org_id]

    def inv_ids(self, code=""):
        """Inventory organizations for a query: the one asked for by code, or all accessible ones."""
        if not self.inv_orgs:
            raise ToolError("This responsibility has no inventory organizations. Check the Organization Access setup.")
        if not code:
            return [o["organization_id"] for o in self.inv_orgs]
        ids = [o["organization_id"] for o in self.inv_orgs if o["organization_code"] == code.strip().upper()]
        if not ids:
            raise ToolError(f"Organization {code!r} is not accessible to this responsibility. Use my_access to see the list.")
        return ids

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
            raise ToolError(f"Refusing to connect as {db_user.upper()}. Use the read-only account from grants_supply_chain.sql.")
        if not ebs_user or not resp:
            raise ToolError("Set EBS_APP_USER and EBS_RESPONSIBILITY_KEY.")
        conn = open_connection(db_user, os.environ.get("EBS_DB_PASSWORD"))
        try:
            db = ScmDb(conn)
            held = db.query(SQL["user_responsibility"], user_name=ebs_user, responsibility_key=resp)[0]
            if not held:
                raise ToolError(f"{ebs_user} is not active or does not hold responsibility {resp}.")
            h = held[0]
            with conn.cursor() as cur:
                cur.execute(CONTEXT_BLOCK, {"user_id": h["user_id"], "resp_id": h["responsibility_id"],
                                            "resp_appl_id": h["application_id"], "mo_app": mo_app})
            conn.commit()                       # end the setup transaction; everything after this is read-only
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
            db.identity = {**db.query(IDENTITY_SQL)[0][0], "ebs_user": ebs_user, "responsibility": resp}
            db.inv_orgs = db.query(SQL["inventory_orgs"], limit=1000, resp_id=h["responsibility_id"],
                                   resp_appl_id=h["application_id"])[0]
            if mo_app:
                db.units = db.query(SQL["operating_units"], limit=1000)[0]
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
        """Inventory organizations and operating units this script can read, based on the configured EBS user and responsibility."""
        return {"inventory_organizations": list(db.inv_orgs), "operating_units": list(db.units)}
