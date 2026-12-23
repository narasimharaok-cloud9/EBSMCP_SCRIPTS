"""Check every SQL statement against your EBS database without running it.

Parsing confirms that each table and column exists and that the account can read it.
Run this first on a non-production instance:   python check_setup.py
"""
from importlib import import_module
import oracledb
from ebs_common import HERE, session


def main():
    ok = bad = 0
    with session() as db:
        i = db.identity
        print(f"Connected to {i['database_name']} / {i['container']}, edition {i['edition']}\n")
        for path in sorted(HERE.glob("0[1-9]_*.py")):
            for name, sql in import_module(path.stem).SQL.items():
                try:
                    with db.conn.cursor() as cur:
                        cur.parse(sql)
                    ok += 1
                    print(f"OK    {path.stem}: {name}")
                except oracledb.Error as e:
                    bad += 1
                    print(f"FAIL  {path.stem}: {name}: {str(e).splitlines()[0]}")
    print(f"\n{ok} OK, {bad} failed")
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
