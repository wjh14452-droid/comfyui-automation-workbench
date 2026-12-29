"""The agent owns stage contents and review decisions. The host records durable writes."""
import hashlib
import json
from collections import Counter
from contextlib import closing
from langchain_core.tools import StructuredTool
from deepagents import create_deep_agent

if __package__:
    from . import candidate_tools as drafts, skill_changes, series_cast, series_review, board_review
else:
    import candidate_tools as drafts
    import skill_changes
    import series_cast
    import series_review
    import board_review

ANALYSIS_BATCH_EPISODES = 5
ANALYSIS_BATCH_SOURCE_CHARS = 10000


def episode_analysis_tool_schema(name,episode_ids):
    observation = {
        'type':'object','additionalProperties':False,'required':['name','mode','anchors'],
        'properties':{'name':{'type':'string'},'mode':{'type':'string','enum':sorted(series_cast.MODES)},
                      'anchors':{'type':'array','items':{'type':'string'},'minItems':1},
                      'quote':{'type':'string','description':'只有段号跨页时才用原文短引定位'}}}
    episode = {
        'type':'object','additionalProperties':False,
        'required':['episode_id','analysis_materials','review','observations'],
        'properties':{
            'episode_id':{'type':'string','enum':list(episode_ids)},
            'analysis_materials':{'type':'string','description':'本集分场分析写在一个字符串中。已保存时填空字符串。'},
            'review':{'type':'string','description':'本集核对所得。已保存时填空字符串。'},
            'observations':{'type':'array','items':observation,'description':'本集人物观察。不需要或无新增时填 []。'}}}
    return {'name':name,'description':'全部给定集号各返回一个对象，然后一次提交。',
            'parameters':{'type':'object','required':['results'],'additionalProperties':False,
                          'properties':{'results':{'type':'array','items':episode,
                                                   'minItems':len(episode_ids),'maxItems':len(episode_ids)}}}}


def episode_analysis_text(value):
    if isinstance(value,str):
        return value
    if isinstance(value,list) and value and all(
            isinstance(scene,dict) and isinstance(scene.get('summary'),str) and scene['summary'].strip()
            and isinstance(scene.get('scene'),str) and scene['scene'].strip() for scene in value):
        return '\n'.join(json.dumps(scene,ensure_ascii=False) for scene in value)
    return ''


def plan_episode_analysis(project,cast,episode_state,connect,focus=()):
    scope = series_cast._scope(project)
    pid,fingerprint,_,pages_by_episode = scope
    progress = {row['episode_id']:row for row in cast['episodes']}
    targets,total_chars = {},0
    for episode in project['episodes']:
        eid = episode['id']
        if focus and eid not in focus:
            continue
        needs_analysis = not any(row['stage']=='analysis' and row['ok'] for row in episode_state[eid]['receipts'])
        cast_pages = progress[eid]['unreviewed_pages']
        if not needs_analysis and not cast_pages:
            continue
        source_hash,pages = pages_by_episode[eid]
        input_pages = list(range(1,len(pages)+1)) if needs_analysis else cast_pages
        paragraphs = [row for number in input_pages for row in pages[number-1]]
        size = sum(len(row['text']) for row in paragraphs)
        if targets and (len(targets)>=ANALYSIS_BATCH_EPISODES or total_chars+size>ANALYSIS_BATCH_SOURCE_CHARS):
            break
        facts = series_cast.source_annotations(episode['text'],project.get('source_projection_policy'))
        target = {'episode_id':eid,'need_analysis':needs_analysis,
                  'paragraphs':[{**row,**facts.get(row['anchor'],{})} for row in paragraphs]}
        if cast_pages:
            target['observation_anchors'] = list(dict.fromkeys(
                row['anchor'] for number in cast_pages for row in pages[number-1]))
            prior_pages = [number for number in cast_pages if progress[eid]['observations_by_page'].get(number)]
            if prior_pages:
                with series_cast._db(connect) as db:
                    target['saved_observations'] = [row for number in prior_pages
                        for row in series_cast._page_observations(db,(pid,eid,source_hash,number))]
        targets[eid] = {'input':target,'pages':cast_pages,'source_hash':hashlib.sha256(episode['text'].encode()).hexdigest()}
        total_chars += size
    return {'fingerprint':fingerprint,'targets':targets}


def _save_batch_analysis(pid,rid,eid,snapshot,source_hash,analysis,review,binding,project,api,connect,record,notify):
    analysis = episode_analysis_text(analysis)
    if not analysis.strip() or not isinstance(review,str) or not review.strip():
        raise ValueError('本集剧情分析和核对说明均须填写')
    if __package__:
        from .workflow_tools import tools_for
    else:
        from workflow_tools import tools_for
    key = (pid,eid,'analysis','')
    with closing(connect()) as conn:
        prior = conn.execute('SELECT source_hash,receipt FROM workflow_steps WHERE project_id=? AND episode_id=? AND stage=? AND segment_id=?',key).fetchone()
    if prior and prior[0]==source_hash and _receipt_current(snapshot,json.loads(prior[1])['receipt'],eid,'analysis',''):
        return False
    writer = next(t for t in tools_for(pid,api,project,connect,run_id=rid,scope={
        'scope_stage':'analysis','scope_segment_id':'','source_hash':source_hash,'skill':binding,
    }) if t.name=='commit_reviewed_stage')
    event = {'episode_id':eid,'stage':'analysis','segment_id':'','observed_version':snapshot['version'],
             'batch_analysis':True}
    record('step_started',event)
    saved = json.loads(writer.invoke({'stage':'analysis','episode_id':eid,'expected_version':snapshot['version'],
        'payload_json':json.dumps({'analysis_materials':analysis},ensure_ascii=False),'review':review}))
    if not saved['saved']:
        record('step_finished',event)
        raise ValueError(saved.get('error','本集剧情分析未保存'))
    if not _store_checkpoint(connect,key,source_hash,saved):
        record('step_finished',event)
        raise ValueError('本集已有更新的分析回执')
    record('step_readback',{**event,'ok':True,'version':saved['receipt']['version'],'review':review})
    notify(f'{eid}  · analysis 已写入。'+review)
    return True


