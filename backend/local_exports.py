"""Project-scoped local whole-episode exports; no browser download or model calls."""
import hashlib,json,os,re,threading,time,uuid
from pathlib import Path
from .store import FlowError
from .subtitle_exports import DEFAULT_VARIANT, VARIANTS, SubtitleIndex

DEFAULT_EXPORT_DIRECTORY=str(Path(__file__).resolve().parents[1] / 'data' / 'exports')

def checked_directory(value):
    if not isinstance(value,str) or not value.strip() or len(value)>220:
        raise FlowError('EXPORT_DIRECTORY_INVALID','请填写有效的绝对导出目录。',422)
    p=Path(value.strip()).expanduser()
    if not p.is_absolute() or any(x=='..' for x in p.parts):
        raise FlowError('EXPORT_DIRECTORY_INVALID','导出位置必须是绝对目录，不能包含上级路径。',422)
    if os.name=='nt' and (not re.match(r'^[A-Za-z]:[\\/]',str(p)) or any(c in ''.join(p.parts[1:]) for c in '<>:"|?*')):
        raise FlowError('EXPORT_DIRECTORY_INVALID','请填写本机磁盘目录，例如 E:\\视频导出。',422)
    if p.exists() and not p.is_dir():raise FlowError('EXPORT_DIRECTORY_INVALID','导出位置是文件，请改为文件夹。',422)
    return str(p.resolve())

def safe_name(value):
    value=re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',str(value)).strip(' .')[:70] or '项目'
    if re.fullmatch(r'(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])',value):value='项目_'+value
    return value

