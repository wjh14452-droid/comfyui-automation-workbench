"""Inspect and repair one addressed shot from a project chat."""
import hashlib
import json
import math
import re
from contextlib import closing
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, create_model

if __package__:
    from . import board_review, pipeline, skill_changes, stage_writer as writer, verify_readback
else:
    import board_review, pipeline, skill_changes, stage_writer as writer, verify_readback


class Timing(BaseModel):
    model_config = ConfigDict(extra='forbid')
    start: float
    end: float


class LipSyncCheck(BaseModel):
    """Read what the given direction asks the visible listener to do."""
    evidence: str = Field(description='摘录镜头文字中说明听者做什么的原词；没有相关动作时填空字符串。')
    listener_action: Literal['speaks_or_lip_syncs','listens_silently','other'] = Field(
        description='只选听者在该句台词期间的动作。speaks_or_lip_syncs 表示听者发声或对口型。')
    extra_gesture: str = Field(description='若字段为表现听而加了剧本未写的具体肢体动作，逐字摘录字段中该动作；无则填空字符串。')


class ShotFinding(BaseModel):
    """Report the cause in simple Chinese and propose only supported changes to this shot."""
    model_config = ConfigDict(extra='forbid')
    outcome: Literal['repair','unchanged','needs_input'] = Field(description=(
        'repair：原稿明确且本镜可改，填写所有受影响字段的最终值；unchanged：本镜正确或用户要求只读；'
        'needs_input：缺少决定正确内容的依据，或须修改本镜以外的内容。'))
    reason: str = Field(min_length=1)
    blocker: str | None = Field(default=None, description='仅 needs_input 填写：还缺哪项依据，或具体还需改哪里？')
    source_quote: str | None = Field(default=None, description='对照原稿时，逐字摘录决定本镜内容的原文。')
    description: str | None = None
    director_plan: str | None = None
    video_direction: str | None = None
    dialogue_times: list[Timing] | None = None


def normalize_address(text):
    def ordinal(match):
        digits = '零一二三四五六七八九'
        number = match[1].replace('两','二').replace('〇','零')
        if all(c in digits for c in number):
            return ''.join(str(digits.index(c)) for c in number)
        total,current=0,0
        for c in number:
            if c in digits:
                current=digits.index(c)
            else:
                total+=(current or 1)*{'十':10,'百':100,'千':1000}[c]
                current=0
        return str(total+current)
    return re.sub(r'([零〇一二两三四五六七八九十百千]+)(?=\s*(?:集|段|个?镜))',ordinal,text)


_ADDRESS_PARTS = (r'(?:第?\s*(\d+)\s*集|EP(\d+))', r'(?:第?\s*(\d+)\s*段|SEG(\d+))',
                  r'(?:第?\s*(\d+)\s*(?:个)?镜(?:头)?|(?:镜头|镜|shot)\s*(\d+))')
_BARE_ADDRESS = re.compile(r'[\s,，·/._-]*'.join(_ADDRESS_PARTS) + r'[\s。.!！]*', re.I)


def is_bare_address(text):
    return _BARE_ADDRESS.fullmatch(normalize_address(text.strip())) is not None


def address(text):
    parts = []
    for pattern in _ADDRESS_PARTS:
        matches = re.findall(pattern,text,re.I)
        if len(matches)!=1 or not 0<int(next(filter(None,matches[0])))<=99999:
            raise ValueError('请一次指出一个镜头，比如“第1集第2段第3镜，说得太快了”。')
        parts.append(int(next(filter(None,matches[0]))))
    if re.search(r'\d+\s*[-~～至到、和及]\s*(?:第)?\s*\d+\s*(?:集|段|镜)|(?:镜头?|shot)\s*\d+\s*[-~～至到、和及]\s*\d+',text,re.I):
        raise ValueError('请一次选一个镜头。')
    return dict(episode_id=f'EP{parts[0]:03d}',segment_id=f'SEG{parts[1]:04d}',shot_index=parts[2])


def stored_project(pid):
    with closing(verify_readback.read_connection(verify_readback.WORKBENCH_DB)) as db:
        row = db.execute('SELECT document FROM projects WHERE id=?',(pid,)).fetchone()
    if not row:
        raise ValueError('找不到这个项目。')
    return json.loads(row[0])


