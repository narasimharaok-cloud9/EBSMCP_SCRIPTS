# EBS R12.2 Supply chain, costing and planning: MCP scripts

One MCP script per scenario in the baseline (20 to 29). All are read-only. None needs approval.

| # | Script | Tools |
|---|---|---|
| 20 | `20_inventory.py` | `stuck_transactions`, `negative_on_hand`, `in_transit_discrepancies` |
| 21 | `21_warehouse.py` | `lpn_errors`, `open_tasks`, `cycle_count_variances` |
| 22 | `22_po_accruals_changes.py` | `period_end_accruals`, `unapproved_changes` |
| 23 | `23_po_receiving.py` | `receiving_errors`, `asn_mismatches`, `drop_ship_mismatches` |
| 24 | `24_order_shipping.py` | `stuck_order_lines`, `shipments_not_interfaced`, `shipped_not_invoiced` |
| 25 | `25_interorg_shipments.py` | `delayed_transfers` |
| 26 | `26_costing.py` | `uncosted_transactions`, `cost_rollup_changes`, `cost_and_layer_issues` |
| 27 | `27_wip_opm.py` | `job_balances`, `batch_variances` |
| 28 | `28_projects.py` | `uncosted_expenditures`, `unbilled_revenue` |
| 29 | `29_supply_planning.py` | `list_plans`, `plan_vs_actual`, `reschedule_actions`, `late_orders` |

Every script also has `my_access`, which lists the inventory organizations and operating units it can read.

Supporting files: `ebs_common.py` (connection, limits, masking, audit), `scm_common.py` (EBS security), `check_setup.py`,
`grants_supply_chain.sql`, `mcp.example.json`.

## Setup (non-production first)
1. Python 3.10 or later: `pip install -r requirements.txt`
2. Review `grants_supply_chain.sql`, then run it: `sqlplus /nolog @grants_supply_chain.sql`. It creates the account `XXMCP_SCM_RO`.
3. Set `EBS_DB_USER`, `EBS_DB_PASSWORD`, `EBS_DB_DSN` (`host:port/service`, the run edition service),
   `EBS_APP_USER` (EBS user name) and `EBS_RESPONSIBILITY_KEY` (the responsibility key, not its display name).
4. Run `python check_setup.py`. It checks every SQL statement without running it, and shows what the responsibility can access.
   Fix any FAIL before use, or leave out scripts for modules you do not use. Repeat with each responsibility you plan to use.
5. Add the scripts from `mcp.example.json` to your MCP client, with the real path. It reads the `${...}` values from environment
   variables, which Claude Code supports; other clients may need them set another way. Each script has its own responsibility, for example `EBS_RESP_INV`.
6. Agree each result with the matching EBS form or report before relying on it.

## Planning (script 29)
Written for Oracle ASCP (MSC tables). If ASCP runs on its own database, also set `EBS_ASCP_DB_DSN`, `EBS_ASCP_DB_USER` and
`EBS_ASCP_DB_PASSWORD`, and add them to that script's `env`. If more than one planning instance is defined, set `EBS_ASCP_INSTANCE_CODE`.

## Security
- Each script runs as one EBS user and responsibility. The user must be active and hold the responsibility.
- Inventory organizations come from the Organization Access setup. **A responsibility with no restriction there can see every organization**, as in EBS.
- Operating units (scripts 22, 23, 24, 28, 29) come from the MO profiles (MOAC).
- Choose the responsibility by job. The scripts do not check that it matches the module.
- The database account itself can read all organizations, so its password must stay with the administrator.
- Employee names are never returned. Long digit runs in error messages are masked.
- Only fixed queries, in a read-only transaction. APPS, SYS, SYSTEM and APPLSYS are refused. Every call is in the audit log.

## Optional settings
| Variable | Default | Use |
|---|---|---|
| `EBS_MAX_ROWS` | 200 | Rows returned per list; the true total is always shown |
| `EBS_QUERY_TIMEOUT_SECONDS` | 60 | Limit per database call |
| `EBS_AUDIT_LOG` | `audit.log` | Audit file |
| `ORACLE_CLIENT_LIB_DIR` | off | Oracle client folder, if the database requires native network encryption |

## Known limits
- Results show the position now, not as of a past date.
- 22 leaves out shipments that accrue at receipt.
- 26 does not cover OPM (process) organizations in the zero-cost and layer checks.
- 27 does not cover repetitive or flow schedules, or estimated scrap. OPM shows quantity variances only.
- 29 compares item totals for one organization, not individual orders.
