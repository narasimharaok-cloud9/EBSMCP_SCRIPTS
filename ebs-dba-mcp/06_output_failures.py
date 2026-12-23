"""Scenario 6: Triage XML Publisher, bursting and Output Post Processor (OPP) failures."""
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import tool, table, label_status

mcp = MCPServer("ebs-dba-06-output-failures")

SQL = {
"failed": """
SELECT r.request_id, p.concurrent_program_name AS program, p.user_concurrent_program_name AS program_name,
       u.user_name AS requested_by, r.phase_code, r.status_code, r.actual_completion_date, r.completion_text,
       CASE WHEN p.concurrent_program_name = 'XDOBURSTREP' THEN 'bursting'
            WHEN LOWER(r.completion_text) LIKE '%post-processing%' THEN 'output post processor'
            ELSE 'program or data (failed before or outside post-processing)' END AS likely_area
FROM fnd_concurrent_requests r
JOIN fnd_concurrent_programs_vl p ON p.application_id = r.program_application_id
                                 AND p.concurrent_program_id = r.concurrent_program_id
LEFT JOIN fnd_user u ON u.user_id = r.requested_by
WHERE r.phase_code = 'C' AND r.status_code IN ('E','G')
AND r.actual_completion_date >= SYSDATE - :hours/24
AND (p.concurrent_program_name = 'XDOBURSTREP'
     OR LOWER(r.completion_text) LIKE '%post-processing%'
     OR EXISTS (SELECT 1 FROM fnd_conc_pp_actions a
                WHERE a.concurrent_request_id = r.request_id AND a.action_type = 6))
ORDER BY r.actual_completion_date DESC""",
"request": """
SELECT r.request_id, r.parent_request_id, p.concurrent_program_name AS program,
       p.user_concurrent_program_name AS program_name, r.phase_code, r.status_code,
       r.actual_start_date, r.actual_completion_date, r.completion_text, r.argument_text,
       r.logfile_node_name AS log_node, r.logfile_name AS request_log,
       r.outfile_node_name AS out_node, r.outfile_name AS request_output
FROM fnd_concurrent_requests r
JOIN fnd_concurrent_programs_vl p ON p.application_id = r.program_application_id
                                 AND p.concurrent_program_id = r.concurrent_program_id
WHERE r.request_id = :request_id""",
"opp_log": """
SELECT DISTINCT a.action_type, fcp.node_name AS opp_node, fcp.logfile_name AS opp_log
FROM fnd_conc_pp_actions a
LEFT JOIN fnd_concurrent_processes fcp ON fcp.concurrent_process_id = a.processor_id
WHERE a.concurrent_request_id = :request_id AND a.action_type >= 6""",
"opp_manager": """
SELECT q.user_concurrent_queue_name AS manager, q.enabled_flag, q.target_node,
       q.max_processes AS target_processes, q.running_processes AS actual_processes
FROM fnd_concurrent_queues_vl q WHERE q.concurrent_queue_name = 'FNDCPOPP'""",
"opp_waiting": """
SELECT COUNT(DISTINCT r.request_id) AS requests_waiting, MIN(r.actual_start_date) AS oldest_request_start
FROM fnd_concurrent_requests r
JOIN fnd_conc_pp_actions a ON a.concurrent_request_id = r.request_id
WHERE a.action_type >= 6 AND a.processor_id IS NULL AND r.phase_code = 'R'""",
"opp_timeouts": """
SELECT o.profile_option_name, o.user_profile_option_name, v.level_id, v.profile_option_value AS seconds
FROM fnd_profile_options_vl o
JOIN fnd_profile_option_values v ON v.profile_option_id = o.profile_option_id AND v.application_id = o.application_id
WHERE o.profile_option_name IN ('CONC_PP_RESPONSE_TIMEOUT','CONC_PP_PROCESS_TIMEOUT') AND v.level_id = 10001""",
}


@tool(mcp)
def failed_outputs(db, hours: int = 24) -> dict:
    """Requests with XML Publisher output, bursting or post-processing that ended in Error or Warning."""
    rows, cut = db.query(SQL["failed"], hours=hours)
    return {"failed": table((label_status(rows), cut))}


@tool(mcp)
def log_locations(db, request_id: int) -> dict:
    """Exact node and path of the request log, output file and OPP log for one request."""
    rows = label_status(db.query(SQL["request"], request_id=request_id)[0])
    if not rows:
        raise ToolError(f"Request {request_id} not found. It may have been purged.")
    return {"request": rows[0], "opp_logs": db.query(SQL["opp_log"], request_id=request_id)[0],
            "note": "Paths only; this script does not read log files. An empty opp_log means no OPP process picked up the action."}


@tool(mcp)
def opp_health(db) -> dict:
    """OPP manager target and actual processes, requests possibly waiting for OPP, and site-level OPP timeouts."""
    return {"manager": db.query(SQL["opp_manager"])[0], "possibly_waiting": db.query(SQL["opp_waiting"])[0][0],
            "site_timeouts": db.query(SQL["opp_timeouts"])[0],
            "note": "possibly_waiting also counts requests whose main program is still running."}


if __name__ == "__main__":
    mcp.run()
