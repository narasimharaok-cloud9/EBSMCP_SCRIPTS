"""Scenario 50: Review segregation-of-duties conflicts, end-dated employees with access, and setup changes during close."""
import json
import os
import re

import oracledb
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import HERE, max_rows, tool
from access_common import access, add_access_tool, date_range

mcp = MCPServer("ebs-audit-50-access-setup")
ACCESS = access("SQLAP")
add_access_tool(mcp, ACCESS)

ACTIVE = "SYSDATE BETWEEN NVL({0}.start_date, SYSDATE) AND NVL({0}.end_date, SYSDATE)"
SQL = {
"find_functions": """
SELECT f.function_name, f.user_function_name, f.type, COUNT(*) OVER () AS total_rows FROM fnd_form_functions_vl f
WHERE UPPER(f.function_name) LIKE '%'||UPPER(:search_text)||'%' OR UPPER(f.user_function_name) LIKE '%'||UPPER(:search_text)||'%'
ORDER BY f.user_function_name""",
"known_functions": "SELECT f.function_name FROM fnd_form_functions f WHERE f.function_name IN (:functions)",
# Functions each active user can open, after the responsibility's function and menu exclusions
"access": f"""
SELECT DISTINCT u.user_name, r.responsibility_name, f.function_name
FROM fnd_user u
JOIN fnd_user_resp_groups g ON g.user_id = u.user_id AND {ACTIVE.format('g')}
JOIN fnd_responsibility_vl r ON r.responsibility_id = g.responsibility_id AND r.application_id = g.responsibility_application_id AND {ACTIVE.format('r')}
JOIN fnd_compiled_menu_functions m ON m.menu_id = r.menu_id AND m.grant_flag = 'Y'
JOIN fnd_form_functions f ON f.function_id = m.function_id
WHERE f.function_name IN (:functions) AND {ACTIVE.format('u')}
AND NOT EXISTS (SELECT 1 FROM fnd_resp_functions x WHERE x.responsibility_id = r.responsibility_id AND x.application_id = r.application_id
                AND x.rule_type = 'F' AND x.action_id = f.function_id)
AND NOT EXISTS (SELECT 1 FROM fnd_resp_functions x JOIN fnd_compiled_menu_functions y ON y.menu_id = x.action_id
                WHERE x.responsibility_id = r.responsibility_id AND x.application_id = r.application_id AND x.rule_type = 'M'
                AND y.function_id = f.function_id)""",
"leavers": f"""
SELECT u.user_name, e.left_on, ROUND(SYSDATE - e.left_on) AS days_since_leaving, u.last_logon_date,
       CASE WHEN u.last_logon_date >= e.left_on + 1 THEN 'Y' ELSE 'N' END AS logged_on_after_leaving, x.responsibilities, COUNT(*) OVER () AS total_rows
FROM fnd_user u
JOIN (SELECT w.person_id, MAX(NVL(w.end_on, TO_DATE('4712-12-31','YYYY-MM-DD'))) AS left_on FROM (
        SELECT s.person_id, s.actual_termination_date AS end_on FROM per_periods_of_service s
        UNION ALL
        SELECT c.person_id, c.actual_termination_date FROM per_periods_of_placement c) w
      GROUP BY w.person_id) e ON e.person_id = u.employee_id
JOIN (SELECT g.user_id, COUNT(*) AS responsibilities FROM fnd_user_resp_groups g WHERE {ACTIVE.format('g')} GROUP BY g.user_id) x ON x.user_id = u.user_id
WHERE {ACTIVE.format('u')} AND e.left_on < TRUNC(SYSDATE)
ORDER BY CASE WHEN u.last_logon_date >= e.left_on + 1 THEN 0 ELSE 1 END, e.left_on""",
}
# Setup areas: each returns item, detail, changed_on, changed_by
CHANGES = {
"profile_options": """
SELECT o.user_profile_option_name AS item, CASE v.level_id WHEN 10001 THEN 'site' WHEN 10002 THEN 'application' WHEN 10003 THEN 'responsibility'
       WHEN 10004 THEN 'user' ELSE 'other' END||' level, value hidden' AS detail, v.last_update_date AS changed_on, v.last_updated_by AS changed_by
FROM fnd_profile_option_values v JOIN fnd_profile_options_vl o ON o.profile_option_id = v.profile_option_id AND o.application_id = v.application_id
WHERE v.level_id <> 10004 AND v.last_update_date >= :date_from AND v.last_update_date < CAST(:date_to AS DATE) + 1""",
"responsibilities_given_or_changed": """
SELECT u.user_name AS item, r.responsibility_name AS detail, g.last_update_date AS changed_on, g.last_updated_by AS changed_by
FROM fnd_user_resp_groups_direct g JOIN fnd_user u ON u.user_id = g.user_id
JOIN fnd_responsibility_vl r ON r.responsibility_id = g.responsibility_id AND r.application_id = g.responsibility_application_id
WHERE g.last_update_date >= :date_from AND g.last_update_date < CAST(:date_to AS DATE) + 1""",
"responsibility_definitions": """
SELECT r.responsibility_name AS item, 'Responsibility definition' AS detail, r.last_update_date AS changed_on, r.last_updated_by AS changed_by
FROM fnd_responsibility_vl r WHERE r.last_update_date >= :date_from AND r.last_update_date < CAST(:date_to AS DATE) + 1""",
"po_approval_limits": """
SELECT g.control_group_name AS item, 'Limit now '||r.amount_limit AS detail, r.last_update_date AS changed_on, r.last_updated_by AS changed_by
FROM po_control_rules r JOIN po_control_groups_all g ON g.control_group_id = r.control_group_id
WHERE g.org_id IN (:orgs) AND r.last_update_date >= :date_from AND r.last_update_date < CAST(:date_to AS DATE) + 1""",
"journal_approval_limits": """
SELECT 'Journal authorization limit' AS item, 'Limit now '||l.authorization_limit AS detail, l.last_update_date AS changed_on, l.last_updated_by AS changed_by
FROM gl_authorization_limits l WHERE l.ledger_id IN (:ledgers) AND l.last_update_date >= :date_from AND l.last_update_date < CAST(:date_to AS DATE) + 1""",
"ledger_setup": """
SELECT g.name AS item, 'Ledger options' AS detail, g.last_update_date AS changed_on, g.last_updated_by AS changed_by
FROM gl_ledgers g WHERE g.ledger_id IN (:ledgers) AND g.last_update_date >= :date_from AND g.last_update_date < CAST(:date_to AS DATE) + 1""",
"accounting_periods": """
SELECT a.application_name||' '||p.period_name AS item, 'Status now '||p.closing_status AS detail, p.last_update_date AS changed_on, p.last_updated_by AS changed_by
FROM gl_period_statuses p JOIN fnd_application_vl a ON a.application_id = p.application_id
WHERE p.ledger_id IN (:ledgers) AND p.application_id IN (101,200,201,222) AND p.last_update_date >= :date_from
AND p.last_update_date < CAST(:date_to AS DATE) + 1""",
"payables_options": """
SELECT h.name AS item, 'Payables options' AS detail, p.last_update_date AS changed_on, p.last_updated_by AS changed_by
FROM ap_system_parameters_all p JOIN hr_operating_units h ON h.organization_id = p.org_id
WHERE p.org_id IN (:orgs) AND p.last_update_date >= :date_from AND p.last_update_date < CAST(:date_to AS DATE) + 1""",
"invoice_tolerances": """
SELECT t.tolerance_name AS item, 'Invoice tolerance template' AS detail, t.last_update_date AS changed_on, t.last_updated_by AS changed_by
FROM ap_tolerance_templates t WHERE t.last_update_date >= :date_from AND t.last_update_date < CAST(:date_to AS DATE) + 1""",
"subledger_accounting_rules": """
SELECT a.application_name||' '||r.product_rule_code AS item, 'Application accounting definition' AS detail, r.last_update_date AS changed_on, r.last_updated_by AS changed_by
FROM xla_product_rules_b r JOIN fnd_application_vl a ON a.application_id = r.application_id
WHERE r.last_update_date >= :date_from AND r.last_update_date < CAST(:date_to AS DATE) + 1""",
}
SQL.update({"change_" + k: "SELECT q.item, q.detail, q.changed_on, u.user_name AS changed_by, COUNT(*) OVER () AS total_rows FROM (" + v
            + ") q LEFT JOIN fnd_user u ON u.user_id = q.changed_by ORDER BY q.changed_on DESC" for k, v in CHANGES.items()})


