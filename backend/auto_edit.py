"""Local editing bridge for a customer's independent agent, separate from production jobs."""
from pathlib import Path
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid

from fastapi import Body, Query
from starlette.responses import FileResponse

from .editing_skills import SkillLibrary, codex_path, write_json, text_digest
from .editing_sources import EditingSources, READY
from .editing_render import analyse, check_plan, plan_with_codex, render
from .local_exports import checked_directory, safe_name
from .store import FlowError

ACTIVE={'QUEUED','RUNNING'}


def check_id(value,pattern):
    if not isinstance(value,str) or not re.fullmatch(pattern,value):
        raise FlowError('EDIT_ID','剪辑项目或批次编号无效。',422)
    return value


class AutoEdit:
    def __init__(self,media,exports):
        self.root=media.store.root
        self.library=SkillLibrary(self.root)
        self.sources=EditingSources(media)
        self.exports=exports
        self.folder=self.root/'runtime'/'auto-edit'
        self.lock=threading.RLock()
        self.active={}
        self.slot=threading.Lock()

    def destination(self,pid):
        return Path(checked_directory(self.exports.settings(pid)['directory']))/'自动剪辑'

    def manifest(self,pid,body):
        include=body.get('include_original',False)
        if type(include) is not bool:raise FlowError('EDIT_SOURCE','请明确是否包含未检出字幕的原片。',422)
        data=self.sources.select(pid,body.get('episodes'),include,body.get('expected'))
        skill=self.library.current()
        if body.get('skill_sha256') and body['skill_sha256']!=skill['sha256']:
            raise FlowError('EDIT_SKILL','剪辑 Skill 已变更，请刷新后再提交。',409)
        return {**data,'skill':skill,'directory':str(self.destination(pid)),'include_original':include,
                'expected':{r['episode_id']:r['source_id'] for r in data['episodes']}}

    def _path(self,pid,token):
        return self.folder/check_id(pid,r'PRJ_[a-f0-9]{32}')/(check_id(token,r'[a-f0-9]{32}')+'.json')

    def _save(self,row,**fields):
        with self.lock:
            row.update(**fields,updated=time.time())
            write_json(self._path(row['project_id'],row['id']),row)

    def _read(self,pid,token):
        try:
            row=json.loads(self._path(pid,token).read_text('utf-8'))
            if row['project_id']!=pid or row['id']!=token:raise ValueError
        except (OSError,ValueError,KeyError) as exc:
            raise FlowError('EDIT_NOT_FOUND','未找到当前剪辑记录。',404) from exc
        if row['state'] in ACTIVE and self.active.get(pid)!=token:
            self._save(row,state='INTERRUPTED',message='工作台重启中断了剪辑。已完成的成片保留，请只重试剩余集数。')
        return row

    def status(self,pid,token=None):
        with self.lock:
            if token:return self._read(pid,token)
            if pid in self.active:return self._read(pid,self.active[pid])
            folder=self._path(pid,'0'*32).parent
            files=sorted(folder.glob('*.json'),key=lambda p:p.stat().st_mtime_ns,reverse=True)
            for p in files:
                try:return self._read(pid,p.stem)
                except FlowError:continue
            return None

    def submit(self,pid,body):
        token=check_id(body.get('request_id'),r'[0-9a-f]{32}')
        path=self._path(pid,token)
        mode=body.get('mode','codex')
        if mode not in ('codex','plan'):
            raise FlowError('EDIT_MODE','请选择外部 Codex 或直接提交时间表。',422)
        request=body.get('request','')
        if not isinstance(request,str) or len(request)>4000:
            raise FlowError('EDIT_REQUEST','本次要求请限制在 4000 字以内。',422)
        fingerprint=text_digest(json.dumps(body,sort_keys=True,ensure_ascii=False))
        with self.lock:
            if path.is_file():
                old=self._read(pid,token)
                if old['fingerprint']!=fingerprint:raise FlowError('EDIT_DUPLICATE','批次编号已用于另一份剪辑请求。',409)
                return old
            if pid in self.active:raise FlowError('EDIT_BUSY','此项目已有剪辑任务，请等待当前批次完成。',409)
        if not isinstance(body.get('expected'),dict):
            raise FlowError('EDIT_SOURCE','先获取本次片源清单，再提交剪辑。',422)
        manifest=self.manifest(pid,body)
        exe=codex_path() if mode=='codex' else None
        if mode=='codex' and not exe:
            raise FlowError('EDIT_AGENT','未检测到独立 Codex CLI，请在设置中查看连接方式。',409)
        if mode=='plan':
            try:plan=check_plan(body.get('plan'),manifest['episodes'])
            except ValueError as exc:raise FlowError('EDIT_PLAN',str(exc),422) from exc
        else:plan=None
        target=Path(manifest['directory'])/(time.strftime('%Y%m%d_%H%M%S')+'_'+token[:8])
        skill=manifest['skill']
        row=dict(id=token,project_id=pid,created=time.time(),mode=mode,fingerprint=fingerprint,
                 state='QUEUED',stage='queued',message='等待本机剪辑',total=len(manifest['episodes']),
                 episodes=body['episodes'],done=0,files=[],issues={},directory=str(target),
                 skill_name=skill['name'],skill_sha256=skill['sha256'])
        with self.lock:
            if path.is_file():
                old=self._read(pid,token)
                if old['fingerprint']!=fingerprint:raise FlowError('EDIT_DUPLICATE','批次编号已使用。',409)
                return old
            if pid in self.active:raise FlowError('EDIT_BUSY','此项目已有剪辑任务。',409)
            self._save(row)
            self.active[pid]=token
            threading.Thread(target=self._run,args=(row,manifest,exe,request,plan),daemon=True,
                             name='r52-auto-edit').start()
            return dict(row)

    def _run(self,row,manifest,exe,request,plan):
        pid=row['project_id']
        try:
            with self.slot:
                self._save(row,state='RUNNING',stage='checking',message='正在核对选片和输出位置')
                output=Path(row['directory'])
                output.mkdir(parents=True,exist_ok=False)
                self.sources.select(pid,row['episodes'],manifest['include_original'],manifest['expected'])
                inputs=manifest['episodes']
                skills=manifest['skill']
                jobs={item['episode_id']:item for item in (plan or [])}
                issues={}
                files=[]
                for offset in range(0,len(inputs),10):
                    batch=inputs[offset:offset+10]
                    if plan is None:
                        analysis=[]
                        for n,source in enumerate(batch,offset+1):
                            self._save(row,stage='analysis',message=f'分析黑场与静音 · {n}/{len(inputs)} · '+source['episode_id'])
                            try:
                                analysis.append({**source,'analysis':analyse(source)})
                            except (ValueError,OSError,subprocess.SubprocessError) as exc:
                                issues[source['episode_id']]=str(exc)[:240]
                                self._save(row,issues=dict(issues),done=len(files)+len(issues))
                        if not analysis:continue
                        self._save(row,stage='planning',message='独立 Codex 正在按所选 Skill 规划剪辑 · '+batch[0]['episode_id']+' 至 '+batch[-1]['episode_id'])
                        with tempfile.TemporaryDirectory(dir=self.folder,prefix='decision-') as temp:
                            decisions=plan_with_codex(exe,Path(temp)/'agent',skills,analysis,request)
                        jobs.update({item['episode_id']:item for item in decisions})
                    for src in batch:
                        eid=src['episode_id']
                        if eid in issues:continue
                        name=safe_name(manifest['project_name'])+f'_第{int(eid[2:]):03d}集_剪辑.mp4'
                        target=output/name
                        temp=output/('.'+uuid.uuid4().hex+'.part.mp4')
                        self._save(row,stage='render',message='正在剪辑与校验 · '+eid)
                        try:
                            info=render(src,jobs[eid],temp)
                            self.sources.select(pid,[eid],manifest['include_original'],manifest['expected'])
                            if target.exists():raise ValueError('目标文件已存在，保留已有文件。')
                            temp.rename(target)
                            files.append(dict(episode_id=eid,path=str(target),source_id=src['source_id'],
                                              source=src['source'],filename=name,**info))
                        except (ValueError,FlowError,OSError,subprocess.SubprocessError) as exc:
                            issues[eid]=str(exc)[:320]
                        finally:
                            temp.unlink(missing_ok=True)
                        self._save(row,files=list(files),issues=dict(issues),done=len(files)+len(issues))
                state='READY' if not issues else 'PARTIAL' if files else 'FAILED'
                message=f'已保存 {len(files)}/{len(inputs)} 集'+('，可查看失败原因。' if issues else '。')
                self._save(row,state=state,stage='finished',message=message)
        except Exception as exc:
            message=(str(exc) if isinstance(exc,(ValueError,FlowError)) else
                     '本次处理超时，未自动重发。' if isinstance(exc,subprocess.TimeoutExpired) else
                     '检查输出目录、磁盘空间和本机程序权限。' if isinstance(exc,OSError) else
                     '本地剪辑未完成。')
            self._save(row,state='PARTIAL' if row['files'] else 'FAILED',stage='failed',message=message[:440])
        finally:
            with self.lock:self.active.pop(pid,None)


