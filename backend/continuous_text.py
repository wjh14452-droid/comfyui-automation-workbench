"""Automatic draft runs. The worker persists each attempt and dispatches only live gaps."""
import copy
import time

from . import text_atomic as atomic, text_delivery_pages as pages
from .response_repair import provider_blocked
from .transient_retry import copy_request_job, temporary_service_error

POLICY = 'continuous_text_v1'
EPISODE_KINDS = ('storyboard','video_prompts')
# Count consecutive failures across both categories. Transport backoff alone
# counts connection errors so that a model correction cannot lengthen the delay.
SWITCH_AFTER = 3
ATTEMPT_LIMIT = 2 * SWITCH_AFTER


def enabled(flow):
    return flow.get('run_policy') == POLICY


def compile_delivery(kind,request):
    if kind=='storyboard':
        from .timed_script import attach
        return 'timed_script' if attach(request) else None
    if kind=='video_prompts':
        from .keyed_prompts import attach
        return 'keyed_prompts' if attach(request) else None
    return None


def _category(source):
    diag = (source.get('artifacts') or {}).get('diagnostic') or {}
    if (source.get('status') not in ('FAILED','UNKNOWN') or provider_blocked(source)
            or source.get('published') or source.get('response_repair_blocked') or diag.get('refusal')):
        return None
    if source.get('status') == 'FAILED' and source.get('stage') == 'response_format':
        return 'correction'
    if (temporary_service_error(diag) or diag.get('http_status') in (408,429,500)
            or diag.get('category') in ('connection_error','timeout','incomplete_stream','catalog_repetition','output_truncated')
            or source.get('stage')=='worker_interrupted'):
        return 'transport'
    return None


def _current(auto, p, src):
    if src.get('project_id') != p['id'] or src.get('batch_retry_id'):
        return False
    provider = auto.engine.provider
    identity = src.get('provider_identity') or {}
    profile = provider.profile()
    if not identity or (any(profile.get(k)!=v for k,v in identity.items())
            and not getattr(provider,'matches_frozen_identity',lambda *_:False)(identity,profile)):
        return False
    if src['kind'] in ('storyboard','restricted_rewrite'):
        return auto.engine._storyboard_publishable(p,src)
    if src['kind'] == 'video_prompts':
        from .storyboard_expansion import inputs_current
        return inputs_current(p,src)
    return p['version'] == src.get('base_version')


def _record_switch(flow,src,method):
    flow.setdefault('strategy_switches',[]).append({
        'source_job_id':src['id'],'stage':src['kind'],'episode_id':src.get('episode_id'),
        'after':sum((src.get('run_attempts') or {}).values())+1,'strategy':method})