def dialogue_roles(project, payload, shot):
    from backend.media import _materialize_dialogue_line
    from backend.video_six_fields import _speech_mode
    names={a['asset_id']:a['name'] for a in project['assets']}
    bindings={b['binding_ref']:b['person_ref'] for b in payload['visual_binding_directory']}
    visible={bindings[c['binding_ref']] for c in shot.get('visible_characters',[])}
    turns={t['turn_ref']:t for t in payload['required_dialogue']}
    roles=[]
    for line in shot.get('dialogue',[]):
        turn=turns[line['turn_ref']]
        words=turn['text']
        part=_materialize_dialogue_line(turn,line,words,line.get('part_start',0),line.get('part_end',len(words)))
        speaker=part.get('speaker_ref')
        listener=part.get('addressee_ref')
        mode='visual_only' if part.get('delivery')=='visual_only' else _speech_mode(part)
        roles.append({'声源':mode,'说话人':names.get(speaker) or part.get('speaker') or speaker,
                      '受话人':names.get(listener,listener),'出镜人物':[names.get(v,v) for v in sorted(visible)],
                      '画外发声且听者出镜':mode in ('off_screen','offscreen','voice_over','voiceover')
                          and bool(speaker and listener and speaker!=listener and listener in visible),
                      '台词':part['text'],'起止秒':[part.get('start'),part.get('end')]})
    return roles


_PACE_LIMIT = '后面的时间不够。要改说话的起点或相邻镜头，请再指定范围。'
_ASK_SHOT = '请告诉我要提前的是第几集、第几段、第几镜。'
_SCOPE = r'只(?:改|动|修)(?:这一个镜头|这一镜头|这个镜头|这一镜|这镜|本镜头|本镜)'
_EARLIER = (r'(?:请|可以)?(?:把|将|让)?(?:这句(?:台词|对白)?|说话的?起点|开口时间|对白|台词)?'
            r'(?:稍微|稍)?(?:提前|往前挪|往前移)(?:一点|一些)?(?:开始|开口|说|这句(?:台词|对白)?)?')


def earlier_reply(text):
    compact=re.sub(r'[\s，,。.!！]+','',text)
    return re.fullmatch(fr'(?:{_SCOPE})?{_EARLIER}(?:{_SCOPE})?',compact) is not None


def refers_to_shot_edit(text,pid,connect,chat_id='main'):
    """Keep an unaddressed request about this line or shot out of free-form save reports."""
    if earlier_reply(text):
        return True
    if (any(re.search(p,text,re.I) for p in _ADDRESS_PARTS)
            or not re.search(r'这句|这一镜|这一个镜头|这镜|本镜|这个镜头',text)
            or not re.search(r'提前|挪|往前|移动|改|调整|保存',text)
            or re.search(r'为什么|是否|不改|别改|不要|[吗呢？?]',text)):
        return False
    with closing(connect()) as db:
        last=db.execute('SELECT state,error FROM runs WHERE project_id=? AND chat_id=? ORDER BY rowid DESC LIMIT 1',(pid,chat_id)).fetchone()
    return bool(last and last[0]=='blocked' and (last[1] or '').endswith(_PACE_LIMIT))


def timing_question(db,pid,rid):
    # Bind the reply to the preceding project turn, never to a remote or older thread.
    runs=db.execute('SELECT id,state,error FROM runs WHERE project_id=? AND chat_id=(SELECT chat_id FROM runs WHERE id=?) AND rowid < '
                    '(SELECT rowid FROM runs WHERE id=?) ORDER BY rowid DESC LIMIT 2',(pid,rid,rid)).fetchall()
    users=db.execute("SELECT content FROM messages WHERE project_id=? AND chat_id=(SELECT chat_id FROM runs WHERE id=?) AND role='user' "
                     "ORDER BY id DESC LIMIT 3",(pid,rid)).fetchall()
    # Old versions could mark a follow-up complete without writing. Only look through
    # an immediately preceding repeat of that authorization, and recheck the actual fault.
    if runs and runs[0][1]=='completed' and len(users)>1 and earlier_reply(users[1][0]):
        runs=runs[1:]
        users=users[1:]
    if runs and runs[0][1]=='blocked' and (runs[0][2] or '').endswith(_PACE_LIMIT) and len(users)>1:
        blocked_id,_,reason=runs[0]
        target=address(normalize_address(users[1][0]))
        if target==address(reason):
            row=None
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shot_timing_questions'").fetchone():
                row=db.execute('SELECT content_hash,source_hash FROM shot_timing_questions WHERE run_id=?',(blocked_id,)).fetchone()
            return target,reason,tuple(row) if row else None
    raise ValueError(_ASK_SHOT)


