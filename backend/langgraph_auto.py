"""Run a workbench's automatic prompt stage through durable episode graphs."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import logging
import sqlite3
from threading import Event

from . import langgraph_text as graph
from . import native
from . import storyboard_expansion as expansion
from .maintenance import active as update_active
from .prompt_graph_resume import blocked_job_id, pause_message, progress, unresolved_segments
from .store import FlowError

log = logging.getLogger(__name__)


class AutomaticTextGraphs:
    def __init__(self, engine, *, wait_budget=None, on_timeout=None):
        self.engine = engine
        self.engine.langgraph_automatic = True
        self.checkpoint = engine.store.root / "workbench" / "langgraph-auto.sqlite3"
        self.checkpoint.parent.mkdir(parents=True, exist_ok=True)
        self.stop = Event()
        self._episode_lists = {}
        self.wait_budget = wait_budget
        self.on_timeout = on_timeout

    def _resume_wardrobe_protocol(self):
        from .auto_workflow import AutoWorkflow
        from .catalog_wardrobe import pending

        store = self.engine.store
        with store.read_context():
            value = store.connection.execute("SELECT value FROM meta WHERE key='workbench'").fetchone()
            if not value:
                return
            scheduled = [(row["id"], row["project_id"], row.get("job_id"))
                         for row in json.loads(value[0]).get("auto_flows", {}).values()
                         if row.get("langgraph_enabled") and row["status"] == "PAUSED" and not row.get("account_hold")
                         and row.get("plan_phase") == "catalog"]
        for fid, pid, jid in scheduled:
            if not jid:
                continue
            with store.project_write(pid):
                flow = store.state["workbench"].get("auto_flows", {}).get(fid)
                controls = store.state["controls"]
                if (not flow or flow.get("account_hold") or not flow.get("langgraph_enabled") or flow["status"] != "PAUSED" or flow.get("job_id") != jid
                        or controls.get(pid, {}).get("paused") or controls.get("_global", {}).get("paused")):
                    continue
                store.load_scoped_jobs(project_id=pid, ids=[jid])
                job = store.state["jobs"].get(jid, {})
                request = job.get("request", {})
                schema = request.get("response_format", {}).get("json_schema", {}).get("name")
                if job.get("status") != "FAILED" or job.get("stage") != "response_format" or schema != "r52_catalog_wardrobe_final_v2":
                    continue
                project = store.project(pid)
                frozen = project.get("planning_staging", {}).get("frozen", {})
                if (request.get("payload", {}).get("catalog_sha256") != frozen.get("catalog_sha256")
                        or not pending(frozen, [e["id"] for e in project["episodes"]])):
                    continue
                flow.update(status="ACTIVE", job_id=None, version=project["version"],
                            error=None, wardrobe_retry=0)
                AutoWorkflow(self.engine)._advance_catalog_review(flow, project)
                store.save()

    def _resume_reassemblable_text(self):
        store = self.engine.store
        with store.read_context():
            value = store.connection.execute("SELECT value FROM meta WHERE key='workbench'").fetchone()
        if value is None:
            return
        for fid, flow in json.loads(value[0]).get("auto_flows", {}).items():
            jid = flow.get("job_id")
            if (flow.get("account_hold") or not flow.get("langgraph_enabled") or flow.get("status") != "PAUSED" or flow.get("stage") != "plan"
                    or flow.get("plan_phase") not in ("catalog","relationships") or not jid):
                continue
            pid = flow["project_id"]
            with store.project_write(pid):
                current = store.state["workbench"]["auto_flows"].get(fid)
                flags = store.state["controls"]
                if (current != flow or flags.get(pid, {}).get("paused")
                        or flags.get("_global", {}).get("paused")):
                    continue
                store.load_scoped_jobs(project_id=pid, ids=[jid])
                job = store.state["jobs"].get(jid, {})
                if job.get("kind") not in ("plan_rel_batch","plan_catalog") or not job.get("raw"):
                    continue
                from .planning_followup import closed_relationship_stream_entries
                from .catalog_gap_replay import closed_gap_stream_wire
                format_failure = (job.get("kind") == "plan_rel_batch" and job.get("status") == "FAILED"
                                  and job.get("stage") == "response_format")
                if not (format_failure or closed_relationship_stream_entries(job) or closed_gap_stream_wire(job)):
                    continue
                project = store.project(pid)
                try:
                    reply = self.engine.reassemble_plan(pid,{
                        "expected_version":project["version"],"source_job_id":jid,"_compact_result":True})
                except FlowError:
                    continue
                current.update(status="ACTIVE",job_id=reply["job"]["id"],
                               version=project["version"],error=None)
                store.save()

    def _flows(self):
        if update_active(self.engine.store.root):
            return []
        db = self.engine.store.root / "r52.sqlite3"
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=8)) as conn:
            meta = dict(conn.execute("SELECT key,value FROM meta WHERE key IN ('workbench','controls')"))
        controls = json.loads(meta.get("controls", "{}"))
        if controls.get("_global", {}).get("paused"):
            return []
        workbench = json.loads(meta.get("workbench", "{}"))
        held = (workbench.get("worker_runtime") or {}).get("held_projects", {})
        return [
            f for f in workbench.get("auto_flows", {}).values()
            if not f.get("account_hold") and f.get("langgraph_enabled") and f.get("langgraph_handoff")
            and f["stage"] == "video_prompts" and f["status"] == "ACTIVE"
            and not f.get("langgraph_complete") and f["project_id"] not in held
            and not controls.get(f["project_id"], {}).get("paused")
        ]

    def _episode(self, flow, episode):
        engine = self.engine
        pid = flow["project_id"]
        retry = flow.get("langgraph_retry_scopes", {}).get(episode, {})
        run_id = "auto-flow:" + flow["id"] + ":" + episode
        if retry:
            run_id += ":r" + str(retry["attempt"])
        while not self.stop.is_set() and any(row["id"] == flow["id"] for row in self._flows()):
            try:
                state, pending = graph.status(engine, self.checkpoint, run_id)
                initial = None
                if not state:
                    initial = {"project_id": pid, "episode_id": episode}
                    if retry:
                        project = graph.read_project(engine, pid)
                        missing = set(expansion.missing_segments(project, episode))
                        initial["segment_ids"] = [sid for sid in retry["segment_ids"] if sid in missing]
                        if retry.get("approved_job_id"):
                            initial["approved_job_id"] = retry["approved_job_id"]
                result, pending = graph.run(
                    engine, self.checkpoint, run_id, initial,
                    wait_seconds=12, wait_budget=self.wait_budget,
                )
                if pending:
                    raise ValueError("当前运行仍有待执行步骤。")
                if retry:
                    project = graph.read_project(engine, pid)
                    missing = expansion.missing_segments(project, episode)
                    if missing:
                        with engine.store.read_context():
                            blocked = unresolved_segments(engine.store.connection, pid, episode, missing)
                        return {"status": "blocked", "run_id": run_id, "job_id": next(iter(blocked), None),
                                "error": "已保存修复段，其余片段仍待处理。", "segments": len(result["ready_segments"])}
                return {"status": "done", "run_id": run_id, "segments": len(result["ready_segments"])}
            except graph.ReceiptPending as exc:
                if self.on_timeout:
                    self.on_timeout(engine, self.checkpoint, run_id, exc)
            except graph.ExpansionReceiptBlocked as exc:
                return {"status": "blocked", "run_id": run_id, "job_id": exc.job_id, "error": str(exc)[:1000]}
            except FlowError as exc:
                if exc.code not in ("VERSION_CONFLICT", "JOB_IN_PROGRESS"):
                    return {"status": "blocked", "run_id": run_id, "error": str(exc)[:1000]}
                self.stop.wait(.5)
            except ValueError as exc:
                return {"status": "blocked", "run_id": run_id, "error": str(exc)[:1000]}
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).casefold() and "busy" not in str(exc).casefold():
                    raise
                self.stop.wait(.5)
        return None

    def _episode_ids(self, pid):
        # Scheduling uses only the source order, never a count or a partial board index.
        store = self.engine.store
        with store.read_context():
            row = store.connection.execute(
                "SELECT p.version FROM projects p JOIN project_cards c ON p.id=c.project_id "
                "WHERE p.id=? AND NOT coalesce(c.deleted_at,0)", (pid,)).fetchone()
            if not row:
                self._episode_lists.pop(pid, None)
                return None
            cached = self._episode_lists.get(pid)
            if cached is None or cached[0] != row[0]:
                ids = tuple(ep["id"] for ep in self.engine._read_project(pid)["episodes"])
                if pid not in self._episode_lists and len(self._episode_lists) >= 8:
                    self._episode_lists.pop(next(iter(self._episode_lists)))
                self._episode_lists[pid] = row[0], ids
                return ids
            return cached[1]

    def _record(self, pid, fid, episode, completion):
        store = self.engine.store
        # A progress update changes only the workflow ledger. Do not re-encode the project.
        with store.project_write(None):
            current = store.state["workbench"].get("auto_flows", {}).get(fid)
            if (not current or current.get("project_id") != pid or current["stage"] != "video_prompts"
                    or not current.get("langgraph_handoff")):
                return
            card = store.connection.execute(
                "SELECT episode_count FROM project_cards WHERE project_id=? AND NOT coalesce(deleted_at,0)",
                (pid,)).fetchone()
            if not card:
                return
            current.setdefault("langgraph_episodes", {})[episode] = completion
            summary, pending, counts = progress(store.connection, current, card[0])
            current["index"] = summary["completed"]
            job = pending.get(blocked_job_id(completion), {})
            if (current["status"] == "ACTIVE" and
                    job.get("category") in ("quota_exhausted", "authentication_or_permission")):
                current.update(status="PAUSED", error=pause_message(counts))
            store.save()

    def _finish(self, flow):
        pid = flow["project_id"]
        project = graph.read_project(self.engine, pid)
        ids = [row["id"] for row in project["episodes"]]
        ledger = flow.get("langgraph_episodes", {})
        if set(ledger) != set(ids):
            return
        blocked = [eid for eid in ids if ledger[eid].get("status") != "done"]
        coverage_complete = False
        if not blocked:
            shared = native.storyboard_batch(project)
            coverage_complete = all(expansion.plan_current(project, eid)
                                    and not expansion.missing_segments(project, eid, shared=shared)
                                    for eid in ids)
        with self.engine.store.project_write(pid):
            store = self.engine.store
            current = store.state["workbench"].get("auto_flows", {}).get(flow["id"])
            if not current or current["stage"] != "video_prompts" or current["status"] != "ACTIVE":
                return
            if store.project(pid)["version"] != project["version"] or current.get("langgraph_episodes", {}) != ledger:
                return
            if blocked:
                summary, _, counts = progress(store.connection, current, len(ids))
                current.update(status="PAUSED", index=summary["completed"], error=pause_message(counts))
            elif coverage_complete:
                current.update(langgraph_complete=True, version=project["version"])
            else:
                current.update(status="PAUSED", error="分镜或展开结果在最终回读前发生变化。")
            store.save()

    def serve(self):
        self._resume_wardrobe_protocol()
        from .catalog_gap_replay import resume_upgraded_gap_rule
        resume_upgraded_gap_rule(self.engine)
        self._resume_reassemblable_text()
        active = {}
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="R52-text-graph") as pool:
            while not self.stop.is_set():
                try:
                    for future, (pid, fid, eid) in list(active.items()):
                        if not future.done():
                            continue
                        try:
                            result = future.result()
                        except Exception as exc:
                            log.exception("Episode graph failed")
                            result = {"status": "blocked", "error": str(exc)[:1000]}
                        if result:
                            self._record(pid, fid, eid, result)
                        active.pop(future)
                    for flow in self._flows():
                        pid, fid = flow["project_id"], flow["id"]
                        reserved = {eid for _, existing, eid in active.values() if existing == fid}
                        slots = self.engine.storyboard_parallel_limit() - len(active)
                        if slots <= 0:
                            break
                        ledger = flow.get("langgraph_episodes", {})
                        ids = self._episode_ids(pid)
                        if ids is None:
                            continue
                        unsent = [eid for eid in ids if eid not in ledger and eid not in reserved]
                        if not unsent and not reserved:
                            self._finish(flow)
                        for eid in unsent[:slots]:
                            active[pool.submit(self._episode, flow, eid)] = (pid, fid, eid)
                except sqlite3.OperationalError as exc:
                    if "locked" not in str(exc).casefold() and "busy" not in str(exc).casefold():
                        raise
                self.stop.wait(.8)
