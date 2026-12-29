"""Provide the same current, whole-episode subtitle sources to the web UI and external CLI."""
import json
from pathlib import Path
import re
from .store import FlowError
from .subtitle_sources import identify
from .subtitle_exports import DEFAULT_VARIANT, SubtitleIndex, parts_sha256, _probe
from .editing_skills import text_digest

LABELS = dict(clean='去字幕副本', no_subtitles='未检出字幕的原片', pending='正在去字幕',
              failed='去字幕失败', outdated='选片已变更，需重新去字幕', unavailable='成片缺失或无法读取',
              unscanned='尚未检测', unmerged='未检出字幕，需先合并原片', missing='当前集缺少完整片源')
READY = ('clean','no_subtitles')
PREFIX = '/api/workbench/media/files/'


def invalid(message):
    return FlowError('EDIT_SOURCE',message,409)


class EditingSources:
    def __init__(self, service):
        self.media=service
        self.store=service.store

    def projects(self):
        with self.store.read_context():
            return [dict(id=r[0],name=r[1],episodes=r[2]) for r in self.store.connection.execute(
                'SELECT project_id,name,episode_count FROM project_cards WHERE deleted_at IS NULL ORDER BY name,project_id')]

    def _project(self,pid):
        if not re.fullmatch(r'PRJ_[\da-f]{32}',pid or ''):
            raise FlowError('NOT_FOUND','请选择工作台项目。',404)
        with self.store.read_context():
            row=self.store.connection.execute("""SELECT json_extract(document,'$.name'),
                json_extract(document,'$.episodes') FROM projects
                WHERE id=? AND json_extract(document,'$.deleted_at') IS NULL""",(pid,)).fetchone()
        if not row:raise FlowError('NOT_FOUND','项目不存在或已移除。',404)
        return row[0],[e['id'] for e in json.loads(row[1] or '[]') if re.fullmatch(r'EP\d{3,6}',e.get('id',''))]

    def _file(self,pid,eid,url,whole):
        if not isinstance(url,str) or not url.startswith(PREFIX):
            raise invalid('分集片源地址无效。')
        relative=url[len(PREFIX):]
        match=re.fullmatch(r'media/(JOB_[0-9a-f]{32})/[a-zA-Z0-9_.-]+\.mp4',relative)
        if not match:raise invalid('当前片源路径无效。')
        query="""SELECT kind,json_extract(document,'$.media_outputs[0]'),
            json_extract(document,'$.request.ordered_files') FROM jobs
            WHERE project_id=? AND id=? AND status='SUCCEEDED'
              AND json_extract(document,'$.episode_id')=?
              AND coalesce(json_extract(document,'$.published'),1)=1"""
        rec=self.store.connection.execute(query,(pid,match.group(1),eid)).fetchone()
        kinds=('media_export',) if whole else ('media_video','media_poll')
        if not rec or rec[0] not in kinds:raise invalid('分集片源已变化。')
        out=json.loads(rec[1] or '{}')
        if out.get('relative_path')!=relative or not re.fullmatch('[a-f0-9]{64}',out.get('sha256') or ''):
            raise invalid('片源与工作台记录不符。')
        path=self.media._file_exists(relative)
        if out.get('bytes') and path.stat().st_size!=out['bytes']:raise invalid('片源大小已变化。')
        return path,out,json.loads(rec[2] or '[]')

    def _details(self,pid,eid,identified):
        with self.store.read_context():
            if identified.get('kind')=='export':
                return self._file(pid,eid,identified['url'],True)
            files=[self._file(pid,eid,url,False)[1] for url in identified['parts']]
            out={k:files[0].get(k) for k in ('width','height')}
            if all(file.get('duration') for file in files):out['duration']=sum(file['duration'] for file in files)
            return None,out,files

    def _one(self,pid,eid,item,index):
        def state(reason,**fields):
            return dict(episode_id=eid,source=reason,label=LABELS[reason],**fields)
        if not index.rows.get(eid):
            batch=index.requested.get(eid)
            if batch and not batch.get('planned'):return state('pending')
            return state('unscanned')
        if not item or not item.get('kind'):
            return state('missing')
        try:
            original,out,parts=self._details(pid,eid,item)
            chosen=index.choose(eid,original,out,parts)
            if chosen.reason not in READY:return state(chosen.reason)
            if not chosen.path:return state('unmerged')
            path=chosen.path.resolve(strict=True)
            stat=path.stat()
            info=_probe(path,stat.st_size,stat.st_mtime_ns)
            identity=[pid,eid,chosen.reason,chosen.job_id,parts_sha256(parts) if parts else out.get('sha256'),
                      str(path),stat.st_size,stat.st_mtime_ns]
            return state(chosen.reason,path=str(path),filename=path.name,bytes=stat.st_size,
                         duration=round(info['duration'],4),width=info['width'],height=info['height'],
                         has_audio=any(s.get('codec_type')=='audio' for s in info['streams']),
                         source_id=text_digest(json.dumps(identity)),subtitle_job_id=chosen.job_id)
        except (FlowError,KeyError,OSError,ValueError,TypeError,IndexError,RuntimeError):
            return state('unavailable')

    def list(self,pid,episodes=None):
        name,known=self._project(pid)
        if episodes is not None:
            if (not isinstance(episodes,list) or not episodes or len(episodes)>500 or
                    any(not isinstance(k,str) or k not in known for k in episodes) or len(set(episodes))!=len(episodes)):
                raise FlowError('EDIT_SELECTION','请选择本项目有效且不重复的集数。',422)
            known=episodes
        index=SubtitleIndex(self.store.root,pid,DEFAULT_VARIANT)
        check=[e for e in known if index.rows.get(e)]
        candidates={}
        for i in range(0,len(check),500):
            candidates.update(identify(self.media,pid,check[i:i+500]))
        return {'project_id':pid,'project_name':name,
                'episodes':[self._one(pid,e,candidates.get(e),index) for e in known]}

    def select(self,pid,episodes,include_original=False,expected=None):
        if not episodes:raise FlowError('EDIT_SELECTION','请先选择要剪辑的集数。',422)
        inventory=self.list(pid,episodes)
        for row in inventory['episodes']:
            eid=row['episode_id']
            if row['source'] not in READY or (row['source']!='clean' and not include_original):
                raise invalid(f"{eid} 无法作为本次片源，{row['label']}。请核对选片。")
            if expected is not None and (not isinstance(expected,dict) or expected.get(eid)!=row['source_id']):
                raise invalid(f'{eid} 片源已变更，请刷新后重选。')
        return inventory
