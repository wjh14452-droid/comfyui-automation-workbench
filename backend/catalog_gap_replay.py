"""Replay complete, previously rejected catalog scenes using current source checks."""
from copy import deepcopy
from time import time
from uuid import uuid4
import json

from .catalog_gap_closure import BATCH_POLICY, targets
from .catalog_gap_scenes import accept
from .native import digest
from .response_json import closed_object_members, decode_response

MATCH_KEYS = ('episode_id','scene_id','source_version','source_end_id','kind','target_ref',
              'source_evidence_ids','allowed_evidence_ids','visible_without_look','current_location_refs')


def closed_gap_stream_wire(job):
    """Retain individually complete choices that need no new catalog assets."""
    diagnostic = (job.get('artifacts') or {}).get('diagnostic') or {}
    request = job.get('request') or {}
    raw = job.get('raw') or ''
    if (job.get('kind') != 'plan_catalog' or not job.get('catalog_reconcile')
            or job.get('status') != 'UNKNOWN' or diagnostic.get('category') != 'incomplete_stream'
            or diagnostic.get('http_status') != 200):
        return None
    if not raw.lstrip().startswith('{'):
        return None
    source = request.get('payload',{}).get('gap_targets') or []
    allowed = {row['gap_id'] for row in source}
    decoder = json.JSONDecoder()
    try:
        root=closed_object_members(raw,raw.index('{')+1,{'gap_results','new_assets','existing_updates'},
                                   decoder,before='gap_results')
        cursor=next((value for key,value in root if key=='gap_results'),len(raw))
        if cursor>=len(raw) or raw[cursor]!='{':
            return None
        result={gid:value for gid,value in closed_object_members(raw,cursor+1,allowed,decoder)
                if isinstance(value,dict) and value.get('outcome')=='not_required' and value.get('asset_ids')==[]}
    except ValueError:
        return None
    return {'gap_results':result,'new_assets':[],'existing_updates':[]} if result else None


def revalidate(engine, project, source):
    interrupted = closed_gap_stream_wire(source)
    if (source['kind'] != 'plan_catalog' or not source.get('catalog_reconcile')
            or not (source.get('published') or interrupted) or not source.get('raw')
            or source.get('input_snapshot',{}).get('draft',{}).get('confirmed_version')
            != project['draft']['confirmed_version']):
        return None
    staging = project['planning_staging']
    req = deepcopy(source['request'])
    if req.get('catalog_gap_scene_policy') != 'scene_atomic_v1' or req.get('catalog_gap_window'):
        return None
    issued = {row['gap_id']:row for row in req['payload']['gap_targets']}
    pending = targets(staging, {row['episode_id'] for row in issued.values()}, remaining=True)
    # The wire for an isolated memory hides the real scene's carried location.
    # Compare the underlying frozen scene before rechecking the issued choice.
    for gid,refs in req.get('source_scene_location_refs',{}).items():
        if gid in issued:issued[gid]['current_location_refs']=refs
    wire = interrupted or decode_response(source['raw'])[0]
    before = wire['gap_results']
    known_assets = {row['asset_id'] for row in staging['frozen']['catalog']}
    groups = {}
    for gid,target in pending.items():
        groups.setdefault((target['episode_id'],target['scene_id']),set()).add(gid)
    added = {row['asset_id'] for row in wire['new_assets']}
    reused = set()
    for group in groups.values():
        if any(gid not in before or gid not in issued or
               any(pending[gid].get(k) != issued[gid].get(k) for k in MATCH_KEYS)
               for gid in group):
            continue
        claimed = {aid for gid in group for aid in before[gid]['asset_ids']}
        # Replaying a proposal cannot overwrite a newly registered asset ID.
        if claimed & added & known_assets or not claimed <= added | known_assets:
            continue
        reused.update(group)
    if not reused:
        return None
    rows = {gid:before[gid] for gid in sorted(reused)}
    touched = {aid for row in rows.values() for aid in row['asset_ids']}
    scoped = {'gap_results':rows,
              **{field:[a for a in wire[field] if a['asset_id'] in touched]
                 for field in ('new_assets','existing_updates')}}
    req['payload']['gap_targets'] = [deepcopy(pending[gid]) for gid in sorted(reused)]
    if req.get('response_format',{}).get('json_schema',{}).get('schema'):
        from .outfit_policy import inventory
        from .scene_resolution import issue
        owners={t.get('target_person_ref') for t in req['payload']['gap_targets'] if t['kind']=='MISSING_LOOK'}
        if owners:req['payload']['wardrobe_inventory']=inventory(staging['frozen']['catalog'],owners,with_designs=True)
        issue(req,staging)
    req['payload']['catalog_sha256'] = staging['frozen']['catalog_sha256']
    replay = {**source,'input_snapshot':project,'request':req,
              'batch_episode_ids':sorted({pending[gid]['episode_id'] for gid in reused})}
    try:
        result = accept(engine,replay,scoped)
    except ValueError:
        return None
    closure = result.get('catalog_gap_resolution') or {}
    if not closure.get('ready_scenes'):
        return None
    return result, scoped


