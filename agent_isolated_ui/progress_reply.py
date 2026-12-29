"""Publish progress from attributed confirmations, without generating new milestones."""
import hashlib
import json
import re
from contextlib import closing

if __package__:
    from .pipeline import _receipt_current
    from .board_review import on_hold
else:
    from pipeline import _receipt_current
    from board_review import on_hold


STATUS=re.compile(r'进度|完成情况|到哪|做到第几|下一步|接下来|还待|待办|核对完|已(?:经)?完成|做完了吗|做好了吗')
ASK=re.compile(r'[?？]|什么|哪|几|是否|汇报|说说|告诉我|(?:说|报|查|看)一下|查询')
CONFIRM=re.compile(r'确认|约定|必须|改成|改为|改用|定为|已|核对完|做完|完成|下一步|接下来|待办|待核对|计划|尚未|暂停|还没')
STAGES={'analysis':'剧本分析','assets':'资产','relationships':'场次关系','storyboard':'分镜','video_prompts':'视频说明'}
SCENE=r'(?:第(?P<episode>\d+)集\s*)?第(?P<scene>\d+)场'
REVIEWED=re.compile(r'(?:^|[。；\n])\s*'+SCENE+r'\s*已(?:经)?(?:核对|复核)(?:完毕|完成|完)?(?=[。；\n]|$)')
PLAN=re.compile(r'(?:下一步|接下来|待办)[：:是为，、\s]*(.+)')
CHECK_SCENE=re.compile(r'(?:核对|复核)\s*'+SCENE)
GENERAL=re.compile(r'(?:现在|目前|当前)?(?:做到哪(?:儿|里)?了?|进度(?:如何|怎么样)?|完成情况)|(?:汇报|说说|报一下)(?:当前)?进度')


def reviewed_scene(snapshot, receipt, eid):
    """An episode save alone does not certify every scene in the episode."""
    checkpoint=receipt.get('workflow_checkpoint') or {}
    entry=snapshot.get('relationships',{}).get('episodes',{}).get(eid,{})
    if not checkpoint.get('source_hash') or checkpoint.get('remaining_issues') != [] or not entry:
        return None
    review=checkpoint.get('review') or ''
    if not isinstance(review,str):return None
    if on_hold(review):return None
    matches=list(REVIEWED.finditer(review))
    if len(matches)!=1:return None
    match=matches[0]
    episode=int(eid[2:])
    number=int(match['scene'])
    if match['episode'] and int(match['episode'])!=episode:return None
    scene_id=f'{eid}_SC{number:03}'
    if not any(s.get('scene_id')==scene_id and s.get('source_paragraph_ids') for s in entry.get('scenes',[])):
        return None
    # The receipt signs the submitted payload. The writer may have expanded the
    # new scene's paragraph IDs on save. Reconstruct that input for older receipts.
    from backend.native import digest
    for omitted in (set(),{scene_id},{s.get('scene_id') for s in entry['scenes']}):
        scenes=[{k:v for k,v in s.items() if k!='source_paragraph_ids' or s.get('scene_id') not in omitted}
                for s in entry['scenes']]
        if digest(['relationships',eid,{**entry,'scenes':scenes}])==receipt.get('digest'):
            return episode,number
    return None


def scene_progress(scope, users, snapshot):
    episode,number=scope
    status=f'第{episode}集第{number}场已核对'
    for statement in users:
        plan=next((m for s in reversed(statement.split('。')) if (m:=PLAN.search(s))),None)
        if not plan:continue
        task=plan[1].strip()
        target=CHECK_SCENE.fullmatch(task)
        if target and int(target['scene'])==number:
            if target['episode']:
                same=int(target['episode'])==episode
            else:
                same=sum(any(s.get('scene_id')==f'{eid}_SC{number:03}' for s in e.get('scenes',[]))
                         for eid,e in snapshot.get('relationships',{}).get('episodes',{}).items())==1
            if same:return status+'，下一步还没定'
        return status+'。'+plan[0]
    return status+'，下一步还没定'


def is_progress_question(text):
    # Mixed requests that also ask the Agent to do work still use the normal action flow.
    return bool(STATUS.search(text) and ASK.search(text) and not re.search(
        r'(?:然后|再帮我|并且|顺便|之后)[，、\s]*(?:开始|生成|保存|修改|执行|排分镜)',text))


