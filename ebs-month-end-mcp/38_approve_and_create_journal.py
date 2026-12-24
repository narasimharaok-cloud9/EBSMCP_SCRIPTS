"""Human approval step for scenario 38. NOT an MCP script: a person runs it in a terminal.

    python 38_approve_and_create_journal.py <approval_id>

It shows the prepared journal, asks for confirmation, then for a database login that may insert into GL_INTERFACE.
The journal is placed in the GL interface only. A person still runs Journal Import, and approves and posts it in EBS.
"""
import datetime as dt
import getpass
import json
import os
import sys
from decimal import Decimal
from importlib import import_module

import close_common
from ebs_common import IDENTITY_SQL, audit, open_connection

prep = import_module("38_accruals_reversals")
MAX_AGE_HOURS = 24

SQL = {
"age": "SELECT (SYSDATE - TO_DATE(:created,'YYYY-MM-DD HH24:MI:SS'))*24 AS hours FROM dual",
"privilege": """
SELECT l.access_privilege_code, s.security_segment_code FROM gl_access_sets s
JOIN gl_access_set_ledgers l ON l.access_set_id = s.access_set_id
WHERE s.access_set_id = :access_set_id AND l.ledger_id = :ledger_id""",
"period": """
SELECT p.closing_status FROM gl_period_statuses p
WHERE p.application_id = 101 AND p.ledger_id = :ledger_id AND p.period_name = :period_name""",
"group": "SELECT gl_interface_control_s.NEXTVAL AS group_id FROM dual",
}
INSERT = """
INSERT INTO gl_interface (status, ledger_id, set_of_books_id, accounting_date, currency_code, date_created, created_by, actual_flag,
  user_je_category_name, user_je_source_name, entered_dr, entered_cr, accounted_dr, accounted_cr, code_combination_id, group_id,
  reference1, reference2, reference4, reference5, reference7, reference8, reference10)
VALUES ('NEW', :ledger_id, :ledger_id, :accounting_date, :currency, SYSDATE, :user_id, 'A', :category, :source,
  :dr, :cr, :dr, :cr, :ccid, :group_id, :batch_name, :reason, :journal_name, :reason, 'Yes', :reversal_period, :line_text)"""


def one(conn, sql, **binds):
    with conn.cursor() as cur:
        cur.execute(sql, binds)
        names = [c[0].lower() for c in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]


def create(conn, item, ebs_user, responsibility):
    """Check the target, expiry, balance and the approver's access, then insert. Returns the group ID."""
    ident = one(conn, IDENTITY_SQL)[0]
    if (ident["database_name"], ident["container"]) != (item["database"], item["container"]):
        raise SystemExit(f"Stopped: prepared for {item['database']}/{item['container']}, "
                         f"but this connection is to {ident['database_name']}/{ident['container']}.")
    if one(conn, SQL["age"], created=item["created"])[0]["hours"] > MAX_AGE_HOURS:
        raise SystemExit("Stopped: this approval is more than 24 hours old. Prepare it again.")
    prep.check_lines(item["lines"])
    held = one(conn, close_common.SQL["user_responsibility"], user_name=ebs_user, responsibility_key=responsibility)
    if not held:
        raise SystemExit(f"Stopped: {ebs_user} is not active or does not hold {responsibility}.")
    h = held[0]
    with conn.cursor() as cur:
        acc, led = cur.var(str, 240), cur.var(str, 240)
        cur.execute(close_common.CONTEXT_BLOCK, {"user_id": h["user_id"], "resp_id": h["responsibility_id"], "resp_appl_id": h["application_id"],
                                                 "mo_app": None, "access_set_id": acc, "profile_ledger_id": led})
        access_set = acc.getvalue()
    rights = one(conn, SQL["privilege"], access_set_id=int(access_set), ledger_id=item["ledger_id"]) if access_set else []
    if not rights or rights[0]["security_segment_code"] != "F" or rights[0]["access_privilege_code"] == "R":
        raise SystemExit(f"Stopped: {responsibility} does not have full read and write access to ledger {item['ledger']}.")
    if one(conn, SQL["period"], ledger_id=item["ledger_id"], period_name=item["period"])[0]["closing_status"] != "O":
        raise SystemExit(f"Stopped: period {item['period']} is no longer open.")
    group_id = one(conn, SQL["group"])[0]["group_id"]
    common = {"ledger_id": item["ledger_id"], "accounting_date": dt.datetime.strptime(item["accounting_date"], "%Y-%m-%d"),
              "currency": item["currency"], "user_id": h["user_id"], "category": item["category"], "source": item["source"], "group_id": group_id,
              "batch_name": f"{item['journal_name']} {item['id']}"[:100], "journal_name": item["journal_name"][:100],
              "reason": item["reason"][:100], "reversal_period": item["reversal_period"]}
    with conn.cursor() as cur:
        for x in item["lines"]:
            dr, cr = Decimal(x["debit"]), Decimal(x["credit"])
            cur.execute(INSERT, {**common, "dr": dr or None, "cr": cr or None, "ccid": x["code_combination_id"],
                                 "line_text": x["description"] or item["reason"][:240]})
    conn.commit()
    return group_id


def main():
    if len(sys.argv) != 2 or not sys.argv[1].isalnum():
        raise SystemExit("Usage: python 38_approve_and_create_journal.py <approval_id>")
    if not sys.stdin.isatty():
        raise SystemExit("Run this in an interactive terminal.")
    pending = prep.approval_dir() / f"{sys.argv[1]}.pending.json"
    if not pending.exists():
        raise SystemExit("No pending journal with that ID.")
    item = json.loads(pending.read_text(encoding="utf-8"))
    print(json.dumps(item, indent=2))
    if input(f"\nPlace this journal ({item['total']} {item['currency']}) in the GL interface of {item['database']}? "
             "Type the database name to approve: ").strip() != item["database"]:
        raise SystemExit("Not approved. Nothing was created.")
    ebs_user = input("Your EBS user name: ").strip().upper()
    responsibility = input("Your GL responsibility key: ").strip()
    conn = open_connection(input("Database user for the insert: ").strip(), getpass.getpass("Database password: "))
    # Rename first, so the same approval can never be used twice
    os.rename(pending, pending.with_name(f"{item['id']}.used.json"))
    record = {"server": "38_approve_and_create_journal", "tool": "create", "database": item["database"], "approver": ebs_user,
              "prepared_as": item["prepared_as"], "approval_id": item["id"], "journal": item["journal_name"], "total": item["total"]}
    audit({**record, "status": "approved"})
    try:
        group_id = create(conn, item, ebs_user, responsibility)
    except BaseException as e:
        conn.rollback()
        audit({**record, "status": "not_created", "error": str(e)[:500]})
        print("Nothing was committed, unless the connection was lost during the commit. If so, check GL_INTERFACE first.")
        raise
    finally:
        conn.close()
    print(f"Placed in the GL interface. Source: {item['source']}, group ID: {group_id}\n"
          "Next, in EBS: run Journal Import for this source and group ID, then review, approve and post the journal.")
    audit({**record, "status": "created", "group_id": group_id})


if __name__ == "__main__":
    main()
