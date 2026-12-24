# EBS R12.2 Cross-module tracing: MCP scripts

One MCP script per scenario in the baseline (30 to 34). All are read-only. None needs approval.

| # | Script | Tools |
|---|---|---|
| 30 | `30_procure_to_pay.py` | `trace_procure_to_pay` (start from a requisition, PO, invoice or payment) |
| 31 | `31_order_to_cash.py` | `trace_order_to_cash` (start from an order, AR invoice or receipt) |
| 32 | `32_gl_drill_back.py` | `explain_account_movement`, `drill_to_source` |
| 33 | `33_stuck_approvals.py` | `pending_approvals` |
| 34 | `34_stuck_transactions.py` | `stuck_summary`, `stuck_details` |

Every script also has `my_access`, which lists the operating units, ledgers and inventory organizations it can read.

Supporting files: `ebs_common.py` (connection, limits, masking, audit), `trace_common.py` (EBS security and accounting links),
`check_setup.py`, `grants_tracing.sql`, `mcp.example.json`.

## Setup (non-production first)
1. Python 3.10 or later: `pip install -r requirements.txt`
2. Review `grants_tracing.sql`, then run it: `sqlplus /nolog @grants_tracing.sql`. It creates the account `XXMCP_TRACE_RO`.
3. Set `EBS_DB_USER`, `EBS_DB_PASSWORD`, `EBS_DB_DSN` (`host:port/service`, the run edition service),
   `EBS_APP_USER` (EBS user name) and `EBS_RESPONSIBILITY_KEY` (the responsibility key, not its display name).
4. Run `python check_setup.py`. It checks every SQL statement without running it, and shows what the responsibility can access.
   Fix any FAIL before use. In script 34, a failing check for a module you do not use can be left as it is: it is reported as not checked.
5. Add the scripts from `mcp.example.json` to your MCP client, with the real path. It reads the `${...}` values from environment
   variables, which Claude Code supports; other clients may need them set another way.
6. Trace a few documents you already know and compare with EBS before relying on the results.

## Security
- Each script runs as one EBS user and responsibility. The user must be active and hold the responsibility.
- **These scripts cross modules, so one responsibility can show purchasing, payables, receivables, order and GL data together.**
  Give them only to people who may see all of it.
- Operating units come from the MO profiles, ledgers from GL: Data Access Set (or the GL Ledger Name profile), and inventory
  organizations from Organization Access. A responsibility with no Organization Access restriction can see every inventory organization.
- If the responsibility has no ledger, scripts 30 and 31 still trace the documents and report that accounting was not checked.
- Data access sets limited to some segment values are refused. Flexfield segment value security rules are NOT applied.
- The database account itself can read everything it was granted, so its password must stay with the administrator.
- Script 33 returns the EBS user or role that holds an approval. No other employee details are returned, and expense reports are left out of script 30.
- Bank account numbers are never returned. Long digit runs in error messages are masked.
- Only fixed queries, in a read-only transaction. APPS, SYS, SYSTEM and APPLSYS are refused. Every call is in the audit log.

## Optional settings
| Variable | Default | Use |
|---|---|---|
| `EBS_MAX_ROWS` | 200 | Rows returned per list; the true total is always shown |
| `EBS_QUERY_TIMEOUT_SECONDS` | 60 | Limit per database call. Raise it if script 32 or 34 times out |
| `EBS_AUDIT_LOG` | `audit.log` | Audit file |
| `ORACLE_CLIENT_LIB_DIR` | off | Oracle client folder, if the database requires native network encryption |

## Known limits
- 30 does not include receipt accrual accounting. 31 does not include cost of goods sold accounting.
- 31 links orders to invoices through the standard Order Management invoice reference (context ORDER ENTRY).
- 32 can link only journals that came through Subledger Accounting. Others are shown as `not_linked`.
- 33 covers purchase orders, releases, requisitions, AP invoices and GL journal batches.
- 34 does not cover lockbox, bank statement import or custom interfaces. Bank statement import is in script 14.
