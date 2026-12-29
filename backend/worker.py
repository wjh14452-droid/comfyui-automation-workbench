"""R52-only durable text worker. Never starts from a web request."""
import argparse,copy,gc,inspect,json,os,re,sqlite3,threading,time,uuid
from concurrent.futures import ThreadPoolExecutor,wait,FIRST_COMPLETED
from pathlib import Path
from .job_capacity import independent_media, TEXT_SLOTS
from .h3_staged.memory_queue import managed_h3_endpoint, memory_wait_reason
from .engine import Engine,now
from .provider import make_provider,FixtureProvider,ProviderFailure,redact
from .store import FlowError, sqlite_busy
from .build_info import BUILD_ID, RELEASE

def order_pending_videos(candidates, priority_batch_jobs=frozenset()):
    """Order each project's video slots by episode/segment, preserving other slots."""
    ordered=sorted(candidates,key=lambda j:j.get('created_at',0))
    groups={}
    for index,job in enumerate(ordered):
        if job.get('status')=='QUEUED' and job.get('kind')=='media_video':
            groups.setdefault(job.get('project_id'),[]).append(index)
    def key(value):
        parts=re.split(r'(\d+)',str(value or ''))
        return tuple((0,int(part)) if part.isdigit() else (1,part.casefold()) for part in parts)
    for project_id, positions in groups.items():
        videos=sorted((ordered[i] for i in positions),key=lambda j:(
            (project_id, j.get('id')) not in priority_batch_jobs,
            not j.get('priority_in_project'),
            key(j.get('episode_id')),key(j.get('segment_id')),j.get('created_at',0)))
        for index,job in zip(positions,videos):ordered[index]=job
    return ordered

def _video_success_outstanding(db, project_id, batch):
    latest_published = {}
    recovered = set()
    failed = []
    missing = set(batch or ())
    # Only read compact receipts. A successful retry can be outside the named
    # batch, and a successful status query can deliver the original video.
    for job_id, kind, status, episode, segment, created, published, source in db.execute("""
            SELECT j.id, j.kind, j.status, json_extract(s.document,'$.episode_id'),
                   json_extract(s.document,'$.segment_id'), json_extract(s.document,'$.created_at'),
                   json_extract(s.document,'$.published'), json_extract(s.document,'$.source_job_id')
              FROM jobs j JOIN job_search_projection s ON s.job_id=j.id
             WHERE j.project_id=? AND j.status IN ('SUCCEEDED','FAILED','UNKNOWN','CANCELLED','NEEDS_USER_ACTION')
               AND (j.kind='media_video' OR (j.kind='media_poll' AND j.status='SUCCEEDED'))""", (project_id,)):
        if kind == 'media_poll':
            if published == 1:
                recovered.add(source)
            continue
        missing.discard(job_id)
        if status == 'SUCCEEDED' and published == 1:
            if episode and segment and type(created) in (int, float):
                key = (episode, segment)
                latest_published[key] = max(latest_published.get(key, float('-inf')), created)
        elif ((batch is not None and job_id in batch)
              or (batch is None and status in ('FAILED', 'CANCELLED', 'UNKNOWN'))):
            failed.append((job_id, episode, segment, created))
    return bool(missing) or any(
        job_id not in recovered and (type(created) not in (int, float)
                                     or latest_published.get((episode, segment), float('-inf')) <= created)
        for job_id, episode, segment, created in failed)


def apply_video_project_priorities(candidates, db, rules, *, priority_batch_jobs=None):
    """Apply user-set ordering only to video jobs, without preempting running work."""
    if not isinstance(rules, list):
        return candidates
    blocked = set()
    for rule in rules:
        if not isinstance(rule, dict) or rule.get('enabled') is not True:
            continue
        before, after = rule.get('before_project_id'), rule.get('after_project_id')
        if not isinstance(before, str) or not isinstance(after, str) or not before or not after or before == after:
            continue
        query = "SELECT 1 FROM jobs WHERE project_id=? AND kind='media_video' AND status IN ('QUEUED','RUNNING')"
        args = [before]
        batch = None
        if 'priority_batch_job_ids' in rule:
            ids = rule['priority_batch_job_ids']
            if not isinstance(ids, list):
                continue
            batch = {jid for jid in ids if isinstance(jid, str) and jid}
            if not batch:
                continue
            query += " AND id IN (SELECT value FROM json_each(?))"
            args.append(json.dumps(list(batch)))
        if db.execute(query + " LIMIT 1", args).fetchone():
            blocked.add(after)
            if batch and priority_batch_jobs is not None:
                priority_batch_jobs.update((before, jid) for jid in batch)
            continue
        if rule.get('require_success') is True and _video_success_outstanding(db, before, batch):
            blocked.add(after)
    return [j for j in candidates if not (j.get('kind') == 'media_video' and j.get('project_id') in blocked)]


PENDING_JOB_SQL = """
    SELECT j.id, j.status, j.project_id, j.kind,
           json_extract(s.document,'$.created_at') AS created_at,
           json_extract(s.document,'$.episode_id') AS episode_id,
           json_extract(s.document,'$.segment_id') AS segment_id,
           CASE WHEN j.kind='media_video' THEN json_extract(s.public_document,'$.priority_in_project')
                END AS priority_in_project,
           CASE WHEN j.kind='media_video' AND json_extract(s.public_document,'$.media_mode')='real'
                     AND json_extract(s.public_document,'$.provider_identity.protocol')='comfyui'
                THEN json_extract(s.public_document,'$.provider_identity.endpoint') END AS local_video_endpoint,
           CASE WHEN j.kind='media_video' THEN json_extract(s.public_document,'$.host_memory_resume_after')
                END AS host_memory_resume_after,
           CASE WHEN j.kind='media_video' THEN json_extract(s.public_document,'$.local_runtime_resume_after')
                END AS local_runtime_resume_after,
           CASE WHEN j.kind='video_prompts' THEN json_extract(s.public_document,'$.dialogue_supplement_expansion') END AS dialogue_supplement_expansion,
           CASE WHEN j.kind IN ('storyboard','video_prompts') THEN json_extract(s.public_document,'$.provider_identity.profile_id') END AS profile_id
    FROM jobs j JOIN job_search_projection s ON s.job_id=j.id WHERE j.status=?
"""


