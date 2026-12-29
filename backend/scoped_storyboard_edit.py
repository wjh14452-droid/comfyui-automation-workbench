"""A local, auditable replacement of one saved storyboard segment."""
import copy
import json
import math
import re
import time
import uuid

from . import native, storyboard_expansion as expansion
from .job_capacity import storyboard_busy, storyboard_save_conflict
from .maintenance import require_writable
from .store import FlowError
from .storyboard_repair import _canonical_dialogue_parts


def prepared(engine, project, episode, segment_id, parts):
    board=project.get('storyboards',{}).get(episode)
    if not board or not expansion.plan_current(project,episode):
        raise ValueError('只有当前制作稿的导演分镜可局部替换。')
    rows=expansion.segment_rows(board)
    idx=next((i for i,(sid,_) in enumerate(rows) if sid==segment_id),None)
    if idx is None or not isinstance(parts,list) or not 1<=len(parts)<=6 or not all(isinstance(p,dict) for p in parts):
        raise ValueError('请选择现有分镜段及有效的局部替换。')
    wrapped=lambda segs:[{'segment':copy.deepcopy(s)} for s in segs]
    before=wrapped([rows[idx][1]])
    replacement=wrapped(parts)
    if _canonical_dialogue_parts(before,lock_delivery=True)!=_canonical_dialogue_parts(replacement,lock_delivery=True):
        raise ValueError('局部替换改变了原对白顺序、范围、说话方式或受话人。')
    def anchors(items):
        return {p for x in items for s in x['segment']['shots'] for p in s.get('source_paragraph_ids',[])}
    if anchors(before)!=anchors(replacement):
        raise ValueError('局部替换必须保留同一组原文动作与场次锚点。')
    if parts[-1].get('end_state')!=rows[idx][1].get('end_state'):
        raise ValueError('后续段的承接状态必须保持不变。')
    candidate=copy.deepcopy(board['technical'])
    candidate['segments']=wrapped([s for _,s in rows[:idx]])+replacement+wrapped([s for _,s in rows[idx+1:]])
    request=engine.request_for(project,'storyboard',episode)
    request['visible_evidence_segments']=list(range(idx,idx+len(parts)))
    if len(parts)>1:
        owners={b['binding_ref']: b['person_ref'] for b in request['payload'].get('visual_binding_directory', [])}
        old_state=rows[idx][1].get('end_state')
        for index, part in enumerate(parts[:-1], 1):
            visible={owners.get(v['binding_ref']) for shot in part['shots'] for v in shot.get('visible_characters', [])}
            state=part.get('end_state')
            if isinstance(state, dict) and state==old_state and any(v.get('person_ref') not in visible for v in state.get('person_states', [])):
                raise ValueError(f'拆分后的第{index}段沿用了旧段尾人物状态，请按本段镜头重新核对。')
    raw=json.dumps(candidate,ensure_ascii=False,separators=(',',':'))
    scope={'kind':'storyboard','request':request,'episode_id':episode,'input_snapshot':project,'artifacts':{}}
    result=engine._parse_result(scope,raw,allow_cast_addition=False,rebalance_cuts=False)
    if (result['segments'][:idx]!=candidate['segments'][:idx]
            or result['segments'][idx+len(parts):]!=candidate['segments'][idx+len(parts):]):
        raise ValueError('检测到范围外分镜变化，未保存。')
    reserved={sid for sid,_ in rows}
    highest=max((int(sid[3:]) for sid in reserved if re.fullmatch(r'SEG\d+',sid)),default=0)
    ids=[sid for sid,_ in rows[:idx]]+[segment_id]+[f'SEG{highest+i:04d}' for i in range(1,len(parts))]+[sid for sid,_ in rows[idx+1:]]
    for sid,item in zip(ids,result['segments']):
        item['segment_id']=sid
    return raw,result,scope,ids[idx:idx+len(parts)]


