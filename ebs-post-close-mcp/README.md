# EBS R12.2 Post-close: MCP scripts

One MCP script per scenario in the baseline (44 to 46). All are read-only. None needs approval.

| # | Script | Tools |
|---|---|---|
| 44 | `44_late_entries.py` | `late_entries`, `reopened_periods`, `unreversed_accruals` |
| 45 | `45_flux_commentary.py` | `flux_accounts`, `flux_support` |
| 46 | `46_close_review.py` | `days_to_close`, `repeat_blockers` |

Every script also has `my_access`. Supporting files: `ebs_common.py`, `access_common.py`, `check_setup.py`, `grants_post_close.sql`, `mcp.example.json`.

## Setup (non-production first)
1. Python 3.10 or later: `pip install -r requirements.txt`
2. Review `grants_post_close.sql`, then run it: `sqlplus /nolog @grants_post_close.sql`. It creates the account `XXMCP_POST_RO`.
3. Set `EBS_DB_USER`, `EBS_DB_PASSWORD`, `EBS_DB_DSN` (`host:port/service`, the run edition service),
   `EBS_APP_USER` (EBS user name) and `EBS_RESPONSIBILITY_KEY` (the responsibility key, not its display name).
4. Run `python check_setup.py`. It checks every SQL statement without running it, and shows what the responsibility can access. Fix any FAIL before use.
5. Add the scripts from `mcp.example.json` to your MCP client, with the real path. It reads the `${...}` values from environment
   variables, which Claude Code supports; other clients may need them set another way.
6. Compare the results for one closed period with EBS before relying on them.

## Security
- Each script runs as one EBS user and responsibility, limited to its ledgers (GL: Data Access Set or GL Ledger Name). Script 46 also uses its operating units and inventory organizations.
- Data access sets limited to some segment values are refused. Flexfield segment value security rules are NOT applied.
- EBS user names are shown for who entered a journal or changed a period. No other employee details are returned.
- Only fixed queries, in a read-only transaction. APPS, SYS, SYSTEM and APPLSYS are refused. Every call is in the audit log.

## Optional settings
| Variable | Default | Use |
|---|---|---|
| `EBS_MAX_ROWS` | 200 | Rows returned per list; the true total is always shown |
| `EBS_QUERY_TIMEOUT_SECONDS` | 60 | Limit per database call. Raise it if a check times out |
| `EBS_AUDIT_LOG` | `audit.log` | Audit file |
| `ORACLE_CLIENT_LIB_DIR` | off | Oracle client folder, if the database requires native network encryption |

## Known limits
- EBS keeps only the last status change of a GL, Payables, Purchasing or Receivables period. Scripts 44 and 46 cannot show every reopening.
- 45 drafts facts only. A person must add and confirm the business reason, which the draft marks clearly.
- 46 shows patterns in dates. The cause behind them must be confirmed with the team.
