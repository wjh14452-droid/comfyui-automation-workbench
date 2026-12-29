"""Revisioned, project-bound Agent drafts. Only the runner's save closure can publish."""
import hashlib
import json
import sqlite3
from contextlib import closing
from typing import Any, Literal

from langchain_core.tools import tool
from pydantic import BaseModel, StrictInt, StrictStr

if __package__:
    from . import board_review
    from .isolated_paths import CANDIDATES, LEGACY_CANDIDATES
    from .workflow_tools import _request
else:
    import board_review
    from isolated_paths import CANDIDATES, LEGACY_CANDIDATES
    from workflow_tools import _request


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class CandidateEdit(BaseModel):
    path: list[StrictStr | StrictInt]
    op: Literal["set","remove"] = "set"
    value: Any = None


def _object(raw):
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("需要 JSON 对象")
    return value


def _visible_text(content):
    if isinstance(content,str):
        return content
    if isinstance(content,list):
        return "".join(part if isinstance(part,str) else part.get("text","")
                       for part in content if isinstance(part,(str,dict)))
    return ""


def _mixed_action_repair(request, general):
    """Keep an exact replacement range when lost source actions and dialogue share it."""
    from backend import storyboard_repair

    if general.get("patch_contract")!=storyboard_repair.FULL_DIALOGUE_CONTRACT:
        return None
    issues=general["payload"].get("technical_issues",[])
    actions=[issue for issue in issues if issue.get("code")=="MISSING_ACTION_ANCHOR"]
    if not actions:
        return None
    prior=general["candidate_before_patch"]
    diagnostic=general["payload"]["candidate"]
    payload=request["payload"]
    affected=set()
    missing_lines=[]
    for issue in issues:
        code=issue["code"]
        if code=="MISSING_ACTION_ANCHOR":
            bounds=storyboard_repair._action_repair_range(diagnostic,payload,issue["paragraph_id"])
            if not bounds:
                return None
            affected.update(range(*bounds))
        elif code in {"DIALOGUE_COVERAGE_OR_ORDER","DIALOGUE_INCOMPLETE"} and issue.get("missing_ranges"):
            missing_lines.extend(issue["missing_ranges"])
        elif code=="UNISSUED_REFERENCE" and isinstance(issue.get("ref"),str):
            matches={i for i,row in enumerate(prior["segments"]) if _json(issue["ref"]) in _json(row)}
            if not matches:
                return None
            affected.update(matches)
        elif type(issue.get("segment_index")) is int and 0<=issue["segment_index"]<len(prior["segments"]):
            affected.add(issue["segment_index"])
        else:
            return None
    start,end=min(affected),max(affected)+1
    if end-start>=len(prior["segments"]):
        return None
    expected=storyboard_repair.expected_range_dialogue_parts(diagnostic,payload["required_dialogue"],start,end)
    if expected is None or any(not any(row["turn_ref"]==gap["turn_ref"]
            and row["part_start"]<=gap["part_start"]<gap["part_end"]<=row["part_end"] for row in expected)
            for gap in missing_lines):
        return None
    return storyboard_repair.build_range(request,prior,start,end,expected,issues)


def _interrupted_board(raw, episode_id):
    from backend.storyboard_repair import retained_prefix

    try:
        plan=_object(raw)
    except ValueError:
        plan=retained_prefix(raw)
    if plan.get("episode_id",episode_id)!=episode_id:
        raise ValueError("在途草稿的集号与请求不一致")
    segments=plan.get("segments")
    if not isinstance(segments,list) or not segments:
        raise ValueError("在途回执中没有完整的分镜段")
    for row in segments:
        segment=row.get("segment",row)
        if not isinstance(segment.get("shots"),list) or not segment["shots"]:
            raise ValueError("在途回执包含没有完整镜头的片段")
    return {"plan":{**plan,"episode_id":episode_id}}


