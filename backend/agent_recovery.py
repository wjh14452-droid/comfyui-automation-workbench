"""Recover an existing workbench fault with its retained, scoped result."""
import json
import re
import time

from .auto_workflow import AutoWorkflow, local_preparation_block
from .maintenance import require_writable
from .native import digest
from .prompt_graph_resume import blocked_job_id, pause_message, progress
from .receipt_coverage import remaining
from .store import FlowError
from .text_tasks import TASKS, TEXT_STAGES, STAGE_TASKS, TEXT_TASKS, recoverable_receipt

FAILURES = {'FAILED', 'UNKNOWN', 'NEEDS_USER_ACTION'}
AUTOMATIC_SINCE = 'workbench_agent_automatic_repair_since'


def flow_jobs(flow):
    graph_jobs = [blocked_job_id(row) for row in (flow.get('langgraph_episodes') or {}).values()
                  if row.get('status') == 'blocked'] if AutoWorkflow._graph_prompt_stage(flow) else []
    return tuple(dict.fromkeys(filter(None, [flow.get('job_id'), *flow.get('job_ids', []), *graph_jobs])))


def create_journal(db):
    db.execute('''CREATE TABLE IF NOT EXISTS workbench_agent_repairs(
        project_id TEXT NOT NULL, request_id TEXT NOT NULL, signature TEXT NOT NULL,
        source_job_id TEXT, result TEXT NOT NULL, PRIMARY KEY(project_id,request_id))''')


def enable_automatic(db):
    create_journal(db)
    db.execute('INSERT OR IGNORE INTO meta(key,value) VALUES(?,?)',(AUTOMATIC_SINCE,json.dumps(time.time())))


def automatic_since(db):
    row=db.execute('SELECT value FROM meta WHERE key=?',(AUTOMATIC_SINCE,)).fetchone()
    return json.loads(row[0]) if row else None


def paused_fault(flow, since):
    return bool(since is not None and flow and not flow.get('batch_policy') and flow.get('status') == 'PAUSED'
                and flow.get('stage') in STAGE_TASKS and flow.get('error'))


def coordinator_fault(flow, since):
    diagnostic=flow.get('last_coordinator_error') or {}
    fault_id=diagnostic.get('id')
    if (fault_id and diagnostic.get('at',0)>=since and diagnostic.get('stage')==flow['stage']
            and diagnostic.get('flow_id')==flow['id'] and fault_id in (flow.get('error') or '')):
        return fault_id


def transitioned_fault(flow, job, since):
    return (job.get('kind') in STAGE_TASKS.get(flow['stage'],())
            and job.get('status') in FAILURES and (job.get('finished_at') or 0)>=since)


def busy_text_projects(flows):
    return {flow['project_id'] for flow in flows
            if flow.get('status') in ('ACTIVE','PAUSED','REVIEW') and flow.get('stage') in STAGE_TASKS}


def standalone_fault(job, since):
    return (since is not None and job and job['kind'] in TEXT_TASKS and job['status'] in FAILURES
            and (job.get('finished_at') or 0)>=since
            and not str(job.get('request_id') or '').startswith(('auto:', 'langgraph:auto-flow:')))


def automatic_request_id(pid,flow_id,job_id,diagnostic_id):
    return digest(['automatic_workbench_repair',pid,flow_id,job_id,diagnostic_id])[:32]


