"""Check the setup against your EBS database. Run this first on a non-production instance:

    python check_setup.py

1. Parses every SQL statement without running it: confirms tables, columns and grants.
2. Opens the EBS user and responsibility from EBS_APP_USER and EBS_RESPONSIBILITY_KEY and shows what it can access.
"""
import os
from importlib import import_module

import oracledb

import scm_common
from ebs_common import HERE, session


def parse_all(conn, name, statements):
    bad = 0
    for key, sql in statements.items():
        try:
            with conn.cursor() as cur:
                cur.parse(sql)
            print(f"OK    {name}: {key}")
        except oracledb.Error as e:
            bad += 1
            print(f"FAIL  {name}: {key}: {str(e).splitlines()[0]}")
    return bad


def main():
    bad = 0
    with session() as db:
        i = db.identity
        print(f"Connected to {i['database_name']} / {i['container']}, edition {i['edition']}\n")
        bad += parse_all(db.conn, "scm_common", scm_common.SQL)
        for path in sorted(HERE.glob("2[0-9]_*.py")):
            bad += parse_all(db.conn, path.stem, import_module(path.stem).SQL)
        planning = import_module("29_supply_planning")
        with planning.planning(db) as pdb:
            bad += parse_all(pdb.conn, "29_supply_planning (ASCP database)", planning.SQL_PLAN)
    print(f"\n{bad} failed\n")
    if os.environ.get("EBS_APP_USER") and os.environ.get("EBS_RESPONSIBILITY_KEY"):
        for app in ("PO", "ONT", "PA"):
            try:
                with scm_common.access(app)() as db:
                    if app == "PO":
                        print(f"Inventory organizations: {[o['organization_code'] for o in db.inv_orgs] or 'none'}")
                    print(f"Operating units through {app}: {[o['name'] for o in db.units] or 'none'}")
            except Exception as e:
                bad += 1
                print(f"Access check {app}: {str(e).splitlines()[0]}")
    else:
        print("Set EBS_APP_USER and EBS_RESPONSIBILITY_KEY to check responsibility access too.")
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
