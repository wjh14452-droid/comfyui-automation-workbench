"""Resume only the still-missing prompt segments of a paused episode graph."""

import json
import re
import time
from collections import defaultdict

from .store import FlowError
from .storyboard_expansion import missing_segments, plan_current, scheduled_missing_segments


def blocked_job_id(result):
    if result.get("job_id"):
        return result["job_id"]
    # Older ledgers recorded the exact terminal job only in the message.
    match = re.search(r"\bJOB_[0-9a-f]{32}\b", result.get("error") or "")
    return match[0] if match else None


def pause_message(counts):
    labels = {"quota_exhausted": "额度不足", "authentication_or_permission": "鉴权或权限异常",
              "unknown": "结果待确认", "upstream_unavailable": "服务暂不可用", "other": "需复核"}
    details = "，".join(f"{labels[key]} {value} 集" for key, value in counts.items() if value)
    return f"视频提示词暂缓。{details}。" if details else None


def blockers(connection, project_id, ledger):
    ids = {blocked_job_id(row) for row in ledger.values() if row.get("status") == "blocked"} - {None}
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    rows = connection.execute(f"""SELECT id,status,json_extract(document,'$.episode_id'),
        json_extract(document,'$.segment_ids'),json_extract(document,'$.artifacts.diagnostic.category')
        FROM jobs WHERE project_id=? AND kind='video_prompts' AND id IN ({marks})""", (project_id,*sorted(ids)))
    return {jid: {"job_id": jid, "status": status, "episode_id": eid,
                  "segment_ids": json.loads(segments or "[]"), "category": category}
            for jid, status, eid, segments, category in rows}


def progress(connection, flow, total):
    ledger = flow.get("langgraph_episodes", {})
    jobs = blockers(connection, flow["project_id"], ledger)
    counts = defaultdict(int)
    completed = 0
    for row in ledger.values():
        if row.get("status") == "done":
            completed += 1
        elif row.get("status") == "blocked":
            job = jobs.get(blocked_job_id(row), {})
            category = "unknown" if job.get("status") == "UNKNOWN" else job.get("category")
            if category not in ("quota_exhausted", "authentication_or_permission", "unknown", "upstream_unavailable"):
                category = "other"
            counts[category] += 1
    return {"completed": completed, "total": total, "blocked": sum(counts.values())}, jobs, counts


def unresolved_segments(connection, project_id, episode_id, ids, allowed_job=None):
    if not ids:
        return {}
    rows = connection.execute("""SELECT id,json_extract(document,'$.segment_ids') FROM jobs
         WHERE project_id=? AND kind='video_prompts' AND status='UNKNOWN'
         AND json_extract(document,'$.episode_id')=? ORDER BY rowid DESC""", (project_id, episode_id))
    return {jid: sorted(held) for jid, segments in rows if jid != allowed_job
            if (held := set(ids).intersection(json.loads(segments or "[]")))}


def resume(auto, flow, project, *, retry_failed=False, retry_unknown_job_id=None,
           retry_unknown_job_ids=()):
    ledger = flow.setdefault("langgraph_episodes", {})
    retry_scopes = flow.setdefault("langgraph_retry_scopes", {})
    db = auto.store.connection
    pid = project["id"]
    _, jobs, _ = progress(db, flow, len(project["episodes"]))
    approved_ids = set(retry_unknown_job_ids)
    if retry_unknown_job_id:
        approved_ids.add(retry_unknown_job_id)
    if any(jobs.get(jid, {}).get("status") != "UNKNOWN" for jid in approved_ids):
        raise FlowError("AUTO_RETRY_TARGET_CHANGED", "待重发的提示词回执已变化，请刷新状态。", 409)
    originally_missing = scheduled_missing_segments(project, auto.engine)
    for _, eid, ids in originally_missing:
        # The usual recovery picker revalidates against the present locked input
        # and retains every independently usable historical segment.
        held = unresolved_segments(db, pid, eid, ids)
        raw_ids = [jid for jid in held if db.execute(
            "SELECT length(json_extract(document,'$.raw')) FROM jobs WHERE id=?", (jid,)
        ).fetchone()[0]]
        if raw_ids:
            auto.store.load_scoped_jobs(project_id=pid, ids=raw_ids)
            for jid in raw_ids:
                auto.engine._recover_video_stream_prefix(project, auto.store.state["jobs"][jid])
            ids = missing_segments(project, eid)
        auto._reuse_expansion_receipts(flow, project, eid, ids)

    remaining = {eid: ids for _, eid, ids in scheduled_missing_segments(project, auto.engine)}
    scheduled = []
    for episode in project["episodes"]:
        eid = episode["id"]
        if not plan_current(project, eid):
            continue
        ids = remaining.get(eid, [])
        row = ledger.get(eid, {})
        if not ids:
            if row.get("status") != "done":
                ledger[eid] = {"status": "done", "segments": len(
                    project["storyboards"][eid]["technical"]["segments"])}
            continue
        job = jobs.get(blocked_job_id(row), {})
        approved = job.get("job_id") if job.get("job_id") in approved_ids else None
        if approved:
            targets = set(ids)
        elif retry_failed and (job.get("status") == "FAILED" or eid in retry_scopes and not row):
            targets = set(ids)
        else:
            continue
        held = unresolved_segments(db, pid, eid, targets, approved)
        excluded = {sid for group in held.values() for sid in group}
        scope = [sid for sid in ids if sid in targets and sid not in excluded]
        if not scope:
            continue
        generation = (retry_scopes.get(eid) or {}).get("attempt", 0) + 1
        retry_scopes[eid] = {"attempt": generation, "segment_ids": scope}
        if approved:
            retry_scopes[eid]["approved_job_id"] = approved
            flow.setdefault("retry_authorizations", []).append({
                "source_job_id": approved, "accepted_duplicate_charge": True,
                "created_at": time.time(), "project_version": project["version"],
            })
        ledger.pop(eid, None)
        scheduled.append(eid)

    done = sum(row.get("status") == "done" for row in ledger.values())
    flow.update(version=project["version"], index=done)
    if scheduled or done == len(project["episodes"]):
        flow.update(status="ACTIVE", error=None)
    else:
        _, _, counts = progress(db, flow, len(project["episodes"]))
        if counts:
            flow["error"] = pause_message(counts)
    auto.store.save()
    return auto._view(flow)