def find_target(auto, pid, flow_id, job_id):
    flows = [f for f in auto._flows().values() if f['project_id'] == pid]
    if flow_id:
        flow = next((f for f in flows if f['id'] == flow_id), None)
        if not flow or (job_id and job_id not in flow_jobs(flow)):
            raise FlowError('REPAIR_TARGET_CHANGED', '工作台当前故障已变化，请刷新后再试。', 409)
    elif job_id:
        flow = next((f for f in flows if f.get('status') in ('ACTIVE', 'PAUSED') and job_id in flow_jobs(f)), None)
    else:
        flow = max((f for f in flows if f.get('status') in ('ACTIVE', 'PAUSED', 'REVIEW')),
                   key=lambda f: (f.get('created_at', 0), f['id']), default=None)
    ids = flow_jobs(flow) if flow else ((job_id,) if job_id else ())
    if ids:
        auto.store.load_scoped_jobs(project_id=pid, ids=ids)
    jobs = auto.store.state['jobs']
    if job_id and (job_id not in jobs or jobs[job_id]['project_id'] != pid):
        raise FlowError('NOT_FOUND', '这个任务不属于当前项目。', 404)
    if job_id:
        return flow, jobs[job_id]
    candidates = [jobs[jid] for jid in ids if jid in jobs]
    waiting = next((j for j in candidates if j.get('status') in ('UNKNOWN', 'NEEDS_USER_ACTION')), None)
    return flow, waiting or next((j for j in candidates if j.get('status') == 'FAILED'), None)


def label(job):
    kind = job.get('kind')
    names = {'media_video':'视频生成', 'media_image':'图片生成'}
    name = TASKS[kind].label if kind in TASKS else names.get(kind, '当前任务')
    episode = re.fullmatch(r'EP(\d+)', str(job.get('episode_id', '')))
    return (f'第{int(episode[1])}集' if episode else '') + name


def explain(job):
    name = label(job)
    diagnostic = (job.get('artifacts') or {}).get('diagnostic') or {}
    if job.get('status') == 'UNKNOWN' or (diagnostic.get('request_sent') is None and diagnostic.get('category') == 'incomplete_stream'):
        return f'{name}的原请求结果还待确认。先在任务后台核对服务商回执。'
    status = diagnostic.get('http_status')
    if status in (401, 403) or diagnostic.get('category')=='authentication_or_permission':
        return f'{name}停在接口权限检查。请核对工作台当前的接口密钥和模型权限。'
    if status in (402, 429) or diagnostic.get('category')=='quota_exhausted':
        return f'{name}停在接口额度或限流。请核对工作台接口的余额和调用限制。'
    if diagnostic.get('category')=='upstream_unavailable':
        return f'{name}的上游服务暂不可用，原回执没有可发布的正文。'
    if local_preparation_block(job):
        return f'{name}在本地组装请求时失败，请求尚未发送。需要先修好这一步的输入或组装问题。'
    if job.get('status') == 'NEEDS_USER_ACTION':
        return f'{name}在等待确认。请查看任务后台的待处理事项。'
    return f'{name}的回执无法在本地恢复。原任务留在任务后台，供继续核对。'


def saved_content(project, source, receipt):
    kind=source['kind']
    if kind=='storyboard':
        return project.get('storyboards',{}).get(source['episode_id'])
    if kind=='asset_prompts':
        rows=project.get('asset_prompts',{})
        return {asset:rows.get(asset) for asset in receipt.get('asset_ids') or ()}
    return {key:project.get(key) for key in TASKS[kind].outputs}


def saved_inputs(project):
    return digest({key:project.get(key) for key in
                   ('source','draft','assets','relationships','relationship_binding','visual_style','visual_style_revision')})


def prompt_content(project, episode, ids):
    rows=project.get('storyboards',{}).get(episode,{}).get('prompt_expansion') or {}
    return {sid:rows.get(sid) for sid in ids}


