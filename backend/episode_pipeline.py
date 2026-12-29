"""Run the two text tasks for each episode as soon as its inputs are ready.

The catalog is shared and frozen. A prompt depends on its own published plan,
never an unrelated episode. The project and the job journal are the checkpoint:
on restart the same selection is reconstructed from live output coverage.
"""
import copy
from collections import Counter,deque

from . import storyboard_expansion as sp, text_completion
from .store import FlowError

PLAN='storyboard'
PROMPTS='video_prompts'
CONTRACT='R52_EPISODE_PIPELINE_V2'


def coverage(engine,project):
    episodes=[ep['id'] for ep in project['episodes']]
    plan=[eid for eid in episodes if text_completion.needs_board(project,eid)]
    missing={eid:list(segments) for _,eid,segments in sp.scheduled_missing_segments(project,engine) if eid not in plan}
    valid=[eid for eid in episodes if eid not in plan]
    counts={eid:len(sp.segment_rows(project['storyboards'][eid])) for eid in valid}
    progress={'episodes':len(episodes),'storyboards':len(valid),'prompt_episodes':len(valid)-len(missing),
              'segments':sum(counts.values()),'prompt_segments':sum(counts.values())-sum(map(len,missing.values()))}
    return plan,missing,progress


def sync(flow,progress):
    flow['episode_pipeline']=CONTRACT
    flow['episode_progress']=progress
    flow['index']=progress['storyboards' if flow['stage']==PLAN else 'prompt_episodes']


def choose(plans,missing,reserved,live,slots):
    """Balance lanes when both have work. A single slot finishes a ready episode."""
    backlog={PLAN:deque(eid for eid in plans if eid not in reserved),
             PROMPTS:deque(eid for eid in missing if eid not in reserved)}
    running=Counter(live)
    while slots>0 and any(backlog.values()):
        kind=PROMPTS if backlog[PROMPTS] and (not backlog[PLAN] or running[PLAN]>=running[PROMPTS]) else PLAN
        eid=backlog[kind].popleft()
        running[kind]+=1
        slots-=1
        yield kind,eid


def advance(auto,flow,project,ids):
    store=auto.store
    engine=auto.engine
    def finish(message=None):
        if message:flow.update(status='PAUSED',error=message)
        store.save()
        return copy.deepcopy(flow)
    fp=engine.storyboard_input_fingerprint(project)
    if flow.get('storyboard_input_sha256') not in (None,fp):
        return finish('制作稿或场次绑定已改变，请核对新输入。已保存的分镜和提示词保留。')
    flow['storyboard_input_sha256']=fp
    plan,missing,progress=coverage(engine,project)
    flow.update(stage=PLAN if plan else PROMPTS,version=project['version'],job_id=None)
    sync(flow,progress)
    active=[];waiting=[];blocked=[]
    for job_id in ids:
        job=store.state['jobs'][job_id]
        if job['status'] in ('QUEUED','RUNNING'):
            active.append(job)
        elif job_id in flow.get('service_retry_deadlines',{}):
            waiting.append(job)
        elif not (job.get('published') and job['status']=='SUCCEEDED') and not auto._episode_job_applied(project,job):
            blocked.append(job)
    flow['job_ids']=[j['id'] for j in active+waiting+blocked]
    if not plan and not missing and not active and not waiting and not blocked:
        from .shot_text_literals import pending_explicit_labels
        labels=list(pending_explicit_labels(project))
        if labels:
            store.checkpoint(project,'text_completion:source_lettering')
            for eid,sid,no,label in labels:
                row=project['storyboards'][eid]['prompt_expansion'][sid]['result']
                row.setdefault('shot_text_directory',{}).setdefault(no,[]).append(label)
            flow['source_labels_restored']=len(labels)
            flow['version']=project['version']
        text_completion.handoff(project,engine,flow)
        return finish()
    # Reserve also any already admitted sibling task from another entry point.
    siblings=[job for jid,job in store.state['jobs'].items() if job['project_id']==project['id']
        and job['kind'] in (PLAN,PROMPTS) and job['status'] in ('QUEUED','RUNNING')
        and jid not in flow['job_ids']]
    reserved={j.get('episode_id') for j in active+waiting+blocked+siblings}
    live=[j['kind'] for j in active+siblings]
    slots=engine.storyboard_parallel_limit()-len(live)
    seen=set(flow.get('video_prompt_seen_episodes',()))
    for kind,eid in choose(plan,missing,reserved,live,slots):
        # The request receipt is stable for the same checkpoint. A committed
        # task changes project.version and removes its input from the next pass.
        body={'kind':kind,'episode_id':eid,'expected_version':project['version'],
              'request_id':f"auto:{flow['id']}:episode:{kind}:{eid}:v{project['version']}"}
        if kind==PROMPTS:body['segment_ids']=missing[eid]
        try:
            result=auto._start_job(project['id'],body)
        except FlowError as exc:
            if exc.code=='JOB_IN_PROGRESS' and (siblings or active or flow['job_ids']):break
            return finish(eid+' '+str(exc))
        if kind==PROMPTS:seen.add(eid)
        flow['job_ids'].append(result['job']['id'])
        flow['version']=result['project']['version']
    flow['video_prompt_seen_episodes']=sorted(seen)
    if blocked and not (siblings or waiting or active) and len(flow['job_ids'])==len(blocked):
        flow['batch_stopped_job_id']=blocked[0]['id']
        return finish('、'.join(j['episode_id'] for j in blocked)+' 尚未通过文本验收。'+
                      (blocked[0].get('error') or '原始回执已保留。'))
    return finish()


def resume_verified(auto,flow,project,live,jid):
    """Resume a stopped episode from a complete receipt, without resending it."""
    from . import text_atomic
    from .maintenance import require_writable
    jobs=auto.store.state['jobs']
    target=jobs.get(jid) or {}
    if target.get('kind')!=PROMPTS or target.get('status')!='FAILED':return False
    if any((jobs.get(other) or {}).get('status') in ('QUEUED','RUNNING') for other in live):return False
    if flow.get('storyboard_input_sha256')!=auto.engine.storyboard_input_fingerprint(project):return False
    require_writable(auto.store.root)
    if not text_atomic.recover_expansion_pair(auto,flow,project,target):return False
    recoveries=flow.setdefault('automatic_recoveries',{})
    recoveries['receipt_replay']=recoveries.get('receipt_replay',0)+1
    flow.pop('batch_stopped_job_id',None)
    flow.update(status='ACTIVE',error=None,job_id=None,job_ids=[k for k in live if k!=jid],version=project['version'])
    sync(flow,coverage(auto.engine,project)[2])
    return True