def retained_analysis_fields(row, previous=None):
    """Keep valid text from a partial response without inventing a review."""
    fields = dict(previous or {})
    material = episode_analysis_text(row.get('analysis_materials')).strip()
    review = row.get('review')
    if material:
        fields.setdefault('analysis_materials',material)
    if isinstance(review,str) and review.strip():
        fields.setdefault('review',review.strip())
    return fields


def save_episode_analysis_batch(pid,rid,plan,results,*,project,api,connect,binding,record,notify,after_step=None,retained=None):
    targets = plan['targets']
    rows = [row for row in results if isinstance(row,dict) and isinstance(row.get('episode_id'),str)]
    grouped = Counter(row['episode_id'] for row in rows)
    submitted = {row['episode_id']:row for row in rows if row['episode_id'] in targets}
    result = {'saved':{},'pending':[],'errors':{},'retained_analysis':dict(retained or {}),
              'outside_scope':[eid for eid in grouped if eid not in targets]}
    snapshot = project(pid)
    fingerprint = series_cast._scope(snapshot)[1]
    for eid,target in targets.items():
        if fingerprint!=plan['fingerprint']:
            result['retained_analysis'].clear()
            result['pending'].append(eid)
            result['errors'][eid] = ['原稿范围已变化，请重新读取待分析集数']
            continue
        row = submitted.get(eid)
        if not row or grouped[eid]>1:
            result['pending'].append(eid)
            result['errors'][eid] = ['模型未返回本集结果' if not row else '模型重复返回本集结果']
            continue
        done,errors = {},[]
        if target['pages']:
            try:
                pages = series_cast.save_episode_observations(snapshot,eid,target['pages'],row.get('observations'),connect,rid)
                done['observation_pages'] = pages
            except (ValueError,TypeError,KeyError) as exc:
                errors.append(str(exc))
        if not target['input']['need_analysis']:
            result['retained_analysis'].pop(eid,None)
        if target['input']['need_analysis']:
            try:
                if skill_changes.binding(connect,pid,'analysis')!=binding:
                    raise ValueError('分析规则已变化，请按当前规则重新提交')
                fields = retained_analysis_fields(row,result['retained_analysis'].get(eid))
                missing = [key for key in ('analysis_materials','review') if key not in fields]
                if fields:
                    result['retained_analysis'][eid] = fields
                if missing:
                    raise ValueError('本集只需补齐以下字段：'+'、'.join(missing))
                done['analysis_saved'] = _save_batch_analysis(pid,rid,eid,snapshot,target['source_hash'],
                    fields['analysis_materials'],fields['review'],binding,project,api,connect,record,notify)
                result['retained_analysis'].pop(eid,None)
            except (ValueError,TypeError,KeyError) as exc:
                errors.append(str(exc))
            snapshot = project(pid)
            fingerprint = series_cast._scope(snapshot)[1]
        if done:
            result['saved'][eid] = done
        if errors:
            result['pending'].append(eid)
            result['errors'][eid] = errors
        if after_step and done.get('analysis_saved'):
            after_step(eid,'analysis','')
    return result


def stage_attempt_history(connect, pid, rid, eid, stage, sid, draft_run, source_hash):
    """Read durable evidence scoped to this stage; an interrupted relay response may have been sent."""
    key = (pid,rid,eid,stage,sid)
    target = """project_id=? AND run_id=? AND json_extract(body,'$.episode_id')=?
        AND json_extract(body,'$.stage')=? AND COALESCE(json_extract(body,'$.segment_id'),'')=?"""
    with closing(connect()) as db:
        has_journal = db.execute("SELECT 1 FROM sqlite_master WHERE name='director_events'").fetchone()
        counts, errors = {}, []
        if has_journal:
            counts = dict(db.execute(f"""SELECT kind,COUNT(*) FROM director_events
                WHERE {target} AND kind IN ('step_started','runtime_recovery') GROUP BY kind""",key))
            errors = [r[0] for r in db.execute(f"""SELECT json_extract(body,'$.transport_exception') FROM director_events
                WHERE {target} AND kind='runtime_recovery' ORDER BY id DESC LIMIT 4""",key)]
    return {"stage_entries":counts.get("step_started",0),"relay_interruptions":counts.get("runtime_recovery",0),
            "recent_relay_errors":errors,"recorded_native_requests":drafts.native_attempt_history(pid,stage,eid,sid,draft_run,source_hash)}