def recover_prompt(auto, project, flow, job):
    from .storyboard_expansion import missing_segments, plan_current
    eid=job.get('episode_id')
    targets=job.get('segment_ids') or []
    if not targets or not plan_current(project,eid):
        return {'status':'blocked','message':f'{label(job)}的原分镜已变化或不存在，原回执已保留。'}
    missing=set(missing_segments(project,eid))
    requested=[sid for sid in targets if sid in missing]
    pending=auto._reuse_expansion_receipts({},project,eid,requested,only_job=job['id'])
    if pending:
        # A later quota or transport error can mask usable rows from an earlier
        # request. The normal replay path checks the current scope and inputs.
        pending=auto._reuse_expansion_receipts({},project,eid,pending)
    recovered=[sid for sid in requested if sid not in pending]
    if not recovered and (pending or not flow):
        return {'status':'blocked' if pending else 'checked',
                'message':explain(job) if pending else f'{label(job)}已有读得回的成果。',
                'missing_segment_ids':pending}
    # The journal records the exact accepted rows; the original request, billing status
    # and wire stay unchanged. Include current rows only to verify an already-covered scope.
    covered=[sid for sid in targets if sid not in pending]
    return {'status':'saved_for_readback','recovered_segment_ids':recovered,'missing_segment_ids':pending,
            '_proof':{'mode':'prompt_segments','content':digest(prompt_content(project,eid,covered)),
                      'raw':digest(job.get('raw') or ''),'segments':covered,
                      'stage':flow.get('stage') if flow else None,'phase':flow.get('plan_phase') if flow else None}}


def resume_prompt_graph(auto, project, flow, source, *, release):
    from .storyboard_expansion import missing_segments, plan_current, segment_rows
    eid=source['episode_id']
    row=(flow.get('langgraph_episodes') or {}).get(eid,{})
    if row.get('status')!='blocked' or blocked_job_id(row)!=source['id']:
        return False
    if not plan_current(project,eid) or missing_segments(project,eid):
        return False
    flow['langgraph_episodes'][eid]={'status':'done','job_id':source['id'],
            'segments':len(segment_rows(project['storyboards'][eid]))}
    summary,_,counts=progress(auto.store.connection,flow,len(project['episodes']))
    flow.update(version=project['version'],index=summary['completed'])
    if summary['blocked']:
        flow['error']=pause_message(counts)
        return False
    if not release:
        return False
    # Keep completed episode entries and retry authorizations untouched. The
    # normal graph scheduler may now advance to episodes not yet attempted.
    flow.update(status='ACTIVE',error=None)
    return True


