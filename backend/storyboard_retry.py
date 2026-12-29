"""Safe, bounded correction notes for a fresh whole-episode attempt."""
import json
import re

from .storyboard_transitions import boundaries


def _position(job, error, *, marker=None, anchor=None):
    match=re.search(r'(?:第(\d{1,4})段|片段(\d{1,4}))(?:第(\d{1,3})镜)?',error)
    if match:return f'第{match[1] or match[2]}段'+(f'第{match[3]}镜' if match[3] else '')
    match=re.search(r'\$\.segments\[(\d{1,4})\]\.segment(?:\.(first_shot|following_shots|shots)(?:\[(\d{1,3})\])?)?',error)
    if match:
        shot=(int(match[3] or 0)+(2 if match[2]=='following_shots' else 1))
        return f'第{int(match[1])+1}段'+(f'第{shot}镜' if match[2] else '')
    if not (marker or anchor):return ''
    # Archived validators didn't include shot numbers. Extract coordinates
    # only; never copy the failed shot, free text or a provider message.
    try:
        obj=json.loads(job.get('raw') or '{}')
        found=''
        for i,item in enumerate(obj['segments'],1):
            row=item.get('segment',item)
            shots=row.get('shots') or [row.get('first_shot',{}),*row.get('following_shots',[])]
            for h,s in enumerate(shots,1):
                ids=s.get('shot_references',s).get('source_paragraph_ids',[])
                if (marker and marker in s.get('director_plan','')) or (anchor and anchor in ids):
                    found=f'第{i}段第{h}镜'
        return found
    except (ValueError,KeyError,TypeError,AttributeError,RecursionError):
        return ''


def record_pacing(artifacts, candidate, turns):
    """Report actual post-adjustment cuts. The validator still decides acceptance."""
    import math
    from .storyboard_repair import segment_speech_estimates, _speech_over_capacity
    from .dialogue_continuation import ledger
    if 'dialogue_continuation' not in artifacts:
        artifacts['dialogue_continuation']=ledger(candidate,turns)
    by_ref={t['turn_ref']:t for t in turns}
    rows=[]
    for i,item in enumerate(candidate['segments'],1):
        estimates=[]
        crowded=[]
        shots=item.get('segment',item).get('shots',())
        budgets=segment_speech_estimates(shots,by_ref)
        for h,shot in enumerate(shots,1):
            start,end=shot.get('start'),shot.get('end')
            if type(start) not in (int,float) or type(end) not in (int,float) or not 0<=start<end<=10:
                break
            seconds=budgets[h-1][2]
            estimates.append(seconds)
            if _speech_over_capacity(seconds,end-start):
                crowded.append([h,math.ceil(seconds*100)/100,round(end-start,3)])
        else:
            total=sum(estimates)
            if crowded or total>10:
                rows.append([i,math.ceil(total*100)/100,crowded])
    artifacts['storyboard_pacing_issues']=rows


def _dialogue_review(job):
    """Use 1-based source order and shot coordinates, never model IDs or copied text."""
    artifacts=job.get('artifacts') or {}
    notes=[]
    for i,seconds,shots in artifacts.get('storyboard_pacing_issues',()):
        spans='、'.join(f'第{h}镜需{need:g}秒仅有{span:g}秒' for h,need,span in shots)
        fix='按自然停顿分段，后句接下一段' if seconds>10 else '先调整切点，仍放不下就增段'
        notes.append(f'第{i}段合计{seconds:g}秒'+('，'+spans if spans else '')+'，'+fix)
    ledger=artifacts.get('dialogue_continuation') or []
    def coord(part):
        return f"第{part['segment_index']+1}段第{part['shot_index']+1}镜"
    for row in ledger:
        if row.get('complete'):continue
        order=row['order']+1
        parts=row['parts']
        if row['missing_ranges']:
            if parts:
                notes.append(f'第{order}句从{coord(parts[0])}起有漏接，核对本句全部意群并连续说完')
            else:
                next_row=next((r for r in ledger[order:] if r['parts']),None)
                anchor=(f"在第{next_row['order']+1}句前补齐（上次{coord(next_row['parts'][0])}）"
                        if next_row else '按原稿位置补齐')
                notes.append(f'第{order}句整句遗漏，'+anchor)
        if row['duplicate_ranges']:
            locations='、'.join(coord(p) for p in parts)
            notes.append(f'第{order}句在{locations}有重叠，只保留一次')
        # An intact line after a gap is an anchor, not another lost line.
        if not row['missing_ranges'] and not row['duplicate_ranges']:
            if order>1 and ledger[order-2]['missing_ranges']:continue
            for part in parts:
                if part['out_of_order']:
                    notes.append(f'第{order}句在{coord(part)}顺序不符，按原序衔接')
    if not notes:return ''
    return ('\n逐项修正，对白序号按required_dialogue从1开始，镜号按上次结果。'
            +'；'.join(notes)+'。同一句用已发放的连续原文范围覆盖一次，保留全部动作和发言人。')