def add_routes(router,service,local_exports):
    edit=AutoEdit(service,local_exports)
    base='/auto-edit'

    @router.get(base+'/agent')
    def agent():
        return edit.library.snapshot(brief=True)

    @router.get(base+'/settings')
    def settings():
        return edit.library.snapshot()

    @router.post(base+'/settings')
    def update(body:dict=Body(...)):
        return edit.library.change(body)

    @router.get(base+'/projects')
    def projects():
        return {'projects':edit.sources.projects()}

    root=base+'/projects/{pid}'

    @router.get(root+'/sources')
    def sources(pid:str,episodes:str|None=Query(None)):
        data=edit.sources.list(pid,episodes.split(',') if episodes else None)
        return {**data,'directory':str(edit.destination(pid)),'skill':edit.library.current()}

    @router.post(root+'/manifest')
    def manifest(pid:str,body:dict=Body(...)):
        return edit.manifest(pid,body)

    @router.get(root+'/sources/{eid}/video')
    def preview(pid:str,eid:str,source_id:str):
        item=edit.sources.select(pid,[eid],True,{eid:source_id})['episodes'][0]
        path=Path(item['path'])
        return FileResponse(path,media_type='video/x-matroska' if path.suffix.lower()=='.mkv' else 'video/mp4',
                            headers={'Cache-Control':'private, no-store'})

    @router.post(root+'/jobs')
    def start(pid:str,body:dict=Body(...)):
        return edit.submit(pid,body)

    @router.get(root+'/jobs')
    def status(pid:str,job_id:str|None=None):
        return {'job':edit.status(pid,job_id)}

    @router.get(root+'/jobs/{token}/{eid}/video')
    def finished(pid:str,token:str,eid:str):
        row=edit.status(pid,token)
        item=next((i for i in row['files'] if i['episode_id']==eid),None)
        if not item:raise FlowError('EDIT_NOT_FOUND','该集尚未剪辑完成。',404)
        path=Path(item['path'])
        if (path.parent!=Path(row['directory']) or path.name!=item['filename'] or path.suffix.lower()!='.mp4'
                or not path.is_file() or path.resolve()!=path or path.stat().st_size!=item['bytes']):
            raise FlowError('EDIT_NOT_FOUND','成片已被移动或修改。',404)
        return FileResponse(path,media_type='video/mp4',headers={'Cache-Control':'private, no-store'})

    @router.post(root+'/jobs/{token}/open')
    def open_folder(pid:str,token:str,body:dict=Body(...)):
        row=edit.status(pid,token)
        path=Path(row['directory'])
        if not row['files'] or not path.is_dir() or path.resolve()!=path:
            raise FlowError('EDIT_NOT_FOUND','剪辑输出目录不存在。',404)
        if not hasattr(os,'startfile'):raise FlowError('EDIT_FOLDER','请手动打开输出目录。',409)
        os.startfile(str(path))
        return {'opened':True}