class LocalExports:
    def __init__(self,service,*,subtitle_service=None):
        self.subtitle_service=subtitle_service
        self.service=service;self.root=service.store.root/'local_exports'
        self.lock=threading.RLock();self.copy_lock=threading.Lock();self.active=set();self.memory={}

    def _project(self,pid):
        with self.service.store.read_context():
            row=self.service.store.connection.execute("SELECT json_extract(document,'$.deleted_at') deleted,json_extract(document,'$.name') name,json_extract(document,'$.export_directory') directory FROM projects WHERE id=?",(pid,)).fetchone()
            if not row or row['deleted']:raise FlowError('NOT_FOUND','项目不存在。',404)
            return dict(row)

    def settings(self,pid):
        p=self._project(pid)
        with self.service.store.read_context():
            row=self.service.store.connection.execute('SELECT value FROM meta WHERE key=?',('local_export_settings:'+pid,)).fetchone()
        value=json.loads(row['value']) if row else {'directory':p['directory'] or str(Path(DEFAULT_EXPORT_DIRECTORY)/(safe_name(p['name'])+'_'+pid[-8:])),'revision':0}
        return value

    def save_settings(self,pid,body):
        self._project(pid);directory=checked_directory(body.get('directory'))
        # Do not change project version or invalidate running generation snapshots.
        with self.service.store._short_write() as db:
            key='local_export_settings:'+pid;row=db.execute('SELECT value FROM meta WHERE key=?',(key,)).fetchone();old=json.loads(row['value']) if row else {'revision':0}
            if body.get('expected_revision')!=old['revision']:raise FlowError('REVISION_CONFLICT','导出位置已变化，请刷新后重试。',409)
            value={'directory':directory,'revision':old['revision']+1};db.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)',(key,json.dumps(value,ensure_ascii=False)))
        return value

    def _path(self,token):
        if not re.fullmatch(r'[0-9a-f]{32}',token or ''):raise FlowError('EXPORT_NOT_FOUND','找不到本次导出。',404)
        return self.root/(token+'.json')

    def _save(self,row):
        self.memory[row['id']]=dict(row);self.root.mkdir(parents=True,exist_ok=True)
        path=self._path(row['id']);temp=path.with_suffix('.tmp');temp.write_text(json.dumps(row,ensure_ascii=False),encoding='utf-8');os.replace(temp,path)

    def _load(self,pid,token):
        try:row=dict(self.memory[token]) if token in self.memory else json.loads(self._path(token).read_text('utf-8'))
        except FileNotFoundError:raise FlowError('EXPORT_NOT_FOUND','找不到本次导出。',404)
        if row['project_id']!=pid:raise FlowError('EXPORT_NOT_FOUND','找不到本次导出。',404)
        if row['state'] in ('QUEUED','RUNNING') and token not in self.active:
            row.update(state='INTERRUPTED',stage='interrupted',error='工作台重启中断了导出，请再次点击一键导出。');self._save(row)
        if row['state'] in ('READY','PARTIAL') and not all(Path(f['path']).is_file() and Path(f['path']).stat().st_size==f['bytes'] for f in row.get('files',[])):
            row.update(state='FAILED',stage='failed',error='部分导出文件已移动或删除，请重新导出。');self._save(row)
        return row

    def _rows(self,pid):
        for path in self.root.glob('*.json'):
            try:
                row=json.loads(path.read_text('utf-8'))
                if row.get('project_id')==pid:yield self._load(pid,row['id'])
            except (OSError,ValueError,FlowError):continue

    def latest(self,pid):
        self._project(pid)
        with self.lock:
            rows=list(self._rows(pid));return max(rows,key=lambda r:r['created_at']) if rows else None

    @staticmethod
    def _validate_variant(variant):
        if variant not in VARIANTS:
            raise FlowError('EXPORT_VARIANT_INVALID','请选择去字幕优先或仅原片。',422)

    def _episode(self,pid,jid):
        # The public job projection omits ordered_files. Read only the needed fields by primary key.
        row=self.service.store.connection.execute("""
            SELECT json_extract(document,'$.episode_id') eid,
                   json_extract(document,'$.media_outputs[0]') output,
                   json_extract(document,'$.request.ordered_files') parts
            FROM jobs WHERE id=? AND project_id=? AND kind='media_export'
                 AND status='SUCCEEDED' AND json_extract(document,'$.published')=1
        """,(jid,pid)).fetchone()
        if not row or not row['output']:
            raise FlowError('EXPORT_CHANGED','整集结果尚未发布或已变化。',409)
        return row['eid'],json.loads(row['output']),json.loads(row['parts'] or '[]')

    def _choose(self,index,episode):
        eid,out,parts=episode
        return index.choose(eid,self.service._file_exists(out['relative_path']),out,parts)

    def download(self,pid,jid,variant=DEFAULT_VARIANT):
        self._validate_variant(variant)
        self._project(pid)
        with self.service.store.read_context():
            episode=self._episode(pid,jid)
        source=self._choose(SubtitleIndex(self.service.store.root,pid,variant),episode)
        name=Path(self.service._episode_filename(episode[0])).stem+'_'+source.label+source.path.suffix.lower()
        return source,name

    def start(self,pid,rid,variant=DEFAULT_VARIANT):
        self._validate_variant(variant)
        project=self._project(pid);directory=checked_directory(self.settings(pid)['directory'])
        if not isinstance(rid,str) or not 1<=len(rid)<=128:raise FlowError('INVALID_REQUEST','缺少导出批次编号。',422)
        with self.service.store.read_context():self.service._approved_export_receipt(pid,rid)
        with self.lock:
            for old in self._rows(pid):
                same=old.get('variant','original')==variant
                if old['state'] in ('QUEUED','RUNNING'):
                    if same and old['request_id']==rid and old['directory']==directory:return old
                    raise FlowError('EXPORT_BUSY','本项目还有导出任务，请在完成后再导出。',409)
                if same and old['request_id']==rid and old['directory']==directory and old['state']=='READY':return old
            token=uuid.uuid4().hex
            row={'id':token,'project_id':pid,'project_name':project['name'],'request_id':rid,'directory':directory,'state':'QUEUED','stage':'checking','created_at':time.time(),'updated_at':time.time(),'files_done':0,'files_total':0,'bytes_done':0,'bytes_total':0,'files':[],'error':None}
            row['variant']=variant
            self.active.add(token);self._save(row);threading.Thread(target=self._run,args=(pid,token),daemon=True,name='r52-local-export').start();return row

    def status(self,pid,token):
        self._project(pid)
        with self.lock:return self._load(pid,token)

    def _update(self,pid,token,**fields):
        with self.lock:
            row=self._load(pid,token);row.update(fields,updated_at=time.time());self._save(row);return row

    @staticmethod
    def _digest(path):
        h=hashlib.sha256()
        with path.open('rb') as f:
            while chunk:=f.read(4*1024*1024):h.update(chunk)
        return h.hexdigest()

    def _merge_issue(self,pid,item,index):
        """A failed merge can still have a clean copy of exactly the approved parts."""
        if item['status']=='STALE' or not item.get('job_id'):
            return None,'批准内容或选片已变更，请核对本集后再导出。'
        with self.service.store.read_context():
            row=self.service.store.connection.execute("""
                SELECT json_extract(document,'$.error') explanation,
                       json_extract(document,'$.request') manifest
                  FROM jobs WHERE id=? AND project_id=? AND kind='media_export'
                       AND json_extract(document,'$.episode_id')=?
            """,(item['job_id'],pid,item['episode_id'])).fetchone()
        if not row:return None,'找不到整集合并记录。'
        plan=json.loads(row['manifest'] or '{}')
        if index.variant==DEFAULT_VARIANT and plan.get('ordered_files'):
            proof={k:plan.get(k) for k in ('duration','width','height')}
            chosen=index.choose(item['episode_id'],None,proof,plan['ordered_files'])
            if chosen.reason=='clean':return chosen,None
        return None,(row['explanation'] or '本集原片合并失败或文件已丢失。')[:260]

    def _sources(self,pid,token,items,variant):
        data=self.service.store.root
        index=SubtitleIndex(data,pid,variant)
        chosen={};issues={};pending={}
        for item in items:
            eid=item['episode_id']
            try:
                if item['status']!='SUCCEEDED':
                    source,reason=self._merge_issue(pid,item,index)
                    if source:chosen[eid]=source
                    else:issues[eid]=reason
                    continue
                with self.service.store.read_context():
                    episode=self._episode(pid,item['job_id'])
                if episode[0]!=eid:raise FlowError('EXPORT_CHANGED','整集结果已变化，请重新导出。',409)
                source=self._choose(index,episode)
                if source.reason in ('original','clean','no_subtitles') or (
                        source.reason=='unscanned' and eid not in index.requested):
                    chosen[eid]=source
                    continue
                # Never substitute a raw episode for a pending or obsolete clean copy.
                _,out,parts=episode
                if source.reason=='pending':
                    job=next(j for j in index.matching(eid,out,parts) if j['status'] in ('QUEUED','RUNNING'))
                else:
                    if not self.subtitle_service:
                        issues[eid]='当前片源尚无可用去字幕副本，请重新去字幕。'
                        continue
                    previous=max(index.rows.get(eid,()),key=lambda j:j['created'],default={})
                    batch=index.requested.get(eid,{})
                    device=previous.get('requested_device') or 'auto'
                    if batch.get('created',-1)>previous.get('created',-1):device=batch['device']
                    job=self.subtitle_service.submit_subtitle(pid,out['relative_path'],device)
                if (job.get('project_id')!=pid or job.get('episode_id')!=eid or job.get('segment_id')
                        or not re.fullmatch('[a-f0-9]{32}',job.get('id') or '')):
                    issues[eid]='去字幕回执与当前集不匹配。'
                    continue
                pending[eid]=(episode,job['id'])
            except FlowError as exc:
                issues[eid]=exc.message
        if pending:
            self._await_subtitles(pid,token,pending,chosen,issues,len(items))
        return [(item['episode_id'],chosen[item['episode_id']]) for item in items if item['episode_id'] in chosen],issues

    def _await_subtitles(self,pid,token,pending,chosen,issues,total):
        data=self.service.store.root
        # Poll only the requested local receipts, without holding a DB transaction or copy lock.
        last=None
        probe_at=time.monotonic()+10
        misses=0
        while pending:
            waiting=list(pending)
            if waiting!=last:
                self._update(pid,token,stage='subtitles',waiting_episodes=waiting,
                             files_done=len(chosen),files_total=total)
                last=waiting
            finished=[]
            for eid,(episode,jid) in pending.items():
                try:
                    job=json.loads((data/'runtime'/'subtitle-jobs'/(jid+'.json')).read_text('utf-8'))
                except (OSError,ValueError):
                    issues[eid]='去字幕回执丢失或无法读取。'
                    finished.append(eid)
                    continue
                if job.get('status') in ('QUEUED','RUNNING'):continue
                finished.append(eid)
                if job.get('status')=='FAILED':
                    issues[eid]='去字幕失败，'+str(job.get('message') or '请重试本集。')[:200]
            if finished:
                current=SubtitleIndex(data,pid,DEFAULT_VARIANT)
                for eid in finished:
                    episode,_=pending.pop(eid)
                    if eid in issues:continue
                    try:
                        source=self._choose(current,episode)
                        if source.reason in ('clean','no_subtitles'):chosen[eid]=source
                        else:issues[eid]='去字幕结果与当前片源不匹配，未导出原片。'
                    except FlowError as exc:issues[eid]=exc.message
            if pending and time.monotonic()>=probe_at:
                probe_at=time.monotonic()+10
                online=self.subtitle_service and self.subtitle_service.probe('subtitle')
                misses=0 if online else misses+1
                if misses>=3:
                    for eid in pending:issues[eid]='去字幕服务未恢复，本集暂未导出。恢复后可重试。'
                    break
            if pending:time.sleep(2)

    @staticmethod
    def _issue_message(issues):
        def label(eid):
            return f'第{int(eid[2:])}集' if re.fullmatch(r'EP\d+',eid) else eid
        first=list(issues.items())[:3]
        message=' '.join(f'{label(eid)}：{reason}' for eid,reason in first)
        return message+(f' 共 {len(issues)} 集未导出。' if len(issues)>3 else '')

    def _run(self,pid,token):
        temporary=None
        try:
            row=self._update(pid,token,state='RUNNING',stage='checking')
            while True:
                status=self.service.approved_export_status(pid,row['request_id'])
                if not status['pending']:break
                self._update(pid,token,stage='merging',files_total=len(status['items']),files_done=sum(r['status']=='SUCCEEDED' for r in status['items']));time.sleep(2)
            items=status['items']
            if not items:
                raise FlowError('EXPORT_NO_APPROVALS','没有可导出的整集。请先完成并批准同一集的全部视频片段。',409)
            self._update(pid,token,stage='selecting',files_total=len(items),files_done=0)
            selected_at=time.monotonic()
            sources,issues=self._sources(pid,token,items,row['variant'])
            note=self._issue_message(issues) if issues else None
            self._update(pid,token,waiting_episodes=[],issues=issues,files_done=0)
            if not sources:raise FlowError('EXPORT_NOT_READY',note or '未找到可导出的成片。',409)
            total=sum(src.path.stat().st_size for _,src in sources);done=0;files=[]
            self._update(pid,token,stage='waiting_copy',files_total=len(items),files_done=0,bytes_total=total)
            with self.copy_lock:
                if time.monotonic()-selected_at>=5 and self.service.approved_export_status(pid,row['request_id'])['items']!=items:
                    raise FlowError('EXPORT_CHANGED','批准内容已发生变化，请重新导出。',409)
                destination=Path(row['directory']);destination.mkdir(parents=True,exist_ok=True)
                for index,(eid,chosen) in enumerate(sources):
                    source,digest=chosen.path,chosen.digest
                    match=re.fullmatch(r'EP(\d+)',eid);episode=f"第{int(match.group(1)):03d}集" if match else safe_name(eid)
                    name=safe_name(row['project_name'])+'_'+episode+'_'+chosen.label
                    extension=source.suffix.lower()
                    target=destination/(name+extension);version=1
                    if target.exists() and not digest:digest=self._digest(source)
                    while target.exists():
                        if target.is_file() and digest and self._digest(target)==digest:break
                        version+=1;target=destination/(name+f'_v{version}'+extension)
                    if not target.exists():
                        temporary=destination/('.r52-'+token+'.part');before=source.stat();h=hashlib.sha256();last=0.0
                        with source.open('rb') as src,temporary.open('xb') as dst:
                            while chunk:=src.read(4*1024*1024):
                                dst.write(chunk);h.update(chunk);done+=len(chunk)
                                if time.monotonic()-last>=0.5:
                                    self._update(pid,token,stage='copying',bytes_done=done,files_done=index);last=time.monotonic()
                            dst.flush();os.fsync(dst.fileno())
                        after=source.stat()
                        if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns) or (digest and h.hexdigest()!=digest):raise FlowError('MEDIA_FILE_CHANGED','整集视频文件发生变化，未发布不完整副本。',422)
                        # Windows rename does not overwrite existing files.
                        while target.exists():version+=1;target=destination/(name+f'_v{version}'+extension)
                        os.rename(temporary,target);temporary=None
                        digest=h.hexdigest()
                    else:done+=source.stat().st_size
                    files.append({'episode_id':eid,'path':str(target),'filename':target.name,'bytes':target.stat().st_size,'sha256':digest,
                                  'source':chosen.reason,'subtitle_job_id':chosen.job_id})
                    self._update(pid,token,stage='copying',bytes_done=done,files_done=index+1,files=list(files))
                self._update(pid,token,stage='verifying')
                current=self.service.approved_export_status(pid,row['request_id'])
                if current['items']!=items:raise FlowError('EXPORT_CHANGED','导出期间批准内容发生变化，已复制文件保留，请重新核对导出。',409)
                self._update(pid,token,state='PARTIAL' if issues else 'READY',
                             stage='partial' if issues else 'ready',files=files,error=note)
        except Exception as exc:
            message=exc.message if isinstance(exc,FlowError) else ('导出目录空间不足。' if isinstance(exc,OSError) and getattr(exc,'errno',None)==28 else '无法保存到指定位置：'+type(exc).__name__+'。请检查目录权限和磁盘。')
            try:self._update(pid,token,state='FAILED',stage='failed',error=message)
            except OSError:pass
        finally:
            if temporary:
                try:temporary.unlink(missing_ok=True)
                except OSError:pass
            with self.lock:self.active.discard(token)

    def open_folder(self,pid,token):
        row=self.status(pid,token);path=Path(row['directory'])
        if row['state'] not in ('READY','PARTIAL') or not path.is_dir():raise FlowError('EXPORT_NOT_READY','导出尚未完成。',409)
        try:os.startfile(str(path))
        except OSError:raise FlowError('EXPORT_OPEN_FAILED','无法自动打开文件夹，请复制页面上的保存路径到文件资源管理器。',409) from None
        return {'opened':True,'directory':str(path)}
