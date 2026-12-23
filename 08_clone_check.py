"""Scenario 8: Confirm that a clone's payment, email and bank interfaces don't point to production."""
import re
import oracledb
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import tool, load_config

mcp = MCPServer("ebs-dba-08-clone-check")

# Each scan returns item + value rows containing the production identifier in :ident (lower case)
SQL = {
"payment_transmission": """
SELECT 'transmission config '||v.transmit_configuration_id||' / '||v.transmit_parameter_code AS item,
       v.transmit_varchar2_value AS value
FROM iby_transmit_values v WHERE INSTR(LOWER(v.transmit_varchar2_value), :ident) > 0""",
"payment_systems": """
SELECT 'payment system '||b.name AS item, b.baseurl AS value
FROM iby_bepinfo b WHERE INSTR(LOWER(b.baseurl), :ident) > 0""",
"workflow_mailer": """
SELECT c.component_name||' / '||p.parameter_name AS item, v.parameter_value AS value
FROM fnd_svc_comp_param_vals v
JOIN fnd_svc_comp_params_b p ON p.parameter_id = v.parameter_id
JOIN fnd_svc_components c ON c.component_id = v.component_id
WHERE INSTR(LOWER(v.parameter_value), :ident) > 0""",
"profile_options": """
SELECT o.user_profile_option_name||' (level '||v.level_id||')' AS item, v.profile_option_value AS value
FROM fnd_profile_option_values v
JOIN fnd_profile_options_vl o ON o.profile_option_id = v.profile_option_id AND o.application_id = v.application_id
WHERE INSTR(LOWER(v.profile_option_value), :ident) > 0""",
"database_links": """
SELECT owner||'.'||db_link AS item, host AS value FROM dba_db_links WHERE INSTR(LOWER(host), :ident) > 0""",
"directories": """
SELECT directory_name AS item, directory_path AS value FROM dba_directories
WHERE INSTR(LOWER(directory_path), :ident) > 0""",
"application_nodes": """
SELECT node_name AS item, host||' '||domain||' '||webhost AS value FROM fnd_nodes
WHERE INSTR(LOWER(node_name||' '||host||' '||domain||' '||webhost), :ident) > 0""",
"pending_requests": """
SELECT 'request '||r.request_id AS item, r.argument_text AS value FROM fnd_concurrent_requests r
WHERE r.phase_code = 'P' AND INSTR(LOWER(r.argument_text), :ident) > 0""",
"mailer_settings": """
SELECT c.component_name, c.component_status, p.parameter_name, v.parameter_value
FROM fnd_svc_comp_param_vals v
JOIN fnd_svc_comp_params_b p ON p.parameter_id = v.parameter_id
JOIN fnd_svc_components c ON c.component_id = v.component_id
WHERE c.component_type = 'WF_MAILER' AND p.parameter_name IN ('OUTBOUND_SERVER','INBOUND_SERVER','REPLYTO','TEST_ADDRESS')
ORDER BY c.component_name, p.parameter_name""",
}
SCANS = [k for k in SQL if k != "mailer_settings"]


def safe_value(item, value):
    if re.search(r"PASS|PWD|SECRET|TOKEN|CREDENTIAL|PRIVATE", item, re.I):
        return "(hidden)"
    value = re.sub(r"(://[^/@\s:]+:)[^@\s]+@", r"\1****@", str(value))        # user:password@host in URLs
    value = re.sub(r"((?:pass(?:word|wd)?|pwd|secret|token)\s*=\s*)[^\s;&]+", r"\1****", value, flags=re.I)
    return re.sub(r"\d(?:[ -]?\d){8,}", "****", value)[:300]


def check_target(database_name, container, prod):
    names = {n.upper() for n in prod.get("database_names") or []}
    ids = [i.strip().lower() for i in prod.get("identifiers") or [] if i.strip()]
    if not names or not ids:
        raise ToolError("Fill in production.database_names and production.identifiers in config.json first.")
    if any(len(i) < 4 for i in ids):
        raise ToolError("Each production identifier must have at least 4 characters, to avoid false matches.")
    if (database_name or "").upper() in names or (container or "").upper() in names:
        raise ToolError(f"This connection is to production ({database_name}). Run this check on the clone.")
    return ids


def scan(db, name, ids):
    found, cut = [], False
    try:
        for ident in ids:
            rows, more = db.query(SQL[name], ident=ident)
            cut = cut or more
            found += [{"identifier": ident, "item": r["item"], "value": safe_value(r["item"], r["value"])} for r in rows]
    except oracledb.Error as e:
        return {"result": "NOT_CHECKED", "error": str(e)}
    return {"result": "FOUND" if found else "NONE_FOUND", "matches": found, "more_rows_exist": cut}


@tool(mcp)
def check_clone(db) -> dict:
    """Run on a clone. Search payment, mailer, profile, DB link, directory, node and scheduled-request settings
    for the production host names and domains listed in config.json."""
    ids = check_target(db.identity["database_name"], db.identity["container"], load_config().get("production") or {})
    results = {n: scan(db, n, ids) for n in SCANS}
    try:
        mailer = [{**r, "parameter_value": safe_value(r["parameter_name"], r["parameter_value"])}
                  for r in db.query(SQL["mailer_settings"])[0]]
    except oracledb.Error as e:
        mailer = {"result": "NOT_CHECKED", "error": str(e)}
    states = {r["result"] for r in results.values()}
    overall = "PRODUCTION_REFERENCES_FOUND" if "FOUND" in states else \
              "INCOMPLETE" if "NOT_CHECKED" in states or isinstance(mailer, dict) else "NO_REFERENCES_FOUND"
    return {"overall": overall, "identifiers_searched": ids, "not_checked": [n for n, r in results.items() if r["result"] == "NOT_CHECKED"],
            "checks": results, "mailer_settings": mailer,
            "note": "Only the listed identifiers are searched, so also list the bank and payment gateway hosts used by production. "
                    "Not covered: files on the application tier (AutoConfig context file, bursting control files, bank scripts, cron). "
                    "Before starting the mailer, confirm TEST_ADDRESS is set to a safe mailbox."}


if __name__ == "__main__":
    mcp.run()