def previous_advance(db,p,rid,text):
    """Look only within consecutive repeats in this project's chat."""
    pid=p['id']
    users=db.execute("SELECT content FROM messages WHERE project_id=? AND chat_id=(SELECT chat_id FROM runs WHERE id=?) AND role='user' ORDER BY id DESC",(pid,rid))
    if next(users,(None,))[0]!=text:
        return None
    runs=db.execute('SELECT id,stage,state,error FROM runs WHERE project_id=? AND chat_id=(SELECT chat_id FROM runs WHERE id=?) AND rowid < '
                    '(SELECT rowid FROM runs WHERE id=? AND project_id=?) ORDER BY rowid DESC',(pid,rid,rid,pid))
    proofs={item['proof']['change_id']:item['proof'] for item in p.get('agent_skill_repairs',{}).values()}
    for (user_text,), (run_id,stage,state,error) in zip(users,runs):
        if user_text!=text or stage=='workflow':
            break
        if state=='blocked' and error==_ASK_SHOT:
            continue  # Earlier versions asked for the address on a duplicate.
        if state!='completed':
            break
        proof=proofs.get(run_id)
        if proof:
            if proof.get('action')!='repaired' or proof.get('modified_fields')!=['dialogue']:
                break
            receipt=p['agent_stage_receipts'].get(proof['board_receipt'],{})
            checkpoint=receipt.get('workflow_checkpoint',{})
            scope=checkpoint.get('shot_request',{})
            target={k:proof[k] for k in ('episode_id','segment_id','shot_index')}
            if (checkpoint.get('run_id')!=run_id or scope.get('target')!=target
                    or scope.get('content_sha256')!=hashlib.sha256(text.encode()).hexdigest()):
                raise ValueError('上次修改的回执对不上，请发镜号重新核对。')
            return proof
    return None


def pace_finding(view, turns, *, advance=False):
    lines = view['shot'].get('dialogue',[])
    times = [{k:line[k] for k in ('start','end')} for line in lines]
    reasons = []
    for i,line in enumerate(lines):
        if line.get('delivery')=='visual_only':
            continue
        words,minimum = board_review.speaking_time(turns[line['turn_ref']][line['part_start']:line['part_end']])
        duration = line['end']-line['start']
        if minimum <= duration+1e-9:
            continue
        reasons.append(f'第{i+1}句有{words}个英文词，只给了{duration:g}秒。')
        if advance:
            # Keep the existing end, move only this line's start, and stay after
            # preceding lines. Ambiguous references need an explicit line number.
            if len(reasons)>1:
                raise ValueError('这一镜有多句时间不够，请指出要提前第几句。')
            start=math.floor((line['end']-minimum)*10+1e-8)/10
            floor=max([view['shot']['start']]+[p['end'] for p in lines[:i]])
            if start<floor:
                raise ValueError('这一句前面也没有足够时间。请指定可以调整哪句或哪一镜。')
            times[i]['start']=start
            continue
        limit = lines[i+1]['start'] if i+1<len(lines) else view['shot']['end']
        end = math.ceil((line['start']+minimum)*10-1e-8)/10
        if end > limit:
            return ShotFinding(outcome='needs_input',reason=''.join(reasons)+_PACE_LIMIT)
        times[i]['end']=end
    if reasons:
        return ShotFinding(outcome='repair',reason=''.join(reasons),dialogue_times=times)