# Fixed messages only. Do not copy raw response text into a retry instruction.
_FIXES = {
    'INVALID_SEGMENT_CUTS':'每段2至4镜，切点在0至10秒之间严格递增',
    'INVALID_STRUCTURE':'按输出格式核对字段和类型',
    'DIALOGUE_WORD_BOUNDARY':'在完整单词或词组之后接续',
    'DIALOGUE_PUNCTUATION_BOUNDARY':'标点紧随原句，不另占一镜',
    'DIALOGUE_SUBJECT_BOUNDARY':'保留主语与助动词，改在自然停顿接续',
    'INVALID_DIALOGUE_LEDGER':'按原稿顺序逐句核对对白引用',
    'UNKNOWN_ADDRESSEE':'只选已发放的受话人编号，未知用null',
    'INCONSISTENT_ADDRESSEE':'同一句延续原受话人，除非原话明确改向；第三人称提名不改变受话人',
    'UNSUPPORTED_DELIVERY':'按原稿指定的发声方式',
    'UNSUPPORTED_SPEAKER_CHOICE':'保留原说话人',
    'INCONSISTENT_SPEAKER':'跨镜保留同一说话人',
    'SHOT_IDENTITY_CONFLICT':'按本场编号写PERSON，区分同名和群体',
    'VISIBLE_BINDING_WITHOUT_SHOT_EVIDENCE':'出镜表与画面一致，director_plan用PERSON写清可见动作，移除误绑',
    'MISSING_VISIBLE_BINDING':'核对本镜实际可见人物，补齐出镜表或明确画外',
    'MISSING_SPEAKER_BINDING':'核对原说话人及是否在画外',
    'CONFLICTING_SHOT_PRESENCE':'同一身份不可同时出镜和画外',
    'UNKNOWN_OFFSCREEN_BINDING':'画外仅用已发行身份',
    'SCENE_SCOPE_REFERENCE':'核对本镜原文所属场次及地点',
    'SCENE_CAST_REFERENCE':'只用本场实际出镜的人物',
    'SCENE_LOOK_REFERENCE':'沿用本场人物的锁定造型',
    'SCENE_PROP_REFERENCE':'只用本场已发放道具，无编号用文字表现',
    'SCENE_REFERENCE':'核对本场地点和日夜',
    'UNISSUED_REFERENCE':'只用本集发放的引用',
    'MISSING_ACTION_ANCHOR':'对应镜头补全原文动作和段落引用',
    'INVALID_ACTION_REF':'动作只引用已发放的编号',
    'ACTION_COUNT_CONFLICT':'按原稿逐项对应动作，接续不重演',
    'VIDEO_REQUIRED_IMAGE_CAPACITY':'减少非必需道具和配角图，仍超限才拆段',
    'SCREENPLAY_TIMING':'按原稿安排动作和对白时序',
}


def _all_findings(job):
    """Run the same independent checks as scoped repair before a whole-batch retry."""
    import copy
    from .flow_storyboard import with_address_cues
    from .storyboard_repair import _build
    from .storyboard_cast_repair import request_with_additions
    request=with_address_cues(copy.deepcopy(job['request']), job.get('input_snapshot'))
    request=request_with_additions(request,(job.get('artifacts') or {}).get('scene_cast_additions') or [])
    candidate,findings=_build(request,job['raw'],diagnostics_only=True)
    turns=request['payload']['required_dialogue']
    order={t['turn_ref']:str(i) for i,t in enumerate(turns,1)}
    art={}
    record_pacing(art,candidate,turns)
    grouped={}
    for row in findings:
        code=row.get('code')
        if code=='COMPRESSED_DIALOGUE' or code in {'DIALOGUE_INCOMPLETE','DIALOGUE_COVERAGE_OR_ORDER'}:
            continue  # The ordered ledger and per-shot budget below supply the exact ranges.
        fix=_FIXES.get(code,'按原文核对本处的对白范围、镜头时序和引用')
        si,hi=row.get('segment_index'),row.get('shot_index')
        pos=f'第{si+1}段' if type(si) is int else ''
        if type(hi) is int:pos+=f'第{hi+1}镜'
        if row.get('turn_ref') in order:pos+='第'+order[row['turn_ref']]+'句'
        pid=row.get('paragraph_id')
        if isinstance(pid,str) and re.fullmatch(r'P[0-9]{1,12}',pid):pos+=pid
        grouped.setdefault(fix,{})[pos or '本集']=None
    lines=['、'.join(locations)+'：'+fix for fix,locations in grouped.items()]
    reviewed={**job,'artifacts':{**(job.get('artifacts') or {}),**art}}
    # A retained receipt can pass the current visibility check yet have a real
    # pacing fault. Do not tell the model to remove a correctly visible person.
    if ('出镜人物缺少本镜画面依据' in (job.get('error') or '') and art.get('storyboard_pacing_issues')
            and not any(r.get('code')=='VISIBLE_BINDING_WITHOUT_SHOT_EVIDENCE' for r in findings)):
        reviewed['error']='第'+str(art['storyboard_pacing_issues'][0][0])+'段对白过密'
    return reviewed, ('逐项核对：'+'；'.join(lines)+'。' if lines else '')


