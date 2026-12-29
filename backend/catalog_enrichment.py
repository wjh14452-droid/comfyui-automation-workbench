"""Add source-specified Q identities before resuming storyboard production."""
import copy
import uuid
from . import native
from .store import FlowError


INSTRUCTION = (
    '本次由用户指定补齐原稿中的独立Q版人物身份和专属造型。现有目录全部保留；只新增缺少的Q版CHARACTER及其LOOK、必要声音资料，'
    '已有正确Q版身份仅追加本批适用范围和证据。不要重新输出或重写真人身份、服装、地点和道具。'
    'Q版与真人使用不同人物编号、说话人和音频绑定。逐场对照原稿中的Q版出场，覆盖本批全部Q版段落，记录原文证据与适用集数。'
    '不得把正常真人段落改成Q版或复制真人对白，不输出关系表或改写原稿。'
)


def start(auto, flow_id, expected_version, episode_ids):
    engine=auto.engine;store=auto.store
    if not getattr(store.lock.local,'depth',0):
        pid=auto._scoped_flow_project(flow_id)
        with store.project_write(pid):
            auto._load_flow_jobs(flow_id,pid)
            return start(auto,flow_id,expected_version,episode_ids)
    with store.lock:
        flow=auto._flows().get(flow_id)
        if not flow:raise FlowError('NOT_FOUND','自动流程不存在。',404)
        p=store.project(flow['project_id']);store.expected(p,{'expected_version':expected_version})
        queue=engine.queue_state(p['id'])
        if not queue.get('scope_paused') or queue.get('running') or queue.get('queued'):
            raise FlowError('CATALOG_ENRICH_BUSY','请先暂停本项目并等待在途任务结束。',409)
        if p.get('planning_staging') or not engine.validation(p)['ready']:
            raise FlowError('CATALOG_ENRICH_BASE','需先完成已有目录和场次关系。',409)
        valid={e['id'] for e in p['episodes']}
        if not isinstance(episode_ids,list) or not episode_ids or any(not isinstance(e,str) for e in episode_ids) or len(episode_ids)!=len(set(episode_ids)) or not set(episode_ids)<=valid:
            raise FlowError('CATALOG_ENRICH_SCOPE','请选择本项目需要补充Q版的集数。',422)
        from .planning_batches import freeze_catalog
        # Freezing reads only episode_id and locked_version from the source rows.
        frozen=freeze_catalog(p['assets'],native.rows_for(p))
        store.checkpoint(p,'user_requested_chibi_catalog_enrichment')
        p['planning_staging']={'frozen':frozen,'draft_version':p['draft']['confirmed_version'],
            'batches':[{'catalog_sha256':frozen['catalog_sha256'],'source_versions':copy.deepcopy(frozen['source_versions']),
                        'relationships':copy.deepcopy(p['relationships'])}],
            'enrichment_request':{'kind':'chibi','episode_ids':list(episode_ids)}}
        submitted=auto._start_job(p['id'],{'kind':'plan_catalog','catalog_reconcile':True,
            'batch_episode_ids':episode_ids,'expected_version':p['version'],'request_id':'chibi-enrich:'+uuid.uuid4().hex})
        flow.setdefault('catalog_enrichment_history',[]).append({'kind':'chibi','job_id':submitted['job']['id'],'episode_ids':list(episode_ids)})
        flow.update(status='ACTIVE',stage='plan',plan_phase='catalog',index=0,batch=0,
            job_id=submitted['job']['id'],job_ids=[],version=submitted['project']['version'],error=None,
            catalog_reconcile_active=True,catalog_reconcile_episode_ids=list(episode_ids),
            retry_count=flow.get('retry_count',0)+1)
        flow.pop('storyboard_input_sha256',None)
        flow.pop('relationship_repair_pending_ids',None)
        store.save();engine.resume_queue(p['id'])
        return copy.deepcopy(flow)
