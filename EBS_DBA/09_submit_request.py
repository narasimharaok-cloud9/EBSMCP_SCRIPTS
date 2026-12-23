"""Scenario 9 (A): Submit or rerun a concurrent request, with human approval.

This MCP script can only PREPARE a request. It has no write access.
A person submits it by running 09_approve_and_submit.py in a terminal.
"""
import json
import os
import uuid
from pathlib import Path
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import HERE, tool, label_status, load_config, mask_text

mcp = MCPServer("ebs-dba-09-submit-request")

SQL = {
"original": """
SELECT r.*, a.application_short_name AS x_application, p.concurrent_program_name AS x_program,
       u.user_name AS x_user_name, resp.responsibility_key AS x_responsibility_key
FROM fnd_concurrent_requests r
JOIN fnd_concurrent_programs_vl p ON p.application_id = r.program_application_id
                                 AND p.concurrent_program_id = r.concurrent_program_id
JOIN fnd_application a ON a.application_id = p.application_id
LEFT JOIN fnd_user u ON u.user_id = r.requested_by
LEFT JOIN fnd_responsibility resp ON resp.responsibility_id = r.responsibility_id
                                 AND resp.application_id = r.responsibility_application_id
WHERE r.request_id = :request_id""",
"program": """
SELECT p.user_concurrent_program_name AS program_name, p.enabled_flag
FROM fnd_concurrent_programs_vl p JOIN fnd_application a ON a.application_id = p.application_id
WHERE a.application_short_name = :application AND p.concurrent_program_name = :program""",
"active_same": """
SELECT r.request_id, r.phase_code, r.status_code
FROM fnd_concurrent_requests r
JOIN fnd_concurrent_programs_vl p ON p.application_id = r.program_application_id
                                 AND p.concurrent_program_id = r.concurrent_program_id
JOIN fnd_application a ON a.application_id = p.application_id
WHERE a.application_short_name = :application AND p.concurrent_program_name = :program
AND r.phase_code IN ('P','R') ORDER BY r.request_id DESC""",
"output_options": "SELECT COUNT(*) AS n FROM fnd_conc_pp_actions WHERE concurrent_request_id = :request_id",
"status": """
SELECT r.request_id, r.phase_code, r.status_code, r.requested_start_date, r.actual_start_date,
       r.actual_completion_date, r.completion_text, r.logfile_node_name, r.logfile_name
FROM fnd_concurrent_requests r WHERE r.request_id = :request_id""",
}
MAX_ARGS = 25   # arguments held on fnd_concurrent_requests itself


def approval_dir():
    d = Path(os.environ.get("EBS_APPROVAL_DIR") or HERE / "approvals")
    d.mkdir(parents=True, exist_ok=True)
    return d


def check_allowed(cfg, application, program):
    if f"{application}/{program}" not in (cfg.get("allowed_request_programs") or []):
        raise ToolError(f"{application}/{program} is not in allowed_request_programs in config.json.")


def prepare(db, application, program, arguments, responsibility_key, org_id, reason, warnings, original=None):
    check_allowed(load_config(), application, program)
    if not reason.strip():
        raise ToolError("A reason is required.")
    if len(arguments) > MAX_ARGS:
        raise ToolError(f"Programs with more than {MAX_ARGS} arguments are not supported.")
    prog = db.query(SQL["program"], application=application, program=program)[0]
    if not prog or prog[0]["enabled_flag"] != "Y":
        raise ToolError(f"Program {application}/{program} does not exist or is disabled.")
    active = db.query(SQL["active_same"], application=application, program=program)[0]
    if active:
        warnings.append(f"This program already has pending or running requests: {[r['request_id'] for r in active]}")
    pid = uuid.uuid4().hex[:8]
    item = {"id": pid, "created": str(db.identity["as_of"]), "database": db.identity["database_name"],
            "container": db.identity["container"], "application": application, "program": program,
            "program_name": prog[0]["program_name"], "arguments": arguments, "responsibility_key": responsibility_key,
            "org_id": org_id, "reason": reason, "rerun_of": original, "warnings": warnings}
    path = approval_dir() / f"{pid}.pending.json"
    path.write_text(json.dumps(item, indent=2), encoding="utf-8")
    os.chmod(path, 0o600)
    return {"result": "PREPARED, NOT SUBMITTED", "approval_id": pid,
            "request": {**item, "arguments": [mask_text(a) for a in arguments]},
            "next_step": f"A person must run: python 09_approve_and_submit.py {pid}"}


@tool(mcp)
def prepare_rerun(db, request_id: int, reason: str) -> dict:
    """Prepare a rerun of a completed request with the same arguments, responsibility and operating unit.
    Nothing is submitted until a person approves it in a terminal."""
    rows = db.query(SQL["original"], request_id=request_id)[0]
    if not rows:
        raise ToolError(f"Request {request_id} not found. It may have been purged.")
    r = rows[0]
    if r["phase_code"] != "C":
        raise ToolError(f"Request {request_id} is still {r['phase_code']}. Only completed requests can be rerun.")
    if not r["x_responsibility_key"]:
        raise ToolError("The responsibility of the original request was not found.")
    n = int(r["number_of_arguments"] or 0)
    if n > MAX_ARGS:
        raise ToolError(f"Request {request_id} has {n} arguments; more than {MAX_ARGS} is not supported.")
    args = ["" if r[f"argument{i}"] is None else str(r[f"argument{i}"]) for i in range(1, n + 1)]
    warnings = [f"Original was submitted by {r['x_user_name']}. The rerun will belong to the approver."]
    if r["status_code"] in ("C", "G"):
        warnings.append("The original completed successfully or with a warning. Check that a rerun will not process data twice.")
    if db.query(SQL["output_options"], request_id=request_id)[0][0]["n"]:
        warnings.append("The original had template, print or delivery options. These are NOT copied to the rerun.")
    return prepare(db, r["x_application"], r["x_program"], args, r["x_responsibility_key"],
                   r["org_id"], reason, warnings, original=request_id)


@tool(mcp)
def prepare_submit(db, application: str, program: str, responsibility_key: str, arguments: list[str], reason: str,
                   org_id: int | None = None) -> dict:
    """Prepare a new concurrent request. Arguments must be in the program's parameter order, "" for an empty one.
    Nothing is submitted until a person approves it in a terminal."""
    return prepare(db, application, program, arguments, responsibility_key, org_id, reason, [])


@tool(mcp)
def request_status(db, request_id: int) -> dict:
    """Current status of a concurrent request."""
    rows = label_status(db.query(SQL["status"], request_id=request_id)[0])
    if not rows:
        raise ToolError(f"Request {request_id} not found.")
    return {"request": rows[0]}


if __name__ == "__main__":
    mcp.run()
