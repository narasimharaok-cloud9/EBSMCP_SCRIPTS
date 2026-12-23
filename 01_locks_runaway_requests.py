"""Scenario 1: Diagnose blocking locks and runaway requests slowing close jobs."""
from mcp.server import MCPServer
from ebs_common import tool, table

mcp = MCPServer("ebs-dba-01-locks-runaway")

SQL = {
"blocking": """
SELECT w.inst_id AS waiter_inst, w.sid AS waiter_sid, w.serial# AS waiter_serial,
       ROUND(w.wait_time_micro/1e6) AS wait_seconds, w.event,
       w.module AS waiter_module, w.client_identifier AS waiter_ebs_user,
       wr.request_id AS waiter_request_id,
       w.final_blocking_instance AS blocker_inst, w.final_blocking_session AS blocker_sid,
       b.serial# AS blocker_serial, b.status AS blocker_status,
       b.last_call_et AS blocker_seconds_since_last_call,
       b.module AS blocker_module, b.client_identifier AS blocker_ebs_user, b.machine AS blocker_machine,
       br.request_id AS blocker_request_id,
       o.owner AS locked_owner, o.object_name AS locked_object
FROM gv$session w
LEFT JOIN gv$session b ON b.inst_id = w.final_blocking_instance AND b.sid = w.final_blocking_session
LEFT JOIN fnd_concurrent_requests wr ON wr.oracle_session_id = w.audsid AND wr.phase_code = 'R'
LEFT JOIN fnd_concurrent_requests br ON br.oracle_session_id = b.audsid AND br.phase_code = 'R'
LEFT JOIN dba_objects o ON o.object_id = w.row_wait_obj#
WHERE w.blocking_session IS NOT NULL
AND w.wait_time_micro/1e6 >= :min_wait_seconds
ORDER BY w.wait_time_micro DESC""",

"runaway": """
WITH running AS (
  SELECT r.request_id, r.program_application_id, r.concurrent_program_id, r.requested_by,
         r.actual_start_date, r.oracle_session_id, r.argument_text,
         (SYSDATE - r.actual_start_date)*1440 AS elapsed_min
  FROM fnd_concurrent_requests r
  WHERE r.phase_code = 'R' AND r.actual_start_date IS NOT NULL
), hist AS (
  SELECT h.program_application_id, h.concurrent_program_id, COUNT(*) AS past_runs,
         MEDIAN((h.actual_completion_date - h.actual_start_date)*1440) AS median_min
  FROM fnd_concurrent_requests h
  WHERE h.phase_code = 'C' AND h.status_code IN ('C','G')
  AND h.actual_start_date >= SYSDATE - :history_days
  AND h.actual_completion_date IS NOT NULL
  AND (h.program_application_id, h.concurrent_program_id) IN
      (SELECT program_application_id, concurrent_program_id FROM running)
  GROUP BY h.program_application_id, h.concurrent_program_id
), sess AS (
  SELECT s.audsid, s.inst_id, s.sid, s.serial#, s.event, s.sql_id, s.final_blocking_session
  FROM gv$session s
  WHERE s.type = 'USER'
  AND NOT EXISTS (SELECT 1 FROM gv$px_session p
                  WHERE p.inst_id = s.inst_id AND p.sid = s.sid AND p.sid <> p.qcsid)
)
SELECT r.request_id, p.concurrent_program_name AS program, p.user_concurrent_program_name AS program_name,
       u.user_name AS requested_by, r.actual_start_date, ROUND(r.elapsed_min,1) AS elapsed_minutes,
       ROUND(h.median_min,1) AS usual_minutes, NVL(h.past_runs,0) AS past_runs, r.argument_text,
       s.inst_id, s.sid, s.serial# AS serial_no, s.event, s.sql_id, s.final_blocking_session AS blocked_by_sid
FROM running r
JOIN fnd_concurrent_programs_vl p ON p.application_id = r.program_application_id
                                 AND p.concurrent_program_id = r.concurrent_program_id
LEFT JOIN fnd_user u ON u.user_id = r.requested_by
LEFT JOIN hist h ON h.program_application_id = r.program_application_id
                AND h.concurrent_program_id = r.concurrent_program_id
LEFT JOIN sess s ON s.audsid = r.oracle_session_id
WHERE r.elapsed_min >= :min_minutes
AND (h.median_min IS NULL OR r.elapsed_min > :multiplier * h.median_min)
ORDER BY r.elapsed_min DESC""",
}


@tool(mcp)
def blocking_locks(db, min_wait_seconds: int = 30) -> dict:
    """List sessions blocked by another session, the final blocker, the locked object,
    and the concurrent request ID on each side when there is one."""
    return {"blocking": table(db.query(SQL["blocking"], min_wait_seconds=min_wait_seconds))}


@tool(mcp)
def runaway_requests(db, min_minutes: int = 30, multiplier: float = 2.0, history_days: int = 60) -> dict:
    """List running concurrent requests that have run at least min_minutes AND longer than
    multiplier x their usual (median) run time. Programs with no history are included, with past_runs = 0."""
    return {"runaway": table(db.query(SQL["runaway"], min_minutes=min_minutes, multiplier=multiplier,
                                      history_days=history_days)),
            "note": "usual_minutes covers all runs of the program, whatever their parameters."}


if __name__ == "__main__":
    mcp.run()
