"""Scenario 36: Check close sequence and prerequisites before a person closes a period."""
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import tool
from close_checks import CHECKS, MODULES, NAMES, run_all, run_check
from close_common import access, add_access_tool, close_scope, pick_binds

mcp = MCPServer("ebs-close-36-sequence")
ACCESS = access("SQLAP")
add_access_tool(mcp, ACCESS)

SQL = {
"gl_periods": """
SELECT s.application_id, s.closing_status FROM gl_period_statuses s
WHERE s.ledger_id = :ledger_id AND s.period_name = :period_name AND s.application_id IN (101,200,201,222)""",
"inv_periods": """
SELECT p.organization_code AS unit, a.open_flag, a.period_close_date
FROM mtl_parameters p LEFT JOIN org_acct_periods a ON a.organization_id = p.organization_id AND a.period_name = :period_name
WHERE p.organization_id IN (:inv) ORDER BY p.organization_code""",
"pa_periods": """
SELECT h.name AS unit, p.status FROM pa_periods_all p JOIN hr_operating_units h ON h.organization_id = p.org_id
WHERE p.org_id IN (:orgs) AND p.gl_period_name = :period_name ORDER BY h.name, p.start_date""",
"fa_periods": """
SELECT c.book_type_code AS unit, p.period_name, p.period_open_date, p.period_close_date
FROM fa_book_controls c LEFT JOIN fa_deprn_periods p ON p.book_type_code = c.book_type_code AND p.period_name = :period_name
WHERE c.set_of_books_id = :ledger_id AND c.book_class = 'CORPORATE' AND NVL(c.date_ineffective, SYSDATE + 1) > SYSDATE
ORDER BY c.book_type_code""",
}
STATUS = {"O": "open", "C": "closed", "P": "permanently closed", "F": "future", "N": "never opened", "W": "close pending"}
CLOSED = {"closed", "permanently closed", "no period"}
APPS = {101: "GL", 200: "AP", 201: "PO", 222: "AR"}
# What must be closed first
NEEDS = {"AP": [], "PO": ["AP"], "OM": [], "INV": ["AP", "PO"], "PA": ["AP"], "AR": ["PA"], "FA": ["AP"],
         "GL": ["AP", "PO", "INV", "PA", "AR", "FA"]}


def combine(units):
    """One status for a module that is closed by organization, operating unit or book."""
    if not units:
        return "not in use or not accessible"
    states = {u["status"] for u in units}
    return states.pop() if len(states) == 1 else "partly closed" if "closed" in states else "open"


def period_status(db, binds):
    out = {m: {"status": "never opened", "units": []} for m in ("AP", "PO", "AR", "GL")}
    for r in db.query(SQL["gl_periods"], **pick_binds(SQL["gl_periods"], binds))[0]:
        out[APPS[r["application_id"]]]["status"] = STATUS.get(r["closing_status"], r["closing_status"])
    out["OM"] = {"status": "no period", "units": []}

    def units(key, state):
        try:
            rows = db.query(SQL[key], limit=2000, **pick_binds(SQL[key], binds))[0]
        except ToolError:
            return []
        return [{"unit": r["unit"], "status": state(r)} for r in rows]
    out["INV"] = {"units": units("inv_periods", lambda r: {"Y": "open", "N": "closed", "P": "close pending", None: "never opened"}.get(r["open_flag"], r["open_flag"]))}
    out["PA"] = {"units": units("pa_periods", lambda r: STATUS.get(r["status"], r["status"]))}
    out["FA"] = {"units": units("fa_periods", lambda r: "never opened" if not r["period_name"] else "closed" if r["period_close_date"] else "open")}
    for m in ("INV", "PA", "FA"):
        out[m]["status"] = combine(out[m]["units"])
    return out


def next_step(module, status, results):
    """What a person should do next for one module."""
    st = status[module]["status"]
    if st in CLOSED or st == "not in use or not accessible":
        return {"state": "done" if st in ("closed", "permanently closed") else st}
    mine = [r for r in results if r["module"] == module and r["required"]]
    if module == "INV":        # unprocessed shipping transactions also stop the inventory close
        mine += [r for r in results if r["check"] == "om_not_interfaced"]
    blockers = {r["check"]: r["count"] for r in mine if r.get("count")}
    unknown = [r["check"] for r in mine if "not_checked" in r]
    waiting = [m for m in NEEDS[module] if status[m]["status"] not in CLOSED and status[m]["status"] != "not in use or not accessible"]
    out = {"state": "blocked" if blockers else "waiting" if waiting else "check first" if unknown else "ready for a person to close"}
    if st == "never opened":
        out["state"] = "period was never opened"
    if blockers:
        out["blockers"] = blockers
    if waiting:
        out["close_first"] = waiting
    if unknown:
        out["not_checked"] = unknown
    review = {r["check"]: r["count"] for r in results if r["module"] == module and not r["required"] and r.get("count")}
    if review:
        out["review"] = review
    return out


@tool(mcp, ACCESS)
def close_sequence(db, period_name: str, ledger_id: int | None = None) -> dict:
    """The closing order for a ledger and period: status of each module, what must be closed first, what blocks it,
    and which modules a person can close now. This tool never closes a period."""
    scope = close_scope(db, period_name, ledger_id)
    status, results = period_status(db, scope["binds"]), run_all(db, scope, 1)
    steps = [{"order": i, "module": m, "name": NAMES[m], "period_status": status[m]["status"], **next_step(m, status, results),
              **({"not_closed": [u for u in status[m]["units"] if u["status"] != "closed"][:50]}
                 if any(u["status"] != "closed" for u in status[m]["units"]) else {})}
             for i, m in enumerate(MODULES, 1)]
    return {"ledger_id": scope["ledger_id"], "period": scope["period"], "steps": steps,
            "ready_now": [s["module"] for s in steps if s["state"] == "ready for a person to close"], "warnings": scope["warnings"],
            "note": "A closed inventory period cannot be reopened, so check the review items first. Use close_blockers for the items. "
                    "Shop Floor Management and Landed Cost pending transactions are not checked here; the Inventory Accounting Periods window shows them. "
                    "Assets periods close through the depreciation run."}


@tool(mcp, ACCESS)
def close_blockers(db, check: str, period_name: str, ledger_id: int | None = None) -> dict:
    """The full item list behind one check from close_sequence or the readiness brief, oldest first."""
    if check not in CHECKS:
        raise ToolError(f"check must be one of: {', '.join(CHECKS)}")
    scope = close_scope(db, period_name, ledger_id)
    r = run_check(db, scope, check)
    if "not_checked" in r:
        raise ToolError(f"{check} could not run: {r['not_checked']}")
    if r["count"] > len(r["items"]):
        r["warning"] = f"Only the first {len(r['items'])} of {r['count']} items are shown."
    return {"period": scope["period"], **r, "warnings": scope["warnings"]}


if __name__ == "__main__":
    mcp.run()