def shot_candidate(project, board, episode, segment_id, patch):
    """Build the replacement from the currently saved shot on the server."""
    if project.get('video_prompt_overrides',{}).get(episode,{}).get(segment_id):
        raise ValueError('本段有单独编辑的提示词，请先核对手工内容。')
    segment=copy.deepcopy(dict(expansion.segment_rows(board))[segment_id])
    index,edits=patch.get('index'),patch.get('edits')
    if (type(index) is not int or not 1<=index<=len(segment['shots'])
            or not isinstance(edits,dict) or not edits
            or set(edits)-{'description','director_plan','video_direction','dialogue_times'}):
        raise ValueError('只允许修改指定镜头的画面、拍法、英文说明或对白时间。')
    before=copy.deepcopy(segment['shots'][index-1])
    shot=segment['shots'][index-1]
    saved=board.get('prompt_expansion',{}).get(segment_id)
    before_direction=None
    if saved:
        if not expansion.expansion_matches(project,episode,segment_id):
            raise ValueError('本段提示词与当前分镜不一致，请先核对旧稿。')
        before_direction=saved['result']['shots'][index-1]['video_direction']
    for field in ('description','director_plan','video_direction'):
        if field in edits and (not isinstance(edits[field],str) or not edits[field].strip() or len(edits[field])>24000):
            raise ValueError('镜头修改文字无效。')
    for field in ('description','director_plan'):
        if field in edits:shot[field]=edits[field]
    if 'dialogue_times' in edits:
        times=edits['dialogue_times']
        lines=shot.get('dialogue',[])
        if not isinstance(times,list) or not lines or len(times)!=len(lines):
            raise ValueError('对白只可调整原有各句的起止时间。')
        for line,pair in zip(lines,times):
            if (not isinstance(pair,dict) or set(pair)!={'start','end'}
                    or any(type(v) not in (float,int) or not math.isfinite(v) for v in pair.values())):
                raise ValueError('对白的起止时间无效。')
            line.update(pair)
    direction=edits.get('video_direction',before_direction)
    if direction is not None and not saved:
        raise ValueError('本段还没有已保存的英文视频提示词。')
    review=patch.get('review')
    if not isinstance(review,str) or not review.strip() or len(review)>2000:
        raise ValueError('需要记录本镜的修正依据。')
    target={'episode_id':episode,'segment_id':segment_id,'shot_index':index}
    modified=sorted(k for k in shot if shot[k]!=before.get(k))
    if direction!=before_direction:modified.append('video_direction')
    proof={**target,'review':review,'before_sha256':native.digest([target,before,before_direction]),
           'before_prompt_receipt':saved.get('source_job_id') if saved else None,'modified_fields':modified}
    return segment, saved, direction, proof


def shot_prompt(request, saved, index, direction):
    """Prepare the original response again, replacing only the addressed English shot."""
    result=saved['result']
    row={k:copy.deepcopy(result[k]) for k in
         ('segment_id','summary','overall_soundscape','shots','text_shot_choices','cross_text_choices') if k in result}
    row['shots'][index-1]['video_direction']=direction
    if request['response_contract']==expansion.LEGACY_RESPONSE_CONTRACT:
        row['retention_analysis']=result['retention_analysis']
    entry=request['payload']['segments'][0]
    if entry.get('english_metadata_candidates'):
        translations=result.get('english_metadata_translations',{})
        row['english_metadata']={key:translations[source] for key,source in entry['english_metadata_candidates'].items()}
    return row


