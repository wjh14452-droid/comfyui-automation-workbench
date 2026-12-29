"""Durable coordinator for the native R52 text queue and scoped edits."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import re
from time import monotonic, sleep
from typing import Callable, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from backend import native, scoped_storyboard_edit, storyboard_expansion, storyboard_repair


class ReceiptPending(TimeoutError):
    def __init__(self, job_id: str, seconds: float):
        super().__init__(f"任务 {job_id} 等待 {seconds:g} 秒后仍未完成，可以继续读取原任务。")
        self.job_id = job_id


class ExpansionReceiptBlocked(ValueError):
    def __init__(self, job):
        self.job_id = job["id"]
        detail = job.get("error") or "需核对原回执。"
        super().__init__(f"任务 {self.job_id}：{detail}")


class TextState(TypedDict, total=False):
    run_id: str
    project_id: str
    episode_id: str
    segment_ids: list[str]
    expected_inputs: dict[str, str]
    batches: list[list[str]]
    batch: int
    active_job_id: str
    completed: list[dict]
    ready_segments: list[str]
    repair_segment_ids: list[str]
    repair_of_job_id: str
    repair_attempt: int
    approved_job_id: str


def read_project(engine, project_id: str) -> dict:
    with engine.store.read_context():
        return engine._read_project(project_id)


def segment_snapshot(project: dict, episode: str) -> dict[str, str]:
    board = project["storyboards"][episode]
    expansions = board.get("prompt_expansion", {})
    return {
        sid: native.digest({"segment": segment, "expansion": expansions.get(sid)})
        for sid, segment in storyboard_expansion.segment_rows(board)
    }


def check_dialogue(engine, project: dict, episode: str, candidate: dict | None = None, *, prepared=None) -> list[dict]:
    board = project["storyboards"][episode]
    # Dialogue coverage only consumes frozen turns. Reading live image state
    # here previously entered the full store transaction out of scope.
    request = engine.request_for(project, "storyboard", episode, include_reference_status=False,
                                 prepared_episode=prepared)
    return storyboard_repair.dialogue_issues(
        board["technical"] if candidate is None else candidate,
        request["payload"]["required_dialogue"],
    )


def _checked_payload(engine, project, episode, error):
    # The director pass annotates its request. Leave the expansion's original
    # ledger and usage context untouched, without building a second native plan.
    from .snapshot_copy import copy_data
    request = native.storyboard_request(project, episode)
    prepared = copy_data({k:v for k,v in request.items() if k != 'context'})
    if check_dialogue(engine, project, episode, prepared=prepared):
        raise ValueError(error)
    return request["payload"]


def repair_segment(engine, project_id: str, episode: str, segment_id: str,
                   replacement: dict, expected_version: int, expected_sha256: str,
                   request_id: str) -> dict:
    """Correct a proven gap in a proposed edit before handing it to the native saver."""
    project = read_project(engine, project_id)
    board = project["storyboards"][episode]
    if project["version"] != expected_version or native.digest(board) != expected_sha256:
        raise ValueError("分镜或项目版本已变化，请重新读取当前段。")
    rows = storyboard_expansion.segment_rows(board)
    position = next((i for i, (sid, _) in enumerate(rows) if sid == segment_id), None)
    if position is None:
        raise ValueError("指定分镜段不存在。")
    request = engine.request_for(project, "storyboard", episode)
    candidate = deepcopy(board["technical"])
    candidate["segments"][position]["segment"] = deepcopy(replacement)
    turns = request["payload"]["required_dialogue"]
    issues = storyboard_repair.dialogue_issues(candidate, turns)
    repaired_ranges = []
    if issues:
        repaired = storyboard_repair.local_dialogue_completion(request, candidate)
        if repaired is None:
            raise ValueError("对白缺失的位置或归属有歧义，请复核指定分镜段。")
        corrected, repaired_ranges = repaired
        changed = [
            index for index, (a, b) in enumerate(zip(candidate["segments"], corrected["segments"]))
            if a != b
        ]
        if changed != [position]:
            raise ValueError("回补对白会影响其他分镜段，请复核原文。")
        candidate = corrected
    result = scoped_storyboard_edit.save(
        engine, project_id, episode, segment_id,
        {
            "expected_version": expected_version,
            "expected_result_sha256": expected_sha256,
            "request_id": request_id,
            "replacement": [candidate["segments"][position]["segment"]],
        },
    )
    return {"receipt": result["job"]["id"], "segment_id": segment_id,
            "issues": issues, "repaired_ranges": repaired_ranges,
            "project_version": result["project_version"]}


def read_job(engine, job_id: str) -> dict:
    return engine.get_job(job_id)["job"]


def dispatch_evidence(engine, job_id: str) -> dict:
    with engine.store.read_context():
        row = engine.store.connection.execute(
            "SELECT physical_dispatch_count,fixture_dispatch_count,usage_known,cost_known,outcome "
            "FROM usage_ledger WHERE job_id=?", (job_id,),
        ).fetchone()
        return dict(row) if row else {}


def _wait(engine, job_id: str, seconds: float) -> dict:
    with engine.store.status_reader() as read_status:
        return _wait_on_connection(engine, job_id, seconds, read_status)


def _wait_on_connection(engine, job_id, seconds, read_status):
    deadline = monotonic() + seconds
    visited = set()
    predecessor = None
    while True:
        # Retry links are published with the terminal state. Read a receipt
        # only when it settles or a successor needs its scope verified.
        if predecessor is not None or read_status(job_id) not in {"QUEUED", "RUNNING"}:
            job = read_job(engine, job_id)
            if predecessor is not None:
                if (job.get("service_retry_of_job_id") != predecessor["id"]
                        or any(job.get(k) != predecessor.get(k)
                               for k in ("project_id", "kind", "episode_id", "segment_ids"))):
                    raise ValueError("服务续跑任务的回执范围不一致。")
                predecessor = None
            if successor := job.get("service_retry_job_id"):
                visited.add(job_id)
                if not isinstance(successor, str) or successor in visited:
                    raise ValueError("服务续跑任务的回执链存在循环或编号无效。")
                predecessor, job_id = job, successor
                continue
            if job["status"] not in {"QUEUED", "RUNNING"}:
                return job
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise ReceiptPending(job_id, seconds)
        sleep(min(0.15, remaining))


def _missing_for_batch(project, episode, ids, expected, payload):
    if not storyboard_expansion.plan_current(project, episode):
        raise ValueError("待展开分镜输入已变化，旧回执仍已保留。")
    board = project["storyboards"][episode]
    rows = dict(storyboard_expansion.segment_rows(board))
    saved = board.get("prompt_expansion") or {}
    missing = []
    for sid in ids:
        if sid not in rows:
            raise ValueError("待展开分镜输入已变化，旧回执仍已保留。")
        stamp = storyboard_expansion.segment_fingerprint(project, episode, sid, payload)
        if stamp != expected[sid]:
            raise ValueError("待展开分镜输入已变化，旧回执仍已保留。")
        row = saved.get(sid)
        if not storyboard_expansion.saved_directions_current(row, sid, rows[sid]) or row.get("input_sha256") != stamp:
            missing.append(sid)
    return missing


def _retain_complete_rows(engine, state, job):
    from .auto_workflow import AutoWorkflow

    with engine.store.project_write(state["project_id"]):
        p = engine.store.project(state["project_id"])
        eid = state["episode_id"]
        ids = state["batches"][state["batch"]]
        payload = storyboard_expansion.validation_payload(p,eid)
        still_missing = _missing_for_batch(p, eid, ids, state["expected_inputs"], payload)
        if not still_missing:
            return []
        if not (job.get("status") == "SUCCEEDED"
                or job.get("status") == "FAILED" and job.get("stage") == "response_format"
                and job.get("raw_available")):
            if job.get("status") == "UNKNOWN" and job.get("raw_available"):
                engine.store.load_scoped_jobs(project_id=p["id"], ids=[job["id"]])
                source = engine.store.state["jobs"][job["id"]]
                if engine._recover_video_stream_prefix(p, source):
                    engine.store.save()
                    if all(storyboard_expansion.expansion_matches(p, eid, sid, payload) for sid in still_missing):
                        return []
            raise ExpansionReceiptBlocked(job)
        prior = len(still_missing)
        still_missing = AutoWorkflow(engine)._reuse_expansion_receipts(
            {}, p, eid, still_missing, only_job=job["id"])
        if len(still_missing) < prior:
            engine.store.save()
        elif job.get("status") == "SUCCEEDED" and not job.get("published"):
            raise ExpansionReceiptBlocked(job)
        return still_missing


def _graph(engine, checkpointer, wait_seconds: float,
           wait_budget: Callable[[TextState], float] | None):
    def plan(state: TextState) -> dict:
        project = read_project(engine, state["project_id"])
        episode = state["episode_id"]
        if not storyboard_expansion.plan_current(project, episode):
            raise ValueError("请先保存当前制作稿的整集分镜。")
        payload = _checked_payload(engine, project, episode, "当前分镜的对白未通过原稿核对。")
        missing = storyboard_expansion.missing_segments(project, episode, payload)
        requested = state.get("segment_ids")
        if requested is not None:
            automatic = str(state["run_id"]).startswith("auto-flow:")
            allowed = (dict(storyboard_expansion.segment_rows(project["storyboards"][episode]))
                       if automatic else set(missing))
            if len(set(requested)) != len(requested) or any(sid not in allowed for sid in requested):
                raise ValueError("请选择仍需展开的有效分镜段。")
            missing_ids = set(missing)
            missing = [sid for sid in requested if sid in missing_ids]
        return {
            "batches": [missing[i:i + 4] for i in range(0, len(missing), 4)],
            "expected_inputs": {
                sid: storyboard_expansion.segment_fingerprint(project, episode, sid, payload) for sid in missing
            },
            "batch": 0, "completed": [],
        }

    def submit(state: TextState, *, repairing=False) -> dict:
        project_id, episode = state["project_id"], state["episode_id"]
        request_id = f"langgraph:{state['run_id']}:{state['batch']}"
        attempt = state.get("repair_attempt", 0) + 1 if repairing else 0
        if repairing:
            request_id += f":repair:{attempt}"
        ids = state["repair_segment_ids"] if repairing else state["batches"][state["batch"]]
        with engine.store.read_context():
            receipt = engine.store.connection.execute(
                "SELECT job_id FROM request_receipts WHERE project_id=? AND request_id=?",
                (project_id, request_id),
            ).fetchone()
        if receipt:
            job = read_job(engine, receipt["job_id"])
            issued = job.get("segment_ids") or []
            if job.get("episode_id") != episode or not issued or issued != [sid for sid in ids if sid in issued]:
                raise ValueError("原任务回执的集数或段范围发生冲突。")
            return {"active_job_id": job["id"], "repair_attempt": attempt, "repair_segment_ids": []}
        project = read_project(engine, project_id)
        payload = storyboard_expansion.validation_payload(project,episode)
        missing = _missing_for_batch(project, episode, ids, state["expected_inputs"], payload)
        if not missing:
            return complete_batch(state, None)
        if str(state["run_id"]).startswith("auto-flow:"):
            from .prompt_graph_resume import unresolved_segments
            with engine.store.read_context():
                pending = unresolved_segments(engine.store.connection, project_id, episode, missing,
                                              state.get("approved_job_id"))
            if pending:
                raise ExpansionReceiptBlocked({
                    "id": next(iter(pending)), "error": "该段原请求仍待确认，已保留回执。",
                })
        body = {
            "kind": "video_prompts", "episode_id": episode, "segment_ids": missing,
            "request_id": request_id, "expected_version": project["version"],
            "expected_provider_mode": engine.provider.profile()["mode"],
            "_compact_result": True,
        }
        if repairing:
            body["auto_repair_of_job_id"] = state["repair_of_job_id"]
        result = engine.start_job(project_id, body)
        return {"active_job_id": result["job"]["id"], "repair_attempt": attempt, "repair_segment_ids": []}

    def repair(state: TextState) -> dict:
        return submit(state, repairing=True)

    def complete_batch(state: TextState, job_id: str | None) -> dict:
        ids = state["batches"][state["batch"]]
        completed = [*state["completed"], {"job_id": job_id, "segment_ids": ids}]
        return {"completed": completed, "batch": state["batch"] + 1, "repair_attempt": 0,
                "active_job_id": "", "repair_segment_ids": []}

    def wait(state: TextState) -> dict:
        seconds = wait_budget(state) if wait_budget else wait_seconds
        job = _wait(engine, state["active_job_id"], seconds)
        missing = _retain_complete_rows(engine, state, job)
        if missing:
            if state.get("repair_attempt", 0) >= 2:
                raise ValueError(f"任务 {job['id']} 的定向修正已尝试两次，保留已通过的段和回执。")
            return {"repair_segment_ids": missing, "repair_of_job_id": job["id"]}
        return complete_batch(state, job["id"])

    def next_step(state: TextState) -> str:
        if state.get("repair_segment_ids"):
            return "repair"
        return "submit" if state["batch"] < len(state["batches"]) else "verify"

    def after_submission(state: TextState) -> str:
        return "wait" if state.get("active_job_id") else next_step(state)

    def verify(state: TextState) -> dict:
        project = read_project(engine, state["project_id"])
        episode = state["episode_id"]
        payload = _checked_payload(engine, project, episode, "最终回读发现对白与确认稿不符。")
        return {"ready_segments": [
            sid for sid, _ in storyboard_expansion.segment_rows(project["storyboards"][episode])
            if storyboard_expansion.expansion_matches(project, episode, sid, payload)
        ]}

    graph = StateGraph(TextState)
    graph.add_node("plan", plan)
    graph.add_node("submit", submit)
    graph.add_node("repair", repair)
    graph.add_node("wait", wait)
    graph.add_node("verify", verify)
    graph.add_edge(START, "plan")
    graph.add_conditional_edges("plan", next_step, ["submit", "verify"])
    graph.add_conditional_edges("submit", after_submission, ["wait", "submit", "verify"])
    graph.add_conditional_edges("repair", after_submission, ["wait", "submit", "verify"])
    graph.add_conditional_edges("wait", next_step, ["repair", "submit", "verify"])
    graph.add_edge("verify", END)
    return graph.compile(checkpointer=checkpointer)


def run(engine, checkpoint: Path, run_id: str, initial: TextState | None = None, *,
        wait_seconds: float = 30, wait_budget=None) -> tuple[dict, tuple]:
    if not re.fullmatch(r"[A-Za-z0-9:_-]{1,120}", run_id):
        raise ValueError("任务续跑编号无效。")
    config = {"configurable": {"thread_id": run_id}}
    with SqliteSaver.from_conn_string(str(checkpoint)) as saver:
        graph = _graph(engine, saver, wait_seconds, wait_budget)
        snapshot = graph.get_state(config)
        if initial is not None:
            if snapshot.values:
                raise ValueError("该编号已有任务，请直接续跑。")
            graph.invoke({**initial, "run_id": run_id}, config, durability="sync")
        elif not snapshot.values:
            raise ValueError("没有找到可续跑的任务。")
        elif snapshot.next:
            graph.invoke(None, config, durability="sync")
        state = graph.get_state(config)
        return state.values, state.next


def status(engine, checkpoint: Path, run_id: str) -> tuple[dict, tuple]:
    with SqliteSaver.from_conn_string(str(checkpoint)) as saver:
        snapshot = _graph(engine, saver, 30, None).get_state({"configurable": {"thread_id": run_id}})
        return snapshot.values, snapshot.next

