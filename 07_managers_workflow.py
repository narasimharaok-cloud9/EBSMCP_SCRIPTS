"""Scenario 7: Detect stuck concurrent or interface managers, workflow mailer failures and WF_DEFERRED backlog."""
from mcp.server import MCPServer
from ebs_common import tool, table

mcp = MCPServer("ebs-dba-07-managers-workflow")

SQL = {
"managers": """
WITH pend AS (
  SELECT w.queue_application_id, w.concurrent_queue_id, COUNT(*) AS pending_requests,
         MIN(w.requested_start_date) AS oldest_due
  FROM fnd_concurrent_worker_requests w
  WHERE w.phase_code = 'P' AND w.hold_flag <> 'Y' AND w.requested_start_date <= SYSDATE
  GROUP BY w.queue_application_id, w.concurrent_queue_id
)
SELECT q.concurrent_queue_name AS manager, q.user_concurrent_queue_name AS manager_name, q.target_node,
       q.max_processes AS target_processes, q.running_processes AS actual_processes, q.control_code,
       NVL(p.pending_requests,0) AS pending_requests, p.oldest_due,
       ROUND((SYSDATE - p.oldest_due)*1440) AS oldest_wait_minutes
FROM fnd_concurrent_queues_vl q
LEFT JOIN pend p ON p.queue_application_id = q.application_id AND p.concurrent_queue_id = q.concurrent_queue_id
WHERE q.enabled_flag = 'Y'
AND (q.running_processes < q.max_processes OR p.oldest_due < SYSDATE - :wait_minutes/1440)
ORDER BY pending_requests DESC, q.concurrent_queue_name""",
"icm": """
SELECT q.concurrent_queue_name AS manager, q.max_processes AS target_processes, q.running_processes AS actual_processes
FROM fnd_concurrent_queues_vl q WHERE q.concurrent_queue_name = 'FNDICM'""",
"components": """
SELECT component_name, component_type, startup_mode, component_status, component_status_info, last_update_date
FROM fnd_svc_components WHERE component_type LIKE 'WF%'
ORDER BY CASE component_status WHEN 'RUNNING' THEN 1 ELSE 0 END, component_name""",
"wf_deferred": """
SELECT msg_state, COUNT(*) AS messages, MIN(enq_time) AS oldest FROM applsys.aq$wf_deferred
GROUP BY msg_state ORDER BY msg_state""",
"wf_notification_out": """
SELECT msg_state, COUNT(*) AS messages, MIN(enq_time) AS oldest FROM applsys.aq$wf_notification_out
GROUP BY msg_state ORDER BY msg_state""",
"mail_status": """
SELECT mail_status, COUNT(*) AS notifications, MIN(begin_date) AS oldest FROM wf_notifications
WHERE status = 'OPEN' AND mail_status IN ('MAIL','FAILED','ERROR') AND begin_date >= SYSDATE - :days
GROUP BY mail_status ORDER BY mail_status""",
}


@tool(mcp)
def manager_problems(db, wait_minutes: int = 15) -> dict:
    """Enabled concurrent, transaction and interface managers that have fewer processes than their target,
    or whose oldest due request has waited longer than wait_minutes."""
    return {"internal_manager": db.query(SQL["icm"])[0],
            "problems": table(db.query(SQL["managers"], wait_minutes=wait_minutes)),
            "note": "A request that several managers can run is counted under each of them. "
                    "Actual process counts are maintained by the Internal Manager and are stale if it is down."}


@tool(mcp)
def workflow_health(db, days: int = 7) -> dict:
    """Workflow mailer and agent listener status, WF_DEFERRED and outbound mail backlog, and unsent notifications."""
    comps, cut = db.query(SQL["components"])
    return {"not_running": [c for c in comps if c["component_status"] != "RUNNING"], "all_components": table((comps, cut)),
            "wf_deferred": db.query(SQL["wf_deferred"])[0], "wf_notification_out": db.query(SQL["wf_notification_out"])[0],
            "unsent_notifications": db.query(SQL["mail_status"], days=days)[0],
            "note": "READY messages are waiting to be processed. Components with a manual or on-demand startup mode may be stopped on purpose."}


if __name__ == "__main__":
    mcp.run()
