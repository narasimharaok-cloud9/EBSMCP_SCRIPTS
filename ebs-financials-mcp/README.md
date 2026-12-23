# EBS R12.2 Financials: MCP scripts

One MCP script per Financials scenario in the baseline (10 to 19). All are read-only. None needs approval.

| # | Script | Tools |
|---|---|---|
| 10 | `10_ap_cutoff.py` | `unvalidated_invoices`, `invoice_holds`, `uninvoiced_receipts` |
| 11 | `11_expense_reports.py` | `open_expense_reports` |
| 12 | `12_ar_open_items.py` | `unapplied_receipts`, `unposted_credit_memos`, `aging_variance` |
| 13 | `13_autoinvoice_revenue.py` | `autoinvoice_rejections`, `revenue_exceptions` |
| 14 | `14_bank_reconciliation.py` | `unreconciled_bank_lines`, `timing_differences`, `statement_import_errors` |
| 15 | `15_gl_journals_suspense.py` | `unposted_journals`, `suspense_accounts` |
| 16 | `16_revaluation_translation.py` | `revaluation_differences`, `translation_check` |
| 17 | `17_intercompany.py` | `intercompany_exceptions` |
| 18 | `18_fixed_assets.py` | `unposted_mass_additions`, `uncapitalized_cip`, `depreciation_status`, `fa_to_gl` |
| 19 | `19_tax.py` | `tax_exceptions`, `tax_to_gl` |

Every script also has `my_access`, which lists the operating units and ledgers it can read.

Supporting files: `ebs_common.py` (connection, limits, masking, audit), `fin_common.py` (EBS security and subledger-to-GL
comparison), `check_setup.py`, `grants_financials.sql`, `mcp.example.json`.

## Setup (non-production first)
1. Python 3.10 or later: `pip install -r requirements.txt`
2. Review `grants_financials.sql`, then run it: `sqlplus /nolog @grants_financials.sql`. It creates the account `XXMCP_FIN_RO`.
3. Set `EBS_DB_USER`, `EBS_DB_PASSWORD`, `EBS_DB_DSN` (`host:port/service`, the run edition service),
   `EBS_APP_USER` (EBS user name) and `EBS_RESPONSIBILITY_KEY` (the responsibility key, not its display name).
4. Run `python check_setup.py`. It checks every SQL statement without running it, and shows what the responsibility can access.
   Fix any FAIL before use. Repeat with each responsibility you plan to use.
5. Add the scripts from `mcp.example.json` to your MCP client, with the real path. It reads the `${...}` values from environment
   variables, which Claude Code supports; other clients may need them set another way. Each script has its own responsibility, for example `EBS_RESP_AP`.
6. Agree each result with the matching EBS standard report for one closed period before relying on it.

## Security
- Each script runs as one EBS user and responsibility. The user must be active and hold the responsibility.
- Operating units come from the MO profiles (MOAC). Ledgers come from GL: Data Access Set, or the GL Ledger Name profile if it is not set.
- Data access sets limited to some segment values are refused, because these scripts do not apply that limit.
- Flexfield segment value security rules are NOT applied. Do not use a responsibility that relies on them to hide accounts.
- Choose the responsibility by job: an AP responsibility for 10 and 11, a GL one for 15 to 17, and so on. The scripts do not check that it matches.
- The database account itself can read all operating units, so its password must stay with the administrator.
- Never returned: bank account numbers, employee names. Long digit runs in bank text and messages are masked.
- Only fixed queries, in a read-only transaction. APPS, SYS, SYSTEM and APPLSYS are refused. Every call is in the audit log,
  with the EBS user and responsibility.

## Optional settings
| Variable | Default | Use |
|---|---|---|
| `EBS_MAX_ROWS` | 200 | Rows returned per list; the true total is always shown |
| `EBS_QUERY_TIMEOUT_SECONDS` | 60 | Limit per database call |
| `EBS_AUDIT_LOG` | `audit.log` | Audit file |
| `ORACLE_CLIENT_LIB_DIR` | off | Oracle client folder, if the database requires native network encryption |

## Known limits
- 10 uninvoiced receipts and 14 timing differences use current balances and statuses, not as of a past date.
- 11 cannot see expenses that employees have not entered.
- 16 lists every asset or liability balance that differs from the rate; your revaluation definition decides which matter.
- 18 and 19 compare the period's activity, not ending balances, and count events that are not accounted separately.
- 19 uses the seeded tax accounting classes listed in the script. Change `TAX_CLASSES` if your accounting setup uses others.
