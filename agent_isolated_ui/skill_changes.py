"""Project Skill revisions and the Agent's durable, scoped review decisions."""
import hashlib
import json
import uuid
from contextlib import closing


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS skill_changes(
        change_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, stage TEXT NOT NULL,
        revision INTEGER NOT NULL, previous_content TEXT NOT NULL, content TEXT NOT NULL,
        status TEXT NOT NULL, targets TEXT, reason TEXT, evidence TEXT NOT NULL DEFAULT '{}',
        UNIQUE(project_id,stage,revision))""")


def _row(row):
    item = dict(row)
    item["targets"] = json.loads(item["targets"]) if item["targets"] is not None else None
    item["evidence"] = json.loads(item["evidence"])
    return item


def _latest(db, pid, stage):
    return db.execute("SELECT * FROM skill_changes WHERE project_id=? AND stage=? ORDER BY revision DESC LIMIT 1",
                      (pid, stage)).fetchone()


def _binding(content, revision):
    return {"revision": revision, "content_sha256": hashlib.sha256(content.encode()).hexdigest()}


def binding(connect, pid, stage):
    with closing(connect()) as db, db:
        _schema(db)
        db.execute("BEGIN")
        row = _latest(db, pid, stage)
        setting = db.execute("SELECT content FROM settings WHERE project_id=? AND stage=?", (pid, stage)).fetchone()
        return _binding(setting[0] if setting else "", row["revision"] if row else 0)


def update(connect, pid, stage, content, *, expected_revision=None):
    with closing(connect()) as db, db:
        _schema(db)
        db.execute("BEGIN IMMEDIATE")
        last = _latest(db, pid, stage)
        revision = last["revision"] if last else 0
        previous = db.execute("SELECT content FROM settings WHERE project_id=? AND stage=?", (pid, stage)).fetchone()
        old = previous[0] if previous else ""
        if expected_revision is not None and expected_revision != revision:
            raise ValueError("阶段规则版本已变化，请重新读取")
        changed = old != content
        change_id = last["change_id"] if last else None
        if changed:
            revision += 1
            change_id = uuid.uuid4().hex
            db.execute("""INSERT INTO settings(project_id,stage,content) VALUES(?,?,?)
                ON CONFLICT(project_id,stage) DO UPDATE SET content=excluded.content""", (pid, stage, content))
            db.execute("UPDATE skill_changes SET status='superseded' WHERE project_id=? AND stage=? AND status='pending'", (pid, stage))
            db.execute("""INSERT INTO skill_changes(change_id,project_id,stage,revision,previous_content,content,status)
                VALUES(?,?,?,?,?,?,'pending')""", (change_id, pid, stage, revision, old, content))
        return {"saved":True,"changed":changed,"project_id":pid,"stage":stage,"change_id":change_id,**_binding(content,revision)}


def list_changes(connect, pid, pending_only=True):
    with closing(connect()) as db, db:
        _schema(db)
        rows = [_row(r) for r in db.execute("SELECT * FROM skill_changes WHERE project_id=? ORDER BY rowid", (pid,))]
    predecessors = {}
    for change in rows:
        stage = change["stage"]
        if change["status"] == "superseded":
            predecessors.setdefault(stage, []).append({k:change[k] for k in
                ("revision","previous_content","content","targets","evidence")})
        elif change["status"] == "reviewed":
            predecessors.pop(stage, None)
        else:
            change["unreviewed_predecessors"] = predecessors.get(stage, [])
    return [c for c in rows if not pending_only or c["status"] == "pending"]


def _pending(db, pid, change_id):
    row = db.execute("SELECT * FROM skill_changes WHERE project_id=? AND change_id=? AND status='pending'",
                     (pid, change_id)).fetchone()
    if not row:
        raise ValueError("规则变更已处理或已被新版取代，请读取最新变更")
    return _row(row)


def _key(target):
    return _json(target)


def _legacy_receipts(db, pid, target):
    """Older reviews kept their author and source binding in the local workflow journal."""
    rows = db.execute("""SELECT source_hash,receipt FROM workflow_steps WHERE project_id=? AND episode_id=?
        AND ((stage='storyboard' AND segment_id='') OR (stage='video_prompts' AND segment_id=?))""",
        (pid,target["episode_id"],target["segment_id"]))
    linked = {}
    for source, body in rows:
        saved = json.loads(body)
        receipt = saved.get("receipt") or {}
        if saved.get("saved") and receipt and saved.get("review"):
            linked[receipt["run_id"]] = {"receipt":receipt, "review":saved["review"],
                                         "source_hash":source,"segment_ids":saved.get("segment_ids")}
    return linked


def tools_for(pid, run_id, *, connect, project):
    from langchain_core.tools import tool
    if __package__:
        from . import pipeline, stage_writer as writer
    else:
        import pipeline
        import stage_writer as writer

    @tool
    def plan_skill_review(change_id: str, targets_json: str, reason: str) -> str:
        """通过比较新版与旧版规则确定受影响范围。targets_json 为对象数组，字段 episode_id、segment_id、shot_index（一基；-1 代表最后镜头）；非镜头阶段只需 episode_id。无已有相关成果时可传 []。"""
        targets = json.loads(targets_json)
        if not isinstance(targets, list) or not reason.strip():
            raise ValueError("须说明影响范围并提交目标数组")
        p = project(pid)
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            change = _pending(db, pid, change_id)
            stage = change["stage"]
            episodes = {e["id"] for e in p["episodes"]}
            output = []
            for raw in targets:
                eid = raw["episode_id"]
                if eid not in episodes:
                    raise ValueError("集号不属于本项目")
                target = {"episode_id":eid}
                if stage in ("storyboard","video_prompts"):
                    sid = raw["segment_id"]
                    board = p.get("storyboards", {}).get(eid) or {}
                    segments = dict(writer.expansion.segment_rows(board))
                    shots = segments[sid]["shots"]
                    index = raw["shot_index"]
                    if index == -1:
                        index = len(shots)
                    if type(index) is not int or not 1 <= index <= len(shots):
                        raise ValueError("镜号不在已保存分镜范围内")
                    target.update(segment_id=sid, shot_index=index)
                if target not in output:
                    output.append(target)
            if any(k != "scope_check" for k in change["evidence"]) and change["targets"] != output:
                raise ValueError("已有目标复核记录，不能覆盖范围")
            evidence = change["evidence"]
            evidence.pop("scope_check", None)
            if not output:
                available = {eid:[sid for sid,_ in writer.expansion.segment_rows(board or {})]
                             for eid,board in p.get("storyboards",{}).items()}
                evidence["scope_check"] = {"project_version":p["version"],"episodes":sorted(episodes),
                    "available_segments":available,"stage_outputs":[[r[0],r[1]] for r in db.execute(
                        "SELECT episode_id,segment_id FROM workflow_steps WHERE project_id=? AND stage=? ORDER BY episode_id,segment_id",
                        (pid,stage))],"reason":reason}
            db.execute("UPDATE skill_changes SET targets=?, reason=?, evidence=? WHERE change_id=?",
                       (_json(output), reason, _json(evidence), change_id))
            return _json({"targets":output,"change_id":change_id})

    def selected(db, change_id, target):
        change = _pending(db, pid, change_id)
        if target not in (change["targets"] or []):
            raise ValueError("请先在 plan_skill_review 中登记该目标")
        return change

    @tool
    def inspect_skill_shot(change_id: str, episode_id: str, segment_id: str, shot_index: int, reason: str) -> str:
        """读取已登记镜头实际的分镜、英文提示词、原稿及签名。只能用此 inspection_hash 提交该镜头的复核。"""
        target = dict(episode_id=episode_id, segment_id=segment_id, shot_index=shot_index)
        with closing(connect()) as db:
            change = selected(db, change_id, target)
            historical = _legacy_receipts(db, pid, target)
        return _json(writer.skill_shot_view(project(pid), change, target, historical=historical))

    @tool
    def review_skill_shot(change_id: str, episode_id: str, segment_id: str, shot_index: int,
                          inspection_hash: str, reason: str, director_plan: str = "", description: str = "",
                          video_direction: str = "") -> str:
        """复核已读取的同一镜头，填写需替换的完整字段。director_plan/description 用原语言，video_direction 用英文。原字段已符合规则可留空，reason 须写出实际复核依据。"""
        if not reason.strip():
            raise ValueError("请填写逐镜复核说明")
        target = dict(episode_id=episode_id, segment_id=segment_id, shot_index=shot_index)
        edits = {k:v for k,v in dict(director_plan=director_plan,description=description,video_direction=video_direction).items() if v}
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            change = selected(db, change_id, target)
            proof, checkpoints = writer.review_skill_shot(pid, run_id, change, target, inspection_hash, edits, reason,
                                                         historical=_legacy_receipts(db, pid, target))
            for checkpoint in checkpoints:
                receipt = checkpoint["receipt"]
                native_scope = receipt["workflow_checkpoint"]
                key = (pid, episode_id, receipt["stage"], native_scope["scope_segment_id"])
                if not pipeline.store_checkpoint_in(db, key, native_scope["source_hash"], checkpoint):
                    raise ValueError("已有不同的更高版本回执，请重新读取")
            evidence = change["evidence"]
            evidence[_key(target)] = proof
            db.execute("UPDATE skill_changes SET evidence=? WHERE change_id=?", (_json(evidence), change_id))
        return _json(proof)

    @tool
    def finish_skill_review(change_id: str, reason: str) -> str:
        """全部登记目标已复核后关闭该次规则变更。非镜头阶段须已由 perform_step 写入此版本的新回执。"""
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            change = _pending(db, pid, change_id)
            if change["targets"] is None or not reason.strip():
                raise ValueError("请先登记影响范围并完成复核")
            p = project(pid)
            for target in change["targets"]:
                evidence = change["evidence"].get(_key(target))
                if "shot_index" in target:
                    view = writer.skill_shot_view(p, change, target, historical=_legacy_receipts(db,pid,target))
                    if evidence is None or view["content_sha256"] != evidence["after_sha256"]:
                        raise ValueError("目标镜头仍需复核 "+_key(target))
                else:
                    row = db.execute("""SELECT receipt FROM workflow_steps WHERE project_id=? AND episode_id=?
                        AND stage=? AND segment_id=''""", (pid,target["episode_id"],change["stage"])).fetchone()
                    receipt = json.loads(row[0])["receipt"] if row else {}
                    if receipt.get("workflow_checkpoint",{}).get("skill") != _binding(change["content"], change["revision"]):
                        raise ValueError("目标阶段仍需依新版规则核对 "+_key(target))
                    change["evidence"][_key(target)] = {"receipt_id":receipt["run_id"]}
            db.execute("UPDATE skill_changes SET status='reviewed', evidence=? WHERE change_id=?",
                       (_json(change["evidence"]),change_id))
        return _json({"reviewed":True,"change_id":change_id,"targets":change["targets"]})

    return [plan_skill_review, inspect_skill_shot, review_skill_shot, finish_skill_review]