def handle(pid,rid,text,connect,model,style,*,workbench_api=None):
    advance=earlier_reply(text)
    question=None
    previous=None
    p=stored_project(pid)
    if advance:
        with closing(connect()) as db:
            previous=previous_advance(db,p,rid,text)
            if previous:
                target={k:previous[k] for k in ('episode_id','segment_id','shot_index')}
            else:
                target,question,signature=timing_question(db,pid,rid)
    else:
        text=normalize_address(text)
        target=address(text)
    eid,sid,index=target['episode_id'],target['segment_id'],target['shot_index']
    label=f'第{int(eid[2:])}集第{int(sid[3:])}段第{index}镜'
    board=p.get('storyboards',{}).get(eid) or {}
    segment=dict(writer.expansion.segment_rows(board)).get(sid)
    if not segment or not 1<=index<=len(segment['shots']):
        raise ValueError(label+'还没有保存。请核对集、段和镜号。')
    change=dict(project_id=pid,stage='storyboard',origin='shot_request',change_id=rid,revision=0,content=text)
    with closing(connect()) as db:
        history=skill_changes._legacy_receipts(db,pid,target)
    view=writer.skill_shot_view(p,change,target,historical=history,workbench=workbench_api is not None)
    if previous:
        if (view['content_sha256'],view['board_receipt_id'],view['prompt_receipt_id'])!=(
                previous['after_sha256'],previous['board_receipt'],previous['prompt_receipt']):
            raise ValueError(label+'：当前镜头和上次保存的内容对不上，请重新发镜号核对。')
        lines=view['shot'].get('dialogue',[])
        index_match=re.match(r'第(\d+)句',previous.get('review',''))
        if index_match and 1<=int(index_match[1])<=len(lines):
            line=lines[int(index_match[1])-1]
            return f"{label}：这句已经提前了，是第{line['start']:g}秒到第{line['end']:g}秒。"
        return label+'：这句已经提前了，刚核对过上次保存的内容。'
    # A process can exit between the native commit and the chat journal commit.
    for key in (view['board_receipt_id'],view['prompt_receipt_id']):
        rec=p.get('agent_stage_receipts',{}).get(key) or {}
        checkpoint=rec.get('workflow_checkpoint') or {}
        if checkpoint.get('shot_request') and not pipeline.recover_step_checkpoint(
                pid,checkpoint['run_id'],project=stored_project,connect=connect,episode_id=eid,
                stage=rec['stage'],segment_id=checkpoint['scope_segment_id']):
            raise ValueError('上次保存的版本还没有核对好，请先检查镜头记录。')
    refs={line['turn_ref'] for line in view['shot'].get('dialogue',[])}
    payload=writer.native.storyboard_payload(p,eid)
    turns={t['turn_ref']:t['text'] for t in payload['required_dialogue'] if t['turn_ref'] in refs}
    finding=None
    # A shot address alone also authorizes a timing check against the locked dialogue.
    complaint=re.sub(r'^.*?(?:\d+\s*(?:个)?镜(?:头)?|(?:镜头|镜|shot)\s*\d+)','',text,flags=re.I).strip('，,。 ：:！!？?')
    readonly=bool(re.search(r'只看|只查|只问|只分析|只检查|先别|别改|不要改|不要保存|先不改|不许改|是否|为什么|[吗呢？?]',text))
    if advance:
        current=pace_finding(view,turns)
        if ((signature and signature!=(view['content_sha256'],view['source_sha256'])) or not current
                or current.outcome!='needs_input' or label+'：'+current.reason!=question):
            raise ValueError(label+'：当前镜头和上次的问题对不上了，请重新发镜号核对。')
        finding=pace_finding(view,turns,advance=True)
    elif is_bare_address(text) or re.fullmatch(r'(?:这句|这段|这里|这镜|人物|台词|对白|说话)*(?:说(?:得|的)?太快(?:了)?|太快(?:了)?|说不完|时间太短(?:了)?|来不及说完|有问题)',complaint):
        finding=pace_finding(view,turns)
        if finding and finding.outcome=='needs_input' and not readonly:
            with closing(connect()) as db,db:
                db.execute('CREATE TABLE IF NOT EXISTS shot_timing_questions '
                           '(run_id TEXT PRIMARY KEY, content_hash TEXT NOT NULL, source_hash TEXT NOT NULL)')
                db.execute('INSERT OR REPLACE INTO shot_timing_questions VALUES(?,?,?)',
                           (rid,view['content_sha256'],view['source_sha256']))
    if finding is None:
        segment_result=(board.get('prompt_expansion',{}).get(sid) or {}).get('result') or {}
        system=('用户已选择“只修这一镜”。只给镜号就是授权对照原稿、修订并保存本镜。明确要求只读时只说明检查结果。'
                '以 source 中的原稿为准，分别对照本镜 description、director_plan 和已有英文 video_direction。'
                '原稿能确定正确内容、且修后与其余镜头和整段约束相容时，直接选 repair，'
                '在同一答复中给出每个受影响字段的完整修订文本，中文保持中文，英文保持英文，正确字段留空。'
                '现有镜头与原稿矛盾是要修的错误；只有修正之后仍有范围外的冲突，或者原稿本身不能确定内容，才选 needs_input 并填写 blocker。'
                '保留原台词、说话人、人物和资产编号。已有整段概述、声音及结束状态作为核对依据。'
                'dialogue_times 只改本镜现有各句起止秒数。reason 用简短中文说具体依据。回复风格：'+style)
        decision=model().with_structured_output(ShotFinding,method='function_calling')
        source='\n'.join(view['source_excerpt'])
        draft={'description':view['shot'].get('description'),'director_plan':view['shot'].get('director_plan'),
               'video_direction':view['video_direction']}
        roles=dialogue_roles(p,payload,view['shot'])
        listener_in_frame=any(row['画外发声且听者出镜'] for row in roles)
        if listener_in_frame:
            system+=(' 逐句使用锁定的发声与出镜资料。画外台词归说话人；同一时段画面内的受话人只听，'
                     '按原稿表现其嘴唇及反应。逐字段修正错误的说话或对口型指令，并保留原镜头的构图、动作和其他时段的对白。')
        constraints={'shot':{k:v for k,v in view['shot'].items() if k not in draft},'dialogue':turns,
                     '本镜逐句发声与出镜':roles,
                     'segment_summary':segment_result.get('summary'),'soundscape':segment_result.get('overall_soundscape'),
                     'end_state':segment.get('end_state')}
        material=json.dumps({'request':text,'只读上下文':constraints,'shot':draft,
            '核对方法':'上面 shot 是可修改的草稿，下面 source 是已签发的剧本原文。按原文纠正草稿。',
            'source':view['source_excerpt']},ensure_ascii=False)
        messages=[('system',system),('user',material)]
        finding=decision.invoke(messages)
        if isinstance(finding,ShotFinding) and not readonly:
            quote=(finding.source_quote or '').strip()
            if finding.outcome=='needs_input' or (quote and quote not in source):
                finding=decision.invoke([('system',system+' 请独立复核：先从最后的剧本原文逐字摘出相关句子填入 source_quote，'
                    '再检查拟修改后的画面、拍法和英文说明。原稿已经回答的问题直接按原文修订；只有原稿没有答案或改完仍越界才询问。'),messages[1]])
                if isinstance(finding,ShotFinding) and finding.outcome=='repair' and finding.source_quote and finding.source_quote.strip() not in source:
                    raise ValueError(label+'：引用与本镜原稿不符，本次没有保存。')
        if listener_in_frame and not readonly and isinstance(finding,ShotFinding) and finding.outcome!='needs_input':
            reviewer=model().with_structured_output(LipSyncCheck,method='function_calling')
            verified={}
            for attempt in range(2):
                candidate=dict(draft)
                if finding.outcome=='repair':
                    candidate.update(finding.model_dump(include=set(draft),exclude_none=True))
                conflicts={}
                for key,value in candidate.items():
                    if not value or verified.get(key)==value:
                        continue
                    review=reviewer.invoke([('system','只阅读这一个字段，判断镜头说明实际写了什么。先逐字摘录字段里的听者动作，'
                        '再分类。即使文字和角色表矛盾，也照文字判。听者自己说话或跟着台词动嘴是 speaks_or_lip_syncs；'
                        '听者闭嘴听、画外另一个人说话是 listens_silently；其他动作是 other。对照原稿，只摘出为表现听而另加的'
                        '肢体反应填 extra_gesture，原稿已有动作、构图和机位不计。摘录使用字段的原语言。'),
                        ('user',json.dumps({'角色与时段':roles,'剧本原文':view['source_excerpt'],'待分类的镜头文字':value},ensure_ascii=False))])
                    if not isinstance(review,LipSyncCheck) or any(q and q not in value for q in (review.evidence,review.extra_gesture)):
                        raise ValueError(label+'：口型复核未能对上镜头原句，本次没有保存。')
                    if review.listener_action=='speaks_or_lip_syncs' or review.extra_gesture:
                        conflicts[key]='听者开口或对口型' if review.listener_action=='speaks_or_lip_syncs' else '移除无原稿依据的反应：'+review.extra_gesture
                    else:
                        verified[key]=value
                if not conflicts:
                    break
                if attempt:
                    raise ValueError(label+'：修订后的听者动作与原稿仍未对上，本次没有保存。')
                fields={key:(str,Field(min_length=1,description=(
                    'Complete corrected English shot direction.' if key=='video_direction' else '修正后的完整中文镜头文字。')))
                    for key in conflicts}
                revision_schema=create_model('ListenerDirectionRevision',**fields)
                revision=model().with_structured_output(revision_schema,method='function_calling').invoke([
                    ('system','按逐项指出的问题，对每项文字做最小修正。原稿怎么写听者，就照原稿写。严禁新添动作、表情或身体反应。'
                     '保留原有称谓、构图、拍法和有依据的动作。每项直接填完整的新文字。'
                     'description 和 director_plan 用中文，video_direction 用英文。'),
                    ('user',json.dumps({'逐句事实':roles,'剧本原文':view['source_excerpt'],
                        '逐项问题':conflicts,'待改文字':{key:candidate[key] for key in fields}},ensure_ascii=False))])
                if not isinstance(revision,revision_schema):
                    raise ValueError(label+'：没有收到完整的口型修订，本次没有保存。')
                updates=finding.model_dump(exclude_none=True) if finding.outcome=='repair' else {}
                updates.update(revision.model_dump())
                finding=ShotFinding(**{**updates,'outcome':'repair','reason':'原稿写的是画外的人说话，画面里的人只听。'})
    if not isinstance(finding,ShotFinding):
        raise ValueError('没有收到可核对的镜头修改。')
    if finding.outcome=='needs_input':
        raise ValueError(label+'：'+finding.reason+(' '+finding.blocker if finding.blocker else ''))
    if readonly or finding.outcome!='repair':
        return label+'：'+finding.reason+' 本镜保持原样。'
    edits=finding.model_dump(exclude={'outcome','reason','blocker','source_quote'},exclude_none=True)
    if not edits:
        raise ValueError('还没有给出具体修改。')
    if view['native_receipt']:
        body={'request_id':rid,'expected_version':view['project_version'],
              'expected_result_sha256':writer.native.digest(board),
              'agent_shot':{'index':index,'edits':edits,'review':finding.reason}}
        result=workbench_api(f'/api/flow/projects/{pid}/storyboards/{eid}/segments/{sid}','PATCH',body)
        proof=result['shot_repair']
    else:
        # In the integrated workbench, the project and Agent journal share SQLite.
        proof,steps=writer.review_skill_shot(pid,rid,change,target,view['inspection_hash'],edits,finding.reason,historical=history)
        with closing(connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            for step in steps:
                rec=step['receipt']
                cp=rec['workflow_checkpoint']
                if not pipeline.store_checkpoint_in(db,(pid,eid,rec['stage'],cp['scope_segment_id']),cp['source_hash'],step):
                    raise ValueError('镜头已有更新，请重新读取。')
    after=writer.skill_shot_view(stored_project(pid),change,target,historical=history,workbench=workbench_api is not None)
    if (after['content_sha256'],after['board_receipt_id'],after['prompt_receipt_id'])!=(proof['after_sha256'],proof['board_receipt'],proof['prompt_receipt']):
        raise ValueError('保存后读到的版本发生变化，请重新核对这一镜。')
    if proof['action']=='verified':
        return label+'：'+finding.reason+' 已核对，本镜保持原样。'
    changes=[]
    for key,name in [('description','画面'),('director_plan','拍法'),('video_direction','视频说明')]:
        if key in proof['modified_fields']:
            value=after['video_direction'] if key=='video_direction' else after['shot'][key]
            if key=='video_direction':
                changes.append('这一镜的英文视频说明也已更新。' if changes else '这一镜的英文视频说明已更新。')
            elif len(value)<=48:
                changes.append(f'{name}改为“{value.rstrip("。")}”。')
            else:
                changes.append(f'已更新这一镜的{name}。')
    if 'dialogue' in proof['modified_fields']:
        for i,(old,new) in enumerate(zip(view['shot']['dialogue'],after['shot']['dialogue']),1):
            if (old['start'],old['end'])!=(new['start'],new['end']):
                changes.append(f"第{i}句现在从第{new['start']:g}秒说到第{new['end']:g}秒。")
    return label+'：'+finding.reason+''.join(changes)+'已保存，重新打开也对上了。'