def storyboard_resume_instruction(attempts, draft):
    state = json.dumps({"attempt_history":attempts,"candidate":draft},ensure_ascii=False)
    text = ("\n本阶段的真实尝试和草稿状态："+state+"。你决定分镜落稿方式。"
            "原生整集生成用于一次可完成的任务；也可自己读原生 schema、payload_keys、必要的 payload.字段，"
            "无草稿时 start_candidate，按原稿自行编写每个原生 segments 元素，"
            "每完成一段立即用 put_candidate_segment(revision,ordinal,segment_json) 落盘，使用它返回的新 revision。")
    if draft and draft.get("source_matches") and draft["segment_count"]:
        text += ("已有与原稿一致的真实分镜草稿。先用 inspect_candidate_dialogue 核对每轮对白和范围，"
                 "按疑点用 read_candidate(ordinal=段序号) 读具体段，保留有效段，"
                 "只用 edit_candidate 或 put_candidate_segment 定点改错或追加剩余段。"
                 "完整草稿经复核后直接 commit_candidate。")
        text += ("对白或原稿动作段号确有缺漏时，可用 generate_native_candidate 返修已定位的段落，"
                 "沿用工具读出的当前 revision。工具只在可限定范围时发送，保留其余段。")
    elif attempts["relay_interruptions"] or attempts["recorded_native_requests"]:
        text += ("已有中断或原生请求记录，请结合上次失败位置与请求体量调整方法。"
                 "整集请求未落稿时优先按段由你编写并保存，避免再次丢失已完成部分。")
    return text+"整集覆盖原稿全部动作、场次、对白后再提交。"


def _receipt_current(snapshot, receipt, eid, stage, segment):
    if (receipt.get('project_id'), receipt.get('episode_id'), receipt.get('stage')) != (snapshot['id'], eid, stage):
        return False
    token = receipt.get('run_id')
    if not token or snapshot.get('agent_stage_receipts', {}).get(token) != receipt:
        return False
    if stage not in ('storyboard', 'video_prompts'):
        return True
    board = snapshot.get('storyboards', {}).get(eid) or {}
    board_receipt=snapshot.get('agent_stage_receipts',{}).get(board.get('agent_run_id'),{})
    if board.get('input_stale') or board_review.on_hold((board_receipt.get('workflow_checkpoint') or {}).get('review')):
        return False
    if stage == 'storyboard':
        from backend import native
        return board.get('agent_run_id') == token and receipt.get('technical_sha256') == native.digest(board.get('technical'))
    saved = board.get('prompt_expansion', {}).get(segment, {})
    if saved.get('agent_run_id') != token:
        return False
    from backend import native, storyboard_expansion
    return (('result_sha256' not in receipt or native.digest(saved.get('result')) == receipt['result_sha256'])
            and storyboard_expansion.expansion_matches(snapshot, eid, segment))


def _store_checkpoint(connect, key, source_hash, saved):
    with closing(connect()) as conn, conn:
        return store_checkpoint_in(conn, key, source_hash, saved)


def store_checkpoint_in(conn, key, source_hash, saved):
    encoded = json.dumps(saved, ensure_ascii=False)
    conn.execute("""INSERT INTO workflow_steps VALUES(?,?,?,?,?,?)
            ON CONFLICT(project_id,episode_id,stage,segment_id) DO UPDATE
            SET source_hash=excluded.source_hash,receipt=excluded.receipt
            WHERE COALESCE(json_extract(workflow_steps.receipt,'$.receipt.version'), -1)
                  < json_extract(excluded.receipt,'$.receipt.version')""", (*key, source_hash, encoded))
    row = conn.execute("""SELECT source_hash,receipt FROM workflow_steps
        WHERE project_id=? AND episode_id=? AND stage=? AND segment_id=?""", key).fetchone()
    return row[0] == source_hash and json.loads(row[1]) == saved


def recover_step_checkpoint(pid, rid, *, project, connect, episode_id, stage, segment_id='', minimum_version=-1):
    """Restore a local checkpoint only from its original committed, reviewed native receipt."""
    snapshot = project(pid)
    episode = next((item for item in snapshot.get('episodes', []) if item['id'] == episode_id), None)
    if episode is None or snapshot.get('id') != pid:
        return False
    source_hash = hashlib.sha256(episode['text'].encode()).hexdigest()
    segment_ids = [segment_id] if segment_id else []
    receipts = snapshot.get('agent_stage_receipts', {})
    for receipt in sorted(receipts.values(), key=lambda item: item['version'], reverse=True):
        if receipt['version'] <= minimum_version:
            break
        if not _receipt_current(snapshot, receipt, episode_id, stage, segment_id):
            continue
        checkpoint = receipt.get('workflow_checkpoint') or {}
        if stage == 'video_prompts' and checkpoint.get('segment_ids') != segment_ids:
            continue
        if (checkpoint.get('run_id'), checkpoint.get('scope_stage'), checkpoint.get('scope_segment_id'),
                checkpoint.get('source_hash'), checkpoint.get('segment_ids')) != (rid, stage, segment_id, source_hash, segment_ids):
            return False
        review = checkpoint.get('review')
        if not isinstance(review, str) or not review.strip():
            return False
        saved = {'saved': True, 'stage': stage, 'episode_id': episode_id,
                 'segment_ids': segment_ids, 'receipt': receipt, 'review': review}
        return _store_checkpoint(connect, (pid, episode_id, stage, segment_id), source_hash, saved)
    return False