def user_statement(text):
    parts=[]
    for sentence in re.split(r'(?<=[。！？!?；\n])',text):
        s=sentence.strip().rstrip('。；').strip()
        if not s or ASK.search(s) or s.startswith(('如果','假设','假如')) or not CONFIRM.search(s):
            continue
        # Preserve both sides of status clauses, including negation. Only simplify
        # an explicit literal replacement, retaining the new literal and subject.
        s=re.sub(r'从[“「][^”」\n]+[”」]\s*(改成|改为|改用)\s*([“「][^”」\n]+[”」])',r'\1\2',s)
        s=re.sub(r'^(?:更新|修改|调整|改一下)(?:之前|原来)?的?(?:约定|要求|安排)[：:]\s*','',s)
        parts.append(s)
    return '。'.join(parts)


def sources(connect,project,pid,rid,question=None):
    with closing(connect()) as db:
        chat=db.execute('SELECT chat_id FROM runs WHERE project_id=? AND id=?',(pid,rid)).fetchone()[0]
        sql="SELECT content FROM messages WHERE project_id=? AND chat_id=? AND role='user' ORDER BY id DESC"
        users=[]
        for (text,) in db.execute(sql,(pid,chat)):
            if text==question:continue
            statement=user_statement(text)
            if statement and statement not in users:
                users.append(statement)
            if len(users)==12:
                break
    facts={f'U{i}':s for i,s in enumerate(users,1) if len(s)<=2000}
    snapshot=project(pid)
    if snapshot.get('id')!=pid:return facts
    episodes={e['id']:e for e in snapshot.get('episodes',[])}
    receipts=sorted(snapshot.get('agent_stage_receipts',{}).values(),key=lambda r:r.get('version',0),reverse=True)
    count=0
    seen=set()
    for receipt in receipts:
        checkpoint=receipt.get('workflow_checkpoint') or {}
        eid,stage=receipt.get('episode_id'),receipt.get('stage')
        if stage not in STAGES or eid not in episodes:continue
        segment=checkpoint.get('scope_segment_id') or ''
        key=(eid,stage,segment)
        if key in seen or receipt.get('project_id')!=pid:continue
        seen.add(key)
        if checkpoint.get('source_hash') and hashlib.sha256(episodes[eid]['text'].encode()).hexdigest()!=checkpoint['source_hash']:continue
        if not checkpoint.get('source_hash') and stage not in ('storyboard','video_prompts') and receipt.get('version')!=snapshot.get('version'):continue
        if not _receipt_current(snapshot,receipt,eid,stage,segment):continue
        ep=re.fullmatch(r'EP(\d+)',eid)
        seg=re.fullmatch(r'SEG(\d+)',segment)
        scope=(f'第{int(ep[1])}集' if ep else eid)+(f'第{int(seg[1])}段' if seg else segment)
        fact=f'{scope}的{STAGES[stage]}已保存'
        reviewed=reviewed_scene(snapshot,receipt,eid) if stage=='relationships' and ep else None
        if reviewed:
            fact=scene_progress(reviewed,users,snapshot)
            if count==0 and GENERAL.fullmatch((question or '').strip(' 。！？!?')):
                return {'R1':fact}
        if fact in facts.values():continue
        count+=1
        facts[f'R{count}']=fact
        if count==12:break
    return facts


def checked_reply(connect,project,pid,rid,question,model):
    facts=sources(connect,project,pid,rid,question)
    missing='这条聊天里还没有找到能确认这项进度的记录。'
    if not facts:return missing
    guide=('你是进度答复的证据选择器。根据问题只选能直接回答的来源编号。'
           'U 是同一聊天的用户陈述，U1 最新；同一事项只选最后的明确确认。R 是已读回且仍有效的保存回执，'
           '按项目版本从新到旧排列。已核对的场次以有效回执为准，旧待办不能推翻回执。不要推算下一项。'
           '用尽可能少的来源覆盖问题。如果没有证据，返回空数组。仅输出 JSON，如 {"sources":["U1"]}。')
    material=json.dumps({'问题':question,'来源':facts},ensure_ascii=False)
    raw=model.invoke([('system',guide),('user',material)]).text.strip()
    if raw.startswith('```'):raw=raw.partition('\n')[2].removesuffix('```').strip()
    try:
        ids=json.loads(raw)['sources']
        if not isinstance(ids,list) or not all(isinstance(k,str) and k in facts for k in ids):
            return missing
    except (TypeError,ValueError,KeyError):return missing
    # Only source text can reach the chat. A model cannot swap the status labels or invent a next scene.
    return '\n'.join(facts[k]+'。' for k in dict.fromkeys(ids)) or missing
