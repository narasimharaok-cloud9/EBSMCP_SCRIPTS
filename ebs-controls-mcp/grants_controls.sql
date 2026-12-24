-- Creates the read-only account for the EBS controls, fraud and audit MCP scripts.
-- It is separate from the accounts of the other script sets.
-- Review it, then run it on non-production first. SQL*Plus prompts for the passwords.
SET DEFINE ON VERIFY OFF SERVEROUTPUT ON
WHENEVER SQLERROR EXIT FAILURE
ACCEPT tns       CHAR PROMPT 'TNS alias of the EBS database (the EBS PDB): '
ACCEPT mcp_pwd   CHAR PROMPT 'Password for the new XXMCP_AUDIT_RO account: ' HIDE
ACCEPT apps_pwd  CHAR PROMPT 'APPS password: ' HIDE

PROMPT == 1. As a DBA with SYSDBA
CONNECT sys@&tns AS SYSDBA
CREATE USER xxmcp_audit_ro IDENTIFIED BY "&mcp_pwd";
GRANT CREATE SESSION TO xxmcp_audit_ro;
GRANT SELECT ON sys.v_$database TO xxmcp_audit_ro;

PROMPT == 2. As APPS. R12.2 grants go through AD_ZD.GRANT_PRIVS to avoid invalidating objects
CONNECT apps/"&apps_pwd"@&tns
SET SERVEROUTPUT ON
BEGIN
  -- Needed to set the EBS user, responsibility and operating unit access
  ad_zd.grant_privs('EXECUTE', 'FND_GLOBAL', 'XXMCP_AUDIT_RO');
  ad_zd.grant_privs('EXECUTE', 'FND_PROFILE', 'XXMCP_AUDIT_RO');
  ad_zd.grant_privs('EXECUTE', 'MO_GLOBAL', 'XXMCP_AUDIT_RO');
  FOR o IN (SELECT column_value AS name FROM TABLE(sys.odcivarchar2list(
    'AP_CHECKS_ALL', 'AP_INVOICES_ALL', 'AP_SUPPLIERS',
    'AP_SYSTEM_PARAMETERS_ALL', 'AP_TOLERANCE_TEMPLATES', 'FND_APPLICATION_VL',
    'FND_COMPILED_MENU_FUNCTIONS', 'FND_FORM_FUNCTIONS', 'FND_FORM_FUNCTIONS_VL',
    'FND_PROFILE_OPTIONS_VL', 'FND_PROFILE_OPTION_VALUES', 'FND_RESPONSIBILITY',
    'FND_RESPONSIBILITY_VL', 'FND_RESP_FUNCTIONS', 'FND_USER',
    'FND_USER_RESP_GROUPS', 'FND_USER_RESP_GROUPS_DIRECT', 'GL_ACCESS_SETS',
    'GL_ACCESS_SET_LEDGERS', 'GL_AUTHORIZATION_LIMITS', 'GL_JE_BATCHES',
    'GL_JE_HEADERS', 'GL_JE_SOURCES_VL', 'GL_LEDGERS',
    'GL_PERIOD_STATUSES', 'HR_OPERATING_UNITS', 'IBY_EXTERNAL_PAYEES_ALL',
    'IBY_EXT_BANK_ACCOUNTS', 'IBY_PMT_INSTR_USES_ALL', 'MO_GLOB_ORG_ACCESS_TMP',
    'ORG_ACCESS_VIEW', 'PER_PERIODS_OF_PLACEMENT', 'PER_PERIODS_OF_SERVICE',
    'PO_CONTROL_GROUPS_ALL', 'PO_CONTROL_RULES', 'PO_HEADERS_ALL',
    'PO_LINES_ALL', 'XLA_PRODUCT_RULES_B')))
  LOOP
    BEGIN
      ad_zd.grant_privs('SELECT', o.name, 'XXMCP_AUDIT_RO');
    EXCEPTION WHEN OTHERS THEN
      dbms_output.put_line('NOT GRANTED: ' || o.name || ': ' || SQLERRM);
    END;
  END LOOP;
END;
/
PROMPT Done. Check any NOT GRANTED lines above. Next: python check_setup.py
EXIT