def seed_relationship_batch(project, run_id, first_episode, *, model, skill_reader, notify):
    """Share a frozen scene-binding catalog across adjacent drafts and save each independently."""
    if __package__:
        from .workflow_tools import relationship_request
    else:
        from workflow_tools import relationship_request

    pid=project['id']
    episodes=project['episodes']
    index=next(i for i,episode in enumerate(episodes) if episode['id']==first_episode)
    batch=episodes[index:index+2]
    existing=project.get('relationships',{}).get('episodes',{})
    if len(batch)!=2 or sum(len(episode['text']) for episode in batch)>6000:
        return None
    sources={episode['id']:hashlib.sha256(episode['text'].encode()).hexdigest() for episode in batch}
    if any(eid in existing or drafts.draft_info(pid,'relationships',eid,'',run_id,source_hash)
           for eid,source_hash in sources.items()):
        return None
    compiled=relationship_request(project,list(sources))
    skill=skill_reader.invoke({'stage':'relationships'})
    notify(f'{first_episode}  · relationships 处理中')
    messages=[('system',compiled['system']+'\n本项目场次规则：\n'+skill),
              ('user',json.dumps(compiled['payload'],ensure_ascii=False))]
    reply=model.bind(response_format=compiled['response_format']).invoke(messages)
    saved=[]
    try:
        rows=drafts._object(drafts._visible_text(reply.content))['relationships']['episodes']
        if not isinstance(rows,dict):
            raise ValueError('场次返回必须按集编号组织')
    except (KeyError,TypeError,ValueError) as exc:
        return {'requested':list(sources),'saved':saved,'format_error':str(exc)[:350]}
    for eid,source_hash in sources.items():
        entry=rows.get(eid)
        if isinstance(entry,dict) and isinstance(entry.get('scenes'),list) and entry['scenes']:
            drafts.save_candidate(pid,'relationships',eid,'',run_id,project['version'],
                                  json.dumps(entry,ensure_ascii=False),source_hash)
            saved.append(eid)
    return {'requested':list(sources),'saved':saved}


def prepare_storyboard_dialogue(snapshot, episode_id, run_id, *, model, notify, record, connect):
    """Use the native translation stage before drafting a new Agent storyboard."""
    import copy
    from backend import dialogue_translation, native, storyboard_language
    if __package__:
        from . import stage_writer
    else:
        import stage_writer

    current_board = snapshot.get("storyboards", {}).get(episode_id) or {}
    if current_board.get("technical"):
        # Existing shot plans retain their exact input and remain separately reviewable.
        return
    state = storyboard_language.prepare(snapshot, episode_id, snapshot.get("source_projection_policy"))
    if not state:
        return
    store = stage_writer._engine().store
    while state:
        request = dialogue_translation.request(state, {})
        key = native.digest([state["basis_sha256"], request["unit_hashes"]])
        with closing(connect()) as db:
            entries = db.execute("""SELECT json_extract(body,'$.raw') FROM director_events
                WHERE project_id=? AND run_id=? AND kind='episode_translation_response'
                AND json_extract(body,'$.input_key')=? ORDER BY id DESC LIMIT 2""",
                (snapshot["id"], run_id, key)).fetchall()
        raw = entries[0][0] if entries else None
        for attempt in range(len(entries), 3):
            if raw is not None:
                try:
                    results = dialogue_translation.response_result(drafts._object(raw), request, state)
                except ValueError as exc:
                    if attempt >= 2:
                        raise ValueError("本集对白补译未通过；回执已保存。"+str(exc)) from exc
                    request["payload"]["previous_format_error"] = str(exc)
                else:
                    break
            notify(f"{episode_id} · dialogue_translate 处理中")
            reply = model.bind(response_format=request["response_format"]).invoke(
                [("system", request["system"]), ("user", json.dumps(request["payload"], ensure_ascii=False))])
            raw = drafts._visible_text(reply.content)
            record("episode_translation_response", {"episode_id": episode_id, "input_key": key, "raw": raw})
        with store.project_write(snapshot["id"]):
            project = store.project(snapshot["id"])
            store.expected(project, {"expected_version": snapshot["version"]})
            if (project.get("storyboards", {}).get(episode_id) or {}).get("technical"):
                raise ValueError("分镜已保存，请对照现有版本。")
            store.checkpoint(project, "agent:storyboard_dialogue_translation")
            final = storyboard_language.publish(project, episode_id, copy.deepcopy(state), results, key)
            if final:
                translated = storyboard_language.effective(project, episode_id)
                project.setdefault("storyboards", {}).setdefault(episode_id, {})[
                    "source_dialogue_translation_sha256"] = translated["translation_sha256"]
            store.save()
        snapshot = project
        state = storyboard_language.prepare(snapshot, episode_id, snapshot.get("source_projection_policy"))
    record("episode_translation_saved", {"episode_id": episode_id, "version": snapshot["version"]})
    notify(f"{episode_id} · dialogue_translate 已写入")


