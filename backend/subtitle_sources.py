"""Select the latest saved full episode or current complete ordered segments. Read only."""
import copy
import json
import re
from contextlib import nullcontext
from types import SimpleNamespace
from .store import FlowError

def identify(service,pid,ids):
    from .media import MediaService
    if not ids or len(ids)>500 or any(not re.fullmatch(r'EP\d{3,6}',eid) for eid in ids):
        raise FlowError('SUBTITLE_EPISODES','请选择有效集数。',422)
    ids=list(dict.fromkeys(ids))
    result={}
    with service.store.read_context():
        db=service.store.connection
        project=db.execute("""SELECT json_extract(document,'$.episodes') FROM projects
              WHERE id=? AND json_extract(document,'$.deleted_at') IS NULL""",(pid,)).fetchone()
        if not project:raise FlowError('NOT_FOUND','项目不存在。',404)
        known={r['id'] for r in json.loads(project[0] or '[]')}
        valid=set(ids)&known
        for eid in set(ids)-valid:result[eid]={'reason':'项目内没有此集'}
        # A whole saved episode requires no regeneration or approval side effects.
        eids=','.join('?' for _ in ids)
        query="""SELECT id,json_extract(document,'$.episode_id') eid,json_extract(document,'$.media_outputs[0]') file,
                coalesce(json_extract(document,'$.request.selected_videos'),json_extract(document,'$.media_request.selected_videos')) selection
            FROM jobs WHERE project_id=? AND kind='media_export' AND status='SUCCEEDED'
              AND coalesce(json_extract(document,'$.published'),1)=1
              AND json_extract(document,'$.episode_id') IN ("""+eids+""")
            ORDER BY coalesce(json_extract(document,'$.finished_at'),json_extract(document,'$.completed_at'),json_extract(document,'$.created_at'),0) DESC,rowid DESC"""
        scope='$.media.projects.'+json.dumps(pid,ensure_ascii=False)
        cfg=db.execute("SELECT json_extract(value,'$.media_settings'),json_extract(value,?) FROM meta WHERE key='workbench'",(scope,)).fetchone()
        settings=json.loads(cfg[0]) if cfg and cfg[0] else {'mode':'fixture','active':{'image':None,'video':None},'items':{}}
        media=json.loads(cfg[1]) if cfg and cfg[1] else {'assets':{}}
        selected=media.get('selected_videos') or {}
        for r in db.execute(query,(pid,*ids)):
            eid=r['eid']
            if eid not in valid or eid in result:continue
            try:
                old=json.loads(r['selection'] or '{}')
                rec=json.loads(r['file'] or '{}')
            except (TypeError,ValueError):continue
            if not isinstance(old,dict) or not isinstance(rec,dict):continue
            current={k:v for k,v in (selected.get(eid) or {}).items() if v}
            if old!=current:continue
            path=rec.get('relative_path') or ''
            if not isinstance(path,str) or not isinstance(rec.get('sha256'),str):continue
            if not re.fullmatch(r'media/'+re.escape(r['id'])+r'/[a-zA-Z0-9_.-]+\.mp4',path):continue
            try:service._file_exists(path)
            except FlowError:continue
            if not re.fullmatch(r'[0-9a-f]{64}',rec.get('sha256','')):continue
            result[eid]={'url':'/api/workbench/media/files/'+path,'kind':'export'}
        pending=[eid for eid in ids if eid not in result]
        if not pending:return result
        # Reuse the workbench's segment-selection and compatibility checks.
        state=service.store.state
        project=json.loads(db.execute('SELECT document FROM projects WHERE id=?',(pid,)).fetchone()[0])
        state['projects'][pid]=project
        state['workbench']={'revision':0,'media_settings':settings,'media':{'projects':{pid:media},'requests':{}}}
        service._load_export_jobs(pid,pending)
        has_parts={j.get('episode_id') for j in state['jobs'].values() if j.get('kind') in ('media_video','media_poll')
                   and j.get('project_id')==pid and j.get('status')=='SUCCEEDED'}
        for eid in pending:
            if eid not in has_parts:result[eid]={'reason':'暂无整集成片或可用分段'}
            else:service._load_episode_source(project,eid)
        if all(e in result for e in pending):return result
        mode=service._profile('video')['mode']
    engine=copy.copy(service.engine)
    engine.store=SimpleNamespace(state=state,root=service.store.root,lock=nullcontext(),project=lambda key:project if key==pid else None)
    detached=MediaService(engine)
    index=detached._video_jobs_index(pid)
    cache={}
    for eid in pending:
        if eid in result:continue
        try:
            segments=detached._segments(project,eid,mode,cache)
            plan=detached._export_input(project,eid,mode,verify_files=False,segment_data=segments,job_index=index)
            if not plan['ready'] or not plan['ordered_files']:
                msg=(plan.get('missing') or [{}])[0].get('message') or '分段尚未齐全'
                result[eid]={'reason':msg[:140]}
                continue
            result[eid]={'kind':'parts','parts':['/api/workbench/media/files/'+out['relative_path'] for out in plan['ordered_files']]}
        except (FlowError,KeyError,TypeError,IndexError,ValueError,OSError) as exc:
            result[eid]={'reason':getattr(exc,'message','分段已变化，暂时不能合并。')}
    return result