def attempt(engine, auto, p, flow, job, *, automatic=False):
    if (flow or {}).get('batch_policy') or (job or {}).get('batch_policy'):
        return {'status':'blocked','message':'整批验收已由工作台接管。保留诊断，不拆分或复用未通过批次。'}
    if not job:
        if flow and flow['status'] == 'PAUSED' and flow.get('error') and flow.get('stage') in TEXT_STAGES:
            return {'status': 'blocked', 'message': f"工作台停在文本流程。{flow['error'][:400]}"}
        return {'status': 'checked', 'message': '当前项目没有待修复的自动流程报错。'}
    if job['status'] not in FAILURES:
        return {'status': 'checked', 'message': f'{label(job)}的当前状态已变化，可以在任务后台查看最新结果。'}
    if flow and flow.get('status') != 'PAUSED':
        return {'status':'blocked','message':explain(job)}
    if job['kind']=='video_prompts' and job['status'] in ('FAILED','UNKNOWN'):
        return recover_prompt(auto,p,flow,job)
    # A locally validated result may be adopted; an unresolved request itself
    # never grants permission to resend.
    if job['status'] not in ('FAILED','UNKNOWN') or (job['status']=='UNKNOWN' and not job.get('raw')):
        return {'status': 'blocked', 'message': explain(job)}
    if job['kind']=='storyboard' and job.get('episode_id'):
        current=p.get('storyboards',{}).get(job['episode_id'])
        if auto._episode_job_applied(p,job):
            return {'status':'checked','message':f'{label(job)}已有读得回的成果。'}
        if automatic and current and not engine._storyboard_publishable(p,job):
            return {'status':'blocked','message':f'{label(job)}已有更新的分镜，旧回执保留供核对。'}
    if automatic and job['kind']=='asset_prompts':
        from .assets import unchanged_prompt_targets
        if not unchanged_prompt_targets(p,job):
            return {'status':'blocked','message':'本批没有仍可应用的提示词目标，原回执保留供核对。'}
    before = p['version']
    changes = auto.store.connection.total_changes
    receipt = None
    try:
        if job.get('raw') and recoverable_receipt(job):
            result = engine.reassemble_plan(p['id'], {'expected_version': before, 'source_job_id': job['id'], '_compact_result': True})
            receipt = result.get('job')
        elif job['kind'] == 'storyboard' and job.get('episode_id'):
            receipt=auto._recover_storyboard_chain(p,{'id':'agent-local-repair:'+job['id']},job,
                                                   reconcile_cast=not automatic,return_receipt=True)
    except FlowError as exc:
        if p['version'] != before or auto.store.connection.total_changes != changes:
            raise
        if exc.code == 'JOB_IN_PROGRESS' and automatic:
            raise
        if exc.code == 'JOB_IN_PROGRESS':
            return {'status': 'blocked', 'message': '这项内容还有任务在处理。等当前任务停稳后，可以重新核对。'}
        return {'status': 'blocked', 'message': f'{label(job)}的回执未通过本地核验。{exc.message[:300]}'}
    if not receipt:
        return {'status': 'blocked', 'message': explain(job)}
    stored = auto.store.state['jobs'].get(receipt['id'])
    if (not stored or stored.get('status')!='SUCCEEDED' or not stored.get('published')
            or (job['kind']!='storyboard' and stored.get('source_job_id')!=job['id'])
            or p['version']<=before):
        raise FlowError('REPAIR_READBACK_FAILED', '修复回执与当前项目对不上，本次未保存。', 409)
    return {'status':'saved_for_readback','receipt_job_id':stored['id'],
            '_proof':{'technical':digest(stored['technical']),'content':digest(saved_content(p,job,stored)),
                      'remaining':digest(remaining(stored)),
                      'actual_source_job_id':stored['source_job_id'],
                      'inputs':saved_inputs(p),
                      'stage':flow.get('stage') if flow else None,'phase':flow.get('plan_phase') if flow else None}}