def execute(pid, rid, *, project, api, connect, model, skill_reader, notify, draft_run=None, single_step=None,
            force=False, repair_instructions='', allow_dependencies=True, review_repair=None):
    if __package__:
        from .workflow_tools import tools_for, WORKFLOW_INSTRUCTIONS, SHAPES, _request, relationship_entry
        from .candidate_tools import tools_for as candidate_tools, save_candidate
    else:
        from workflow_tools import tools_for, WORKFLOW_INSTRUCTIONS, SHAPES, _request, relationship_entry
        from candidate_tools import tools_for as candidate_tools, save_candidate
    current = project(pid)
    if not current['draft']['confirmed']:
        current = api('/api/flow/projects/'+pid+'/confirm', 'POST',
                      {'expected_version': current['version'], 'from_source': True})
    if not current['episodes']:
        raise ValueError('导入后未能识别集数')

    def turn(episode, stage, segment=''):
        eid = episode['id']
        key = (pid, eid, stage, segment)
        source_hash = hashlib.sha256(episode['text'].encode()).hexdigest()
        with closing(connect()) as conn:
            checkpoint = conn.execute('SELECT source_hash,receipt FROM workflow_steps WHERE project_id=? AND episode_id=? AND stage=? AND segment_id=?',key).fetchone()
        if not force and checkpoint and checkpoint[0] == source_hash:
            snapshot=project(pid)
            previous=json.loads(checkpoint['receipt'])['receipt']
            if _receipt_current(snapshot, previous, eid, stage, segment):
                return
        notify(f'{eid} {segment} · {stage} 处理中')
        binding = skill_changes.binding(connect, pid, stage)
        skill = skill_reader.invoke({'stage':stage})
        if binding != skill_changes.binding(connect, pid, stage):
            raise ValueError('载入期间阶段规则已变化，请按最新版本继续')
        available = tools_for(pid, api, project, connect, run_id=rid, scope={
            'scope_stage': stage, 'scope_segment_id': segment, 'source_hash': source_hash, 'skill': binding})
        writer = next(t for t in available if t.name=='commit_reviewed_stage')
        finished = []
        errors = []
        def save(*, capture_candidate=True, **args):
            if finished:
                return finished[0]
            dependency = args['stage'] != stage
            if review_repair and dependency and (stage, args['stage']) != ('relationships', 'assets'):
                return '场次返修仅可补齐本集所需资产；保留其他阶段。'
            if dependency and not allow_dependencies:
                return '规则复核只能修改此次登记的阶段与范围。'
            order=('analysis','assets','relationships','storyboard','video_prompts')
            if args['episode_id'] != eid or args['stage'] not in order or order.index(args['stage']) > order.index(stage):
                return '目标不符。请使用本轮指定的阶段和集号。'
            if segment and not dependency:
                try:
                    targeted=[s.get('segment_id') for s in json.loads(args['payload_json'])['segments']]
                except (KeyError, TypeError, ValueError, AttributeError):
                    return '片段写入参数须为包含 segments 数组的 JSON 对象。请修正并再次调用。'
                if targeted != [segment]:
                    return '请只写入本轮指定的片段。'
            saved_segment = '' if dependency else segment
            if review_repair and args['stage'] == 'relationships':
                try:
                    proposal = json.loads(args['payload_json'])
                    snapshot = project(pid)
                    if isinstance(proposal,dict) and set(proposal)=={'confirm_existing_look'}:
                        proof = proposal['confirm_existing_look']
                        if not isinstance(proof, dict):
                            raise ValueError('造型核对凭据必须是对象')
                        resolved = series_review.confirm_bound_look(snapshot,eid,proof)
                        args['payload_json'] = json.dumps(resolved,ensure_ascii=False)
                        args['review'] += ' 已回读造型与原文凭据：' + json.dumps(proof,ensure_ascii=False)
                    else:
                        proposal=series_review.check_binding_repair(current,snapshot,eid,proposal,review_repair.get('issues',()))
                        args['payload_json']=json.dumps(proposal,ensure_ascii=False)
                except (ValueError, TypeError, KeyError) as exc:
                    return json.dumps({'saved':False, 'error':str(exc)}, ensure_ascii=False)
            if capture_candidate:
                save_candidate(pid, args['stage'], eid, saved_segment, draft_run or rid,
                               args['expected_version'], args['payload_json'], source_hash)
            result = writer.invoke(args)
            receipt = json.loads(result) if isinstance(result,str) else result
            if receipt.get('saved') is True:
                encoded=json.dumps(receipt,ensure_ascii=False)
                saved_key=(pid,eid,args['stage'],saved_segment)
                if not _store_checkpoint(connect, saved_key, source_hash, receipt):
                    raise RuntimeError('阶段写入已存在更高项目版本的回执')
                if dependency:
                    notify(f"{eid} · Agent 修正了前序阶段 {args['stage']}。"+receipt.get('review',''))
                else:
                    finished.append(encoded)
            else:
                errors.append(str(receipt.get('error','写入失败'))[:600])
                print('阶段写入反馈', eid, stage, segment, errors[-1], flush=True)
            return result
        scope_note=""
        if stage=="storyboard" and not force:
            if __package__:
                from . import changed_shots
            else:
                import changed_shots
            scoped=changed_shots.review(current,eid,binding,skill,connect,model)
            if scoped is not None and scoped[0] is not None:
                plan,review=scoped
                result=save(stage=stage,episode_id=eid,expected_version=current["version"],
                            payload_json=json.dumps(plan,ensure_ascii=False),review=review,remaining_issues=[])
                if not finished:
                    raise ValueError("造型复核后分镜尚未保存："+str(result)[:700])
                notify(eid+" 分镜已保存。"+review)
                return
            if scoped is not None:
                scope_note=scoped[1]
        if review_repair:
            fresh = series_review.status(current, connect)
            if series_review.repair_target(fresh,eid) != review_repair or (eid, stage) != (
                    review_repair['episode_id'], review_repair['stage']):
                raise ValueError('资产复核依据已变化，请重新读取当前问题')
            patch=None
            if stage=='assets':
                patch=(series_review.grade_patch(review_repair['issues'])
                       or series_review.character_scope_patch(current,eid,review_repair['issues']))
            if stage=='relationships':
                patch=series_review.mention_only_relationship_patch(current,eid)
            if patch:
                review=("原文核对确认该称谓只出现在他人的台词中，未在本场独立出镜或发声。清除无须建身份的待核项，场次安排和已有绑定均沿用。"
                        if stage=="relationships" else repair_instructions)
                result = save(capture_candidate=False, stage=stage, episode_id=eid, expected_version=current['version'],
                              payload_json=json.dumps(patch, ensure_ascii=False), review=review)
                if not finished:
                    raise ValueError('按已核验的角色表或原文证据保存资产修订失败：' + str(result)[:600])
                return
        wrapped = StructuredTool.from_function(func=save,name=writer.name,description=writer.description,args_schema=writer.args_schema)
        active = [wrapped if t.name==writer.name else t for t in available]+[skill_reader]
        catalog_gaps=[gap for issue in (review_repair or {}).get('issues',[])
                      if issue.get('kind')=='unresolved_scene_bindings' for gap in issue.get('details',[])
                      if gap.get('kind') in ('MISSING_CHARACTER','MISSING_GROUP','MISSING_LOOK','MISSING_LOCATION')]
        if stage=='relationships' and catalog_gaps:
            def save_gap_assets(expected_version:int, assets:list[dict], review:str)->str:
                """先保存当前场次缺项对应的资产对象列表。成功后用回执的项目版本和正式编号更新场次。"""
                return save(stage='assets',episode_id=eid,expected_version=expected_version,
                            payload_json=json.dumps({'assets':assets},ensure_ascii=False),review=review)
            active.append(StructuredTool.from_function(save_gap_assets))
        candidate_model=None if stage=="relationships" and (force or review_repair) else model
        active += candidate_tools(pid,stage,eid,project=project,save=save,model=candidate_model,skill=skill,
                                  segment_id=segment,run_id=draft_run or rid,source_hash=source_hash)
        current_draft = drafts.draft_info(pid,stage,eid,segment,draft_run or rid,source_hash)
        if (stage=="relationships" and not (force or review_repair)
                and eid not in current.get("relationships",{}).get("episodes",{})):
            stage_tools={item.name:item for item in active}
            if not current_draft and not drafts.native_attempt_history(pid,stage,eid,segment,draft_run or rid,source_hash):
                result=json.loads(stage_tools["generate_native_candidate"].invoke({"revision":0}))
                if result.get("error"):
                    errors.append(result["error"][:600])
                current_draft=drafts.draft_info(pid,stage,eid,segment,draft_run or rid,source_hash)
            if current_draft and current_draft["source_matches"] is True and current_draft["payload_chars"]<=40000:
                retained=json.loads(stage_tools["read_candidate"].invoke({"limit":40000}))
                result=save(stage=stage,episode_id=eid,expected_version=current["version"],
                            payload_json=retained["content"],capture_candidate=False,
                            review="场次候选用当前原稿和冻结目录完成技术核对并保存。人物、造型、地点和道具进入本集逐项复核。")
                if finished:
                    notify(eid+" 场次关系已保存，进入本集复核。")
                    return
        if (stage=="storyboard" and current_draft and current_draft["source_matches"] is True
                and current_draft["project_version"]==current["version"] and current_draft["payload_chars"]<=40000):
            tool_index={item.name:item for item in active}
            existing=json.loads(tool_index["read_candidate"].invoke({"limit":40000}))
            content=json.loads(existing["content"])
            source_plan=content.get("plan",content)
            if isinstance(source_plan,dict) and source_plan.get("done") is True and source_plan.get("segments"):
                problems=[]
                try:
                    inputs=_request(current,episode,stage,[])["payload"]
                    previous_plan=current.get('storyboards', {}).get(eid, {}).get('technical')
                    problems=board_review.problems(source_plan,inputs,previous=previous_plan)
                except (AttributeError,KeyError,TypeError,ValueError):
                    # A partially formed draft can still be repaired through the normal stage tools.
                    pass
                native_attempts=drafts.native_attempt_history(pid,stage,eid,segment,draft_run or rid,source_hash)
                if problems and not any(attempt["draft_revision"]==existing["revision"] for attempt in native_attempts):
                    result=json.loads(tool_index["generate_native_candidate"].invoke({"revision":existing["revision"],
                        "instructions":"沿用现有完整草稿，只补齐下列带原文依据的问题。"+"；".join(problems)}))
                    if result.get("error"):
                        errors.append(result["error"][:600])
                    current_draft=drafts.draft_info(pid,stage,eid,segment,draft_run or rid,source_hash)
        if (review_repair and stage=="relationships" and current_draft and current_draft["source_matches"] is True
                and current_draft["project_version"]==current["version"] and current_draft["payload_chars"]<=40000):
            tools_by_name={item.name:item for item in active}
            existing=json.loads(tools_by_name["read_candidate"].invoke({"limit":40000}))
            try:
                entry=relationship_entry(json.loads(existing["content"]),eid)
                original=current["relationships"]["episodes"][eid]
                pending=entry.get("unresolved")
                previous=original.get("unresolved") or []
                if (isinstance(pending,list) and len(pending)<len(previous)
                        and all(finding in previous for finding in pending)):
                    check_result=tools_by_name["commit_candidate"].invoke({
                        "revision":existing["revision"],
                        "review":"沿用本轮场次返修草稿。已回读当前原文范围和目录绑定，复核有实际修正的缺项。"})
                    if finished:
                        notify(eid+"复用已有场次返修回执。")
                        return
                    errors.append(str(check_result)[:600])
            except (KeyError,ValueError,TypeError) as exc:
                errors.append(str(exc)[:600])
        with closing(connect()) as conn:
            latest=conn.execute("SELECT role,content FROM messages WHERE project_id=? AND chat_id=(SELECT chat_id FROM runs WHERE id=?) AND role IN ('user','assistant') ORDER BY id DESC LIMIT 6",(pid,rid)).fetchall()
        history=[{'role':r['role'],'content':r['content']} for r in reversed(latest)]
        agent = create_deep_agent(model=model, tools=active,system_prompt=WORKFLOW_INSTRUCTIONS+
            '\n本轮只负责指定阶段。由你依据原稿复核、修正并提交。成功保存即结束本轮。'
            + ('若发现前序阶段的资产或场次有误，可先修正已写入的前序阶段，再继续当前任务。' if allow_dependencies
               else '此次仅复核已登记的规则阶段和集号，保持其余成果。') +
            '使用已提供的 Skill 和写入格式。原生上下文目录可通过 overview 选择读取，'
            'Skill 中旧文本接口所用的外层响应格式只作参考。\n'+skill)
        instruction = (f'当前目标 {eid} {stage} {segment}。读取原始输入和本阶段工具写入格式，完成本阶段。'
                       '严格保留原始台词，资产沿用本项目已有编号。'
                       '可用 put_candidate 分批保存可继续复核的草稿。定点修改用 edit_candidate 的 edits 数组，'
                       'path 从 read_candidate 返回的草稿正文根对象开始，按原样保留外层字段。'
                       '分镜和提示词可调用 generate_native_candidate 用原生契约生成候选，使用 read_candidate 分页复核、'
                       '自行改正后 commit_candidate。逐个核对原片段序号、人物与英文对白范围是否完整连续，'
                       '检查镜头前后动作、说话者和可执行语速。视频对白只在原生锁定对白位置出现。原剧本：\n'+episode['text'])
        if stage in ("assets","relationships"):
            if __package__:
                from . import series_flow
            else:
                import series_flow
            cast = series_flow.episode_cast(current, connect, eid)
            cast_rows = [{k:v for k,v in row.items() if k != "evidence"} for row in cast]
            instruction += ("\n已从全部导入原稿汇总的本集相关角色如下。沿用其中身份、编号和分级，原文别名按同一确认身份关联；"
                            "UNRESOLVED 留待核查，不能自行升级、补造出镜或按等级生成造型。"
                            "读 read_workflow_context(section='series_cast') 可分页查对应证据及实际出镜/声源线索。"
                            "只登记本场实际出镜、服装与地点。全剧规划造型与本集实际引用分别记录。\n"
                            + json.dumps(cast_rows,ensure_ascii=False))
        if stage=="relationships" and candidate_model is not None and not current_draft:
            instruction += ("\n本集首次建立场次关系可先调用 generate_native_candidate(revision=0)，"
                            "让工具一次带入本集原稿、冻结目录和可选造型并保存草稿。"
                            "随后对照原文核对场次覆盖和实际引用，遇到具体疑点再查看对应资产，"
                            "复核后用 commit_candidate 提交。遇到原生候选失败，可直接按原文和场次契约起草接续。")
        if current_draft and current_draft.get('source_matches') is not False:
            instruction+=' 已找到匹配原稿的草稿。先读取并复用，项目版本变化时重新对照上下文后再调用 rebase_candidate。'
        if stage == 'analysis':
            instruction += ('\n本集原文、规则和写入格式已齐。核对内容后直接调用 commit_reviewed_stage。'
                            '首次可直接开始；如需接续，按当前回执读取已保存的匹配草稿。\n本集分析写入依据：'
                            + json.dumps({'version': current['version'], 'payload': SHAPES[stage]},ensure_ascii=False))
        if stage in ("storyboard", "video_prompts"):
            if __package__:
                from .story_review import RULES
            else:
                from story_review import RULES
            instruction += '\n提交前逐镜对照原稿。'+RULES
        if stage == "storyboard":
            instruction+=(" 由你在本阶段对照原稿、镜头和本集发放的引用完成复核。用 inspect_candidate_dialogue 查看对白问题，"
                          "已有疑点再精读对应镜头或目录单项。文本阶段只核对引用编号及原文依据，图片可在后续阶段补齐。"
                          "逐条改好实际问题并保留已核对的镜头。完成本轮复核、确认无待处理问题后，"
                          "立即用 commit_candidate 和 remaining_issues=[] 保存当前版本。复核和提交由同一个 Agent 完成。")
            attempt_history = stage_attempt_history(connect,pid,rid,eid,stage,segment,draft_run or rid,source_hash)
            instruction += storyboard_resume_instruction(attempt_history,current_draft)
        if stage=='video_prompts':
            snapshot=project(pid)
            compiled=_request(snapshot,episode,stage,[segment])
            instruction+=('\n本阶段已读取并提供原生规则、输入、输出格式及版本，可直接在本轮自行编写并逐镜比对、用 commit_reviewed_stage 提交指定段，'
                          '无需为了重复取得相同材料再请求模型。保留实际入库的逐镜复核说明。\n'+
                          json.dumps({'version':snapshot['version'],'rules':compiled['system'],'input':compiled['payload'],'format':compiled['response_format']},ensure_ascii=False))
        if repair_instructions:
            instruction+='\n项目总控 Agent 的任务说明：'+repair_instructions
        if scope_note:
            instruction+="\n局部复核发现："+scope_note
        if review_repair and stage == 'relationships':
            instruction += ('\n只处理待核项涉及的人物或地点，已正确绑定的其他人物和场次沿用原记录。'
                            '先用待核原文段号在已保存的 source_paragraph_ids 定位具体场次，'
                            '仅在对应场次修复，按原稿判断是同一群体还是有独立戏份的个人。'
                            '若待核造型本来已绑定且锁定范围明确覆盖原稿，直接用 commit_reviewed_stage，payload_json 只填'
                            '{"confirm_existing_look":{"asset_id":"实际编号","paragraph_id":"待核原文段号",'
                            '"source_quote":"该段逐字短引","usage_quote":"目录中完整的适用阶段或起止事件"}}。'
                            '此方式保留全部场次和人物绑定。若确需补资产，再修订对应场次，保留原文段号。')
            if catalog_gaps:
                compiled=_request(current,episode,stage,[])['payload']
                previous=compiled.get('previous_continuous_scene')
                instruction += ('\n先处理场次待核缺项。原稿确认为连续动作时，可从上一集末场核对身份和造型。'
                                '使用已有正确编号时直接更新它的本场引用。确缺人物、造型、场景或群像时，先调用 save_gap_assets，'
                                'assets 直接填写资产对象数组；原文明确变形时可新增该人物所属的形态造型，人物身份和音色沿用。'
                                '保存成功后用回执的新版本将正式编号写入场次，核对已解决项后更新 unresolved。'
                                '每次先解决实际缺项，再提交场次。资产字段和相邻已锁定场次如下：\n'
                                +json.dumps({'asset_write':SHAPES['assets'],'previous_scene':previous},ensure_ascii=False))
            bad_looks={aid for issue in review_repair['issues'] for aid in issue.get('binding_look_ids',[])}
            if bad_looks:
                affected={sid for issue in review_repair['issues'] for sid in issue.get('scene_ids',[])
                          if issue.get('binding_look_ids')}
                uses=[{'scene_id':scene['scene_id'],'person_ref':person['person_ref'],
                       'look_refs':person['look_refs'],'presence_type':person['presence_type']}
                      for scene in current['relationships']['episodes'][eid]['scenes'] if scene['scene_id'] in affected
                      for person in scene.get('people',[]) if bad_looks.intersection(person.get('look_refs',[]))]
                owners={row['person_ref'] for row in uses}
                scoped=[row for row in current['assets'] if row['asset_id'] in owners|bad_looks
                        or row.get('parent_asset_id') in owners and row['asset_type']=='LOOK']
                instruction += ('\n本轮包含已核实的造型适用范围冲突。实际 visible 的人物应继续出镜并持有适用的造型编号。'
                                '查到已有合适造型就直接改绑；确无适用造型时，先用 commit_reviewed_stage 的 assets 阶段，'
                                '提交仅含新增或确有原文依据的改动项的 {"assets":[...]}。'
                                '造型归属写在 parent_asset_id，正式适用集数及起止依据写在 definition.usage_rules。'
                                '资产保存成功后用回执版本更新对应场次，再提交 relationships。'
                                '原稿未写具体服装时，结合其时代、人物身份和本场情境设计，保留后续造型原有适用阶段。'
                                '涉及的已保存绑定和目录如下：\n'+json.dumps({'uses':uses,'assets':scoped},ensure_ascii=False))
        # Stop after a confirmed native write. No extra model turn to approve a receipt.
        last_reply=''
        for update in agent.stream({'messages':history+[{'role':'user','content':instruction}]},config={'recursion_limit':80},stream_mode='updates'):
            for value in update.values():
                if not isinstance(value,dict): continue
                for m in value.get('messages',[]):
                    if getattr(m,'tool_calls',None):
                        print('工具',[(t['name'],(t.get('args') or {}).get('section','')) for t in m.tool_calls],flush=True)
                    if getattr(m,'type',None)=='tool' and str(m.content).startswith('{"error"'):
                        print('工具回执',str(m.content)[:280],flush=True)
                    if getattr(m,'type',None)=='ai' and m.content:
                        last_reply=str(m.content)
            if finished:
                break
        if not finished:
            raise ValueError(f'{eid} {stage} 未收到写入回执。'+('；'.join(errors[-2:]) or last_reply[-900:]))
        notify(f'{eid} {segment} · {stage} 已写入。'+str(json.loads(finished[0]).get('review','')))

    if single_step is not None:
        eid,stage,segment=single_step
        ep=next(e for e in current['episodes'] if e['id']==eid)
        if stage not in ('analysis','assets','relationships','storyboard','video_prompts'):
            raise ValueError('未知文本阶段')
        if stage=='video_prompts' and not segment:
            raise ValueError('写入提示词需要明确片段编号')
        return turn(ep,stage,segment)

    for stage in ('analysis','assets','relationships'):
        for episode in current['episodes']:
            turn(episode,stage)
    for episode in current['episodes']:
        turn(episode,'storyboard')
        board=project(pid)['storyboards'][episode['id']]
        segments=board['technical']['segments']
        if not segments:
            raise ValueError('未读到已保存的分镜分段')
        for i, row in enumerate(segments, 1):
            sid=row.get('segment_id') or row.get('segment',{}).get('segment_id') or f'SEG{i:04d}'
            turn(episode,'video_prompts',sid)
