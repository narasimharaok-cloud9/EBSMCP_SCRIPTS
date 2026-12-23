"""Scenario 5: Warn when a patch cycle, cutover or clone overlaps the close calendar."""
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from ebs_common import tool, load_config, parse_dt

mcp = MCPServer("ebs-dba-05-change-freeze")

SQL = {
"open_adop": """
SELECT adop_session_id, node_name, prepare_status, apply_status, finalize_status, cutover_status,
       cleanup_status, abort_status, status
FROM ad_adop_sessions
WHERE adop_session_id = (SELECT MAX(adop_session_id) FROM ad_adop_sessions)
AND status <> 'C'
ORDER BY node_name""",
}


def windows(cfg, key, label):
    out = []
    for x in cfg.get(key) or []:
        s, e = parse_dt(x["start"], f"{key} start"), parse_dt(x["end"], f"{key} end")
        if e <= s:
            raise ToolError(f"{key}: end must be after start for {x[label]!r}.")
        out.append({"name": x[label], "type": x.get("type", ""), "start": s, "end": e})
    return out


def overlaps(changes, closes):
    return [{"change": c["name"], "type": c["type"], "close": w["name"],
             "overlap_start": max(c["start"], w["start"]), "overlap_end": min(c["end"], w["end"])}
            for c in changes for w in closes if c["start"] < w["end"] and w["start"] < c["end"]]


def need_closes(cfg):
    closes = windows(cfg, "closes", "period")
    if not closes:
        raise ToolError("'closes' in config.json is empty, so there is no close calendar to check against.")
    return closes


@tool(mcp)
def check_freeze(db) -> dict:
    """Check 'planned_changes' in config.json and any ADOP cycle open now against the close calendar."""
    cfg, now = load_config(), db.identity["as_of"]
    closes, changes = need_closes(cfg), windows(cfg, "planned_changes", "name")
    adop = db.query(SQL["open_adop"])[0]
    active = [c["name"] for c in closes if c["start"] <= now < c["end"]]
    upcoming = sorted((c for c in closes if c["start"] > now), key=lambda c: c["start"])
    conflicts = overlaps([c for c in changes if c["end"] > now], closes)
    warnings = [f"{c['type'] or 'Change'} {c['change']!r} overlaps the {c['close']} close." for c in conflicts]
    if adop and active:
        warnings.append(f"ADOP session {adop[0]['adop_session_id']} is not completed during the {active[0]} close.")
    elif adop and upcoming:
        warnings.append(f"ADOP session {adop[0]['adop_session_id']} is not completed. Next close: "
                        f"{upcoming[0]['name']}, starting {upcoming[0]['start']}.")
    return {"warnings": warnings, "close_in_progress": active, "next_close": upcoming[0] if upcoming else None,
            "conflicts": conflicts, "adop_session_not_completed": adop, "planned_changes_checked": len(changes),
            "note": "EBS does not store planned patch or clone dates, so only changes listed in config.json are checked."}


@tool(mcp)
def check_proposed_window(db, start: str, end: str) -> dict:
    """Check one proposed patch, cutover or clone window ('YYYY-MM-DD HH:MM', database server time) against the close calendar."""
    s, e = parse_dt(start, "start"), parse_dt(end, "end")
    if e <= s:
        raise ToolError("end must be after start.")
    closes = need_closes(load_config())
    hits = overlaps([{"name": "proposed", "type": "", "start": s, "end": e}], closes)
    out = {"overlaps_close": bool(hits), "conflicts": hits}
    if e > max(c["end"] for c in closes):
        out["warning"] = "The window ends after the last close in config.json. Later closes were not checked."
    return out


if __name__ == "__main__":
    mcp.run()
