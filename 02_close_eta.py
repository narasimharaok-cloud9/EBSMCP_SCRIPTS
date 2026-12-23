"""Scenario 2: Track the critical path and ETA of close programs ("Will posting finish by 6 AM?")."""
import datetime as dt
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import tool, table, load_config, parse_dt

mcp = MCPServer("ebs-dba-02-close-eta")

SQL = {
"find_program": """
SELECT a.application_short_name AS application, p.concurrent_program_name AS program,
       p.user_concurrent_program_name AS program_name, p.enabled_flag
FROM fnd_concurrent_programs_vl p
JOIN fnd_application a ON a.application_id = p.application_id
WHERE UPPER(p.user_concurrent_program_name) LIKE '%'||UPPER(:search_text)||'%'
   OR UPPER(p.concurrent_program_name) LIKE '%'||UPPER(:search_text)||'%'
ORDER BY p.user_concurrent_program_name""",

"program_exists": """
SELECT COUNT(*) AS n
FROM fnd_concurrent_programs_vl p JOIN fnd_application a ON a.application_id = p.application_id
WHERE a.application_short_name = :application AND p.concurrent_program_name = :program""",

"runs": """
SELECT SUM(CASE WHEN r.phase_code='C' AND r.status_code='C' THEN 1 ELSE 0 END) AS normal,
       SUM(CASE WHEN r.phase_code='C' AND r.status_code='G' THEN 1 ELSE 0 END) AS warning,
       SUM(CASE WHEN r.phase_code='C' AND r.status_code NOT IN ('C','G') THEN 1 ELSE 0 END) AS failed,
       SUM(CASE WHEN r.phase_code='R' THEN 1 ELSE 0 END) AS running,
       SUM(CASE WHEN r.phase_code='P' AND r.hold_flag<>'Y' THEN 1 ELSE 0 END) AS pending,
       SUM(CASE WHEN r.phase_code='P' AND r.hold_flag='Y' OR r.phase_code='I' THEN 1 ELSE 0 END) AS held,
       MIN(CASE WHEN r.phase_code='R' THEN r.actual_start_date END) AS first_running_start,
       MAX(CASE WHEN r.phase_code='R' THEN r.actual_start_date END) AS last_running_start,
       MAX(CASE WHEN r.phase_code='P' THEN r.requested_start_date END) AS last_pending_start,
       MAX(CASE WHEN r.phase_code='C' AND r.status_code IN ('C','G') THEN r.actual_completion_date END) AS last_success,
       MAX(CASE WHEN r.phase_code='C' AND r.status_code NOT IN ('C','G') THEN r.request_id END) AS last_failed_request_id,
       MAX(CASE WHEN r.phase_code='R' THEN r.request_id END) AS last_running_request_id
FROM fnd_concurrent_requests r
JOIN fnd_concurrent_programs_vl p ON p.application_id = r.program_application_id
                                 AND p.concurrent_program_id = r.concurrent_program_id
JOIN fnd_application a ON a.application_id = p.application_id
WHERE a.application_short_name = :application AND p.concurrent_program_name = :program
AND r.request_date >= :close_start
AND (:arg_text IS NULL OR INSTR(r.argument_text, :arg_text) > 0)""",

"history": """
SELECT COUNT(*) AS past_runs,
       MEDIAN((r.actual_completion_date - r.actual_start_date)*1440) AS median_min,
       PERCENTILE_CONT(0.9) WITHIN GROUP (ORDER BY (r.actual_completion_date - r.actual_start_date)*1440) AS p90_min
FROM fnd_concurrent_requests r
JOIN fnd_concurrent_programs_vl p ON p.application_id = r.program_application_id
                                 AND p.concurrent_program_id = r.concurrent_program_id
JOIN fnd_application a ON a.application_id = p.application_id
WHERE a.application_short_name = :application AND p.concurrent_program_name = :program
AND r.phase_code = 'C' AND r.status_code IN ('C','G')
AND r.actual_start_date >= SYSDATE - :history_days
AND r.actual_completion_date IS NOT NULL
AND (:arg_text IS NULL OR INSTR(r.argument_text, :arg_text) > 0)""",
}


def step_state(runs, expected):
    ok = (runs["normal"] or 0) + (runs["warning"] or 0)
    if runs["running"]:
        return "running"
    if ok >= expected:          # a further scheduled run (e.g. a repeating request) does not reopen the step
        return "done"
    if runs["held"]:
        return "on_hold"
    if runs["pending"]:
        return "pending"
    return "failed_needs_rerun" if runs["failed"] else "not_submitted"


def step_finish(runs, expected, hist, now, ready_at, slow):
    """Estimated finish of one step, or None when it cannot be estimated.
    slow=False uses the usual (median) run time, slow=True the 90th percentile."""
    state = step_state(runs, expected)
    if state == "done":
        return runs["last_success"]
    if state == "on_hold" or not hist["past_runs"]:
        return None
    median = dt.timedelta(minutes=float(hist["median_min"]))
    p90 = dt.timedelta(minutes=float(hist["p90_min"]))
    usual = p90 if slow else median
    ok = (runs["normal"] or 0) + (runs["warning"] or 0)
    running, pending = runs["running"] or 0, runs["pending"] or 0
    end = None
    if running:
        if now - runs["first_running_start"] > p90:
            return None                      # already slower than 90% of past runs: no honest estimate
        end = runs["last_running_start"] + usual
        if end < now:
            end = runs["last_running_start"] + p90
        end = max(end, now)
    left = expected - ok - running   # runs still to start, assumed one after another
    if left > 0:
        if ready_at is None:
            return None
        start = max([now, ready_at] + ([end] if end else [])
                    + ([runs["last_pending_start"]] if pending and runs["last_pending_start"] else []))
        end = start + usual * left
    return end


