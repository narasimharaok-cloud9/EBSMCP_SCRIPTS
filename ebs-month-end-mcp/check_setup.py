"""Check the setup against your EBS database. Run this first on a non-production instance:

    python check_setup.py

1. Parses every SQL statement without running it: confirms tables, columns and grants.
2. Opens the EBS user and responsibility from EBS_APP_USER and EBS_RESPONSIBILITY_KEY and shows what it can access.
"""
import os
from importlib import import_module

import oracledb

import close_checks
import close_common
from ebs_common import HERE, session


def main():
    ok = bad = 0
    with session() as db:
        i = db.identity
        print(f"Connected to {i['database_name']} / {i['container']}, edition {i['edition']}\n")
        mods = [("close_common", close_common.SQL), ("close_checks", close_checks.SQL)] + [(p.stem, getattr(import_module(p.stem), "SQL", {})) for p in sorted(HERE.glob("3[0-9]_*.py")) if "approve" not in p.stem]
        for mod, statements in mods:
            for name, sql in statements.items():
                try:
                    with db.conn.cursor() as cur:
                        cur.parse(sql)
                    ok += 1
                    print(f"OK    {mod}: {name}")
                except oracledb.Error as e:
                    bad += 1
                    print(f"FAIL  {mod}: {name}: {str(e).splitlines()[0]}")
    print(f"\n{ok} OK, {bad} failed\n")
    if os.environ.get("EBS_APP_USER") and os.environ.get("EBS_RESPONSIBILITY_KEY"):
        for app in ("SQLAP", "PO", None):
            try:
                with close_common.access(app)() as db:
                    if app:
                        print(f"Operating units through {app}: {[o['name'] for o in db.orgs] or 'none'}")
                    else:
                        print(f"Ledgers: {[x['name'] for x in db.ledgers] or 'none'}")
            except Exception as e:
                bad += app is None
                print(f"Access check {app or 'ledgers'}: {str(e).splitlines()[0]}")
    else:
        print("Set EBS_APP_USER and EBS_RESPONSIBILITY_KEY to check responsibility access too.")
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
