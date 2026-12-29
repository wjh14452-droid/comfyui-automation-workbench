"""Local API for the workbench's persisted text runs."""
from __future__ import annotations

from contextlib import closing
import json
import sqlite3
from threading import RLock
from time import time
from uuid import uuid4

from fastapi import APIRouter
from pydantic import BaseModel, Field

from backend import native, storyboard_expansion as expansion
from backend.store import FlowError
from . import langgraph_text as pipeline


class RunBody(BaseModel):
    segment_ids: list[str] | None = Field(default=None, max_length=200)


class RepairBody(BaseModel):
    segment_id: str
    expected_version: int
    expected_result_sha256: str
    segment: dict


def create_router(engine, domains):
    router = APIRouter()
    database = engine.store.root / "workbench" / "langgraph.sqlite3"
    lock = RLock()
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS text_runs(
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL, episode_id TEXT NOT NULL,
            segment_ids TEXT, created_at REAL NOT NULL
        )""")

    def require_separate_run(project_id):
        # The whole-series coordinator owns its pending prompt work, including
        # account holds. A stale tab cannot launch a second writer on that scope.
        from .continuous_text import enabled
        with engine.store.read_context():
            data=engine.store.connection.execute(
                "SELECT json_extract(value,'$.auto_flows') FROM meta WHERE key='workbench'").fetchone()
        for flow in (json.loads(data[0] or '{}') if data else {}).values():
            if (flow.get("project_id")==project_id and flow.get("status") in ("ACTIVE","REVIEW","PAUSED")
                    and (enabled(flow) or flow.get("account_hold"))):
                raise FlowError("TEXT_FLOW_OWNS_EPISODE", "本集由整剧文本流程处理，请查看整剧进度或从原暂停处继续。",409)

    def record(run_id):
        with closing(sqlite3.connect(database)) as db:
            row = db.execute("SELECT id,project_id,episode_id,segment_ids FROM text_runs WHERE id=?",
                             (run_id,)).fetchone()
        if row is None:
            raise FlowError("LANGGRAPH_RUN_NOT_FOUND", "没有找到该文本运行。", 404)
        return {"run_id": row[0], "project_id": row[1], "episode_id": row[2],
                "segment_ids": json.loads(row[3])}

    def describe(info, status_override=None, detail=None):
        state, pending = pipeline.status(engine, database, info["run_id"])
        job_id = state.get("active_job_id") if pending else None
        job = pipeline.read_job(engine, job_id) if job_id else {}
        response = {**info, "status": status_override or (
            "ready" if not state else "waiting" if pending else "done"
        ), "completed": state.get("completed", []), "ready_segments": state.get("ready_segments", []),
            "batch_count": len(state.get("batches", [])), "pending_step": pending[0] if pending else None,
            "job_id": job_id, "job_status": job.get("status")}
        if detail:
            response["detail"] = detail
        return response

    def validate_episode(project_id, episode):
        project = pipeline.read_project(engine, project_id)
        if not any(ep["id"] == episode for ep in project["episodes"]):
            raise FlowError("LANGGRAPH_EPISODE_NOT_FOUND", "本项目没有该集。", 404)
        return project

    def find_open(project_id, episode):
        with closing(sqlite3.connect(database)) as db:
            rows = db.execute(
                "SELECT id FROM text_runs WHERE project_id=? AND episode_id=? ORDER BY created_at DESC",
                (project_id, episode),
            ).fetchall()
        for (run_id,) in rows:
            info = record(run_id)
            current = describe(info)
            if current["status"] != "done":
                return current
        return None

    def new_run(project_id, episode, ids):
        run_id = uuid4().hex
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("INSERT INTO text_runs VALUES (?,?,?,?,?)",
                       (run_id, project_id, episode, json.dumps(ids), time()))
        return record(run_id)

    @router.get("/projects/{project_id}/episodes/{episode}")
    def episode_status(project_id: str, episode: str):
        project = validate_episode(project_id, episode)
        with lock:
            active = find_open(project_id, episode)
            board = project.get("storyboards", {}).get(episode)
            current = bool(board and expansion.plan_current(project, episode))
            return {"current_storyboard": current, "project_version": project["version"],
                    "board_sha256": native.digest(board) if board else None,
                    "segment_ids": [sid for sid, _ in expansion.segment_rows(board)] if board else [],
                    "missing": expansion.missing_segments(project, episode) if current else [],
                    "run": active}

    @router.post("/projects/{project_id}/episodes/{episode}/runs")
    def create_run(project_id: str, episode: str, body: RunBody):
        require_separate_run(project_id)
        project = validate_episode(project_id, episode)
        with lock:
            active = find_open(project_id, episode)
            if active:
                if body.segment_ids is not None and active["segment_ids"] != body.segment_ids:
                    raise FlowError("LANGGRAPH_RUN_ACTIVE", "请先处理本集待续跑的文本任务。", 409)
                return active
            if not expansion.plan_current(project, episode):
                raise FlowError("LOCKED_STORYBOARD_REQUIRED", "请先在分镜页保存当集分镜。", 422)
            if pipeline.check_dialogue(engine, project, episode):
                raise FlowError("LANGGRAPH_DIALOGUE_CHECK", "当前分镜对白需先核对。", 422)
            if body.segment_ids is not None:
                missing = expansion.missing_segments(project, episode)
                if len(set(body.segment_ids)) != len(body.segment_ids) or any(
                    sid not in missing for sid in body.segment_ids
                ):
                    raise FlowError("EXPANSION_SEGMENTS_INVALID", "请选择当前待展开的分镜段。", 422)
            return describe(new_run(project_id, episode, body.segment_ids))

    @router.get("/runs/{run_id}")
    def status(run_id: str):
        return describe(record(run_id))

    @router.post("/runs/{run_id}/advance")
    def advance(run_id: str):
        with lock:
            info = record(run_id)
            require_separate_run(info["project_id"])
            state, pending = pipeline.status(engine, database, run_id)
            if not state or pending:
                initial = {key: info[key] for key in ("project_id", "episode_id", "segment_ids")}
                try:
                    pipeline.run(engine, database, run_id, initial if not state else None,
                                 wait_seconds=1.5)
                except pipeline.ReceiptPending:
                    return describe(info, "waiting")
                except (ValueError, FlowError) as exc:
                    return describe(info, "review", str(exc))
            return describe(info, "done")

    @router.get("/projects/{project_id}/episodes/{episode}/segments/{segment_id}")
    def segment(project_id: str, episode: str, segment_id: str):
        project = validate_episode(project_id, episode)
        board = project.get("storyboards", {}).get(episode)
        item = dict(expansion.segment_rows(board)).get(segment_id) if board else None
        if item is None:
            raise FlowError("LANGGRAPH_SEGMENT_NOT_FOUND", "没有找到该分镜段。", 404)
        return {"segment_id": segment_id, "segment": item, "expected_version": project["version"],
                "expected_result_sha256": native.digest(board)}

    @router.post("/projects/{project_id}/episodes/{episode}/repair")
    def repair(project_id: str, episode: str, body: RepairBody):
        require_separate_run(project_id)
        validate_episode(project_id, episode)
        with lock:
            if find_open(project_id, episode):
                raise FlowError("LANGGRAPH_RUN_ACTIVE", "请先处理本集待续跑的文本任务。", 409)
            request_id = "langgraph-edit:" + native.digest(body.model_dump())
            try:
                result = pipeline.repair_segment(engine, project_id, episode, body.segment_id,
                                                 body.segment, body.expected_version,
                                                 body.expected_result_sha256, request_id)
            except ValueError as exc:
                raise FlowError("LANGGRAPH_REPAIR_CHECK", str(exc), 422) from None
            result["run"] = describe(new_run(project_id, episode, [body.segment_id]))
            return result

    @router.post("/model-check")
    def model_check():
        identity = engine.provider.profile()
        if identity.get("mode") != "real" or not identity.get("configured"):
            raise FlowError("LANGGRAPH_API_NOT_CONFIGURED", "请在已配置 API 模式保存文本接口。", 422)
        from .langgraph_model_check import verify
        configuration = domains.load_provider_configuration(identity)
        if configuration.get("configuration_mismatch"):
            raise FlowError("LANGGRAPH_API_CONFIG_CHANGED", "接口配置已变化，请重新检测。", 409)
        try:
            return verify(configuration)
        except Exception as exc:
            raise FlowError("LANGGRAPH_MODEL_CHECK_FAILED",
                            "接口未完成结构化回执检测（" + type(exc).__name__ + "）。", 422) from None

    return router
