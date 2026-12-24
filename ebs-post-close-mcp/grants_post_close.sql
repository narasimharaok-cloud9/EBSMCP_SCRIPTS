-- Creates the read-only account for the EBS post-close MCP scripts.
-- It is separate from the accounts of the other script sets.
-- Review it, then run it on non-production first. SQL*Plus prompts for the passwords.
SET DEFINE ON VERIFY OFF SERVEROUTPUT ON
WHENEVER SQLERROR EXIT FAILURE
ACCEPT tns       CHAR PROMPT 'TNS alias of the EBS database (the EBS PDB): '
ACCEPT mcp_pwd   CHAR PROMPT 'Password for the new XXMCP_POST_RO account: ' HIDE
ACCEPT apps_pwd  CHAR PROMPT 'APPS password: ' HIDE

PROMPT == 1. As a DBA with SYSDBA
CONNECT sys@&tns AS SYSDBA
CREATE USER xxmcp_post_ro IDENTIFIED BY "&mcp_pwd";
GRANT CREATE SESSION TO xxmcp_post_ro;
GRANT SELECT ON sys.v_$database TO xxmcp_post_ro;

PROMPT == 2. As APPS. R12.2 grants go through AD_ZD.GRANT_PRIVS to avoid invalidating objects
CONNECT apps/"&apps_pwd"@&tns
SET SERVEROUTPUT ON
BEGIN
  -- Needed to set the EBS user, responsibility and operating unit access
  ad_zd.grant_privs('EXECUTE', 'FND_GLOBAL', 'XXMCP_POST_RO');
  ad_zd.grant_privs('EXECUTE', 'FND_PROFILE', 'XXMCP_POST_RO');
  ad_zd.grant_privs('EXECUTE', 'MO_GLOBAL', 'XXMCP_POST_RO');
  FOR o IN (SELECT column_value AS name FROM TABLE(sys.odcivarchar2list(
    'AP_HOLDS_ALL', 'AP_INVOICES_ALL', 'FA_BOOK_CONTROLS',
    'FA_DEPRN_PERIODS', 'FND_APPLICATION', 'FND_APPLICATION_VL',
    'FND_FLEX_VALUES_VL', 'FND_ID_FLEX_SEGMENTS', 'FND_RESPONSIBILITY',
    'FND_SEGMENT_ATTRIBUTE_VALUES', 'FND_USER', 'FND_USER_RESP_GROUPS',
    'GL_ACCESS_SETS', 'GL_ACCESS_SET_LEDGERS', 'GL_BALANCES',
    'GL_CODE_COMBINATIONS', 'GL_CODE_COMBINATIONS_KFV', 'GL_JE_BATCHES',
    'GL_JE_CATEGORIES_VL', 'GL_JE_HEADERS', 'GL_JE_LINES',
    'GL_JE_SOURCES_VL', 'GL_LEDGERS', 'GL_PERIOD_STATUSES',
    'HR_OPERATING_UNITS', 'MO_GLOB_ORG_ACCESS_TMP', 'ORG_ACCESS_VIEW',
    'ORG_ACCT_PERIODS', 'ORG_ORGANIZATION_DEFINITIONS', 'XLA_AE_HEADERS',
    'XLA_AE_LINES')))
  LOOP
    BEGIN
      ad_zd.grant_privs('SELECT', o.name, 'XXMCP_POST_RO');
    EXCEPTION WHEN OTHERS THEN
      dbms_output.put_line('NOT GRANTED: ' || o.name || ': ' || SQLERRM);
    END;
  END LOOP;
END;
/
PROMPT Done. Check any NOT GRANTED lines above. Next: python check_setup.py
EXIT
