-- Creates the read-only account for the EBS DBA MCP scripts.
-- Review it, then run it on non-production first. SQL*Plus prompts for the passwords.
-- For a pluggable database, connect to the EBS PDB in each CONNECT below.
SET DEFINE ON VERIFY OFF
WHENEVER SQLERROR EXIT FAILURE
ACCEPT tns       CHAR PROMPT 'TNS alias of the EBS database: '
ACCEPT mcp_pwd   CHAR PROMPT 'Password for the new XXMCP_RO account: ' HIDE
ACCEPT apps_pwd  CHAR PROMPT 'APPS password: ' HIDE

PROMPT == 1. As a DBA with SYSDBA
CONNECT sys@&tns AS SYSDBA
CREATE USER xxmcp_ro IDENTIFIED BY "&mcp_pwd";
GRANT CREATE SESSION TO xxmcp_ro;
GRANT SELECT ON sys.v_$database TO xxmcp_ro;
GRANT SELECT ON sys.gv_$session TO xxmcp_ro;
GRANT SELECT ON sys.gv_$px_session TO xxmcp_ro;
GRANT SELECT ON sys.gv_$undostat TO xxmcp_ro;
GRANT SELECT ON sys.dba_objects TO xxmcp_ro;
GRANT SELECT ON sys.dba_editions TO xxmcp_ro;
GRANT SELECT ON sys.database_properties TO xxmcp_ro;
GRANT SELECT ON sys.dba_tablespaces TO xxmcp_ro;
GRANT SELECT ON sys.dba_tablespace_usage_metrics TO xxmcp_ro;
GRANT SELECT ON sys.dba_undo_extents TO xxmcp_ro;
GRANT SELECT ON sys.dba_db_links TO xxmcp_ro;
GRANT SELECT ON sys.dba_directories TO xxmcp_ro;
GRANT SELECT ON applsys.aq$wf_deferred TO xxmcp_ro;
GRANT SELECT ON applsys.aq$wf_notification_out TO xxmcp_ro;
-- Only with the Oracle Diagnostics Pack licence (scenario 3, compare_sql_plans):
-- GRANT SELECT ON sys.dba_hist_sqlstat TO xxmcp_ro;
-- GRANT SELECT ON sys.dba_hist_snapshot TO xxmcp_ro;

PROMPT == 2. As APPS. R12.2 grants go through AD_ZD.GRANT_PRIVS to avoid invalidating objects
CONNECT apps/"&apps_pwd"@&tns
BEGIN
  FOR o IN (SELECT column_value AS name FROM TABLE(sys.odcivarchar2list(
    'AD_ADOP_SESSIONS', 'AD_ADOP_SESSION_PATCHES', 'AD_BUGS',
    'AD_TRACKABLE_ENTITIES', 'FND_APPLICATION', 'FND_CONCURRENT_PROCESSES',
    'FND_CONCURRENT_PROGRAMS_VL', 'FND_CONCURRENT_QUEUES_VL', 'FND_CONCURRENT_REQUESTS',
    'FND_CONCURRENT_WORKER_REQUESTS', 'FND_CONC_PP_ACTIONS', 'FND_NODES',
    'FND_PRODUCT_GROUPS', 'FND_PROFILE_OPTIONS_VL', 'FND_PROFILE_OPTION_VALUES',
    'FND_RESPONSIBILITY', 'FND_SVC_COMPONENTS', 'FND_SVC_COMP_PARAMS_B',
    'FND_SVC_COMP_PARAM_VALS', 'FND_USER', 'IBY_BEPINFO',
    'IBY_TRANSMIT_VALUES', 'WF_NOTIFICATIONS')))
  LOOP
    ad_zd.grant_privs('SELECT', o.name, 'XXMCP_RO');
  END LOOP;
END;
/
PROMPT Done. Next: python check_setup.py
EXIT