def scoped_retry(source):
    """Build one private patch against the frozen episode, never against a later draft."""
    if (source.get('kind')!='storyboard' or source.get('status')!='FAILED'
            or source.get('stage')!='response_format' or not source.get('raw')):
        return None
    request=source.get('request') or {}
    if not request.get('storyboard_ordered_speech') or request.get('patch_contract'):
        return None
    from .storyboard_repair import retained_candidate, build, bounded_repair
    from .storyboard_expansion import PLAN_CONTRACT
    from .flow_storyboard import with_address_cues
    import copy
    original,raw=retained_candidate(source)
    original=with_address_cues(copy.deepcopy(original),source.get('input_snapshot'))
    patch=build(original,raw,technical_error=source.get('error'),bounded=True)
    if not bounded_repair(patch):
        return None
    patch.update(plan_contract=PLAN_CONTRACT,require_bounded_storyboard_repair=True)
    return patch


def correction(job, *, engine=None):
    if job.get('kind')!='storyboard' or job.get('stage')!='response_format' or job.get('status')!='FAILED':
        return ''
    summary=''
    if job.get('raw') and job['request'].get('storyboard_ordered_speech') and not job['request'].get('patch_contract'):
        try:
            job,summary=_all_findings(job)
        except (ValueError,KeyError,TypeError,IndexError,AttributeError,RecursionError,OverflowError):
            # A malformed response may not be reconstructible. Keep the primary diagnosis.
            pass
    error=str(job.get('error') or '')[:1600]
    payload=job['request'].get('payload') or {}
    units={u.get('paragraph_id') for u in payload.get('source_units',())}
    marker=re.search(r'\[ACTION (P[0-9]{1,12})\.([0-9]{1,6})\]',error)
    missing=re.search(r'缺少动作来源段落引用[：:]((?:P[0-9]{1,12},?)+)',error)
    at=_position(job,error)
    if marker and '动作编号' in error:
        at=at or _position(job,error,marker=marker[0])
        pid=marker[1]
        count=len((payload.get('required_action_clauses') or {}).get(pid,()))
        why=(f'{pid} 只发放第 1 至 {count} 项。' if count else '此项没有发放动作编号。')
        fix=(f'{marker[0]} 无效或重复。{why}执行动作的镜头引用对应段落并标一次，'
             '紧接的镜头沿用段落编号，说明动作进展，不重领或自编动作编号。')
    elif missing:
        ids=[i for i in missing[1].split(',') if i in units][:16]
        edge={pid:anchor for pid,_,anchor in boundaries(payload)}
        anchors=[edge[i] for i in ids if i in edge]
        if anchors:at=at or _position(job,error,anchor=anchors[0])
        fix='缺少原文段落关联。'
        actions=[pid for pid in ids if pid not in edge]
        if actions:fix+='把 '+','.join(actions)+' 的动作拍全，在对应镜头的 source_paragraph_ids 逐一引用。'
        if anchors:
            fix+='核对闪回边界 '+','.join(i for i in ids if i in edge)+' 及相邻原文 '+','.join(anchors)+'。拍全闪回内容，工作台关联边界，不另加动作或台词。'
    elif 'prop_ref' in error or '道具' in error:
        fix='核对道具编号。只用本镜场次发放的道具编号，未编号物件在镜头描述中表现。'
    elif '对白过密' in error:
        fix='同一句跨镜连续发声合计时间，另计换人和必要停顿，先移动切点。整段放不下就增段，按完整意群紧接下一段，允许情绪性提速，不为塞词抢说或删句。'
        if not (job.get('artifacts') or {}).get('storyboard_pacing_issues'):
            times=re.search(r'至少约需([0-9.]{1,8})秒，该镜仅有([0-9.]{1,8})秒',error)
            if times:fix=f'本镜至少需{times[1]}秒，原分配{times[2]}秒。'+fix
    elif '对白' in error or 'speech_ref' in error:
        fix='按 required_dialogue 原序逐字分配，保持说话人、受话人和发声方式。跨镜紧接未说的下一处，不漏不重。'
    elif '人物' in error or 'binding_ref' in error or '场次' in error:
        fix='检查本镜实际出镜者和地点，只选对应原文范围发放的地点、人物绑定和造型。'
    elif '切点' in error and re.search(r'有[0-9]+镜',error):
        fix='每段固定10秒，给出2至4镜。首镜不写时间，following_shots必须有1至3项，分别写递增切点。用原稿动作结果或有效反应承接。'
    elif '时长' in error or '时间' in error or '切点' in error:
        fix='检查每段十秒内的切点和自然语速，放不下的内容按原文顺序另起一段。'
    else:
        fix='按本次返回格式逐项核对字段、类型和必填项，返回完整的单个 JSON 对象。'
    return '整集重发。上次未通过位置为'+(at or '本集')+'。'+fix+summary+_dialogue_review(job)+'重新交付完整本集，保持原文、顺序和人物绑定。'