class Worker:
    def __init__(self,engine,provider=None,lease_seconds=15,heartbeat_interval=3,shutdown_file=None,hold_existing=False):
        self.engine=engine;self.store=engine.store;self.provider=provider or engine.provider;self.owner_id='R52W_'+uuid.uuid4().hex
        self.lease_seconds=lease_seconds;self.stop=threading.Event();self.file=None;self.thread=None;self.heartbeat_interval=heartbeat_interval
        self.wal_thread=None;self._wal_anchor=None
        self.shutdown_file=__import__('pathlib').Path(shutdown_file) if shutdown_file else None
        self.hold_existing=hold_existing;self.held_projects={}
        self.local_ready=True
        self.last_repair_sweep=None
        self.repair_sweep_future=None
    def acquire(self):
        if self.file:return self
        self.file=open(self.store.root/'R52-text-worker.lock','a+b');self.file.seek(0);self.file.write(b'0');self.file.flush();self.file.seek(0)
        try:
            if os.name=='nt':
                import msvcrt;msvcrt.locking(self.file.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl;fcntl.flock(self.file,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            self.file.close();self.file=None;raise FlowError('WORKER_ALREADY_RUNNING','该R52数据目录已有独立后台。',409)
        try:
            # Do not let a short connection close become the last-close WAL
            # checkpoint. The idle handle has no active transaction.
            self._wal_anchor=self.store.wal_keepalive()
            self._local_write(self._initialize_owner)
        except BaseException:
            self.close()
            raise
        self.thread=threading.Thread(target=self._heartbeat,daemon=True);self.thread.start()
        self.wal_thread=threading.Thread(target=self._wal_maintenance,name='R52-wal-checkpoint',daemon=True)
        self.wal_thread.start()
        return self

    def _initialize_owner(self):
        if self.hold_existing:
            # The isolated release path must not seize an in-flight request.
            with self.store.project_write(None):
                if self.store.connection.execute("SELECT 1 FROM jobs WHERE status='RUNNING' LIMIT 1").fetchone():
                    self.file.close();self.file=None
                    raise FlowError('WORKER_RUNNING_JOBS','仍有执行中的任务，安全模式不接管。',409)
                projects={r['project_id'] for r in self.store.connection.execute("SELECT DISTINCT project_id FROM jobs WHERE status='QUEUED'")}
                projects.update(f['project_id'] for f in self.store.state['workbench'].get('auto_flows',{}).values() if f.get('status') in ('ACTIVE','REVIEW'))
                from .response_repair import PENDING
                projects.update((self.store.state['workbench'].get(PENDING) or {}).values())
                self.held_projects={pid:self.engine.queue_state(pid).get('revision',0) for pid in projects}
        elif getattr(self,'restore_held',False):
            with self.store.read_context():
                db=self.store.connection
                previous=db.execute("SELECT json_extract(value,'$.worker_runtime.held_projects') FROM meta WHERE key='workbench'").fetchone()
                record=db.execute("SELECT value FROM meta WHERE key='controls'").fetchone()
                controls=json.loads(record[0]) if record else {}
                self.held_projects={pid:revision for pid,revision in json.loads((previous[0] if previous else None) or '{}').items()
                                    if controls.get(pid,{}).get('revision',0)==revision}
        self.store.set_owner(self.owner_id,os.getpid(),self.lease_seconds)
        runtime={'build_id':BUILD_ID,'release':RELEASE,'owner_id':self.owner_id,'role':'R52-worker','policy':getattr(self.provider,'execution_policy','fixture' if isinstance(self.provider,FixtureProvider) else 'injected_fixture'),'pid':os.getpid(),'started_at':now(),'held_projects':copy.deepcopy(self.held_projects)}
        with self.store._short_write() as db:
            db.execute("UPDATE meta SET value=json_set(value,'$.worker_runtime',json(?)) WHERE key='workbench'",(json.dumps(runtime,ensure_ascii=False),))
            if getattr(self.store.lock.local,'depth',0):self.store.state['workbench']['worker_runtime']=runtime
        self._recover()
    def _diagnostic(self, phase, exc):
        import logging
        logging.getLogger('r52.worker').error('worker phase=%s exception=%s sqlite_code=%s sqlite_name=%s message=%s',
            phase,type(exc).__name__,getattr(exc,'sqlite_errorcode',None),getattr(exc,'sqlite_errorname',None),redact(str(exc)))

    def _heartbeat(self):
        readonly_failures=0
        while not self.stop.wait(self.heartbeat_interval):
            try:
                self.store.heartbeat(self.owner_id,self.lease_seconds)
                readonly_failures=0
            except sqlite3.OperationalError as exc:
                code=getattr(exc,'sqlite_errorcode',0) & 255
                if sqlite_busy(exc):
                    continue
                # Each heartbeat opens a fresh SQLite connection. Retry a
                # transient read-only condition locally without resending jobs.
                if code==sqlite3.SQLITE_READONLY or 'readonly database' in str(exc).lower():
                    readonly_failures+=1
                    if readonly_failures in (1,10):self._diagnostic('heartbeat',exc)
                    if readonly_failures<10:continue
                else:self._diagnostic('heartbeat',exc)
                self.stop.set();return
            except MemoryError as exc:
                self._diagnostic('heartbeat_memory',exc)
                continue
            except Exception as exc:
                self._diagnostic('heartbeat',exc);self.stop.set();return
    def _wal_maintenance(self):
        from .maintenance import active
        from .project_delete import cleanup_step
        next_checkpoint = time.monotonic()+30
        while not self.stop.wait(4):
            if active(self.store.root):continue
            if time.monotonic()>=next_checkpoint:
                try:self.store.checkpoint_wal_passive()
                except (sqlite3.Error,OSError) as exc:
                    if not sqlite_busy(exc):self._diagnostic('wal_checkpoint',exc)
                next_checkpoint = time.monotonic()+30
            try:
                with self.store.read_context():
                    paused = self.store.connection.execute(
                        "SELECT json_extract(value,'$._global.paused') FROM meta WHERE key='controls'"
                    ).fetchone()
                if not (paused and paused[0]):
                    cleanup_step(self.store, self.owner_id)
            except Exception as exc:
                if not sqlite_busy(exc):self._diagnostic('project_cleanup',exc)

    def _local_write(self, operation, *args, **kwargs):
        for attempt in range(3):
            try:
                return operation(*args,**kwargs)
            except sqlite3.OperationalError as exc:
                if not sqlite_busy(exc) or attempt==2:raise
                time.sleep(.1*(attempt+1))

    def _recover(self, ids=None):
        pending=[];media_pending=[]
        if ids is None and not getattr(self.store.lock.local,'depth',0):
            with self.store.read_context():
                if not self.store.connection.execute("SELECT 1 FROM jobs WHERE status='RUNNING' LIMIT 1").fetchone():return
        with self.store.project_write(None):
            self.store.load_scoped_jobs(ids=ids,statuses=('RUNNING',))
            for j in self.store.state['jobs'].values():
                if j['status']!='RUNNING':continue
                if ids is not None and j.get('owner_id')!=self.owner_id:continue
                evidence=self.store.journal_snapshot(j['id'])
                terminal=evidence['terminal']
                sent=self.store.connection.execute('SELECT started_at,physical FROM dispatches WHERE job_id=?',(j['id'],)).fetchone()
                if j['kind'] in ('media_image','media_video','media_export','media_poll'):
                    if terminal:
                        j['owner_id']=self.owner_id;media_pending.append(copy.deepcopy(j))
                    elif j['kind']=='media_export' and sent and not sent['physical']:
                        # Local FFmpeg can continue without a second dispatch
                        # reservation or a physical provider call.
                        j.update(status='QUEUED',stage='queued',owner_id=None,lease_until=None)
                    elif sent and sent['started_at'] is not None:
                        original_id=j.get('provider_request_id') or j.get('request',{}).get('provider_request_id')
                        # A staged H3 job may have advanced from preparation to a durable
                        # AV checkpoint or a decode retry after the last job snapshot.
                        for event in self.store.connection.execute("SELECT payload,created_at FROM provider_events WHERE job_id=? AND kind IN ('provider_submitted','provider_state','local_h3_submission_intent','local_h3_bundle_receipt') ORDER BY event_id DESC",(j['id'],)):
                            receipt=json.loads(event['payload'])
                            reference=receipt.get('provider_request_id')
                            if not reference:continue
                            if (j['kind']=='media_video' and receipt.get('protocol')=='comfyui_h3_two_stage'
                                    and receipt.get('stage') in ('prepare','sample','decode')):
                                j['resume_local_receipt']={**receipt,'accepted_at':event['created_at']}
                            if (j['kind']=='media_video' and receipt.get('protocol')=='comfyui_h3_two_stage'
                                    and receipt.get('stage')=='prepare' and (not j.get('resume_h3_memory') or
                                    (j.get('resume_h3_memory') or {}).get('provider_request_id')!=reference)):
                                # Resume only the unstarted work after the checked local preparation.
                                # The staged runner rechecks owner, request signature and checkpoint.
                                original_id=reference
                                j.pop('resume_h3_memory',None)
                                j['resume_prepared_h3']=reference
                            elif (j['kind']=='media_video' and receipt.get('protocol')=='comfyui_h3_two_stage'
                                    and receipt.get('av_checkpoint') is True and receipt.get('stage') in ('sample','decode')):
                                original_id=reference
                                j.pop('resume_prepared_h3',None)
                                j['resume_h3_memory']={'provider_request_id':reference,'from_checkpoint':True}
                            original_id=original_id or reference
                            break
                        if original_id:
                            j['provider_request_id']=original_id
                        if (original_id and j.get('media_mode')=='real' and
                                j.get('provider_identity',{}).get('protocol') in ('comfyui','minimax-h3')):
                            # Keep the original task's queue position and dispatch record.
                            j.update(status='QUEUED',stage='queued',owner_id=None,lease_until=None,
                                     recover_provider_result=True)
                        else:
                            j.update(status='UNKNOWN',stage='worker_interrupted',finished_at=now(),
                                     error='媒体请求已发送但结果未决；保留原任务，不自动重发。',lease_until=None)
                    else:
                        j.update(status='QUEUED',stage='queued',owner_id=None,lease_until=None)
                    continue
                if terminal:
                    j['owner_id']=self.owner_id;pending.append((j['id'],terminal))
                elif sent and sent['started_at'] is not None:
                    from .storyboard_binding_codec import restore
                    evidence['raw']=restore(j.get('request') or {},evidence['raw'])
                    j.update(status='UNKNOWN',stage='worker_interrupted',finished_at=now(),error='后台中断后发送结果未决；保留回执，禁止自动重发。',raw=evidence['raw'],usage=evidence['usage'],artifacts={'transport_raw':evidence['wire']},raw_available=bool(evidence['raw'] or evidence['wire']),lease_until=None)
                else:
                    # A reserved INTENT may already exist. It is safe to reuse only before dispatch_started.
                    j.update(status='QUEUED',stage='queued',owner_id=None,lease_until=None)
            self.store.save()
        for job in media_pending:
            from .media import MediaService
            try:
                MediaService(self.engine).run_job(job,self.owner_id)
            except Exception as exc:
                if sqlite_busy(exc):raise
                self._local_write(self._mark_worker_error,job,exc)
        for jid,t in pending:
            p=t['payload'];error=ProviderFailure(p.get('message','已保留失败回执。'),unknown=p.get('unknown',False),raw=p.get('raw',''),usage=p.get('usage'),artifacts=p.get('artifacts'),needs_action=p.get('needs_action',False)) if t['kind']=='terminal_error' else None
            try:
                self._local_write(self.engine.finish_job,jid,self.owner_id,p if error is None else None,error)
            except Exception as exc:
                if sqlite_busy(exc):raise
                self._local_write(self._mark_worker_error,{'id':jid},exc)

    def _claim_jobs(self,active_jobs=(),export_available=True):
        self.acquire()
        from .auto_workflow import AutoWorkflow
        from .maintenance import active
        if active(self.store.root):return []
        if self.held_projects:self._release_held_projects()
        texts=[j for j in active_jobs if not j['kind'].startswith('media_')]
        flow_ids=self._eligible_flow_ids() if self._text_capacity(texts) else []
        auto=AutoWorkflow(self.engine)
        for flow_id in flow_ids:
            try:
                auto.advance(flow_id)
            except Exception as exc:
                if sqlite_busy(exc):raise
                # Keep unrelated projects and the queue available on coordinator errors.
                with self.store.project_write(None):
                    flow = self.store.state['workbench'].get('auto_flows', {}).get(flow_id)
                    if flow and flow.get('status') == 'ACTIVE':
                        from .flow_diagnostics import coordinator_error, coordinator_message
                        diagnostic = coordinator_error(exc, flow, BUILD_ID)
                        flow.update(status='PAUSED', error=coordinator_message(diagnostic), last_coordinator_error=diagnostic)
                        self.store.save()
                        print('R52_AUTO_FLOW_ERROR '+json.dumps(diagnostic, ensure_ascii=False), flush=True)
        # Ranking and dependency history can be expensive. Do them in a
        # WAL read snapshot, never in the writer/heartbeat critical section.
        with self.store.read_context():
            if active(self.store.root):return []
            db=self.store.connection
            control_raw=self._dispatch_policy_snapshot(db)
            controls=json.loads(control_raw[0] or '{}')
            self.store.state['workbench']={'text_interfaces':json.loads(control_raw[3] or '{}')}
            if controls.get('_global',{}).get('paused'):return []
            candidates=self._pending_admission(db,controls,json.loads(control_raw[1] or '[]'),
                                                account_flows=json.loads(control_raw[4] or '{}'))
            selected=[];peers=list(active_jobs)
            for j in candidates:
                if j['kind']=='media_export':
                    if export_available:
                        selected.append(j['id']);export_available=False
                elif self._can_run_with(j,peers):
                    selected.append(j['id']);peers.append(j)
                if len(peers)>=TEXT_SLOTS+1 and not export_available:break
        if not selected:return []
        # Reconfirm the tiny admission guards before the atomic claim. Nothing
        # deserializes or rewrites a full project/flow inside this transaction.
        claimed=[]
        with self.store._short_write() as db:
            if active(self.store.root) or self._dispatch_policy_snapshot(db)!=control_raw:return []
            current=db.execute('SELECT owner_id FROM worker_owner WHERE singleton=1').fetchone()
            if not current or current[0]!=self.owner_id:return []
            started=now();lease_until=started+self.lease_seconds
            for jid in selected:
                hit=db.execute("""UPDATE jobs SET status='RUNNING',owner_id=?,lease_until=?,
                    document=json_set(document,'$.status','RUNNING','$.owner_id',?,'$.lease_until',?,
                      '$.stage',CASE WHEN json_extract(document,'$.recover_provider_result')=1
                            THEN 'recovering_original' ELSE 'provider' END,
                      '$.started_at',CASE WHEN json_extract(document,'$.recover_provider_result')=1
                            THEN coalesce(nullif(json_extract(document,'$.started_at'),0),?) ELSE ? END)
                    WHERE id=? AND status='QUEUED'""",
                    (self.owner_id,lease_until,self.owner_id,lease_until,started,started,jid))
                if hit.rowcount:claimed.append(jid)
        if not claimed:return []
        with self.store.read_context():
            docs={row['id']:self.store.decode_job(row) for row in self.store.connection.execute(
                self.store.JOB_SELECT+' WHERE j.id IN ('+','.join('?' for _ in claimed)+')',claimed)}
        return [docs[jid] for jid in claimed if jid in docs and docs[jid]['owner_id']==self.owner_id]

    @staticmethod
    def _dispatch_policy_snapshot(db):
        from .continuous_text import POLICY
        controls=db.execute("SELECT value FROM meta WHERE key='controls'").fetchone()
        settings=db.execute("""SELECT json_extract(value,'$.video_project_priority_rules'),
                         json_extract(value,'$.text_interfaces'),
                         CASE WHEN instr(value,'"PAUSED"') THEN
                          (SELECT json_group_object(f.key,json_object('status','PAUSED',
                                   'account_hold',json_extract(f.value,'$.account_hold.category'),
                                   'run_policy',json_extract(f.value,'$.run_policy'),
                                   'job_id',json_extract(f.value,'$.job_id'),'job_ids',json_extract(f.value,'$.job_ids')))
                           FROM json_each(meta.value,'$.auto_flows') f
                           WHERE json_extract(f.value,'$.status')='PAUSED'
                             AND (json_extract(f.value,'$.account_hold.category') IS NOT NULL
                                  OR json_extract(f.value,'$.run_policy')=?)) END
                         FROM meta WHERE key='workbench'""",(POLICY,)).fetchone()
        last=db.execute('SELECT max(rowid) FROM jobs').fetchone()[0]
        return (controls[0] if controls else None,settings[0] if settings else None,last,settings[1] if settings else None,settings[2] if settings else None)

    def _release_held_projects(self):
        # A deliberate pause/resume releases that project only.
        with self.store.project_write(None):
            controls=self.store.state['controls']
            runtime=self.store.state['workbench'].get('worker_runtime',{})
            held={pid:revision for pid,revision in self.held_projects.items()
                  if controls.get(pid,{}).get('revision',0)==revision}
            if runtime.get('owner_id')==self.owner_id and runtime.get('held_projects')!=held:
                runtime['held_projects']=copy.deepcopy(held);self.store.save()
        self.held_projects=held

    def _eligible_flow_ids(self):
        with self.store.read_context():
            db=self.store.connection
            control_row=db.execute("SELECT value FROM meta WHERE key='controls'").fetchone()
            flow_row=db.execute("SELECT json_extract(value,'$.auto_flows') FROM meta WHERE key='workbench'").fetchone()
        controls=json.loads(control_row[0] if control_row else '{}')
        flows=json.loads(flow_row[0] or '{}') if flow_row else {}
        return [f['id'] for f in flows.values() if f.get('status') in ('ACTIVE','REVIEW') and self._eligible_project(f['project_id'],controls)]

    def _pending_admission(self, db, controls, rules, blocked=None, rows=None, account_flows=None):
        """Read the same eligible order for dispatch and read-only queue inspection."""
        if rows is None:rows=db.execute(PENDING_JOB_SQL, ('QUEUED',))
        from .text_provider_state import held_ids
        # Dispatch and diagnostics pass the same pre-read policy. Pure
        # priority calculations need no account/flow table or extra I/O.
        on_hold=held_ids(account_flows or {})
        candidates=[]
        for row in rows:
            pid=row['project_id']
            if row['id'] in on_hold:
                if blocked is not None:
                    account=any(f.get('account_hold') and (row['id']==f.get('job_id') or row['id'] in (f.get('job_ids') or ()))
                                for f in (account_flows or {}).values())
                    blocked[row['id']]='text_account_paused' if account else 'text_flow_paused'
                continue
            if self._eligible_project(pid,controls):
                candidates.append(dict(row))
            elif blocked is not None:
                blocked[row['id']]='startup_hold' if pid in self.held_projects else 'project_paused'
        priority_batch_jobs=set()
        prioritized=apply_video_project_priorities(candidates,db,rules,priority_batch_jobs=priority_batch_jobs)
        prioritized=order_pending_videos(prioritized, priority_batch_jobs)
        if blocked is not None:
            kept={row['id'] for row in prioritized}
            blocked.update((row['id'],'project_priority_wait') for row in candidates if row['id'] not in kept)
        endpoint = managed_h3_endpoint(self.store.root)
        local = [row for row in prioritized if endpoint and row.get('local_video_endpoint') == endpoint]
        at = now()
        service_wait = not self.local_ready or any((row.get('local_runtime_resume_after') or 0)>at for row in local)
        memory_wait = local and (any((row.get('host_memory_resume_after') or 0)>at for row in local)
                                 or memory_wait_reason())
        eligible=[]
        for row in prioritized:
            if endpoint and row.get('local_video_endpoint')==endpoint and service_wait:
                if blocked is not None:blocked[row['id']]='waiting_local_runtime'
            elif memory_wait and row.get('local_video_endpoint') == endpoint:
                if blocked is not None:blocked[row['id']]='waiting_host_memory'
            else:
                eligible.append(row)
        eligible.sort(key=lambda row:not row.get('dialogue_supplement_expansion'))
        return eligible

    def _eligible_project(self,pid,controls):
        return (pid not in self.held_projects and not controls.get('_global',{}).get('paused')
                and not controls.get(pid,{}).get('paused'))

    def _text_capacity(self,active,candidate=None):
        if not active:return True
        if len(active)>=TEXT_SLOTS:return False
        if any(item['kind'] not in ('storyboard','video_prompts') for item in active):
            return False
        jobs=active if candidate is None else [*active,candidate]
        profiles={j.get('profile_id') or (j.get('provider_identity') or {}).get('profile_id') for j in jobs}
        return all(len(active)<self.engine.storyboard_parallel_limit(profile) for profile in profiles)

    def _can_run_with(self,job,peers):
        media = job['kind'].startswith('media_')
        same_lane = [peer for peer in peers if peer['kind'].startswith('media_') == media]
        if media and same_lane:
            return False
        if not media and not self._text_capacity(same_lane,job):
            return False
        return all(self._compatible_pair(job, peer) for peer in peers)

    def _compatible_pair(self,job,peer):
        if independent_media(job,peer) or independent_media(peer,job):
            return True
        from .dialogue_supplement import PROJECT_ID, CHANGED, unaffected_video
        for expansion, video in ((job, peer), (peer, job)):
            if (expansion.get('dialogue_supplement_expansion') and expansion.get('kind') == 'video_prompts'
                    and expansion.get('project_id') == PROJECT_ID and expansion.get('episode_id') in CHANGED
                    and unaffected_video(video, expansion['episode_id'])):
                return True
        episode_kinds=('storyboard','video_prompts','restricted_rewrite')
        if job['kind'] not in episode_kinds or peer['kind'] not in episode_kinds:return False
        if job['project_id']!=peer['project_id']:return peer['kind']==job['kind']
        # The engine admits distinct episodes under the same input fingerprint.
        # A published plan can be expanded while another episode is being shot.
        return bool(job.get('episode_id') and peer.get('episode_id') and job['episode_id']!=peer['episode_id'])

    def _sweep_response_repairs(self, executor=None):
        if self.repair_sweep_future and not self.repair_sweep_future.done():
            return
        tick=time.monotonic()
        if self.last_repair_sweep is not None and tick-self.last_repair_sweep<60:
            return
        self.last_repair_sweep=tick
        if executor is None:
            self._run_response_repair_sweep()
        else:
            self.repair_sweep_future=executor.submit(self._run_response_repair_sweep)

    def _run_response_repair_sweep(self):
        from .response_repair import sweep
        from .maintenance import active
        try:
            def stopping():
                return self.stop.is_set() or bool(self.shutdown_file and self.shutdown_file.exists())
            if not stopping() and not active(self.store.root):
                sweep(self.engine,should_stop=stopping)
        except Exception as exc:
            self._diagnostic('response_repair_sweep',exc)

    def run_once(self):
        self.acquire()
        self._sweep_response_repairs()
        jobs=self._claim_jobs()
        if not jobs:return False
        if len(jobs)==1:self._execute_job(jobs[0])
        else:
            with ThreadPoolExecutor(max_workers=len(jobs),thread_name_prefix='R52-episode') as pool:
                list(pool.map(self._execute_job,jobs))
        return True

    def _scheduling_signature(self):
        """Cheap change detector; don't hydrate every historical job when idle."""
        from .maintenance import active
        with self.store.read_context():
            db=self.store.connection
            controls=db.execute("SELECT value FROM meta WHERE key='controls'").fetchone()
            workbench=db.execute("SELECT json_extract(value,'$.revision'),json_extract(value,'$.auto_flows'),json_extract(value,'$.text_interfaces'),json_extract(value,'$.video_project_priority_rules') FROM meta WHERE key='workbench'").fetchone()
            pending=tuple(tuple(row) for row in db.execute("SELECT id,status,owner_id,project_id FROM jobs WHERE status IN ('QUEUED','RUNNING') ORDER BY id"))
            projects=tuple(tuple(row) for row in db.execute('SELECT id,version FROM projects ORDER BY id'))
            control_json = controls[0] if controls else None
            endpoint = managed_h3_endpoint(self.store.root) if pending else None
            local = db.execute(
                '''SELECT count(*), max(json_extract(s.public_document,'$.host_memory_resume_after')),max(json_extract(s.public_document,'$.local_runtime_resume_after'))
                FROM jobs j JOIN job_search_projection s ON s.job_id=j.id
                WHERE j.status='QUEUED' AND j.kind='media_video' AND json_extract(s.public_document,'$.media_mode')='real'
                AND json_extract(s.public_document,'$.provider_identity.protocol')='comfyui'
                AND json_extract(s.public_document,'$.provider_identity.endpoint')=?''', (endpoint,)
            ).fetchone() if endpoint else (0,None,None)
            waiting_memory = bool(local[0] and ((local[1] or 0)>now() or memory_wait_reason()))
            return (control_json, tuple(workbench) if workbench else (), pending, projects,
                    active(self.store.root), waiting_memory, bool((local[2] or 0)>now()))

    @staticmethod
    def _may_have_work(signature,held_projects=None):
        if signature[4]:return False
        try:
            controls=json.loads(signature[0] or '{}')
            if controls.get('_global',{}).get('paused'):return False
            held=held_projects or {}
            # A revision change deliberately releases a held project and must
            # still trigger the normal coordinator to persist that change.
            if any(controls.get(pid,{}).get('revision',0)!=revision for pid,revision in held.items()):return True
            from .text_provider_state import held_ids
            flows=json.loads(signature[1][1] or '{}') if signature[1] else {}
            on_hold=held_ids(flows)
            if any(status=='QUEUED' and jid not in on_hold and pid not in held and not controls.get(pid,{}).get('paused') for jid,status,_,pid in signature[2]):return True
            return any(f.get('status') in ('ACTIVE','REVIEW') and f.get('project_id') not in held and not controls.get(f.get('project_id'),{}).get('paused') for f in flows.values())
        except (ValueError,TypeError,KeyError,AttributeError):return True

    def _execute_job(self,job):
        from .verbatim_draft import LEGACY_DRAFT_JOBS
        from .production_localization import is_job as production_translation
        if job['kind'] in LEGACY_DRAFT_JOBS and not production_translation(job) and not (job.get('request') or {}).get('bilingual_selection_only'):
            self._local_write(self.engine.finish_legacy_draft_locally,job['project_id'],job['id'],self.owner_id)
            return True
        if job['kind'] in ('media_image','media_video','media_export','media_poll'):
            try:
                from .media import MediaService
                MediaService(self.engine).run_job(job,self.owner_id)
            except Exception as exc:
                if sqlite_busy(exc) or self.store.journal_snapshot(job['id'])['terminal']:raise
                self._local_write(self._mark_worker_error,job,exc)
            return True
        from .storyboard_cut_points import INLINE_CUTS
        from .storyboard_wire_ownership import FIELD_PATCHES
        contract=job['request'].get('patch_contract')
        if job['kind']=='storyboard' and (contract or job.get('auto_repair_of_job_id')
                or (str(job.get('request_id','')).startswith('auto:') and ':full' in str(job.get('request_id','')))):
            from .storyboard_repair import bounded_repair
            if not bounded_repair(job['request']):
                issue=ProviderFailure('整集自动返修已停用；原回执已保留，未发送请求。',
                    artifacts={'diagnostic':{'category':'legacy_storyboard_repair_unsent'
                        if job.get('auto_repair_of_job_id') else 'unbounded_storyboard_repair_unsent'}})
                self._local_write(self.engine.finish_job,job['id'],self.owner_id,error=issue)
                return True
        if (job['kind'] == 'storyboard' and contract and contract not in FIELD_PATCHES
                and not job['request'].get(INLINE_CUTS)):
            issue = ProviderFailure('旧分镜返修协议已失效，保留任务和回执，由当前规则重新准备。未发送请求。',
                                    artifacts={'diagnostic':{'category':'legacy_storyboard_repair_unsent'}})
            self._local_write(self.engine.finish_job, job['id'], self.owner_id, error=issue)
            return True
        jid=job['id'];terminal=None
        if job['kind']=='plan_catalog' and job.get('catalog_reconcile'):
            from .scene_resolution import validated as validated_gaps
            derived=validated_gaps(self.engine,job)
            if derived:
                self._apply_terminal(jid,derived)
                return True
        if job['kind']=='plan_rel_batch' and job['request'].get('relationship_scene_patch'):
            from .verified_looks import validated
            derived=validated(self.engine,job)
            if derived:
                self._apply_terminal(jid,derived)
                return True
        def sink(kind,payload):
            nonlocal terminal
            payload=redact(payload)
            if kind=='terminal':terminal=payload
            self._local_write(self.store.append_event,jid,self.owner_id,kind,payload)
        # Only the dispatch reservation is needed here; loading every project
        # and historical job would delay each request before it reaches the API.
        with self.store.read_context():
            exists=self.store.connection.execute('SELECT 1 FROM dispatches WHERE job_id=?',(jid,)).fetchone()
        if not exists:sink('dispatch_intent',{'provider_identity':job.get('provider_identity',{}),'request_sha256':__import__('hashlib').sha256(json.dumps(job['request'],sort_keys=True,ensure_ascii=False).encode()).hexdigest()})
        try:
            if isinstance(self.provider,FixtureProvider) and job.get('provider_identity',{}).get('mode') not in (None,'fixture'):raise ProviderFailure('任务配置与离线后台不一致；未发送。',needs_action=True)
            if 'event_sink' in inspect.signature(self.provider.dispatch).parameters:result=self.provider.dispatch(job['request'],event_sink=sink)
            else:sink('dispatch_started',{'physical':False,'provider':'injected_fixture'});result=self.provider.dispatch(job['request'])
        except Exception as exc:
            # A provider can wrap a failed local terminal write as its own
            # error. Use the completed response still in memory.
            if terminal is not None:
                self._apply_terminal(jid,terminal)
                return True
            if sqlite_busy(exc):raise
            err=exc if isinstance(exc,ProviderFailure) else ProviderFailure('后台执行中断；无自动重试。',unknown=True)
            ev=self.store.journal_snapshot(jid)
            if ev['terminal'] and ev['terminal']['kind']=='terminal':
                self._local_write(self.engine.finish_job,jid,self.owner_id,result=ev['terminal']['payload'])
            else:
                if not ev['terminal']:sink('terminal_error',{'message':str(err),'unknown':err.unknown,'needs_action':err.needs_action,'raw':err.raw or ev['raw'],'usage':err.usage or ev['usage'],'artifacts':{**err.artifacts,'transport_raw':ev['wire']}})
                self._local_write(self.engine.finish_job,jid,self.owner_id,error=err)
        else:
            if terminal is None:self._apply_terminal(jid,redact(result))
            else:self._local_write(self.engine.finish_job,jid,self.owner_id,result=result)
        return True

    def _apply_terminal(self,jid,result):
        try:
            with self.store.read_context():
                terminal=self.store.connection.execute('SELECT 1 FROM provider_terminal WHERE job_id=?',(jid,)).fetchone()
            if not terminal:self._local_write(self.store.append_event,jid,self.owner_id,'terminal',result)
            self._local_write(self.engine.finish_job,jid,self.owner_id,result=result)
        except sqlite3.OperationalError as exc:
            if sqlite_busy(exc):exc.retained_result=result
            raise

    def _mark_worker_error(self,job,exc):
        jid=job['id']
        with self.store.project_write(None):
            self.store.load_scoped_jobs(ids=[jid],statuses=('RUNNING',))
            current=self.store.state['jobs'].get(jid)
            if not current or current.get('owner_id')!=self.owner_id:return
            sent=self.store.connection.execute('SELECT started_at FROM dispatches WHERE job_id=?',(jid,)).fetchone()
            evidence=self.store.journal_snapshot(jid)
            from .storyboard_binding_codec import restore
            evidence['raw']=restore(current.get('request') or {},evidence['raw'])
            current.update(status='UNKNOWN' if sent and sent['started_at'] is not None else 'FAILED',
                           stage='worker_error',error='后台未能应用任务结果，已保留原记录。'+type(exc).__name__,
                           raw=evidence['raw'],usage=evidence['usage'],raw_available=bool(evidence['raw'] or evidence['wire']),
                           finished_at=now(),lease_until=None)
            self.store.save()

    def serve(self,poll_interval=.2):
        self.acquire()
        from .local_runtime import LocalRuntime, read_config, _owner
        local=LocalRuntime(self.store.root);next_local=0.;next_release=0.
        # Fill only configured slots. The next eligible episode can
        # start as soon as one finishes, while unrelated stages remain serial.
        inflight={};unsettled={};next_claim=0.0;last_signature=None
        with (ThreadPoolExecutor(max_workers=TEXT_SLOTS,thread_name_prefix='R52-episode') as pool,
              ThreadPoolExecutor(max_workers=1,thread_name_prefix='R52-media') as media_pool,
              ThreadPoolExecutor(max_workers=1,thread_name_prefix='R52-response-repair') as repair_pool,
              ThreadPoolExecutor(max_workers=1,thread_name_prefix='R52-export') as exports):
            while not self.stop.is_set():
                if self.shutdown_file and self.shutdown_file.exists():break
                self._sweep_response_repairs(repair_pool)
                if time.monotonic()>=next_local and getattr(self.provider,'execution_policy','fixture')!='fixture':
                    try:
                        local.ensure_started()
                        cfg=read_config(self.store.root)
                        self.local_ready=not cfg.get('enabled') or _owner(self.store.root,cfg)
                    except (OSError,ValueError,KeyError):
                        self.local_ready=False
                    next_local=time.monotonic()+(10 if self.local_ready else 2)
                completed=[f for f in inflight if f.done()]
                for future in completed:
                    finished=inflight.pop(future)
                    try:
                        future.result()
                    except Exception as exc:
                        unsettled[finished['id']]=(finished,exc)
                for jid,(job,exc) in list(unsettled.items()):
                    try:
                        if sqlite_busy(exc) and hasattr(exc,'retained_media_result'):
                            from .media import MediaService
                            MediaService(self.engine)._publish_media_result(job, self.owner_id, exc.retained_media_result)
                        elif sqlite_busy(exc) and hasattr(exc,'retained_result'):
                            self._apply_terminal(jid,exc.retained_result)
                        elif sqlite_busy(exc):
                            self._recover(ids=[jid])
                        else:
                            self._mark_worker_error(job,exc)
                    except sqlite3.OperationalError as db_error:
                        if not sqlite_busy(db_error):raise
                    else:
                        unsettled.pop(jid)
                if completed:next_claim=0.0
                if time.monotonic()>=next_release:
                    try:
                        with self.store.read_context():
                            active=self.store.connection.execute("SELECT 1 FROM jobs WHERE kind IN ('media_image','media_video','media_poll') AND status='RUNNING' LIMIT 1").fetchone()
                        local.release_when_idle(bool(active))
                    except sqlite3.OperationalError as exc:
                        if not sqlite_busy(exc):raise
                    next_release=time.monotonic()+2
                active_jobs=[*inflight.values(),*(job for job,_ in unsettled.values())]
                active_compute=tuple(job for job in active_jobs if job['kind']!='media_export')
                export_available=len(active_compute)==len(active_jobs)
                if (len(active_compute)<TEXT_SLOTS+1 or export_available) and time.monotonic()>=next_claim:
                    jobs=[]
                    try:
                        signature=(*self._scheduling_signature(),self.local_ready)
                        flows=json.loads(signature[1][1] or '{}') if signature[1] else {}
                        retry_due=any(f.get('status') in ('ACTIVE','REVIEW') and any(t<=time.time() for t in f.get('service_retry_deadlines',{}).values()) for f in flows.values())
                        if (completed or signature!=last_signature or retry_due) and self._may_have_work(signature,self.held_projects):
                            jobs=self._claim_jobs(active_compute,export_available)
                            for job in jobs:
                                executor=pool
                                if job['kind'].startswith('media_'):
                                    executor=exports if job['kind']=='media_export' else media_pool
                                inflight[executor.submit(self._execute_job,job)]=job
                        # A task submitted during the scan still triggers the next scan.
                        last_signature=signature
                    except MemoryError as exc:
                        self._diagnostic('scheduling_memory',exc)
                        last_signature=None
                        gc.collect()
                        next_claim=time.monotonic()+10
                        continue
                    except sqlite3.OperationalError as exc:
                        if not sqlite_busy(exc):raise
                        last_signature=None
                    next_claim=time.monotonic()+(0.2 if jobs else max(1.0,poll_interval))
                if inflight:wait(tuple(inflight),timeout=poll_interval,return_when=FIRST_COMPLETED)
                else:self.stop.wait(poll_interval)
    def close(self):
        self.stop.set()
        if self.thread:self.thread.join(5)
        if self.wal_thread:self.wal_thread.join(1)
        if self.file:
            try:
                with self.store._short_write() as db:
                    db.execute('DELETE FROM worker_owner WHERE owner_id=?',(self.owner_id,))
                    db.execute("UPDATE meta SET value=json_remove(value,'$.worker_runtime') WHERE key='workbench' AND json_extract(value,'$.worker_runtime.owner_id')=?",(self.owner_id,))
                    if getattr(self.store.lock.local,'depth',0) and self.store.state['workbench'].get('worker_runtime',{}).get('owner_id')==self.owner_id:self.store.state['workbench'].pop('worker_runtime',None)
            except sqlite3.Error as exc:
                self._diagnostic('shutdown',exc)
            finally:
                self.file.close();self.file=None
        if self._wal_anchor is not None:
            self._wal_anchor.close();self._wal_anchor=None

    def __enter__(self):return self.acquire()
    def __exit__(self,*args):self.close()

def main():
    p=argparse.ArgumentParser();p.add_argument('--data-dir',required=True);p.add_argument('--provider',choices=('configured','managed'),default='managed');p.add_argument('--once',action='store_true');p.add_argument('--fixture-delay',type=float,default=0,help=argparse.SUPPRESS);p.add_argument('--shutdown-file');p.add_argument('--hold-existing',action='store_true');p.add_argument('--restore-held',action='store_true');args=p.parse_args()
    provider=make_provider(args.provider,fixture_delay=args.fixture_delay);engine=Engine(args.data_dir,provider=provider,seed=False)
    if args.provider in ('configured','managed'):
        from .domains import DomainService
        DomainService(engine)
    worker=Worker(engine,shutdown_file=args.shutdown_file,hold_existing=args.hold_existing)
    worker.restore_held=args.restore_held
    try:worker.acquire()
    except FlowError as exc:
        if exc.code!='WORKER_ALREADY_RUNNING':raise
        owner=engine.store.owner() or {}
        print(json.dumps({'role':'R52-worker','already_running':True,'pid':owner.get('pid'),'owner_id':owner.get('owner_id'),'data_dir':str(engine.store.root),'provider':args.provider}),flush=True);return
    print(json.dumps({'role':'R52-worker','build_id':BUILD_ID,'release':RELEASE,'pid':os.getpid(),'owner_id':worker.owner_id,'data_dir':str(engine.store.root),'provider':args.provider}),flush=True)
    graphs = graph_thread = None
    try:
        from .langgraph_runtime import activate
        if not args.once and activate():
            from .langgraph_auto import AutomaticTextGraphs
            graphs = AutomaticTextGraphs(engine)
            graph_thread = threading.Thread(target=graphs.serve, name='R52-langgraph', daemon=True)
            graph_thread.start()
        worker.run_once() if args.once else worker.serve()
    except KeyboardInterrupt:pass
    except Exception as exc:
        worker._diagnostic('serve',exc)
        raise
    finally:
        if graphs is not None:
            graphs.stop.set()
            if graph_thread is not None:
                graph_thread.join(14)
        worker.close()
if __name__=='__main__':main()
