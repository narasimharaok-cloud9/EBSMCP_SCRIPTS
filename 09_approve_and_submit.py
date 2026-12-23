"""Human approval step for scenario 9. NOT an MCP script: a person runs it in a terminal.

    python 09_approve_and_submit.py <approval_id>

It shows the prepared request, asks for confirmation, then for a database login that may execute
FND_GLOBAL and FND_REQUEST. The password is never stored or shown to the AI client.
"""
import getpass
import json
import os
import sys
from importlib import import_module
import oracledb
from ebs_common import audit, load_config, open_connection, IDENTITY_SQL

prep = import_module("09_submit_request")
MAX_AGE_HOURS = 24

SQL = {
# Approver must be an active EBS user who holds the responsibility, and it must be allowed to run the program
"access": """
SELECT u.user_id, r.responsibility_id, r.application_id AS resp_application_id,
       (SELECT COUNT(*) FROM fnd_request_group_units g
        WHERE g.application_id = r.group_application_id AND g.request_group_id = r.request_group_id
        AND ((g.request_unit_type = 'P' AND g.unit_application_id = p.application_id
                                        AND g.request_unit_id = p.concurrent_program_id)
          OR (g.request_unit_type = 'A' AND g.unit_application_id = p.application_id))) AS in_request_group
FROM fnd_user u
JOIN fnd_user_resp_groups ug ON ug.user_id = u.user_id
     AND SYSDATE BETWEEN NVL(ug.start_date, SYSDATE) AND NVL(ug.end_date, SYSDATE)
JOIN fnd_responsibility r ON r.responsibility_id = ug.responsibility_id
     AND r.application_id = ug.responsibility_application_id
     AND SYSDATE BETWEEN r.start_date AND NVL(r.end_date, SYSDATE)
CROSS JOIN (SELECT p0.application_id, p0.concurrent_program_id FROM fnd_concurrent_programs_vl p0
            JOIN fnd_application a0 ON a0.application_id = p0.application_id
            WHERE a0.application_short_name = :application AND p0.concurrent_program_name = :program) p
WHERE u.user_name = :user_name AND r.responsibility_key = :responsibility_key
AND SYSDATE BETWEEN u.start_date AND NVL(u.end_date, SYSDATE)""",
"age": "SELECT (SYSDATE - TO_DATE(:created,'YYYY-MM-DD HH24:MI:SS'))*24 AS hours FROM dual",
}


def submit_block(n):
    args = "".join(f",\n    argument{i} => :a{i}" for i in range(1, n + 1))
    return f"""
DECLARE
  l_id NUMBER;
BEGIN
  fnd_global.apps_initialize(:user_id, :resp_id, :resp_appl_id);
  IF :org_id IS NOT NULL THEN fnd_request.set_org_id(:org_id); END IF;
  l_id := fnd_request.submit_request(application => :application, program => :program{args});
  :request_id := l_id;
  IF l_id = 0 THEN :message := SUBSTR(fnd_message.get, 1, 2000); END IF;
END;"""


def one(conn, sql, **binds):
    with conn.cursor() as cur:
        cur.execute(sql, binds)
        names = [c[0].lower() for c in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]


def submit(conn, item, ebs_user):
    """Check the target, expiry and approver's access, then submit. Returns the request ID."""
    ident = one(conn, IDENTITY_SQL)[0]
    if (ident["database_name"], ident["container"]) != (item["database"], item["container"]):
        raise SystemExit(f"Stopped: prepared for {item['database']}/{item['container']}, "
                         f"but this connection is to {ident['database_name']}/{ident['container']}.")
    if one(conn, SQL["age"], created=item["created"])[0]["hours"] > MAX_AGE_HOURS:
        raise SystemExit("Stopped: this approval is more than 24 hours old. Prepare it again.")
    acc = one(conn, SQL["access"], application=item["application"], program=item["program"],
              user_name=ebs_user, responsibility_key=item["responsibility_key"])
    if not acc:
        raise SystemExit(f"Stopped: {ebs_user} is not active or does not hold {item['responsibility_key']}.")
    if not acc[0]["in_request_group"]:
        raise SystemExit(f"Stopped: {item['program']} is not in the request group of {item['responsibility_key']}.")
    with conn.cursor() as cur:
        rid, msg = cur.var(oracledb.NUMBER), cur.var(str, 2000)
        cur.execute(submit_block(len(item["arguments"])),
                    {"user_id": acc[0]["user_id"], "resp_id": acc[0]["responsibility_id"],
                     "resp_appl_id": acc[0]["resp_application_id"], "org_id": item["org_id"],
                     "application": item["application"], "program": item["program"], "request_id": rid, "message": msg,
                     **{f"a{i}": a for i, a in enumerate(item["arguments"], 1)}})
        if not rid.getvalue():
            conn.rollback()
            raise SystemExit(f"EBS rejected the request: {msg.getvalue()}")
    conn.commit()
    return int(rid.getvalue())


def main():
    if len(sys.argv) != 2 or not sys.argv[1].isalnum():
        raise SystemExit("Usage: python 09_approve_and_submit.py <approval_id>")
    if not sys.stdin.isatty():
        raise SystemExit("Run this in an interactive terminal.")
    pending = prep.approval_dir() / f"{sys.argv[1]}.pending.json"
    if not pending.exists():
        raise SystemExit("No pending request with that ID.")
    item = json.loads(pending.read_text(encoding="utf-8"))
    prep.check_allowed(load_config(), item["application"], item["program"])
    print(json.dumps(item, indent=2))
    if input(f"\nSubmit this request in {item['database']}? Type the database name to approve: ").strip() != item["database"]:
        raise SystemExit("Not approved. Nothing was submitted.")
    ebs_user = input("Your EBS user name: ").strip().upper()
    db_user = input("Database user for submission: ").strip()
    conn = open_connection(db_user, getpass.getpass("Database password: "))
    # Rename first, so the same approval can never be submitted twice
    used = pending.with_name(f"{item['id']}.used.json")
    os.rename(pending, used)
    record = {"server": "09_approve_and_submit", "tool": "submit", "database": item["database"], "approver": ebs_user,
              "approval_id": item["id"], "program": f"{item['application']}/{item['program']}"}
    audit({**record, "status": "approved"})
    try:
        rid = submit(conn, item, ebs_user)
    except BaseException as e:
        audit({**record, "status": "not_confirmed", "error": str(e)[:500]})
        print("Before preparing it again, check in EBS that no request was created.")
        raise
    finally:
        conn.close()
    print(f"Submitted. Request ID: {rid}")
    audit({**record, "status": "submitted", "request_id": rid})


if __name__ == "__main__":
    main()
