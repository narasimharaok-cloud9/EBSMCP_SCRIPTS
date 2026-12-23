"""Scenario 3: Compare close job run times and SQL plans with previous closes."""
import os
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import tool, load_config, parse_dt

mcp = MCPServer("ebs-dba-03-compare-closes")

SQL = {
"runtimes": """
SELECT a.application_short_name AS application, p.concurrent_program_name AS program,
       COUNT(*) AS runs,
       SUM(CASE WHEN r.status_code NOT IN ('C','G') THEN 1 ELSE 0 END) AS failed_runs,
       ROUND(AVG((r.actual_completion_date - r.actual_start_date)*1440),1) AS avg_minutes,
       ROUND(MAX((r.actual_completion_date - r.actual_start_date)*1440),1) AS max_minutes,
       ROUND(SUM((r.actual_completion_date - r.actual_start_date)*1440),1) AS total_minutes
FROM fnd_concurrent_requests r
JOIN fnd_concurrent_programs_vl p ON p.application_id = r.program_application_id
                                 AND p.concurrent_program_id = r.concurrent_program_id
JOIN fnd_application a ON a.application_id = p.application_id
WHERE r.phase_code = 'C' AND r.actual_completion_date IS NOT NULL
AND r.actual_start_date >= :window_start AND r.actual_start_date < :window_end
GROUP BY a.application_short_name, p.concurrent_program_name
ORDER BY total_minutes DESC""",

# AWR: requires the Oracle Diagnostics Pack licence
"awr_plans": """
SELECT s.sql_id, s.plan_hash_value, SUM(s.executions_delta) AS executions,
       ROUND(SUM(s.elapsed_time_delta)/1e6,1) AS elapsed_seconds,
       SUM(s.buffer_gets_delta) AS buffer_gets
FROM dba_hist_sqlstat s
JOIN dba_hist_snapshot n ON n.snap_id = s.snap_id AND n.dbid = s.dbid AND n.instance_number = s.instance_number
WHERE n.end_interval_time > :window_start AND n.begin_interval_time < :window_end
AND INSTR(s.module, :program) > 0
AND s.plan_hash_value <> 0
GROUP BY s.sql_id, s.plan_hash_value
ORDER BY elapsed_seconds DESC""",
}


def pick_closes(period, previous):
    closes = load_config().get("closes") or []
    items = sorted(({"period": c["period"], "start": parse_dt(c["start"], "close start"),
                     "end": parse_dt(c["end"], "close end")} for c in closes), key=lambda c: c["start"])
    names = [c["period"] for c in items]
    if period not in names:
        raise ToolError(f"Period {period!r} is not in 'closes' in config.json. Available: {names}")
    i = names.index(period)
    if i == 0:
        raise ToolError("There is no earlier close in config.json to compare with.")
    return items[i], items[max(0, i - previous):i]


def compare_runtimes(current, earlier):
    """current: rows; earlier: {period: rows}."""
    out = []
    for r in current:
        key = (r["application"], r["program"])
        prev = {p: next((x for x in rows if (x["application"], x["program"]) == key), None)
                for p, rows in earlier.items()}
        avgs = [x["avg_minutes"] for x in prev.values() if x]
        base = sum(avgs) / len(avgs) if avgs else None
        out.append({**r, "previous_avg_minutes": {p: x["avg_minutes"] if x else None for p, x in prev.items()},
                    "previous_runs": {p: x["runs"] if x else 0 for p, x in prev.items()},
                    "change_percent": round((r["avg_minutes"] - base) / base * 100) if base else None})
    return out


def compare_plans(current, earlier):
    out, seen = [], {}
    for rows in earlier.values():
        for r in rows:
            seen.setdefault(r["sql_id"], {}).setdefault(r["plan_hash_value"], []).append(r)
    for r in current:
        old = seen.get(r["sql_id"])
        if old is None or r["plan_hash_value"] in old:
            continue
        ex = sum(x["executions"] or 0 for v in old.values() for x in v)
        el = sum(x["elapsed_seconds"] or 0 for v in old.values() for x in v)
        out.append({"sql_id": r["sql_id"], "new_plan": r["plan_hash_value"], "earlier_plans": sorted(old),
                    "seconds_per_exec_now": round(r["elapsed_seconds"] / r["executions"], 3) if r["executions"] else None,
                    "seconds_per_exec_before": round(el / ex, 3) if ex else None,
                    "elapsed_seconds_now": r["elapsed_seconds"]})
    return out


@tool(mcp)
def compare_close_runtimes(db, period: str, previous_closes: int = 3, all_programs: bool = False) -> dict:
    """Compare average run times in one close with earlier closes. Close windows come from 'closes' in config.json.
    By default only programs in 'close_steps' are compared; all_programs=True shows the 50 longest by total time."""
    now, before = pick_closes(period, previous_closes)
    wanted = {(s["application"], s["program"]) for s in load_config().get("close_steps") or []}
    if not wanted and not all_programs:
        raise ToolError("close_steps in config.json is empty. Fill it in or use all_programs=True.")

    def rows(c):
        data, cut = db.query(SQL["runtimes"], limit=5000, window_start=c["start"], window_end=c["end"])
        if cut:
            raise ToolError("Too many programs in the window; the comparison would be incomplete.")
        return data
    cur = rows(now)
    cur_keys = {(r["application"], r["program"]) for r in cur}
    if not all_programs:
        cur = [r for r in cur if (r["application"], r["program"]) in wanted]
    earlier = {c["period"]: rows(c) for c in before}
    return {"period": period, "programs": compare_runtimes(cur[:50], earlier),
            "programs_not_run_in_this_period": [] if all_programs else sorted("/".join(k) for k in wanted - cur_keys),
            "closes_with_no_data": [p for p, r in earlier.items() if not r],
            "note": "Averages include failed runs. A close with no data has probably been purged from concurrent request history."}


@tool(mcp)
def compare_sql_plans(db, period: str, program: str, previous_closes: int = 3) -> dict:
    """Find SQL of one program (short name) that used a new execution plan in this close.
    Uses AWR, which requires the Oracle Diagnostics Pack licence."""
    if os.environ.get("EBS_DIAGNOSTICS_PACK_LICENSED", "").upper() != "Y":
        raise ToolError("AWR is switched off. Set EBS_DIAGNOSTICS_PACK_LICENSED=Y only if the database has the Oracle Diagnostics Pack licence.")
    now, before = pick_closes(period, previous_closes)

    def rows(c):
        return db.query(SQL["awr_plans"], limit=2000, window_start=c["start"], window_end=c["end"], program=program)[0]
    cur, earlier = rows(now), {c["period"]: rows(c) for c in before}
    return {"period": period, "program": program, "sql_found_in_this_close": len({r["sql_id"] for r in cur}),
            "closes_with_no_awr_data": [p for p, r in earlier.items() if not r],
            "changed_plans": compare_plans(cur, earlier),
            "note": "AWR keeps only the top SQL and only for its retention period, so an empty result does not prove that no plan changed."}


if __name__ == "__main__":
    mcp.run()