def _filename(pid, stage, episode_id, segment_id, run_id):
    binding = _json([pid, stage, episode_id, segment_id, run_id])
    return hashlib.sha256(binding.encode()).hexdigest() + ".sqlite3"


def _read_draft(path):
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        row = db.execute("SELECT revision,version,payload FROM draft WHERE id=1").fetchone()
        if not row:
            return None
        origin = _source(db) if db.execute("SELECT 1 FROM sqlite_master WHERE name='draft_origin'").fetchone() else None
        return (*row, origin)


def draft_info(pid, stage, episode_id, segment_id, run_id, source_hash):
    name = _filename(pid,stage,episode_id,segment_id,run_id)
    row = _read_draft(CANDIDATES / name)
    legacy = False
    if not row and source_hash and CANDIDATES != LEGACY_CANDIDATES:
        row = _read_draft(LEGACY_CANDIDATES / name)
        if not row or row[3] != source_hash:
            return None
        legacy = True
    if not row:
        return None
    rev, version, raw, origin = row
    body = json.loads(raw)
    segments = body.get("plan",body).get("segments",[])
    return {"revision":rev,"project_version":version,"payload_chars":len(raw),"segment_count":len(segments),
            "source_matches":origin == source_hash if origin and source_hash else None,
            "storage":"verified_legacy" if legacy else "current"}


