# EBS R12.2 Month-end close: MCP scripts

One MCP script per scenario in the baseline (35 to 39). All are read-only. Scenario 38 has a human approval step.

| # | Script | Tools |
|---|---|---|
| 35 | `35_close_readiness.py` | `readiness_brief` |
| 36 | `36_close_sequence.py` | `close_sequence`, `close_blockers` |
| 37 | `37_subledger_reconciliation.py` | `reconcile_subledgers`, `account_differences`, `accounting_exceptions` |
| 38 (A) | `38_accruals_reversals.py` | `accrual_candidates`, `reversal_candidates`, `prepare_accrual_journal` |
| 39 | `39_exchange_rates.py` | `missing_rates`, `documents_without_rate` |

Every script also has `my_access`, which lists the operating units, ledgers and inventory organizations it can read.

Supporting files: `ebs_common.py` (connection, limits, masking, audit), `close_common.py` (EBS security), `close_checks.py`
(the 31 close checks used by 35 and 36), `38_approve_and_create_journal.py` (human approval), `check_setup.py`,
`grants_month_end.sql`, `owners.example.json`, `mcp.example.json`.

## Setup (non-production first)
1. Python 3.10 or later: `pip install -r requirements.txt`
2. Review `grants_month_end.sql`, then run it: `sqlplus /nolog @grants_month_end.sql`. It creates the account `XXMCP_CLOSE_RO`.
3. Set `EBS_DB_USER`, `EBS_DB_PASSWORD`, `EBS_DB_DSN` (`host:port/service`, the run edition service),
   `EBS_APP_USER` (EBS user name) and `EBS_RESPONSIBILITY_KEY` (the responsibility key, not its display name).
4. Run `python check_setup.py`. It checks every SQL statement without running it, and shows what the responsibility can access.
   Fix any FAIL before use. A failing check in `close_checks` for a module you do not use is reported as not checked.
5. Optional: copy `owners.example.json` to `owners.json` and enter who is responsible for each module.
6. Add the scripts from `mcp.example.json` to your MCP client, with the real path. It reads the `${...}` values from environment
   variables, which Claude Code supports; other clients may need them set another way.
7. Run them for a period that is already closed and compare with EBS before relying on them.

## How the checks work
- Each check in 35 and 36 is either **required** (clear it before closing) or for **review**.
- Module order: Payables, Purchasing, Order Management (no period of its own), Inventory, Projects, Receivables, Assets, General Ledger.
- Payables comes before Purchasing, Inventory, Projects and Assets; Purchasing before Inventory; Projects before Receivables; General Ledger last.
- If the responsibility cannot see every operating unit or inventory organization of the ledger, the result says it is incomplete.
- A check that cannot run is listed under `not_checked`. It is never shown as clear.

## Scenario 38: how approval works
1. The AI client finds candidates and prepares a journal. Nothing is created, and it holds no write access.
   Preparing is off until `EBS_JOURNAL_SOURCE` is set to a journal source name.
2. A person runs `python 38_approve_and_create_journal.py <approval_id>`, reads the journal and types the database name.
3. The person enters their EBS user, their GL responsibility key and a database login that may insert into `GL_INTERFACE`.
4. The script checks that the period is still open, the journal balances and the responsibility can write to the ledger.
   It then places the journal in the GL interface, marked to reverse in the period you chose.
5. In EBS, a person runs Journal Import, then reviews, approves and posts the journal as usual.

An approval expires after 24 hours and works once. **Do not use a receipt accrual journal together with the Receipt Accruals - Period-End program.**

## Security
- Each script runs as one EBS user and responsibility, limited to its operating units (MO profiles), ledgers (GL: Data Access Set or
  GL Ledger Name) and inventory organizations (Organization Access).
- One responsibility can show several modules together. Give these scripts only to people who may see all of it.
- Data access sets limited to some segment values are refused. Flexfield segment value security rules are NOT applied.
- `entered_by` shows the EBS user name of whoever entered an item. No other employee details are returned.
- Only fixed queries, in a read-only transaction. APPS, SYS, SYSTEM and APPLSYS are refused. Every call is in the audit log.
- No script closes a period, reverses a journal or posts a journal.

## Optional settings
| Variable | Default | Use |
|---|---|---|
| `EBS_MAX_ROWS` | 200 | Rows returned per list; the true total is always shown |
| `EBS_QUERY_TIMEOUT_SECONDS` | 60 | Limit per database call. Raise it if a check times out |
| `EBS_AUDIT_LOG` | `audit.log` | Audit file |
| `EBS_OWNERS_FILE` | `owners.json` | Module owners for script 35 |
| `EBS_JOURNAL_SOURCE` | off | Journal source for script 38 |
| `EBS_APPROVAL_DIR` | `approvals` | Prepared journals for script 38. Keep it private |
| `ORACLE_CLIENT_LIB_DIR` | off | Oracle client folder, if the database requires native network encryption |

## Known limits
- 36 does not check Shop Floor Management or Landed Cost pending transactions, or Cash Management.
- 37 compares the period's activity, not ending balances.
- 38 uses current received and billed totals, before tax. It does not cover ledgers with average balances.
- 39 checks currencies used in AP and AR, foreign currency GL balances, and recently translated currencies.
