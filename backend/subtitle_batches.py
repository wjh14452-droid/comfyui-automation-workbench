"""Persistent post-processing batches. Jobs never enter the production queue."""
import json,logging,os,queue,re,subprocess,sys,tempfile,threading,time,urllib.request,urllib.parse,uuid
from .subtitle_exports import parts_sha256, same_episode_source
from pathlib import Path
from contextlib import contextmanager
WAITING={'QUEUED','RUNNING'}
DEVICES=('cpu','cuda','auto')
EP=re.compile(r'EP\d{3,6}')
UID=re.compile(r'[0-9a-f]{32}')
def write_atomic(file,record):
    tmp=file.with_suffix('.tmp')
    tmp.write_text(json.dumps(record,ensure_ascii=False),'utf-8')
    tmp.replace(file)

class Batches:
    def begin_batches(self,wb_port):
        self.web=f'http://127.0.0.1:{wb_port}'
        self.folder=self.data/'runtime'/'subtitle-batches'
        self.folder.mkdir(parents=True,exist_ok=True)
        self.batches={}
        self.plan_queue=queue.Queue()
        for f in self.folder.glob('*.json'):
            try:
                record=json.loads(f.read_text('utf-8'))
                if not UID.fullmatch(f.stem) or f.stem!=record.get('id'): continue
                self.batches[f.stem]=record
            except (OSError,ValueError):logging.warning('读取去字幕批次失败 %s',f.name)
        for rec in sorted(self.batches.values(),key=lambda r:r['created']):
            if not rec.get('planned'):self.plan_queue.put(rec['id'])
        threading.Thread(target=self.planner,daemon=True,name='r52-episode-selection').start()

    def save_batch(self,record):
        write_atomic(self.folder/(record['id']+'.json'),record)

    def describe(self,b):
        # Called with the lock held. Return immutable display fields, not source manifests.
        items=[]
        for eid in b['episodes']:
            row=b['rows'].get(eid,{})
            job=self.jobs.get(row.get('job_id',''))
            status=job['status'] if job else 'SKIPPED' if row.get('message') else 'PREPARING'
            if row.get('job_id') and not job:status='FAILED'
            items.append(dict(episode_id=eid,job_id=row.get('job_id'),status=status,kind=row.get('kind'),
                              message=job['message'] if job else '本集任务记录缺失，请重试本集。' if row.get('job_id') else row.get('message','正在核对成片')))
        terminal=sum(x['status'] not in ('PREPARING','RUNNING','QUEUED') for x in items)
        return dict(id=b['id'],device=b['device'],items=items,created=b['created'],total=len(items),done=terminal,
                    active=(not b.get('planned') or terminal<len(items)))

    def state_for(self,pid,batch_id=''):
        with self.lock:
            batches=sorted((b for b in self.batches.values() if b['pid']==pid),key=lambda b:-b['created'])
            if batch_id and not any(b['id']==batch_id for b in batches):raise ValueError('当前项目没有此批次。')
            heads=[]
            summary=None
            for b in batches:
                full=self.describe(b)
                if len(heads)<50 or full['active'] or b['id']==batch_id:
                    heads.append({k:v for k,v in full.items() if k!='items'})
                if b['id']==batch_id:summary=full
            if summary:
                out=[self.public(self.jobs[r['job_id']]) for r in summary['items'] if r.get('job_id') in self.jobs]
            else:
                out=[self.public(j) for j in sorted(self.jobs.values(),key=lambda j:-j['created']) if j['project_id']==pid][:100]
            # The episode picker shows the whole project, independent of the open
            # history batch and the 100-row detail limit. Segment jobs never override it.
            latest={}
            for job in self.jobs.values():
                if job['project_id']!=pid or job.get('segment_id'):continue
                eid=job['episode_id']
                if eid not in latest or job['created']>latest[eid]['created']:
                    latest[eid]=job
            states={eid:job['status'] for eid,job in latest.items()}
            for b in batches:
                if b.get('planned'):continue
                for eid in b['episodes']:
                    if eid not in b['rows'] and latest.get(eid,{}).get('created',0)<b['created']:
                        states[eid]='PREPARING'
            return dict(jobs=out,batches=heads,batch=summary,episode_states=states)

    def submit_batch(self,body):
        pid=body.get('project_id');ids=body.get('episode_ids');uid=body.get('request_id');device=body.get('device','cpu')
        if not isinstance(pid,str) or not re.fullmatch(r'PRJ_[0-9a-f]{32}',pid) or device not in DEVICES:
            raise ValueError('项目或设备不正确。')
        if not isinstance(uid,str) or not UID.fullmatch(uid):raise ValueError('批次编号无效。')
        if not isinstance(ids,list) or not 1<=len(ids)<=500 or any(not isinstance(i,str) or not EP.fullmatch(i) for i in ids):
            raise ValueError('请勾选 1 到 500 集。')
        ids=sorted(set(ids),key=lambda e:int(e[2:]))
        with self.lock:
            existing=self.batches.get(uid)
            if existing:
                if (existing['pid'],existing['episodes'],existing['device'])!=(pid,ids,device):
                    raise ValueError('重复的批次编号与原请求不同。')
                return self.describe(existing)
            for b in reversed(self.batches.values()):
                if (b['pid'],b['episodes'],b['device'])==(pid,ids,device) and self.describe(b)['active']:
                    return self.describe(b)
            b=dict(id=uid,pid=pid,episodes=ids,device=device,created=time.time(),rows={},planned=False)
            self.save_batch(b)
            self.batches[uid]=b
            self.plan_queue.put(uid)
            return self.describe(b)

    def sources(self,pid,episodes):
        local=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        url=self.web+'/api/workbench/media/projects/'+pid+'/subtitle-sources?'+urllib.parse.urlencode({'episodes':','.join(episodes)})
        for attempt in range(3):
            try:
                with local.open(url,timeout=150) as response:
                    if response.url!=url:raise ValueError('成片地址异常。')
                    return json.loads(response.read())
            except (OSError,ValueError):
                if attempt==2:raise
                time.sleep(1.5+attempt)
    def planner(self):
        while True:
            bid=self.plan_queue.get()
            b=self.batches[bid]
            try:
                pending=[eid for eid in b['episodes'] if eid not in b['rows']]
                sources=self.sources(b['pid'],pending) if pending else {}
                for eid in pending:
                    item=sources.get(eid) or {}
                    try:
                        if item.get('kind')=='export':
                            j=self.submit(b['pid'],item.get('url'),b['device'],expected_episode=eid)
                        elif item.get('kind')=='parts':
                            j=self.submit(b['pid'],'',b['device'],expected_episode=eid,parts=item['parts'])
                        else:raise ValueError(item.get('reason') or '暂无可用成片')
                        result=dict(job_id=j['id'],kind=item['kind'])
                    except Exception as exc:
                        result=dict(message=str(exc)[:155] or '本集片源不可用。')
                    with self.lock:
                        b['rows'][eid]=result
                        self.save_batch(b)
            except Exception:
                logging.exception('无法查询所选集数')
                with self.lock:
                    for eid in b['episodes']:
                        b['rows'].setdefault(eid,dict(message='当前无法读取工作台成片，请重新提交本集。'))
            finally:
                with self.lock:
                    b['planned']=True
                    self.save_batch(b)
                self.plan_queue.task_done()
    def inputs(self,pid,eid,urls):
        if not isinstance(urls,list) or not urls:raise ValueError('缺少可合并的分段。')
        seen=set()
        ordered=[]
        for u in urls:
            path,digest,actual,segment=self.published_source(pid,u)
            if eid!=actual or not segment or segment in seen:raise ValueError('分段重复或与所选集数不一致。')
            seen.add(segment)
            ordered.append(dict(relative_path=path.relative_to(self.data).as_posix(),sha256=digest))
        key=parts_sha256(ordered)
        return ordered,key

    def submit(self,project_id,source_url,device='cpu',expected_episode=None,parts=None):
        if device not in DEVICES:raise ValueError('请先选择去字幕设备。')
        if parts is not None:
            _,digest=self.inputs(project_id,expected_episode,parts)
            manifest=digest
            episode=expected_episode
            segment=None
        else:
            _,digest,episode,segment,manifest=self.published_source(project_id,source_url,with_manifest=True)
            if expected_episode is not None and (expected_episode!=episode or segment):raise ValueError('整集成片与所选集数不符。')
        with self.lock:
            for job in sorted(self.jobs.values(),key=lambda j:-j['created']):
                if (job['project_id'],job['episode_id'],job.get('segment_id'))!=(project_id,episode,segment):continue
                if segment:
                    if (job['source_url'],job['source_sha256'])!=(source_url,digest):continue
                elif not same_episode_source(job,None if parts else digest,manifest):continue
                if job['status'] in WAITING:return self.public(job)
                if job['status']=='NO_SUBTITLES':return self.public(job)
                if job.get('requested_device','cpu')!=device:continue
                if job['status']=='SUCCEEDED' and Path(job['result']['path']).is_file():
                    return self.public(job)
                if job['status']=='FAILED':break
            job=dict(id=uuid.uuid4().hex,project_id=project_id,episode_id=episode,segment_id=segment,
                     source_url=source_url,source_sha256=digest,source_parts=parts,source_parts_sha256=manifest,
                     status='QUEUED',stage='scan',progress=0,
                     requested_device=device,message='等待去字幕扫描',created=time.time())
            self.persist(job)
            self.jobs[job['id']]=job
            self.pending.put(job['id'])
            return self.public(job)

    @contextmanager
    def local_input(self,job):
        from batch import Source
        if not job.get('source_parts'):
            path,digest,eid,segment=self.published_source(job['project_id'],job['source_url'])
            src=Source.read(path)
            if src.digest!=digest or digest!=job['source_sha256'] or (eid,segment)!=(job['episode_id'],job['segment_id']):
                raise ValueError('原片已变更，请重新选择。')
            yield src
            return
        self.update(job,True,stage='merge',message='正在本地无损拼接当前分段')
        parts,checksum=self.inputs(job['project_id'],job['episode_id'],job['source_parts'])
        if checksum!=job['source_sha256']:raise ValueError('分段已经改变。')
        # Reuse the running subtitle interpreter. The local media module resolves its own FFmpeg pair.
        root=Path(__file__).resolve().parents[1]
        media=(self.data/'media').resolve(strict=True)
        if media.parent!=self.data:raise ValueError('素材目录无效。')
        with tempfile.TemporaryDirectory(dir=media,prefix='.subtitle-join-') as tmp:
            folder=Path(tmp).resolve()
            if folder.parent!=media or not folder.name.startswith('.subtitle-join-'):raise ValueError('临时目录异常。')
            helper="""import sys,json
from pathlib import Path
sys.path.insert(0,str(Path.cwd()))
from backend.media_providers import concatenate
x=json.loads(sys.stdin.buffer.read())
result=concatenate(x['files'],x['output'],data_root=x['data'])
print(json.dumps(result,ensure_ascii=True))
"""
            packet=dict(files=parts,output=str(folder),data=str(self.data))
            p=subprocess.run([sys.executable,'-B','-I','-X','utf8','-c',helper],
                       input=json.dumps(packet).encode(),cwd=root,creationflags=subprocess.CREATE_NO_WINDOW,
                       capture_output=True,timeout=900)
            if p.returncode:raise ValueError('本地拼接工具无法读取当前分段。')
            result=json.loads(p.stdout)
            if result['status']!='SUCCEEDED':raise ValueError(result.get('error','本地拼接失败。'))
            out=result['outputs'][0]
            path=(self.data/out['relative_path']).resolve(strict=True)
            if path.parent!=folder:raise ValueError('临时合并位置不匹配。')
            src=Source.read(path)
            if src.digest!=out['sha256']:raise ValueError('临时成片校验失败。')
            yield src