def finish_readback(engine, pid, request_id):
    """Reload the committed result and only then release its original workflow."""
    store=engine.store
    auto=AutoWorkflow(engine)
    with store.project_write(pid):
        p=store.project(pid)
        db=store.connection
        row=db.execute('SELECT result FROM workbench_agent_repairs WHERE project_id=? AND request_id=?',
                       (pid,request_id)).fetchone()
        result=json.loads(row[0])
        if result['status']!='saved_for_readback':
            return result
        require_writable(store.root)
        proof=result.pop('_proof')
        flow=auto._flows().get(result['flow_id'])
        if flow and flow.get('project_id')!=pid:
            flow=None
        ids=[result['source_job_id'],result.get('receipt_job_id')]
        store.load_scoped_jobs(project_id=pid,ids=list(filter(None,ids))+list(flow_jobs(flow) if flow else ()))
        jobs=store.state['jobs']
        source,receipt=(jobs.get(jid) for jid in ids)
        prompt=proof.get('mode')=='prompt_segments'
        missing={}
        if prompt:
            from .storyboard_expansion import expansion_matches, plan_current
            eid=source.get('episode_id') if source else None
            verified=bool(source and source['kind']=='video_prompts'
                          and digest(source.get('raw') or '')==proof['raw']
                          and plan_current(p,eid) and p['version']>=result['project_version']
                          and set(proof['segments'])<=set(source['segment_ids'])
                          and digest(prompt_content(p,eid,proof['segments']))==proof['content'])
            if verified:
                from .storyboard_expansion import validation_payload
                payload=validation_payload(p,eid)
                verified=all(expansion_matches(p,eid,sid,payload) for sid in proof['segments'])
            if result['missing_segment_ids']:
                missing['missing_segment_ids']=result['missing_segment_ids']
        else:
            missing=remaining(receipt) if receipt else {}
            verified=bool(source and receipt and receipt.get('status')=='SUCCEEDED' and receipt.get('published')
                          and receipt.get('source_job_id')==proof.get('actual_source_job_id',source['id'])
                          and digest(receipt.get('technical'))==proof['technical']
                          and ('remaining' not in proof or digest(missing)==proof['remaining'])
                          and digest(saved_content(p,source,receipt))==proof['content']
                          and saved_inputs(p)==proof['inputs'] and p['version']>=result['project_version'])
        resumed=False
        graph_progress=False
        if verified and flow and flow.get('status')=='PAUSED' and flow.get('stage')==proof['stage'] and flow.get('plan_phase')==proof['phase']:
            def applied(job):
                if not job:
                    return False
                if job.get('kind') in ('storyboard','video_prompts'):
                    return auto._episode_job_applied(p,job)
                return job['status']=='SUCCEEDED' and job.get('published')

            members=flow_jobs(flow)
            owns_result=(receipt and receipt['id'] in members) or (source['id'] in members and applied(source))
            siblings=(jobs.get(jid) for jid in members if jid not in ids)
            held=(store.state['workbench'].get('worker_runtime') or {}).get('held_projects',{})
            outstanding=db.execute("""SELECT 1 FROM workbench_agent_repairs WHERE project_id=? AND request_id<>?
                AND json_extract(result,'$.flow_id')=? AND json_extract(result,'$.status')='saved_for_readback' LIMIT 1""",
                (pid,request_id,flow['id'])).fetchone()
            if not engine.queue_state(pid).get('paused') and pid not in held and not flow.get('storyboard_interface_block'):
                if prompt and auto._graph_prompt_stage(flow):
                    resume_index=flow.get('index')
                    resumed=resume_prompt_graph(auto,p,flow,source,release=not outstanding)
                    graph_progress=flow.get('index')!=resume_index
                elif not outstanding and owns_result and all(map(applied,siblings)):
                    flow.update(status='ACTIVE',version=p['version'],error=None)
                    resumed=True
        if verified:
            step=label(source)
            suffix='已交回工作台接着跑。' if resumed else '工作台仍停在原处。' if flow and flow.get('status')=='PAUSED' else ''
            if prompt:
                count=len(result['recovered_segment_ids'])
                missing_count=len(result['missing_segment_ids'])
                message=(f'{step}已恢复 {count} 段并读回核验。' if count else f'{step}已有读得回的成果。')
                if missing_count:message+=f'仍缺 {missing_count} 段，已保留原回执。'
                message+=suffix
            elif missing:
                units=(', '.join(ids) for key,ids in missing.items()
                       if key in ('missing_asset_ids','missing_episode_ids'))
                details='、'.join(units)
                message=f'{step}已保存部分结果并读回核验。'
                if details:message+=f'本次仍缺 {details}。'
                if missing.get('preserved_asset_ids'):
                    preserved='、'.join(missing['preserved_asset_ids'])
                    message+=f'已保留 {preserved} 的当前提示词状态。'
                if missing.get('pending_catalog_count'):
                    message+=f"目录仍有 {missing['pending_catalog_count']} 项待补。"
                if missing.get('draft_incomplete'):message+='制作稿仍待完成。'
                if missing.get('planning_validation_incomplete'):message+='规划仍有待处理的校验项。'
                message+=suffix
            else:
                message=f'{step}已修好并保存，读回确认正确。{suffix}'
        else:
            message='保存后的结果与修正回执对不上，请核对后继续。'
        status=('partial' if missing else 'recovered') if verified else 'blocked'
        result.update(status=status,verified=verified,resumed=resumed,message=message)
        if verified and missing:
            result['remaining']=missing
        db.execute('UPDATE workbench_agent_repairs SET result=? WHERE project_id=? AND request_id=?',
                   (json.dumps(result,ensure_ascii=False),pid,request_id))
        if resumed or graph_progress:
            store.save()
        return result