def load_rules():
    path = os.environ.get("EBS_SOD_RULES") or HERE / "sod_rules.json"
    try:
        with open(path, encoding="utf-8") as f:
            rules = json.load(f)
    except FileNotFoundError:
        rules = []
    if not rules:
        raise ToolError("No segregation-of-duties rules are set. Copy sod_rules.example.json to sod_rules.json and enter your own rules. "
                        "Use find_functions to get the function names.")
    for r in rules:
        if not r.get("name") or not r.get("side_a") or not r.get("side_b"):
            raise ToolError("Each rule in sod_rules.json needs a name, side_a and side_b.")
    return rules


def find_conflicts(rules, rows):
    users = {}
    for r in rows:
        users.setdefault(r["user_name"], {}).setdefault(r["function_name"], set()).add(r["responsibility_name"])
    out = []
    for rule in rules:
        for user, has in users.items():
            a, b = [f for f in rule["side_a"] if f in has], [f for f in rule["side_b"] if f in has]
            if a and b:
                out.append({"rule": rule["name"], "user": user,
                            "side_a": {f: sorted(has[f]) for f in a}, "side_b": {f: sorted(has[f]) for f in b}})
    return out


@tool(mcp, ACCESS)
def find_functions(db, search_text: str) -> dict:
    """Find EBS function names to use in sod_rules.json."""
    return {"functions": db.list(SQL["find_functions"], search_text=search_text)}


