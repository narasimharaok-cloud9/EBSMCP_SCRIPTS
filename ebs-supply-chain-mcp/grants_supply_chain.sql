-- Creates the read-only account for the EBS supply chain, costing and planning MCP scripts.
-- It is separate from the DBA (XXMCP_RO) and Financials (XXMCP_FIN_RO) accounts.
-- Review it, then run it on non-production first. SQL*Plus prompts for the passwords.
-- If ASCP runs on its own database, run it there too: objects that do not exist there are reported and skipped.
SET DEFINE ON VERIFY OFF SERVEROUTPUT ON
WHENEVER SQLERROR EXIT FAILURE
ACCEPT tns       CHAR PROMPT 'TNS alias of the EBS database (the EBS PDB): '
ACCEPT mcp_pwd   CHAR PROMPT 'Password for the new XXMCP_SCM_RO account: ' HIDE
ACCEPT apps_pwd  CHAR PROMPT 'APPS password: ' HIDE

PROMPT == 1. As a DBA with SYSDBA
CONNECT sys@&tns AS SYSDBA
CREATE USER xxmcp_scm_ro IDENTIFIED BY "&mcp_pwd";
GRANT CREATE SESSION TO xxmcp_scm_ro;
GRANT SELECT ON sys.v_$database TO xxmcp_scm_ro;

PROMPT == 2. As APPS. R12.2 grants go through AD_ZD.GRANT_PRIVS to avoid invalidating objects
CONNECT apps/"&apps_pwd"@&tns
SET SERVEROUTPUT ON
BEGIN
  -- Needed to set the EBS user, responsibility and operating unit access
  ad_zd.grant_privs('EXECUTE', 'FND_GLOBAL', 'XXMCP_SCM_RO');
  ad_zd.grant_privs('EXECUTE', 'MO_GLOBAL', 'XXMCP_SCM_RO');
  FOR o IN (SELECT column_value AS name FROM TABLE(sys.odcivarchar2list(
    'AP_SUPPLIERS', 'CST_COST_TYPES', 'CST_ITEM_COSTS',
    'CST_QUANTITY_LAYERS', 'FND_RESPONSIBILITY', 'FND_USER',
    'FND_USER_RESP_GROUPS', 'GME_BATCH_HEADER', 'GME_MATERIAL_DETAILS',
    'HR_OPERATING_UNITS', 'MFG_LOOKUPS', 'MO_GLOB_ORG_ACCESS_TMP',
    'MTL_CYCLE_COUNT_ENTRIES', 'MTL_CYCLE_COUNT_HEADERS', 'MTL_MATERIAL_TRANSACTIONS',
    'MTL_MATERIAL_TRANSACTIONS_TEMP', 'MTL_ONHAND_QUANTITIES_DETAIL', 'MTL_PARAMETERS',
    'MTL_SECONDARY_INVENTORIES', 'MTL_SUPPLY', 'MTL_SYSTEM_ITEMS_KFV',
    'MTL_TRANSACTIONS_INTERFACE', 'MTL_TRANSACTION_TYPES', 'OE_DROP_SHIP_SOURCES',
    'OE_ORDER_HEADERS_ALL', 'OE_ORDER_HOLDS_ALL', 'OE_ORDER_LINES_ALL',
    'ORG_ACCESS_VIEW', 'PA_EXPENDITURE_ITEMS_ALL', 'PA_PROJECTS_ALL',
    'PA_SUMMARY_PROJECT_FUNDINGS', 'PA_TASKS', 'PO_CHANGE_REQUESTS',
    'PO_HEADERS_ALL', 'PO_INTERFACE_ERRORS', 'PO_LINES_ALL',
    'PO_LINE_LOCATIONS_ALL', 'PO_RELEASES_ALL', 'RCV_SHIPMENT_HEADERS',
    'RCV_SHIPMENT_LINES', 'RCV_TRANSACTIONS', 'RCV_TRANSACTIONS_INTERFACE',
    'WF_ITEM_ACTIVITY_STATUSES', 'WIP_COST_TXN_INTERFACE', 'WIP_DISCRETE_JOBS',
    'WIP_ENTITIES', 'WIP_PERIOD_BALANCES', 'WIP_TXN_INTERFACE_ERRORS',
    'WMS_DISPATCHED_TASKS', 'WMS_LICENSE_PLATE_NUMBERS', 'WMS_LPN_CONTENTS',
    'WSH_DELIVERY_ASSIGNMENTS', 'WSH_DELIVERY_DETAILS', 'WSH_NEW_DELIVERIES',
    -- Planning (ASCP)
    'MSC_APPS_INSTANCES', 'MSC_DEMANDS', 'MSC_PLANS',
    'MSC_PLAN_ORGANIZATIONS', 'MSC_SUPPLIES', 'MSC_SYSTEM_ITEMS')))
  LOOP
    BEGIN
      ad_zd.grant_privs('SELECT', o.name, 'XXMCP_SCM_RO');
    EXCEPTION WHEN OTHERS THEN
      dbms_output.put_line('NOT GRANTED: ' || o.name || ': ' || SQLERRM);
    END;
  END LOOP;
END;
/
PROMPT Done. Check any NOT GRANTED lines above. Next: python check_setup.py
EXIT