def _split(flow,src,project=None):
    """Discard no accepted work. Split only uncommitted first-pass episode batches."""
    from .production_localization import is_job as production_translation
    if project and production_translation(src):
        count=len(src['request']['unit_hashes'])
        if count<2:return False
        project['draft_staging']['translation']['batch_limit']=max(1,count//2)
        flow.update(job_id=None,error=None,retry_count=flow.get('retry_count',0)+1)
        return True
    if src.get('kind')=='asset_prompts' and len(src.get('asset_ids') or ())>=2:
        flow.update(asset_batch_limit=max(1,len(src['asset_ids'])//2),
                    job_id=None,error=None,retry_count=flow.get('retry_count',0)+1)
        return True
    ids = src.get('batch_episode_ids') or []
    req = src.get('request') or {}
    if (len(ids)<2 or src.get('id')!=flow.get('job_id') or flow.get('stage')!='plan'
            or src.get('catalog_reconcile') or src.get('relationship_recheck')
            or req.get('catalog_wardrobe_finalize') or req.get('catalog_prop_review')
            or req.get('relationship_scene_patch') or req.get('payload',{}).get('gap_targets')
            or flow.get('catalog_reconcile_active')):
        return False
    field = {'plan_catalog':'catalog_batch_size','plan_rel_batch':'relationship_batch_size'}.get(src['kind'])
    if not field:
        return False
    size = max(1,len(ids)//2)
    flow[field] = size
    flow['plan_phase']='catalog' if field=='catalog_batch_size' else 'relationships'
    flow.setdefault('automatic_batch_reductions',[]).append({
        'source_job_id':src['id'],'episode_ids':list(ids),'new_batch_size':size,'reason':'repeat_validation'})
    flow.update(job_id=None,error=None,retry_count=flow.get('retry_count',0)+1)
    return True


def _storyboard_patch(src):
    from .storyboard_retry import scoped_retry
    req=src['request']
    if req.get('patch_contract'):
        from .storyboard_repair import retained_candidate
        original,raw=retained_candidate(src)
        src={**src,'request':original,'raw':raw}
    return scoped_retry(src)


def _request(auto,p,src,retry,number):
    """Use a scoped response if it can be rebuilt. Never nest a patch inside a patch."""
    from . import receipt_delta, scheduled_shots, keyed_prompts
    from . import gap_choices
    if gap_choices.KEY in retry['request']:
        issues=(src.get('catalog_validation') or {}).get('issues') or []
        retry['request'][gap_choices.KEY]['feedback']=list(dict.fromkeys(
            str(i.get('code','')) for i in issues if isinstance(i,dict)))[:8]
        return 'scene_choices'
    if (src.get('artifacts') or {}).get('provider')=='local_verified_looks':
        return 'review_scene'
    if (src['kind']=='storyboard' and (src.get('provider_identity') or {}).get('mode')=='real'
            and not retry['request'].get('timed_script_contract') and not retry['request'].get(scheduled_shots.KEY)
            and not retry['request'].get('patch_contract') and compile_delivery('storyboard',retry['request'])):
        return 'timed_script'
    if (number==SWITCH_AFTER and src['kind']=='storyboard' and not retry['request'].get('timed_script_contract')
            and scheduled_shots.attach(retry)):
        return 'scheduled_shots'
    if number>=SWITCH_AFTER and src['kind'] not in EPISODE_KINDS and receipt_delta.attach(src,retry):
        return 'field_patch'
    retry['request'].pop(receipt_delta.KEY,None)
    if number and src['kind']=='plan_catalog':
        from . import catalog_sparse
        retry['request'].pop(catalog_sparse.KEY,None)
    if src['kind']=='storyboard':
        try:
            patch=_storyboard_patch(src)
        except (ValueError,KeyError,TypeError,IndexError,AttributeError,RecursionError,OverflowError):
            patch=None
        if patch:
            for k in ('_provider_identity','_transport_options'):
                if k in src['request']:patch[k]=src['request'][k]
            retry.update(request=patch,auto_repair_of_job_id=src['id'],require_bounded_storyboard_repair=True)
            return 'shot_patch'
        if src['request'].get('patch_contract'):
            retry['request']=copy.deepcopy(src['request']['original_request'])
            retry.pop('auto_repair_of_job_id',None)
    elif src['kind']=='video_prompts':
        narrowed=atomic.narrow_prompt_retry(p,keyed_prompts.retry_source(src),retry)
        if narrowed:
            if src['request'].get(keyed_prompts.KEY):keyed_prompts.attach(retry['request'])
            return 'prompt_patch'
        if number>=SWITCH_AFTER and keyed_prompts.attach(retry['request']):
            return 'keyed_prompts'
    # A new attempt must not accumulate a long stack of obsolete instructions.
    req=retry['request']
    if 'continuous_base_system' in src:
        req['system']=src['continuous_base_system']
    retry['continuous_base_system']=req.get('system','')
    if not atomic._apply_feedback(auto,src,req):
        return None
    if req.get('timed_script_contract'):
        req['schedule_feedback']=(src.get('error') or '')[:900]
    return 'correct'


def _enqueue(auto,flow,p,source,category,counters):
    store=auto.store
    parent=source['id']
    rid='auto:'+flow['id']+':recover:'+parent
    key=p['id']+':'+rid
    if key in store.state['requests']:
        return False
    retry=copy_request_job(source,rid)
    for k in ('continuous_base_system','require_bounded_storyboard_repair','expansion_repair_source_id'):
        if k in source:retry[k]=source[k]
    number=sum(counters.values())
    request=retry['request']
    in_page=pages.KEY in request
    if category=='page':
        request[pages.KEY]=copy.deepcopy(source['next_delivery_page'])
        method='continue_segments'
    elif in_page and not source.get('delivery_assembled'):
        method='retry_segments'
        if category=='correction':
            request['schedule_feedback']=(source.get('error') or '')[:900]
        if number==SWITCH_AFTER:
            page=request[pages.KEY]
            if len(page['keys'])>1:
                page.update(width=1,keys=page['keys'][:1])
                method='single_segment'
            else:
                pages.focus(retry)
                method='unit_ledger'
        if source.get('status')=='UNKNOWN':retry['accepted_duplicate_charge']=True
    elif category=='transport':
        method='reconnect'
        if source['kind']=='video_prompts' and source.get('raw'):
            from . import keyed_prompts
            candidate=keyed_prompts.retry_source(source)
            if candidate is not source and atomic.narrow_prompt_retry(p,candidate,retry):
                keyed_prompts.attach(retry['request'])
                method='prompt_patch'
        request=retry['request']
        if (retry.get('provider_identity',{}).get('mode')=='real' and source['kind']=='storyboard'
                and not request.get('timed_script_contract') and not request.get('patch_contract')
                and not request.get('_scheduled_shots_v1')):
            compile_delivery('storyboard',request)
        if number==SWITCH_AFTER:
            from . import scheduled_shots, keyed_prompts
            if (source['kind']=='storyboard' and not request.get('timed_script_contract')
                    and scheduled_shots.attach(retry)):
                method='scheduled_shots'
            elif (source['kind']=='video_prompts' and not retry['request'].get(keyed_prompts.KEY)
                  and keyed_prompts.attach(retry['request'])):
                method='keyed_prompts'
            elif request.get(scheduled_shots.KEY) or request.get(keyed_prompts.KEY):
                method='retry_segments'
            else:
                options=retry['request'].setdefault('_transport_options',{})
                options['stream']=not options.get('stream',True)
                method='stream' if options['stream'] else 'single_response'
        if source.get('status')=='UNKNOWN':
            retry['accepted_duplicate_charge']=True
    else:
        if in_page:
            request.pop(pages.KEY,None)
        method=_request(auto,p,source,retry,number)
        if not method:return False
    if number==SWITCH_AFTER:
        # Change the work being assigned. An already compiled schedule or
        # indexed delivery is not a new strategy just because attach returned True.
        if (not in_page and (source['request'].get('_scheduled_shots_v1')
                or source['request'].get('_prompts_by_id_v1')) and pages.attach(retry['request'])):
            method='segment_pages'
        strategy=method
        if method in ('stream','single_response','correct','prompt_patch','shot_patch','retry_segments'):
            pages.focus(retry)
            strategy='unit_ledger'
        _record_switch(flow,source,strategy)
    retry.update(batch_retry_of=parent,batch_policy=atomic.POLICY,run_policy=POLICY,
                 run_attempts=counters,recovery_method=method,
                 run_root_id=source.get('run_root_id',parent))
    jid=retry['id']
    source['batch_retry_id']=jid
    store.state['jobs'][jid]=retry
    store.state['requests'][key]=jid
    if flow.get('job_id')==parent:flow['job_id']=jid
    if parent in flow.get('job_ids',()):
        flow['job_ids']=[jid if v==parent else v for v in flow['job_ids']]
    flow.setdefault('whole_batch_retries',{})[parent]=jid
    counts=flow.setdefault('automatic_recoveries',{})
    counts[method]=counts.get(method,0)+1
    flow['error']=None
    return True


def _gap_counters(flow,src):
    if not src.get('catalog_reconcile'):return {}
    from .gap_continuity import anchor,progress_for
    from .catalog_gap_closure import BATCH_POLICY
    targets=src['request'].get('payload',{}).get('gap_targets') or ()
    if not targets:return {}
    progress=progress_for(flow,targets)
    rows={}
    # An interrupted older worker can have a durable failed receipt but no
    # progress row. One original request plus its recorded retries is known.
    attempts=sum((src.get('run_attempts') or {}).values())
    for t in targets:
        key=anchor(t)
        if key in rows:continue
        if key not in progress:
            progress[key]={**{k:t[k] for k in ('episode_id','scene_id','kind')},
                           'count':1,'attempts':1+attempts}
        elif not src.get('gap_attempt_counted'):
            progress[key]['attempts']+=attempts
        rows[key]=progress[key]
    flow.update(catalog_gap_progress=progress,catalog_gap_batch_policy=BATCH_POLICY)
    src['gap_attempt_counted']=True
    return rows


def _reschedule_gaps(auto,flow,p,src):
    from .store import FlowError
    from .gap_choices import KEY
    try:
        auto._submit_catalog_reconcile(flow,p,auto._unresolved_reference_batches(p))
    except FlowError as exc:
        flow.update(status='PAUSED',version=p['version'],batch_stopped_job_id=src['id'],error=str(exc))
        return
    jid=flow['job_id']
    src['batch_retry_id']=jid
    flow.setdefault('whole_batch_retries',{})[src['id']]=jid
    counts=flow.setdefault('automatic_recoveries',{})
    method='scene_choices' if KEY in (auto.store.state['jobs'].get(jid) or {}).get('request',{}) else 'next_scene'
    counts[method]=counts.get(method,0)+1

def advance(auto,flow,p,ids):
    from .maintenance import require_writable
    changed=False
    waiting=False
    exhausted=[]
    deadlines=flow.setdefault('service_retry_deadlines',{})
    now=time.time()
    for old in set(deadlines)-set(ids):
        deadlines.pop(old)
        changed=True
    for jid in ids:
        src=auto.store.state['jobs'].get(jid)
        if not src or src.get('project_id')!=p['id']:
            flow.update(status='PAUSED',error='未找到当前项目的文本任务。')
            return True
        if src.get('stage')==pages.STAGED and src.get('next_delivery_page'):
            require_writable(auto.store.root)
            if _current(auto,p,src) and _enqueue(auto,flow,p,src,'page',{}):
                changed=True
            else:
                exhausted.append(src)
            continue
        if src.get('status') in ('QUEUED','RUNNING') or (src.get('status')=='SUCCEEDED' and src.get('published')):
            continue
        if jid in deadlines and deadlines[jid]>now:
            waiting=True
            continue
        if deadlines.pop(jid,None) is not None:changed=True
        if src['kind'] in EPISODE_KINDS and auto._episode_job_applied(p,src):
            continue
        from .restricted_rewrite import episode_refusal, adapt_output
        if episode_refusal(flow,src):
            if _current(auto,p,src) and adapt_output(auto,flow,p,src):
                changed=True
            # Reserve this episode only. A refused action revision never
            # authorizes resubmitting either refused request.
            continue
        category=_category(src)
        if not category or not _current(auto,p,src):
            exhausted.append(src)
            continue
        require_writable(auto.store.root)
        counters=dict(src.get('run_attempts') or {})
        count=counters[category]=counters.get(category,0)+1
        number=sum(counters.values())
        gaps=_gap_counters(flow,src)
        if number>=ATTEMPT_LIMIT and not gaps:
            exhausted.append(src)
            continue
        if number==SWITCH_AFTER and _split(flow,src,p):
            _record_switch(flow,src,'split_batch')
            return True
        if category=='correction' and (pages.KEY not in src['request'] or src.get('delivery_assembled')):
            # Re-read complete failed director receipts through the same
            # independent publication checks before paying for any rewrite.
            if (src['kind']=='storyboard' and src.get('raw') and not src['request'].get('patch_contract')
                    and auto._recover_storyboard_chain(p,flow,src,reconcile_cast=True)):
                counts=flow.setdefault('automatic_recoveries',{})
                counts['receipt_replay']=counts.get('receipt_replay',0)+1
                changed=True
                continue
            if src['kind']=='video_prompts' and atomic.recover_expansion_pair(auto,flow,p,src):
                recoveries=flow.setdefault('automatic_recoveries',{})
                recoveries['receipt_replay']=recoveries.get('receipt_replay',0)+1
                changed=True
                continue
        elif category=='transport':
            delay=(5,15,35,70,120)[count-1]
            diag=(src.get('artifacts') or {}).get('diagnostic') or {}
            if diag.get('http_status')==429:delay=max(30,delay)
            due=(src.get('finished_at') or now)+delay
            if due>now:
                deadlines[jid]=due
                changed=waiting=True
                continue
        if gaps:
            attempts=max(r['attempts'] for r in gaps.values())
            from .gap_choices import KEY as choices_key
            if attempts>=ATTEMPT_LIMIT or (attempts>=SWITCH_AFTER and not src['request'].get(choices_key)):
                # The scheduler first sets aside exhausted scenes, then issues
                # the next eligible atomic scene. Only stop at an actual block.
                _reschedule_gaps(auto,flow,p,src)
                return True
        if not _enqueue(auto,flow,p,src,category,counters):
            exhausted.append(src)
            continue
        if gaps:
            for row in gaps.values():row['attempts']+=1
            auto.store.state['jobs'][src['batch_retry_id']]['gap_attempt_counted']=True
        changed=True
    if exhausted:
        src=exhausted[0]
        if not all((s['kind']=='restricted_rewrite' and s.get('restriction_source_job_id')) or
                   s['kind'] in EPISODE_KINDS and
                   (atomic.independent_stop({**flow,'stage':s['kind']},s)
                    or (_category(s)=='correction' and _current(auto,p,s))) for s in exhausted):
            flow.update(status='PAUSED',version=p['version'],batch_stopped_job_id=src['id'],
                        error=' '.join(x for x in [src.get('episode_id'),src.get('error') or '当前输入与原任务不一致。'] if x))
            return True
    if changed:
        # A retry can consume the slot freed by a different, successful episode.
        # Count already committed work before returning to the worker; the
        # coordinator version remains the input-conflict checkpoint.
        if flow.get('version')!=p.get('version') and flow.get('stage') in EPISODE_KINDS:
            refresh_count(auto,flow,p)
        return True
    if waiting and flow['stage'] not in EPISODE_KINDS:return atomic.RETRY_PENDING
    return False


def refresh_count(auto,flow,project):
    if flow.get('episode_pipeline'):
        from .episode_pipeline import coverage,sync
        sync(flow,coverage(auto.engine,project)[2])
        return
    episodes=project.get('episodes',())
    if flow['stage']=='storyboard':
        from .text_completion import needs_board
        flow['index']=sum(not needs_board(project,ep['id']) for ep in episodes)
    elif flow['stage']=='video_prompts':
        from .storyboard_expansion import scheduled_missing_segments
        flow['index']=len(episodes)-len(scheduled_missing_segments(project,auto.engine))