def _last_received(db, pid):
    for (raw,) in db.execute("""SELECT document FROM jobs
        WHERE project_id=? AND kind='plan_catalog' AND status='SUCCEEDED'
        AND json_extract(document,'$.catalog_reconcile')=1 ORDER BY rowid DESC LIMIT 12""",(pid,)):
        yield json.loads(raw)


def resume_upgraded_gap_rule(engine):
    """Continue an automatic scene budget stop after replacement of the validator."""
    store = engine.store
    with store.read_context():
        row = store.connection.execute("SELECT value FROM meta WHERE key='workbench'").fetchone()
    if row is None:
        return
    flows = json.loads(row[0]).get('auto_flows',{})
    for fid, flow in flows.items():
        if (flow.get('account_hold') or not flow.get('langgraph_enabled') or flow.get('status') != 'PAUSED' or flow.get('plan_phase') != 'relationships'
                or flow.get('job_id') or flow.get('catalog_gap_batch_policy') not in ('atomic_scene_batch','atomic_scene_batch_v2','atomic_scene_batch_v3')
                or '同一批已尝试两次仍未解决' not in str(flow.get('error'))):
            continue
        pid = flow['project_id']
        with store.project_write(pid):
            flags = store.state['controls']
            if flags.get(pid,{}).get('paused') or flags.get('_global',{}).get('paused'):
                continue
            if store.connection.execute("SELECT 1 FROM jobs WHERE project_id=? AND status IN ('QUEUED','RUNNING')",(pid,)).fetchone():
                continue
            current = store.state['workbench']['auto_flows'].get(fid)
            if not current or current != flow:
                continue
            project = store.project(pid)
            current.update(status='ACTIVE',error=None,version=project['version'],
                           catalog_gap_batch_policy=BATCH_POLICY)
            for original in _last_received(store.connection,pid):
                try:
                    recovered = revalidate(engine,project,original)
                except (ValueError,KeyError,TypeError):
                    continue
                if not recovered:
                    continue
                result, selected_wire = recovered
                scope = result['catalog_gap_resolution']['ready_scenes']
                snapshot = deepcopy(project)
                receipt = original['id']
                store.checkpoint(project,'technical_reassembly:'+receipt)
                at = time()
                jid = 'JOB_'+uuid4().hex
                job = {'id':jid,'project_id':pid,'kind':'plan_catalog','episode_id':None,
                       'status':'SUCCEEDED','stage':'planning_staged','created_at':at,'started_at':at,
                       'finished_at':at,'published':True,'dispatch_count':0,'error':None,'usage':{},
                       'source_job_id':receipt,'input_snapshot':snapshot,'base_version':snapshot['version'],
                       'batch_episode_ids':sorted(scope),'catalog_reconcile':True,
                       'request':{'source_job_id':receipt,'api_calls':0},'raw':original['raw'],'raw_available':True,
                       'technical':result,
                       'artifacts':{'assembly_only':True,'api_calls':0,'source_raw_sha256':digest(original['raw']),
                                    'replayed_wire_sha256':digest(selected_wire),'ready_scenes':scope}}
                engine._publish(project,job,result)
                store.state['jobs'][jid] = job
                current.update(job_id=jid,plan_phase='catalog',catalog_reconcile_active=True,
                               catalog_reconcile_episode_ids=sorted(scope),version=project['version'])
                break
            store.save()