def prepare_repair(engine, pid, body):
    request_id = body.get('request_id')
    flow_id = body.get('flow_id')
    job_id = body.get('job_id')
    automatic=body.get('automatic') is True
    diagnostic_id=body.get('diagnostic_id')
    if (not isinstance(request_id, str) or not re.fullmatch('[a-f0-9]{32}', request_id)
            or any(v is not None and (not isinstance(v, str) or not re.fullmatch('[A-Za-z0-9_-]{1,80}', v)) for v in (flow_id, job_id))):
        raise FlowError('INVALID_REPAIR_TARGET', '需要当前项目的有效故障记录。', 422)
    if automatic and ((bool(job_id)==bool(diagnostic_id)) or (diagnostic_id and not flow_id)
                      or request_id!=automatic_request_id(pid,flow_id,job_id,diagnostic_id)):
        raise FlowError('INVALID_REPAIR_TARGET','自动处理需要本轮的明确故障记录。',422)
    signature = digest([pid,flow_id,job_id,diagnostic_id,True] if automatic else [pid, flow_id, job_id])
    auto = AutoWorkflow(engine)
    with engine.store.project_write(pid):
        require_writable(engine.store.root)
        p = engine.store.project(pid)
        db = engine.store.connection
        create_journal(db)
        previous = db.execute('SELECT signature,result FROM workbench_agent_repairs WHERE project_id=? AND request_id=?',
                              (pid, request_id)).fetchone()
        if previous:
            if previous['signature'] != signature:
                raise FlowError('REQUEST_ID_CONFLICT', '此故障处理编号已使用。', 409)
            return json.loads(previous['result'])
        engine.store.expected(p, body)
        flow, job = find_target(auto, pid, flow_id, job_id)
        if automatic:
            since=automatic_since(db)
            held=(auto.store.state['workbench'].get('worker_runtime') or {}).get('held_projects',{})
            if flow_id:
                actionable=paused_fault(flow,since) and (
                    (job_id and job and transitioned_fault(flow,job,since))
                    or (diagnostic_id and coordinator_fault(flow,since)==diagnostic_id))
            else:
                actionable=(not flow and standalone_fault(job,since)
                            and pid not in busy_text_projects(auto._flows().values()))
            if not actionable or engine.queue_state(pid).get('paused') or pid in held:
                raise FlowError('REPAIR_TARGET_CHANGED','工作台当前故障已变化或项目已暂停。',409)
            if diagnostic_id:
                job=None
        recovered = db.execute("""SELECT result FROM workbench_agent_repairs WHERE project_id=? AND source_job_id=?
            AND json_extract(result,'$.receipt_job_id') IS NOT NULL ORDER BY rowid DESC LIMIT 1""",
                               (pid, job['id'])).fetchone() if job else None
        if recovered:
            prior=json.loads(recovered['result'])
            if prior['status']=='saved_for_readback':
                return prior
            result={'status':'checked','message':f'{label(job)}已有处理记录，可查看原结果。'}
        else:
            result=attempt(engine,auto,p,flow,job,automatic=automatic)
        result.update(project_version=p['version'], flow_id=flow['id'] if flow else None,
                      source_job_id=job['id'] if job else None, request_id=request_id, automatic=automatic,
                      _target={'flow_id':flow_id,'job_id':job_id,'diagnostic_id':diagnostic_id})
        db.execute('INSERT INTO workbench_agent_repairs VALUES(?,?,?,?,?)',
                   (pid, request_id, signature, result['source_job_id'], json.dumps(result,ensure_ascii=False)))
        engine.store.save()
        return result


def resolve(engine, pid, body):
    result=prepare_repair(engine,pid,body)
    if result['status']=='saved_for_readback':
        result=finish_readback(engine,pid,result['request_id'])
    return {key:value for key,value in result.items() if not key.startswith('_')}
