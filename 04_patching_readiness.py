"""Scenario 4: Check ADOP readiness, invalid objects, patch level, and tablespace/undo headroom."""
from mcp.server import MCPServer
from ebs_common import tool, table

mcp = MCPServer("ebs-dba-04-patching-readiness")

SQL = {
"adop_sessions": """
SELECT * FROM (
  SELECT adop_session_id, node_name, prepare_status, apply_status, finalize_status, cutover_status,
         cleanup_status, abort_status, status, abandon_flag
  FROM ad_adop_sessions ORDER BY adop_session_id DESC, node_name
) WHERE ROWNUM <= 20""",
"editions": """
SELECT (SELECT property_value FROM database_properties WHERE property_name = 'DEFAULT_EDITION') AS run_edition,
       (SELECT COUNT(*) FROM dba_editions) AS total_editions
FROM dual""",
"invalid": """
SELECT owner, object_type, object_name, last_ddl_time
FROM dba_objects WHERE status = 'INVALID'
ORDER BY owner, object_type, object_name""",
"invalid_count": """
SELECT owner, object_type, COUNT(*) AS invalid_count
FROM dba_objects WHERE status = 'INVALID'
GROUP BY owner, object_type ORDER BY invalid_count DESC""",
"release": "SELECT release_name FROM fnd_product_groups",
"codelevels": """
SELECT abbreviation, name, codelevel FROM ad_trackable_entities
WHERE LOWER(abbreviation) IN ('ad','txk') ORDER BY abbreviation""",
"product_codelevel": """
SELECT abbreviation, name, codelevel FROM ad_trackable_entities
WHERE LOWER(abbreviation) = LOWER(:product)""",
"patch_in_bugs": """
SELECT bug_number, MIN(creation_date) AS first_recorded FROM ad_bugs
WHERE bug_number = :patch_number GROUP BY bug_number""",
"patch_in_adop": """
SELECT * FROM ad_adop_session_patches WHERE bug_number = :patch_number ORDER BY adop_session_id DESC""",
"tablespaces": """
SELECT m.tablespace_name, t.contents, ROUND(m.used_space*t.block_size/1048576) AS used_mb,
       ROUND(m.tablespace_size*t.block_size/1048576) AS max_mb,
       ROUND((m.tablespace_size-m.used_space)*t.block_size/1048576) AS free_mb,
       ROUND(m.used_percent,1) AS used_percent
FROM dba_tablespace_usage_metrics m JOIN dba_tablespaces t ON t.tablespace_name = m.tablespace_name
WHERE m.used_percent >= :min_used_percent
ORDER BY m.used_percent DESC""",
"undo_extents": """
SELECT tablespace_name, status, ROUND(SUM(bytes)/1048576) AS mb
FROM dba_undo_extents GROUP BY tablespace_name, status ORDER BY tablespace_name, status""",
"undo_stats": """
SELECT inst_id, MAX(maxquerylen) AS longest_query_seconds, MIN(tuned_undoretention) AS lowest_retention_seconds,
       SUM(ssolderrcnt) AS ora_01555_errors, SUM(nospaceerrcnt) AS out_of_space_errors
FROM gv$undostat WHERE begin_time >= SYSDATE - 7 GROUP BY inst_id ORDER BY inst_id""",
}
LEGEND = {"phases": {"Y": "done", "N": "not done", "R": "running", "F": "failed", "X": "not applicable",
                     "P": "apply only: at least one patch applied"},
          "cutover": {"0": "started", "1": "services shut down", "3": "database cutover done", "D": "snapshots flipped",
                      "4": "file system cutover done", "5": "admin server started", "6": "services started"},
          "status": {"C": "session completed", "R": "running", "F": "failed", "N": "not completed"}}


@tool(mcp)
def adop_status(db) -> dict:
    """Latest ADOP patching sessions by node, the run edition and the edition count. Status only; cannot run ADOP."""
    return {"sessions": table(db.query(SQL["adop_sessions"])), "editions": db.query(SQL["editions"])[0][0],
            "code_meanings": LEGEND,
            "note": "Confirm with 'adop -status' on the application tier. File system space is not visible from the database."}


@tool(mcp)
def invalid_objects(db) -> dict:
    """Invalid objects in the run edition: counts by owner and type, and the object list."""
    return {"summary": table(db.query(SQL["invalid_count"])), "objects": table(db.query(SQL["invalid"]))}


@tool(mcp)
def patch_level(db, product: str = "", patch_number: str = "") -> dict:
    """EBS release and AD/TXK code levels. Optionally the code level of a product (e.g. 'gl')
    and where a patch number is recorded."""
    out = {"release": db.query(SQL["release"])[0], "ad_txk": db.query(SQL["codelevels"])[0]}
    if product:
        out["product"] = db.query(SQL["product_codelevel"], product=product)[0]
    if patch_number:
        out["patch_in_ad_bugs"] = db.query(SQL["patch_in_bugs"], patch_number=patch_number)[0]
        out["patch_in_adop_sessions"] = db.query(SQL["patch_in_adop"], patch_number=patch_number)[0]
        out["note"] = ("These records alone do not prove the patch is active: it may be in an aborted or unfinished "
                       "cycle. Confirm with the adop_status result or AD_PATCH.IS_PATCH_APPLIED.")
    return out


@tool(mcp)
def space_headroom(db, min_used_percent: float = 0) -> dict:
    """Tablespace use against maximum size (autoextend included), undo use, and undo errors in the last 7 days."""
    return {"tablespaces": table(db.query(SQL["tablespaces"], min_used_percent=min_used_percent)),
            "undo_extents": db.query(SQL["undo_extents"])[0], "undo_last_7_days": db.query(SQL["undo_stats"])[0],
            "note": "Autoextend space is only real if the disk group or file system has room for it."}


if __name__ == "__main__":
    mcp.run()
