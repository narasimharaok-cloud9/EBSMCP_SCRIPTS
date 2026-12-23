"""Shared code for all EBS DBA MCP scripts: connection, limits, masking, audit log.

The database account must be a read-only account. Do not use APPS.
"""
import datetime as dt
import decimal
import functools
import getpass
import json
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

import oracledb
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

HERE = Path(__file__).resolve().parent
oracledb.defaults.fetch_lobs = False

STATUS_TEXT = {
    "A": "Waiting", "B": "Resuming", "C": "Normal", "D": "Cancelled", "E": "Error",
    "G": "Warning", "H": "On Hold", "I": "Normal", "M": "No Manager", "P": "Scheduled",
    "Q": "Standby", "R": "Normal", "S": "Suspended", "T": "Terminating",
    "U": "Disabled", "W": "Paused", "X": "Terminated", "Z": "Waiting",
}
PHASE_TEXT = {"P": "Pending", "R": "Running", "C": "Completed", "I": "Inactive"}


def _int_env(name, default):
    return int(os.environ.get(name) or default)


def max_rows():
    return _int_env("EBS_MAX_ROWS", 200)


# ---------- configuration ----------
def load_config():
    path = Path(os.environ.get("EBS_MCP_CONFIG") or HERE / "config.json")
    if not path.exists():
        raise ToolError(f"Config file not found: {path}. Copy config.example.json to config.json and fill it in.")
    return json.loads(path.read_text(encoding="utf-8"))


def parse_dt(text, what="date"):
    """Dates are 'YYYY-MM-DD HH:MM' in the DATABASE server's time zone."""
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(text, fmt)
        except (ValueError, TypeError):
            pass
    raise ToolError(f"Invalid {what}: {text!r}. Use 'YYYY-MM-DD HH:MM' in database server time.")


# ---------- masking ----------
def mask_text(value):
    """Hide long digit runs (possible account, card or tax numbers) in free text."""
    if value is None:
        return None
    return re.sub(r"\d(?:[ -]?\d){8,}", lambda m: "****" + re.sub(r"\D", "", m.group())[-4:], str(value))


FREE_TEXT = {"argument_text", "completion_text", "sql_text"}


def _clean(name, v):
    if isinstance(v, (dt.datetime, dt.date)):
        return v
    if isinstance(v, decimal.Decimal):
        v = float(v)
    if isinstance(v, float):
        return int(v) if v.is_integer() else round(v, 2)
    if isinstance(v, bytes):
        return v.hex()
    if name in FREE_TEXT:
        return mask_text(v)
    return v


# ---------- database ----------
class Db:
    def __init__(self, conn):
        self.conn = conn
        self.rows_read = 0

    def query(self, sql, limit=None, **binds):
        """Return (rows, truncated)."""
        limit = limit or max_rows()
        with self.conn.cursor() as cur:
            cur.arraysize = min(limit + 1, 1000)
            cur.execute(sql, binds)
            names = [c[0].lower() for c in cur.description]
            raw = cur.fetchmany(limit + 1)
        rows = [{n: _clean(n, v) for n, v in zip(names, r)} for r in raw[:limit]]
        self.rows_read += len(rows)
        return rows, len(raw) > limit


IDENTITY_SQL = """
SELECT d.name AS database_name, d.database_role,
       SYS_CONTEXT('USERENV','CON_NAME') AS container,
       SYS_CONTEXT('USERENV','CURRENT_EDITION_NAME') AS edition,
       SYSDATE AS as_of
FROM v$database d"""


def open_connection(user, password):
    dsn = os.environ.get("EBS_DB_DSN")
    if not (user and password and dsn):
        raise ToolError("Set EBS_DB_USER, EBS_DB_PASSWORD and EBS_DB_DSN.")
    lib = os.environ.get("ORACLE_CLIENT_LIB_DIR")
    if lib:  # needed only when the database requires the Oracle client (e.g. native network encryption)
        oracledb.init_oracle_client(lib_dir=lib)
    conn = oracledb.connect(user=user, password=password, dsn=dsn, tcp_connect_timeout=20)
    conn.call_timeout = _int_env("EBS_QUERY_TIMEOUT_SECONDS", 60) * 1000
    with conn.cursor() as cur:
        cur.execute("ALTER SESSION SET CURRENT_SCHEMA = APPS")
    return conn


@contextmanager
def session():
    """New read-only connection per tool call, so an ADOP cutover never leaves
    a script connected to the old edition."""
    user = os.environ.get("EBS_DB_USER", "")
    if user.upper() in ("APPS", "SYS", "SYSTEM", "APPLSYS"):
        raise ToolError(f"Refusing to connect as {user.upper()}. Use the read-only account from grants.sql.")
    conn = open_connection(user, os.environ.get("EBS_DB_PASSWORD"))
    try:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
        db = Db(conn)
        db.identity = db.query(IDENTITY_SQL)[0][0]
        yield db
    finally:
        conn.close()


# ---------- audit log ----------
def audit(entry):
    path = Path(os.environ.get("EBS_AUDIT_LOG") or HERE / "audit.log")
    entry = {"time": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
             "os_user": getpass.getuser(), **entry}
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, default=str) + "\n")


def _jsonable(v):
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, (dt.datetime, dt.date)):
        return v.isoformat(sep=" ", timespec="seconds") if isinstance(v, dt.datetime) else v.isoformat()
    return v


READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)


def tool(mcp):
    """Register fn(db, ...) as an MCP tool. Adds the connection, audit record and error handling."""
    def wrap(fn):
        import inspect
        sig = inspect.signature(fn)
        public = [p for n, p in sig.parameters.items() if n != "db"]

        @functools.wraps(fn)
        def inner(**kwargs):
            started = time.time()
            record = {"server": mcp.name, "tool": fn.__name__,
                      "params": {k: mask_text(v) if isinstance(v, str) else v for k, v in kwargs.items()}}
            try:
                with session() as db:
                    record["database"] = db.identity["database_name"]
                    result = fn(db, **kwargs)
                    record.update(status="ok", rows=db.rows_read)
                    return _jsonable({"source": db.identity, **result})
            except Exception as e:
                record.update(status="error", error=mask_text(str(e))[:500])
                raise ToolError(str(e)) from e
            finally:
                record["seconds"] = round(time.time() - started, 2)
                audit(record)

        inner.__signature__ = sig.replace(parameters=public, return_annotation=dict)
        inner.__annotations__ = {**{p.name: p.annotation for p in public}, "return": dict}
        del inner.__wrapped__
        mcp.tool(annotations=READ_ONLY)(inner)
        return fn
    return wrap


def table(rows_truncated):
    rows, truncated = rows_truncated
    out = {"count": len(rows), "rows": rows}
    if truncated:
        out["warning"] = f"Only the first {len(rows)} rows are shown. More exist."
    return out


def label_status(rows):
    for r in rows:
        if "phase_code" in r:
            r["phase"] = PHASE_TEXT.get(r["phase_code"], r["phase_code"])
        if "status_code" in r:
            r["status"] = STATUS_TEXT.get(r["status_code"], r["status_code"])
    return rows