def ordered(steps):
    """Return steps so that each one comes after the steps it depends on."""
    names = [s["name"] for s in steps]
    if len(set(names)) != len(names):
        raise ToolError("close_steps has duplicate step names.")
    by_name, done, out = {s["name"]: s for s in steps}, set(), []
    for s in steps:
        for d in s.get("depends_on", []):
            if d not in by_name:
                raise ToolError(f"Step {s['name']!r} depends on unknown step {d!r}.")
    while len(out) < len(steps):
        ready = [s for s in steps if s["name"] not in done and all(d in done for d in s.get("depends_on", []))]
        if not ready:
            raise ToolError("close_steps has a circular dependency.")
        for s in ready:
            done.add(s["name"])
            out.append(s)
    return out


def build_plan(steps, runs, hist, now):
    result, fin = [], {False: {}, True: {}}
    for s in ordered(steps):
        n, exp, deps = s["name"], s.get("expected_runs", 1), s.get("depends_on", [])
        for slow in (False, True):
            ends = [fin[slow][d] for d in deps]
            ready = None if any(e is None for e in ends) else max(ends + [now])
            fin[slow][n] = step_finish(runs[n], exp, hist[n], now, ready, slow)
        r, state = runs[n], step_state(runs[n], exp)
        issues = []
        if r["failed"] and state != "done":
            issues.append(f"{r['failed']} failed run(s); latest failed request {r['last_failed_request_id']}")
        if r["warning"]:
            issues.append(f"{r['warning']} run(s) completed with Warning")
        if state == "on_hold":
            issues.append("a request is on hold or inactive")
        if not hist[n]["past_runs"]:
            issues.append("no run history, so no estimate")
        if state == "running" and hist[n]["past_runs"] and fin[False][n] is None \
                and (now - r["first_running_start"]).total_seconds() / 60 > float(hist[n]["p90_min"]):
            issues.append("running longer than 90% of past runs, so no estimate")
        result.append({"step": n, "program": s["program"], "state": state,
                       "successful_runs": (r["normal"] or 0) + (r["warning"] or 0), "expected_runs": exp,
                       "running_request_id": r["last_running_request_id"],
                       "usual_minutes": hist[n]["median_min"], "slow_minutes": hist[n]["p90_min"],
                       "past_runs": hist[n]["past_runs"], "estimated_finish": fin[False][n],
                       "slow_case_finish": fin[True][n], "issues": issues, "depends_on": deps})
    return result


def critical_path(plan, target):
    by, path, cur = {p["step"]: p for p in plan}, [], target
    while cur:
        path.append(cur)
        deps = [d for d in by[cur]["depends_on"] if by[d]["state"] != "done"]
        unknown = [d for d in deps if by[d]["estimated_finish"] is None]
        cur = unknown[0] if unknown else max(deps, key=lambda d: by[d]["estimated_finish"], default=None)
    return path[::-1]


def verdict(step, deadline):
    a, b = step["estimated_finish"], step["slow_case_finish"]
    if step["state"] == "done":
        return "finished_on_time" if a <= deadline else "finished_late"
    if a is None:
        return "cannot_estimate"
    if a > deadline:
        return "likely_late"
    return "on_track" if b is not None and b <= deadline else "at_risk"


@tool(mcp)
def find_program(db, search_text: str) -> dict:
    """Find the application and program short names to use in config.json."""
    return {"programs": table(db.query(SQL["find_program"], search_text=search_text))}


@tool(mcp)
def close_eta(db, close_start: str, target_step: str = "", deadline: str = "", history_days: int = 180) -> dict:
    """Status, estimated finish and critical path of the close steps listed in config.json.
    close_start and deadline are 'YYYY-MM-DD HH:MM' in database server time.
    target_step is the step to judge against the deadline; default is the last to finish."""
    steps = load_config().get("close_steps") or []
    if not steps:
        raise ToolError("close_steps in config.json is empty. Use find_program to get the short names, then fill it in.")
    start, now, runs, hist = parse_dt(close_start, "close_start"), db.identity["as_of"], {}, {}
    due = parse_dt(deadline, "deadline") if deadline else None
    for s in ordered(steps):
        key = {"application": s["application"], "program": s["program"]}
        if not db.query(SQL["program_exists"], **key)[0][0]["n"]:
            raise ToolError(f"Program {s['application']}/{s['program']} (step {s['name']!r}) does not exist. Use find_program.")
        arg = s.get("argument_contains") or None
        runs[s["name"]] = db.query(SQL["runs"], close_start=start, arg_text=arg, **key)[0][0]
        hist[s["name"]] = db.query(SQL["history"], history_days=history_days, arg_text=arg, **key)[0][0]
    plan = build_plan(steps, runs, hist, now)
    by = {p["step"]: p for p in plan}
    if target_step and target_step not in by:
        raise ToolError(f"Unknown target_step. Choose from: {', '.join(by)}")
    unknown = [p for p in plan if p["estimated_finish"] is None]
    target = by[target_step] if target_step else (unknown[-1] if unknown else max(plan, key=lambda p: p["estimated_finish"]))
    out = {"target_step": target["step"], "estimated_finish": target["estimated_finish"],
           "slow_case_finish": target["slow_case_finish"],
           "critical_path": critical_path(plan, target["step"]), "steps": plan,
           "how_estimated": "Usual case = median past run time, slow case = 90th percentile. "
                            "Unstarted runs of a step are assumed to run one after another, and failed runs to be rerun now. "
                            "Manager queue waits are not included."}
    if due:
        out.update(deadline=due, verdict=verdict(target, due))
    return out


if __name__ == "__main__":
    mcp.run()
