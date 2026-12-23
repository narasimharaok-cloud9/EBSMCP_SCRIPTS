# EBS R12.2 DBA: MCP scripts

One MCP script per DBA scenario in the baseline.

| # | Script | Tools |
|---|---|---|
| 1 | `01_locks_runaway_requests.py` | `blocking_locks`, `runaway_requests` |
| 2 | `02_close_eta.py` | `find_program`, `close_eta` |
| 3 | `03_compare_closes.py` | `compare_close_runtimes`, `compare_sql_plans` (AWR) |
| 4 | `04_patching_readiness.py` | `adop_status`, `invalid_objects`, `patch_level`, `space_headroom` |
| 5 | `05_change_freeze.py` | `check_freeze`, `check_proposed_window` |
| 6 | `06_output_failures.py` | `failed_outputs`, `log_locations`, `opp_health` |
| 7 | `07_managers_workflow.py` | `manager_problems`, `workflow_health` |
| 8 | `08_clone_check.py` | `check_clone` (run on the clone) |
| 9 (A) | `09_submit_request.py` | `prepare_rerun`, `prepare_submit`, `request_status` |

Supporting files: `ebs_common.py` (connection, limits, masking, audit), `09_approve_and_submit.py`
(human approval), `check_setup.py`, `grants.sql`, `config.example.json`, `mcp.example.json`.

## Setup (non-production first)
1. Python 3.10 or later: `pip install -r requirements.txt`
2. Review `grants.sql`, then run it: `sqlplus /nolog @grants.sql`. It creates the read-only account `XXMCP_RO`.
3. Set `EBS_DB_USER`, `EBS_DB_PASSWORD` and `EBS_DB_DSN` (`host:port/service`, the run edition service).
4. Copy `config.example.json` to `config.json` and fill it in (below).
5. Run `python check_setup.py`. It checks every SQL statement against your instance without running it. Fix any FAIL before use.
   The two AWR statements in script 3 fail unless you granted them.
6. Add the scripts you want from `mcp.example.json` to your MCP client, with the real path. The `${...}` values are read from environment variables, which Claude Code supports; other clients may need the variables set another way.

## config.json
All dates are `YYYY-MM-DD HH:MM` in the database server's time. The values below only show the format.

```json
{
  "close_steps": [
    {"name": "Step A", "application": "APP_SHORT_NAME", "program": "PROGRAM_SHORT_NAME", "expected_runs": 1, "depends_on": []},
    {"name": "Step B", "application": "APP_SHORT_NAME", "program": "PROGRAM_SHORT_NAME", "expected_runs": 3, "depends_on": ["Step A"]}
  ],
  "closes": [{"period": "PERIOD", "start": "YYYY-MM-DD HH:MM", "end": "YYYY-MM-DD HH:MM"}],
  "planned_changes": [{"name": "Patch cycle", "type": "cutover", "start": "YYYY-MM-DD HH:MM", "end": "YYYY-MM-DD HH:MM"}],
  "production": {"database_names": ["PRODDB"], "identifiers": ["prod-host.example.com", "bank-host.example.com"]},
  "allowed_request_programs": ["APP_SHORT_NAME/PROGRAM_SHORT_NAME"]
}
```

- `close_steps` (scripts 2, 3): get the short names with `find_program`. `expected_runs` is how many successful runs
  finish the step, for example one per operating unit. Optional `argument_contains` limits a step to matching parameters.
- `closes` (3, 5): this close and earlier ones.
- `planned_changes` (5): EBS does not store these dates.
- `production` (8): production database names, host names and domains, plus the bank and payment hosts production uses.
- `allowed_request_programs` (9): empty means no program can be submitted.

## Optional settings
| Variable | Default | Use |
|---|---|---|
| `EBS_MAX_ROWS` | 200 | Rows returned per query |
| `EBS_QUERY_TIMEOUT_SECONDS` | 60 | Limit per database call |
| `EBS_AUDIT_LOG` | `audit.log` | Audit file |
| `EBS_MCP_CONFIG` | `config.json` | Config file |
| `EBS_APPROVAL_DIR` | `approvals` | Prepared requests |
| `EBS_DIAGNOSTICS_PACK_LICENSED` | off | `Y` allows AWR in script 3 |
| `ORACLE_CLIENT_LIB_DIR` | off | Oracle client folder, if the database requires native network encryption |

## Safety
- Scripts 1 to 9 use a read-only account and a read-only transaction. They refuse APPS, SYS, SYSTEM and APPLSYS.
- There is no free-form SQL tool. Every call goes to the audit log.
- Long digit runs in request arguments and messages are masked; passwords in clone settings are hidden.
- Each call opens a new connection, so it always uses the current run edition after an ADOP cutover.

## Scenario 9: how approval works
1. The AI client prepares the request. Nothing is submitted, and it holds no write access.
2. A person runs `python 09_approve_and_submit.py <approval_id>`, reads the details and types the database name.
3. The person enters their EBS user and a database login that may execute `FND_GLOBAL` and `FND_REQUEST`.
4. The script checks that the user holds the responsibility and that its request group includes the program, then submits.
   A program that is only in the group through a request set is refused.

Prepared files in `approvals` contain the unmasked arguments. Keep that folder private. An approval expires after 24 hours and works once.
