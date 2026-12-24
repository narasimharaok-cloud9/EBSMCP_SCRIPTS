# EBS R12.2 Controls, fraud and audit: MCP scripts

One MCP script per scenario in the baseline (47 to 50). All are read-only. None needs approval.

| # | Script | Tools |
|---|---|---|
| 47 | `47_duplicate_bank_changes.py` | `duplicate_invoices`, `bank_changes_before_payment` |
| 48 | `48_split_pos_dormant_suppliers.py` | `split_purchase_orders`, `reactivated_suppliers` |
| 49 | `49_journal_red_flags.py` | `journal_red_flags` |
| 50 | `50_access_setup_review.py` | `find_functions`, `sod_conflicts`, `leavers_with_access`, `setup_changes` |

Every script also has `my_access`. Supporting files: `ebs_common.py`, `access_common.py`, `check_setup.py`, `grants_controls.sql`,
`sod_rules.example.json`, `mcp.example.json`.

## Setup (non-production first)
1. Python 3.10 or later: `pip install -r requirements.txt`
2. Review `grants_controls.sql`, then run it: `sqlplus /nolog @grants_controls.sql`. It creates the account `XXMCP_AUDIT_RO`.
3. Set `EBS_DB_USER`, `EBS_DB_PASSWORD`, `EBS_DB_DSN` (`host:port/service`, the run edition service),
   `EBS_APP_USER` (EBS user name) and `EBS_RESPONSIBILITY_KEY` (the responsibility key, not its display name).
4. Run `python check_setup.py`. It checks every SQL statement without running it, and shows what the responsibility can access. Fix any FAIL before use.
5. Add the scripts from `mcp.example.json` to your MCP client, with the real path. It reads the `${...}` values from environment
   variables, which Claude Code supports; other clients may need them set another way.
6. For `sod_conflicts`, copy `sod_rules.example.json` to `sod_rules.json` and enter your own rules. A user conflicts with a rule when they can
   open any function in `side_a` and any in `side_b`. Get the names with `find_functions`.

## Who should have this
- **Give these scripts only to internal audit, compliance or controls staff.** They show who entered, changed and approved things.
- Keep them away from the people whose work they review, and keep the audit log where those people cannot change it.
- **A flag is a reason to check, not proof of wrongdoing.** A person must review the evidence before anyone is contacted or accused.
- Agree their use with HR and legal if your country or company requires it, because they report on named users' activity.
- `grants_controls.sql` includes read access to two HR tables (service and placement dates), used only by `leavers_with_access`.
  If HR does not agree, remove `PER_PERIODS_OF_SERVICE` and `PER_PERIODS_OF_PLACEMENT`; the other tools still work.

## Security
- Each script runs as one EBS user and responsibility. Scripts 47 and 48 are limited to its operating units, and 49 to its ledgers.
- Script 50 covers all EBS users, because access is not split by operating unit.
- Never returned: supplier bank account numbers, employee names, termination reasons, profile option values.
  EBS user names and the date a user left are returned.
- Data access sets limited to some segment values are refused. Flexfield segment value security rules are NOT applied.
- Only fixed queries, in a read-only transaction. APPS, SYS, SYSTEM and APPLSYS are refused. Every call is in the audit log.

## Optional settings
| Variable | Default | Use |
|---|---|---|
| `EBS_MAX_ROWS` | 200 | Rows returned per list; the true total is always shown |
| `EBS_QUERY_TIMEOUT_SECONDS` | 60 | Limit per database call. Raise it if a check times out |
| `EBS_AUDIT_LOG` | `audit.log` | Audit file |
| `EBS_SOD_RULES` | `sod_rules.json` | Segregation-of-duties rules |
| `ORACLE_CLIENT_LIB_DIR` | off | Oracle client folder, if the database requires native network encryption |

## Known limits
- 47: credits that already corrected a duplicate are not considered. Any update to a bank account record counts as a change.
- 48: give each approval limit yourself. Blanket releases and requisitions are not covered.
- 49: EBS sometimes records a different user as the poster. Generated reversals are not flagged as self-posted.
- 50: shows access, not use. Access given only through grants or roles (User Management) is not included. Setup shows only the last change of each record.