def save(engine, project_id, episode, segment_id, body):
    store=engine.store
    with store.project_write(project_id):
        require_writable(store.root)
        p=store.project(project_id)
        rid=body.get('request_id')
        if not isinstance(rid,str) or not rid.strip() or len(rid)>200:
            raise FlowError('REQUEST_ID_REQUIRED','需要唯一的局部保存编号。',422)
        existing=store.state['requests'].get(project_id+':'+rid)
        scoped={'scope':segment_id,'episode':episode,'replacement':body.get('replacement'),
                'prompt_expansion':body.get('prompt_expansion')}
        agent_shot=body.get('agent_shot')
        if agent_shot is not None:scoped['agent_shot']=agent_shot
        mark=native.digest(scoped)
        if existing:
            store.load_scoped_jobs(project_id=project_id,ids=[existing])
            job=store.state['jobs'][existing]
            if job.get('request',{}).get('scoped_edit_signature')!=mark:
                raise FlowError('REQUEST_ID_CONFLICT','局部保存编号已另作他用。',409)
            result={'job':engine._public_job(job),'project_version':p['version'],'replayed':True}
            if agent_shot is not None:result['shot_repair']=job['artifacts']['shot_repair']
            return result
        store.expected(p,body)
        board=p.get('storyboards',{}).get(episode) or {}
        if body.get('expected_result_sha256')!=native.digest(board):
            raise FlowError('STORYBOARD_VERSION_CONFLICT','当前分镜已变化，未覆盖结果。',409)
        source=(board.get('summary') or {}).get('job_id')
        if not isinstance(source,str):
            raise FlowError('STORYBOARD_SOURCE_REQUIRED','当前分镜缺少可追溯来源。',422)
        store.load_scoped_jobs(project_id=project_id,ids=[source])
        store.load_scoped_jobs(project_id=project_id,statuses=('RUNNING','QUEUED'))
        segment_order = [sid for sid, _ in expansion.segment_rows(board)]
        successor = next((b for a, b in zip(segment_order, segment_order[1:]) if a == segment_id), None)
        for job in store.state['jobs'].values():
            if (job['project_id'] == project_id and job['status'] in ('RUNNING','QUEUED')
                    and storyboard_save_conflict(project_id, episode, job, segment_id=segment_id, next_segment_id=successor)):
                raise storyboard_busy(job)
        try:
            replacement=body.get('replacement')
            proof=None
            if agent_shot is not None:
                canonical=store.state['jobs'].get(source) or {}
                if (replacement is not None or body.get('prompt_expansion') is not None or not isinstance(agent_shot,dict)
                        or canonical.get('project_id')!=project_id or canonical.get('episode_id')!=episode
                        or not canonical.get('published') or native.digest(canonical.get('technical'))!=native.digest(board.get('technical'))):
                    raise ValueError('当前分镜与工作台原始保存回执不一致。')
                segment,saved,direction,proof=shot_candidate(p,board,episode,segment_id,agent_shot)
                proof.update(change_id=rid,before_board_receipt=source)
                if not proof['modified_fields']:
                    proof.update(action='verified',after_sha256=proof['before_sha256'],board_receipt=source,
                                 prompt_receipt=proof['before_prompt_receipt'])
                    return {'project_version':p['version'],'shot_repair':proof,'replayed':False}
                replacement=[segment]
            raw,result,tested,touched=prepared(engine,p,episode,segment_id,replacement)
            # Verify the original identity and expansion context of every
            # unaffected segment before touching a live board or its queue.
            before=expansion.segment_rows(board)
            simulated={**p,'storyboards':{**p['storyboards'],episode:{**board,'technical':result}}}
            payload=tested['request']['payload']
            for sid,_ in before:
                if sid!=segment_id and expansion.segment_fingerprint(p,episode,sid,payload)!=expansion.segment_fingerprint(simulated,episode,sid,payload):
                    raise ValueError('拆分影响了范围外视频段的输入，未保存。')
            prompt=None
            prompt_body=body.get('prompt_expansion')
            if proof:
                index=proof['shot_index']
                checked_segment=dict(expansion.segment_rows(simulated['storyboards'][episode]))[segment_id]
                if checked_segment!=replacement[0]:
                    raise ValueError('工作台核验时发现该段还有其他变化，未保存。')
                if saved:
                    request=expansion.request(simulated,episode,touched)
                    prompt_body={'episode_id':episode,'segments':[shot_prompt(request,saved,index,direction)]}
            if prompt_body is not None:
                request=expansion.request(simulated,episode,touched)
                prompt=expansion.parse(prompt_body,episode,touched,simulated,
                                       response_contract=request['response_contract'],request=request)
                if prompt['missing_segment_ids'] or prompt['issues'] or set(prompt['segments'])!=set(touched):
                    raise ValueError('局部提示词没有通过展开格式及绑定核验：'+json.dumps(prompt['issues'],ensure_ascii=False))
                if proof:
                    checked=prompt['segments'][segment_id]['shots']
                    if checked!=prompt_body['segments'][0]['shots']:
                        raise ValueError('提示词核验改变了原有镜头说明，未保存。')
        except (ValueError,KeyError,TypeError) as exc:
            raise FlowError('STORYBOARD_TECHNICAL_FORMAT',str(exc),422) from None
        snapshot=copy.deepcopy(p)
        store.checkpoint(p,'scoped_storyboard_edit:'+segment_id)
        at=time.time();jid='JOB_'+uuid.uuid4().hex
        job={'id':jid,'project_id':project_id,'kind':'storyboard_edit','episode_id':episode,'source_job_id':source,
             'request_id':rid,'status':'SUCCEEDED','stage':'completed','created_at':at,'started_at':at,'finished_at':at,
             'base_version':p['version'],'dispatch_count':0,'physical_dispatch_count':0,'fixture_dispatch_count':0,
             'usage':{},'error':None,'published':True,'raw_available':True,'raw':raw,'technical':result,'input_snapshot':snapshot,
             'request':{'scoped_edit_signature':mark,'reference_budget_policy':tested['request']['reference_budget_policy']},
             'artifacts':{**tested['artifacts'],'local_only':True,'scoped_original_segment':segment_id,'scoped_new_segment_ids':touched}}
        engine._publish(p,job,result)
        now=p['storyboards'][episode]
        now['contract']=expansion.PLAN_CONTRACT
        now['reference_budget_policy']=tested['request']['reference_budget_policy']
        now['prompt_expansion']=copy.deepcopy(board.get('prompt_expansion',{}))
        for sid in touched:now['prompt_expansion'].pop(sid,None)
        if prompt is not None:
            # Only the native rendering context defines the saved expansion
            # fingerprint. Request-time pacing hints are not part of it.
            render_payload=native.storyboard_payload(p,episode)
            for sid,row in prompt['segments'].items():
                now['prompt_expansion'][sid]={'layer_input_version':1,'input_sha256':expansion.segment_fingerprint(p,episode,sid,render_payload),
                                               'source_job_id':jid,'result':copy.deepcopy(row)}
        now.update(origin='manual',source_job_id=source,local_revision_id=jid,updated_at=at)
        if proof:
            target={k:proof[k] for k in ('episode_id','segment_id','shot_index')}
            after=checked_segment['shots'][proof['shot_index']-1]
            proof.update(action='repaired',after_sha256=native.digest([target,after,direction]),
                         board_receipt=jid,prompt_receipt=jid if saved else None)
            job['artifacts']['shot_repair']=proof
            p.setdefault('agent_skill_repairs',{})[rid]={'proof':proof}
        store.state['jobs'][jid]=job
        store.state['requests'][project_id+':'+rid]=jid
        store.save()
        reply={'job':engine._public_job(job),'project_version':p['version'],'segment_ids':touched,'replayed':False}
        if proof:reply['shot_repair']=proof
        return reply