@tool(mcp, ACCESS)
def sod_conflicts(db) -> dict:
    """Active users who can open functions on both sides of a segregation-of-duties rule in sod_rules.json, and through which responsibilities."""
    rules = load_rules()
    names = sorted({f for r in rules for f in r["side_a"] + r["side_b"]})
    known = {r["function_name"] for r in db.query(SQL["known_functions"], limit=1000, functions=names)[0]}
    unknown = [n for n in names if n not in known]
    rows, cut = db.query(SQL["access"], limit=200000, functions=names)
    if cut:
        raise ToolError("Too many users and functions to check completely. Use fewer rules.")
    found, n = find_conflicts(rules, rows), max_rows()
    out = {"rules_checked": len(rules), "total": len(found), "conflicts": found[:n],
           "by_rule": {r["name"]: sum(c["rule"] == r["name"] for c in found) for r in rules},
           "note": "Shows access, not use. Query-only functions, access given only through grants or roles (User Management), and compensating controls "
                   "are not considered. Menus must be compiled (Compile Security) for this to be current."}
    if len(found) > n:
        out["warning"] = f"Only the first {n} conflicts are shown."
    if unknown:
        out["incomplete"] = f"These function names do not exist, so rules that use them may miss conflicts: {', '.join(unknown)}"
    return out


@tool(mcp, ACCESS)
def leavers_with_access(db) -> dict:
    """Active EBS users linked to an employee or contingent worker who has left, with active responsibilities. Those who logged on after leaving come first."""
    return {"users": db.list(SQL["leavers"]),
            "note": "Only user names are returned. Users not linked to a person in EBS HR cannot be checked. A leaver with a later or current service period is not listed."}


@tool(mcp, ACCESS)
def setup_changes(db, date_from: str, date_to: str) -> dict:
    """Setup changed in a date range such as the close window ('YYYY-MM-DD'): profile options, access, approval limits, ledger, period, Payables,
    tolerance and accounting rule setup, with who changed it."""
    dates, found, clear, failed = date_range(date_from, date_to), {}, [], {}
    for area in CHANGES:
        sql = SQL["change_" + area]
        try:
            scope = dict(dates)
            if re.search(r":orgs\b", sql):
                scope["orgs"] = db.org_ids()
            if re.search(r":ledgers\b", sql):
                scope["ledgers"] = db.ledger_ids()
            r = db.list(sql, **scope)
        except (oracledb.Error, ToolError) as e:
            failed[area] = str(e).splitlines()[0]
            continue
        if r["total"]:
            found[area] = r
        else:
            clear.append(area)
    return {"changes": found, "no_changes": clear, "not_checked": failed,
            "note": "EBS keeps only the last change of each record, so an earlier change in the window can be hidden by a later one. "
                    "Changes by users such as AUTOINSTALL usually come from patches. User-level profile options are left out."}


if __name__ == "__main__":
    mcp.run()
