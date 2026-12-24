"""Scenario 49: Flag backdated, weekend or self-posted manual journals."""
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import max_rows, tool
from access_common import access, add_access_tool

mcp = MCPServer("ebs-audit-49-journal-red-flags")
ACCESS = access()
add_access_tool(mcp, ACCESS)

SQL = {
"journals": """
SELECT h.je_header_id, b.name AS batch, h.name AS journal, h.je_source AS source, h.je_category AS category, h.default_effective_date AS effective_date,
       h.creation_date AS created, h.posted_date, c.user_name AS created_by, p.user_name AS posted_by, NVL(h.running_total_accounted_dr,0) AS total,
       h.status, b.approval_status_code, h.reversed_je_header_id
FROM gl_je_headers h
JOIN gl_je_batches b ON b.je_batch_id = h.je_batch_id
LEFT JOIN fnd_user c ON c.user_id = h.created_by
LEFT JOIN fnd_user p ON p.user_id = b.posted_by
WHERE h.ledger_id = :ledger_id AND h.period_name = :period_name AND h.actual_flag = 'A' AND h.je_source IN (:sources)
ORDER BY h.je_header_id""",
"sources": "SELECT s.je_source_name, s.user_je_source_name FROM gl_je_sources_vl s",
}
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def flag(j, period_end, backdated_days, weekend):
    """The red flags of one journal."""
    out = []
    late = (j["created"].date() - period_end.date()).days
    gap = (j["created"].date() - j["effective_date"].date()).days if j["effective_date"] else 0
    if late > backdated_days:
        out.append(f"backdated: entered {late} days after the period ended")
    elif gap > backdated_days and late > 0:
        out.append(f"backdated: entered {gap} days after its effective date")
    if j["created"].weekday() in weekend:
        out.append(f"entered on a {DAYS[j['created'].weekday()].capitalize()}")
    if j["posted_date"] and j["posted_date"].weekday() in weekend:
        out.append(f"posted on a {DAYS[j['posted_date'].weekday()].capitalize()}")
    # A generated reversal shows whoever opened the period as creator and poster, so it is not counted
    if j["status"] == "P" and j["created_by"] and j["created_by"] == j["posted_by"] and not j["reversed_je_header_id"]:
        out.append("created and posted by the same user" + ("" if j["approval_status_code"] == "A" else ", without journal approval"))
    return out


@tool(mcp, ACCESS)
def journal_red_flags(db, period_name: str, ledger_id: int | None = None, sources: list[str] | None = None, backdated_days: int = 5,
                      weekend_days: list[str] | None = None, min_amount: float = 0) -> dict:
    """Manual journals in a period with red flags: entered more than backdated_days days after the period ended, entered or posted on a weekend, or
    created and posted by the same user. sources defaults to Manual and Spreadsheet; weekend_days to Saturday and Sunday."""
    led = db.ledger(ledger_id)
    per = db.period(led, period_name)
    wanted = [s.strip().lower() for s in sources or ["Manual", "Spreadsheet"]]
    known = db.query(SQL["sources"], limit=5000)[0]
    codes = [r["je_source_name"] for r in known if str(r["je_source_name"]).lower() in wanted or str(r["user_je_source_name"]).lower() in wanted]
    if not codes:
        raise ToolError(f"None of these journal sources exist: {sources or ['Manual', 'Spreadsheet']}")
    days = [d.strip().lower() for d in weekend_days or ["Saturday", "Sunday"]]
    if any(d not in DAYS for d in days):
        raise ToolError("weekend_days must be English day names, for example ['Friday', 'Saturday'].")
    rows, cut = db.query(SQL["journals"], limit=50000, ledger_id=led, period_name=period_name, sources=codes)
    if cut:
        raise ToolError("More than 50000 journals; the result would be incomplete.")
    weekend, found, users = {DAYS.index(d) for d in days}, [], {}
    for j in rows:
        flags = flag(j, per["end_date"], backdated_days, weekend) if j["total"] >= min_amount else []
        if flags:
            found.append({**{k: v for k, v in j.items() if k not in ("approval_status_code", "reversed_je_header_id")}, "flags": flags})
            u = users.setdefault(j["created_by"], {"user": j["created_by"], "journals": 0, "total": 0})
            u["journals"] += 1
            u["total"] = round(u["total"] + j["total"], 2)
    found.sort(key=lambda j: (-len(j["flags"]), -j["total"]))
    n = max_rows()
    return {"ledger_id": led, "period": per, "journals_checked": len(rows), "flagged": len(found), "journals": found[:n],
            **({"warning": f"Only the first {n} are shown."} if len(found) > n else {}),
            "by_user": sorted(users.values(), key=lambda u: -u["total"]),
            "note": "A flag is a reason to look, not proof of a problem: period-end work is often done at weekends. Times are in the database server's "
                    "time zone. EBS sometimes records a different user as the poster, so confirm posted_by before raising it."}


if __name__ == "__main__":
    mcp.run()