def _workspace(pid, stage, episode_id, segment_id, run_id, source_hash=None):
    name = _filename(pid,stage,episode_id,segment_id,run_id)
    CANDIDATES.mkdir(exist_ok=True, parents=True)
    path = CANDIDATES / name
    with closing(sqlite3.connect(path,timeout=30)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("CREATE TABLE IF NOT EXISTS draft(id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER, version INTEGER, payload TEXT)")
        conn.execute("CREATE TABLE IF NOT EXISTS draft_origin(id INTEGER PRIMARY KEY CHECK(id=1), source_hash TEXT)")
        conn.execute("""CREATE TABLE IF NOT EXISTS native_attempts(id INTEGER PRIMARY KEY, source_hash TEXT,
            revision INTEGER NOT NULL, input_hash TEXT NOT NULL, status TEXT NOT NULL, error_kind TEXT)""")
        if source_hash and CANDIDATES != LEGACY_CANDIDATES and not conn.execute("SELECT 1 FROM draft WHERE id=1").fetchone():
            row = _read_draft(LEGACY_CANDIDATES / name)
            if row and row[3] == source_hash:
                rev, version, raw, origin = row
                _object(raw)
                conn.execute("INSERT INTO draft VALUES(1,?,?,?)", (rev,version,raw))
                conn.execute("INSERT OR REPLACE INTO draft_origin VALUES(1,?)",(origin,))
    return path


def native_attempt_history(pid,stage,eid,sid,run,source_hash):
    path = CANDIDATES / _filename(pid,stage,eid,sid,run)
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='native_attempts'").fetchone():
            return []
        rows = db.execute("""SELECT id,revision,status,error_kind FROM native_attempts
            WHERE source_hash IS ? ORDER BY id DESC LIMIT 6""",(source_hash,))
        return [dict(zip(("attempt_id","draft_revision","status","error_kind"),row)) for row in rows]


def _begin_native_request(path, source_hash, revision, input_hash, stage):
    with closing(sqlite3.connect(path,timeout=30)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if _current(db)[0] != revision:
            raise ValueError("草稿版本已变化，请读取当前草稿")
        previous = db.execute("""SELECT status FROM native_attempts WHERE source_hash IS ? AND revision=? AND input_hash=?
            ORDER BY id DESC LIMIT 2""",(source_hash,revision,input_hash)).fetchall()
        if stage == "storyboard" and len(previous) == 2 and all(r[0] in ("unconfirmed","interrupted","invalid") for r in previous):
            raise ValueError("相同输入及草稿版本已有两次完整分镜请求未产出草稿。请读现有候选，"
                             "自行按原生契约用 put_candidate_segment 分段写入；没有草稿时先 start_candidate。")
        return db.execute("""INSERT INTO native_attempts(source_hash,revision,input_hash,status)
            VALUES(?,?,?,'unconfirmed')""",(source_hash,revision,input_hash)).lastrowid


def _finish_native_request(path, attempt, status, error_kind=None):
    with closing(sqlite3.connect(path,timeout=30)) as db, db:
        db.execute("UPDATE native_attempts SET status=?,error_kind=? WHERE id=?",(status,error_kind,attempt))


def _current(conn):
    row = conn.execute("SELECT revision,version,payload FROM draft WHERE id=1").fetchone()
    return (0, None, {}) if row is None else (row[0], row[1], json.loads(row[2]))


def _source(conn):
    row = conn.execute("SELECT source_hash FROM draft_origin WHERE id=1").fetchone()
    return row[0] if row else None


def _persist(conn, revision, version, payload, source_hash):
    conn.execute("INSERT OR REPLACE INTO draft VALUES(1,?,?,?)", (revision, version, _json(payload)))
    if source_hash is not None:
        conn.execute("INSERT OR REPLACE INTO draft_origin VALUES(1,?)", (source_hash,))


def save_candidate(pid, stage, episode_id, segment_id, run_id, version, payload_json, source_hash):
    """Keep explicitly submitted material inspectable even when the native write fails."""
    try:
        payload = _object(payload_json)
        _json(payload)
    except (ValueError, TypeError):
        return
    path = _workspace(pid, stage, episode_id, segment_id, run_id, source_hash)
    with closing(sqlite3.connect(path, timeout=30)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        revision, old_version, old_payload = _current(conn)
        old_source = _source(conn)
        if old_source == source_hash and old_version is not None and (
                old_version > version or (old_version == version and old_payload == payload)):
            return
        _persist(conn, revision + 1, version, payload, source_hash)


def tools_for(pid, stage, episode_id, *, project, save, model=None, skill="", segment_id="", run_id="", source_hash=None):
    segmented = stage in ("storyboard", "video_prompts")
    path = _workspace(pid, stage, episode_id, segment_id, run_id, source_hash)

    def matching_source(conn):
        origin = _source(conn)
        return None if origin is None else origin == source_hash

    def plan(payload):
        return payload.get("plan", payload) if stage == "storyboard" else payload

    def info(revision, version, payload):
        result = {"revision": revision, "expected_version": version}
        if not segmented:
            return result
        body = plan(payload)
        rows = body.get("segments", []) if isinstance(body, dict) else []
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            return result
        return {**result, "segment_count": len(rows),
                "segment_ids": [row.get("segment_id") or f"SEG{i:04d}" for i, row in enumerate(rows, 1)]}

    @tool
    def inspect_candidate_dialogue() -> str:
        """逐轮返回候选分镜使用的对白区间、原文长度、原文、镜头和顺序，供 Agent 自行复核修订。"""
        from collections import defaultdict
        with closing(sqlite3.connect(path)) as conn:
            rev,version,payload=_current(conn)
        if stage!='storyboard' or not payload:
            return '本工具用于已保存的分镜候选。'
        p=project(pid)
        ep=next(e for e in p['episodes'] if e['id']==episode_id)
        context=_request(p,ep,'storyboard',[])['payload']
        turns=context['required_dialogue']
        actual=defaultdict(list)
        for n,row in enumerate(plan(payload)['segments'],1):
            for j,shot in enumerate(row.get('segment',row)['shots'],1):
                for line in shot.get('dialogue',[]):
                    actual[line['turn_ref']].append([n,j,line.get('part_start'),line.get('part_end'),
                        line.get('start'),line.get('end'),line.get('addressee_ref'),line.get('delivery')])
        previous=p.get('storyboards', {}).get(episode_id, {}).get('technical')
        issues=board_review.problems(plan(payload),context,previous=previous)
        return _json({'revision':rev,'issues':issues,
            'range_fields':['segment','shot','part_start','part_end','start','end','addressee_ref','delivery'],
            'turns':[{'ref':t['turn_ref'],'speaker':t['speaker'],'source':t['text'],'length':len(t['text']),
                      'segment_shot_ranges':actual[t['turn_ref']]} for t in turns]})

    def update(revision, transform, *, version=None, replace=False):
        with closing(sqlite3.connect(path, timeout=30)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            old_revision, old_version, payload = _current(conn)
            if old_revision != revision:
                raise ValueError(f"草稿版本已变化，当前 revision={old_revision}")
            if not replace and matching_source(conn) is False:
                raise ValueError("草稿绑定的原稿已变化，请创建新草稿")
            value = transform(payload)
            body = plan(value)
            if not isinstance(body, dict) or value.get("episode_id", episode_id) != episode_id or body.get("episode_id", episode_id) != episode_id:
                raise ValueError("草稿集号不符或格式无效")
            if segmented:
                rows = body.get("segments")
                if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                    raise ValueError("segments 须为 JSON 对象数组")
            new_version = old_version if version is None else version
            meta = info(revision + 1, new_version, value)
            ids = meta.get("segment_ids", [])
            if any(not isinstance(sid, str) for sid in ids) or len(set(ids)) != len(ids):
                raise ValueError("草稿包含重复段号")
            if segment_id and any(sid != segment_id for sid in ids):
                raise ValueError("草稿包含本轮范围以外的段号")
            _persist(conn, revision + 1, new_version, value, source_hash)
            return _json(meta)

    @tool
    def put_candidate(revision: int, payload_json: str) -> str:
        """保存或整体替换可分页检查的阶段草稿。先读取当前 revision，首次为 0。payload_json 使用阶段写入格式。"""
        try:
            value = _object(payload_json)
            return update(revision, lambda _: value, version=project(pid)["version"], replace=True)
        except (ValueError, KeyError, TypeError) as exc:
            return _json({"error": str(exc)})

    @tool
    def rebase_candidate(revision: int, expected_version: int) -> str:
        """重新对照当前原稿、资产、场次关系及阶段规则后，将现有草稿绑定到当前项目版本。"""
        try:
            if not revision or project(pid)["version"] != expected_version:
                raise ValueError("请重新读取草稿和当前项目版本")
            return update(revision, lambda value: value, version=expected_version)
        except (ValueError, KeyError, TypeError) as exc:
            return _json({"error": str(exc)})

    @tool
    def start_candidate(revision: int = 0, header_json: str = "{}") -> str:
        """初始化空草稿并绑定当前项目版本。重建旧草稿须传实际 revision。header_json 可含计划头字段。"""
        try:
            header = _object(header_json)
            header["segments"] = []
            header.setdefault("episode_id", episode_id)
            if stage == "storyboard":
                header.setdefault("done", True)
                header.setdefault("appearance_candidates", [])
            return update(revision, lambda _: {"plan": header} if stage == "storyboard" else header,
                          version=project(pid)["version"], replace=True)
        except (ValueError, KeyError, TypeError) as exc:
            return _json({"error": str(exc)})

    @tool
    def put_candidate_segment(revision: int, ordinal: int, segment_json: str) -> str:
        """按从 1 开始的段序号追加一段或整体替换已有段；segment_json 为原生 segments 数组的一个元素。"""
        try:
            row = _object(segment_json)
            def replace(payload):
                rows = plan(payload)["segments"]
                if not 1 <= ordinal <= len(rows) + 1:
                    raise ValueError("段序号必须连续")
                rows[ordinal - 1:ordinal] = [row]
                return payload
            return update(revision, replace)
        except (KeyError, ValueError, TypeError) as exc:
            return _json({"error": str(exc)})

    @tool
    def read_candidate(ordinal: int = 0, offset: int = 0, limit: int = 12000) -> str:
        """读取草稿和版本。ordinal=0 读整份，分镜可用正数读该段。每页最多 40000 字符，续读用 next_offset。"""
        try:
            with closing(sqlite3.connect(path)) as conn:
                rev, version, payload = _current(conn)
                source_matches = matching_source(conn)
            if offset < 0 or limit < 1:
                raise ValueError("offset 须非负，limit 须为正数，续读请使用 next_offset")
            if ordinal < 0 or (ordinal and not segmented):
                raise ValueError("ordinal=0 读整份，只有分镜草稿可用正数读取指定段")
            limit=min(limit,40000)
            value = payload if not ordinal else plan(payload)["segments"][ordinal - 1]
            data = _json(value)
            return _json({**info(rev, version, payload), "source_matches": source_matches,
                          "total_chars": len(data), "content": data[offset:offset + limit],
                          "next_offset": offset + limit if offset + limit < len(data) else None})
        except (KeyError, IndexError, ValueError, TypeError) as exc:
            return _json({"error": str(exc)})

    @tool
    def edit_candidate(revision: int, path_json: str = "", value_json: str = "", edits_json: str = "",
                       edits: list[CandidateEdit] | None = None) -> str:
        """传 edits 数组修改草稿。path 从草稿根对象开始，数组下标从 0 开始。设值用 op=set 加 value，删除列表元素用 op=remove。整批成功才保存一个版本。旧 JSON 字符串参数仍可用。"""
        try:
            if edits is not None:
                if path_json or value_json or edits_json:
                    raise ValueError("edits 与旧 JSON 字符串参数只能使用一种")
                changes = [item.model_dump(exclude_unset=True) for item in edits]
            elif edits_json:
                if path_json or value_json:
                    raise ValueError("单项与批量参数只能使用一种")
                changes = json.loads(edits_json)
            else:
                if not path_json or not value_json:
                    raise ValueError("请传 edits 数组，或同时提供 path_json 和 value_json")
                changes = [{"path":json.loads(path_json),"value":json.loads(value_json)}]
            if not isinstance(changes, list) or not changes:
                raise ValueError("请提供非空修改列表")
            def replace(payload):
                for item_number,edit in enumerate(changes,1):
                    keys = edit["path"]
                    if not isinstance(keys, list) or not keys or any(type(k) not in (str, int) or type(k) is int and k < 0 for k in keys):
                        raise ValueError("请提供有效的字段路径")
                    obj = payload
                    try:
                        for key in keys[:-1]:
                            obj = obj[key]
                        op=edit.get("op","set")
                        if op=="remove":
                            del obj[keys[-1]]
                        elif op=="set" and "value" in edit:
                            obj[keys[-1]] = edit["value"]
                        else:
                            raise ValueError("设值需提供 value，删除使用 op=remove")
                    except IndexError as exc:
                        raise ValueError(f"第 {item_number} 项 path {_json(keys)} 的数组下标越界；"
                                         f"该列表共有 {len(obj)} 项，数组下标从 0 开始。请按当前草稿路径重试。") from exc
                return payload
            return update(revision, replace)
        except json.JSONDecodeError:
            return _json({"error":"旧参数需要完整 JSON；也可直接传 edits、path 数组和 value。"})
        except (KeyError, IndexError, ValueError, TypeError) as exc:
            return _json({"error": str(exc)})

    @tool
    def generate_native_candidate(revision: int = 0, instructions: str = "") -> str:
        """按原生契约生成场次关系、分镜或指定段视频提示词。有分镜草稿时只返修定位到的片段，保留其他段。主 Agent 复核后提交。"""
        attempt = None
        chunks = []
        try:
            p = project(pid)
            episode = next(e for e in p["episodes"] if e["id"] == episode_id)
            req = _request(p, episode, stage, [segment_id] if segment_id else [])
            with closing(sqlite3.connect(path)) as conn:
                existing, _, previous = _current(conn)
            if existing != revision:
                raise ValueError(f"草稿版本已变化，当前 revision={existing}")
            repairing=stage=="storyboard" and bool(plan(previous or {}).get("segments"))
            if repairing:
                from backend import storyboard_repair
                candidate=plan(previous)
                previous_plan=p.get('storyboards', {}).get(episode_id, {}).get('technical')
                problems=board_review.problems(candidate,req["payload"],previous=previous_plan)
                original=req
                req=storyboard_repair.build(original,_json(candidate),technical_error="；".join(problems),bounded=True)
                if not storyboard_repair.bounded_repair(req):
                    req=_mixed_action_repair(original,req) or req
                if not storyboard_repair.bounded_repair(req):
                    raise ValueError("已有分镜草稿，待修范围未能确认。请用 inspect_candidate_dialogue 查看问题，再按段修改。")
            request_model = model.bind(response_format=req["response_format"])
            input_hash = hashlib.sha256(_json([req,skill,episode["text"]]).encode()).hexdigest()
            attempt = _begin_native_request(path,source_hash,revision,input_hash,stage)
            content_input={"input":req["payload"],"agent_instructions":instructions}
            if not repairing:
                content_input["source"]=episode["text"]
            messages=[("system",req["system"]+"\n本项目补充规则：\n"+skill),("user",_json(content_input))]
            stream=getattr(request_model,"stream",None)
            if stage=="storyboard" and callable(stream):
                for chunk in stream(messages):
                    if chunk.response_metadata.get("finish_reason")=="content_filter":
                        raise ValueError("上游模型过滤了本次响应，已保留既有草稿")
                    chunks.append(_visible_text(chunk.content))
                content="".join(chunks)
            else:
                content=_visible_text(request_model.invoke(messages).content)
            raw=storyboard_repair.merge(req,content) if repairing else _object(content)
            result = update(revision, lambda _: {"plan": raw} if stage == "storyboard" else raw, version=p["version"], replace=True)
            _finish_native_request(path,attempt,"saved")
            return result
        except Exception as exc:
            if __package__:
                from .agent_host import transport_failure
            else:
                from agent_host import transport_failure
            failure = transport_failure(exc)
            if failure and attempt is not None and chunks and not plan(previous or {}).get("segments"):
                try:
                    partial=_interrupted_board("".join(chunks),episode_id)
                    update(revision,lambda _:partial,version=p["version"],replace=True)
                except (ValueError,AttributeError,KeyError,TypeError,sqlite3.OperationalError):
                    # Existing drafts remain available when the stream ended before a complete segment.
                    pass
            if attempt is not None:
                _finish_native_request(path,attempt,"interrupted" if failure else "invalid",failure or type(exc).__name__)
            if failure:
                raise
            return _json({"error": str(exc), "error_type": type(exc).__name__})

    @tool
    def commit_candidate(revision: int, review: str, remaining_issues: list[str] | None = None) -> str:
        """复核当前草稿版本再提交。分镜必须填写 remaining_issues，尚有问题先修改，全部改好后填 []。"""
        try:
            with closing(sqlite3.connect(path, timeout=30)) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                actual, version, payload = _current(conn)
                if not actual or actual != revision or not payload or (segmented and not plan(payload)["segments"]) or not review.strip():
                    raise ValueError("需要非空草稿、最新 revision 以及具体复核说明")
                if matching_source(conn) is False:
                    raise ValueError("草稿绑定的原稿已变化")
                return save(stage=stage, episode_id=episode_id, expected_version=version,
                            payload_json=_json(payload), review=review, capture_candidate=False,
                            **({"remaining_issues":remaining_issues} if stage=="storyboard" else {}))
        except (KeyError, IndexError, ValueError, TypeError) as exc:
            return _json({"error": str(exc)})

    result = [put_candidate, read_candidate, edit_candidate, rebase_candidate, commit_candidate]
    if segmented:
        result.extend([start_candidate, put_candidate_segment])
        if stage == "storyboard":
            result.append(inspect_candidate_dialogue)
    if model is not None and (segmented or stage=="relationships"):
        result.append(generate_native_candidate)
    return result
