"""Scenario 35: One close readiness brief with blockers, owners and transaction IDs."""
import json
import os
from mcp.server import MCPServer
from ebs_common import HERE, tool
from close_checks import MODULES, NAMES, run_all
from close_common import access, add_access_tool, close_scope

mcp = MCPServer("ebs-close-35-readiness")
ACCESS = access("SQLAP")
add_access_tool(mcp, ACCESS)

def owners():
    """Optional: who is responsible for each module, from owners.json. {"AP": "name", ...}"""
    path = os.environ.get("EBS_OWNERS_FILE") or HERE / "owners.json"
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def summarise(results, people):
    modules, order = [], {m: i for i, m in enumerate(MODULES)}
    for m in MODULES:
        mine = [r for r in results if r["module"] == m]
        blockers = [r for r in mine if r["required"] and r.get("count")]
        modules.append({"module": m, "name": NAMES[m], "owner": people.get(m),
                        "status": "blocked" if blockers else "not fully checked" if any("not_checked" in r for r in mine)
                        else "to review" if any(r.get("count") for r in mine) else "clear",
                        "blocking_items": sum(r["count"] for r in blockers),
                        "items_to_review": sum(r.get("count", 0) for r in mine if not r["required"])})
    found = sorted((r for r in results if r.get("count")), key=lambda r: (not r["required"], order[r["module"]], -r["count"]))
    return modules, [{**r, "owner": people.get(r["module"])} for r in found]


@tool(mcp, ACCESS)
def readiness_brief(db, period_name: str, ledger_id: int | None = None, examples: int = 5) -> dict:
    """One close readiness brief for a ledger and period: status by module, then every blocker and review item with its
    count, owner, oldest transaction references and who entered them. Blockers come first."""
    scope = close_scope(db, period_name, ledger_id)
    results = run_all(db, scope, max(1, min(examples, 50)))
    people = owners()
    modules, found = summarise(results, people)
    failed = {r["check"]: r["not_checked"] for r in results if "not_checked" in r}
    out = {"overall": "NOT READY" if any(m["blocking_items"] for m in modules)
           else "INCOMPLETE" if failed or scope["warnings"] else "NO BLOCKERS FOUND",
           "ledger_id": scope["ledger_id"], "period": scope["period"], "modules": modules, "items": found,
           "clear": [r["check"] for r in results if r.get("count") == 0], "not_checked": failed, "warnings": scope["warnings"],
           "note": "required = true must be cleared before closing. Others are for review. "
                   "Use script 36 for the closing order and full item lists, and script 39 for exchange rates."}
    if not people:
        out["owners"] = "No owners are set. Fill in owners.json to show them."
    return out


if __name__ == "__main__":
    mcp.run()
