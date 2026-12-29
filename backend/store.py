"""R52 transactional state adapter. Every outer lock refreshes from the isolated SQLite database."""
from pathlib import Path
from datetime import datetime,timezone
import copy,json,os,re,sqlite3,threading,time,uuid
from contextlib import closing,contextmanager
from collections.abc import MutableMapping
from .text_tasks import REASSEMBLY

SEARCH_FIELDS=('stream_progress','id','project_id','kind','episode_id','asset_ids','asset_id','segment_id','provider_request_id','media_mode','provider_mode','source_job_id','auto_repair_of_job_id','handling','request_id','status','stage','error','created_at','started_at','finished_at','base_version','dispatch_count','provider_dispatch_count','physical_dispatch_count','fixture_dispatch_count','usage','usage_known','cost','cost_known','raw_available','published','owner_id','lease_until','send_state','outcome','reassemblable','worker_disconnected','upstream_cancel_supported')

def sqlite_busy(exc):
    return isinstance(exc, sqlite3.OperationalError) and (
        (getattr(exc, 'sqlite_errorcode', 0) & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
        or str(exc) in ('database is locked', 'database table is locked'))


def encode(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)

def pending_revisions(pid, rows):
    """Use the same immutable JSON for normal saves and deferred repair commits."""
    for row in rows:
        if 'snapshot_json' in row:
            document = row['snapshot_json']
        elif 'snapshot' in row:
            document = encode(row['snapshot'])
        else:
            continue  # Metadata only, revision already persisted.
        yield pid, row['version'], row['reason'], document


class _MediaSummary(dict):
    """Read-only admission view. A subsequent full job read replaces it."""

class RequestReceipts(MutableMapping):
    """Transaction-local receipts. Read one indexed key for an idempotency check."""
    def __init__(self, db, project_id=None):
        self.db = db
        self.project_id = project_id
        self.known = {}
        self.missing = set()
        self.pending = {}
        self.loaded_all = False

    def __getitem__(self, key):
        if not isinstance(key, str):
            raise KeyError(key)
        if key in self.pending:
            return self.pending[key]
        if key in self.known:
            return self.known[key]
        pid, separator, rid = key.partition(':')
        if not separator or self.loaded_all or key in self.missing or self.project_id not in (None, pid):
            raise KeyError(key)
        row = self.db.execute('SELECT job_id FROM request_receipts WHERE project_id=? AND request_id=?', (pid,rid)).fetchone()
        if row is None:
            self.missing.add(key)
            raise KeyError(key)
        self.known[key] = row[0]
        return row[0]

    def __setitem__(self, key, value):
        self.pending[key] = value

    def __delitem__(self, key):
        self[key]
        self.pending.pop(key, None)
        self.known.pop(key, None)
        self.missing.add(key)

    def __iter__(self):
        if not self.loaded_all:
            sql = 'SELECT project_id,request_id,job_id FROM request_receipts'
            params = ()
            if self.project_id is not None:
                sql += ' WHERE project_id=?'
                params = (self.project_id,)
            for pid,rid,jid in self.db.execute(sql, params):
                key = pid + ':' + rid
                if key not in self.missing:
                    self.known[key] = jid
            self.loaded_all = True
        return iter(dict.fromkeys((*self.known, *self.pending)))

    def __len__(self):
        return sum(1 for _ in self)

    def __deepcopy__(self, memo):
        return dict(self)

    def forget_project(self, pid):
        """The caller has deleted this project's receipts in the same transaction."""
        prefix = pid + ':'
        self.known = {k:v for k,v in self.known.items() if not k.startswith(prefix)}
        self.pending = {k:v for k,v in self.pending.items() if not k.startswith(prefix)}

    def flush(self):
        for key, jid in self.pending.items():
            pid, rid = key.split(':', 1)
            if self.known.get(key) == jid:
                continue
            inserted = self.db.execute('INSERT OR IGNORE INTO request_receipts VALUES(?,?,?,?)',(pid,rid,jid,time.time()))
            if not inserted.rowcount:
                old = self.db.execute('SELECT job_id FROM request_receipts WHERE project_id=? AND request_id=?',(pid,rid)).fetchone()
                if old is not None and old[0] != jid:
                    raise FlowError('REQUEST_ID_CONFLICT','请求编号已被另一个任务使用。',409)
            self.known[key] = jid
            self.missing.discard(key)
        self.pending.clear()

class FlowError(Exception):
    def __init__(self,code,message,status=400,details=None):
        super().__init__(message);self.code,self.message,self.status,self.details=code,message,status,details

class TransactionLock:
    def __init__(self,store):self.store=store;self.local=threading.local();self.mutex=threading.RLock()
    def __enter__(self):
        self.mutex.acquire();depth=getattr(self.local,'depth',0)
        if depth==0:
            try:
                db=self.store._connect();db.execute('BEGIN IMMEDIATE')
                self.local.db=db;self.local.state=self.store._load(db);self.local.dirty=False
            except BaseException:
                if 'db' in locals():db.close()
                self.mutex.release();raise
        self.local.depth=depth+1;return self
    def __exit__(self,kind,value,trace):
        self.local.depth-=1
        try:
            if self.local.depth==0:
                db=self.local.db
                try:db.commit() if kind is None else db.rollback()
                finally:db.close();self.local.state=None;self.local.db=None
        finally:self.mutex.release()

class Store:
    def __init__(self,data_dir):
        from .data_home import validate_store_path, DataHomeError
        try:self.root=validate_store_path(data_dir)
        except DataHomeError as exc:raise FlowError('DATA_ISOLATION_REQUIRED',str(exc),422,{'reason':exc.code}) from None
        self.data_dir=self.root
        self.root.mkdir(parents=True,exist_ok=True);self.path=self.root/'r52.sqlite3';self.db_path=self.path
        self.lock=TransactionLock(self);self._reconciled_jobs=set()
        with closing(self._connect()) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY,version INTEGER NOT NULL,document TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS project_cards(project_id TEXT PRIMARY KEY,name TEXT,episode_count INTEGER,
              project_type TEXT,dialogue_language TEXT,deleted_at REAL);
            CREATE TABLE IF NOT EXISTS project_video_counts(project_id TEXT PRIMARY KEY,episode_totals TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS project_deletions(project_id TEXT PRIMARY KEY,requested_at REAL NOT NULL,
              phase TEXT NOT NULL DEFAULT 'media',retry_at REAL NOT NULL DEFAULT 0,last_error TEXT);
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,project_id TEXT NOT NULL,kind TEXT NOT NULL,status TEXT NOT NULL,
              owner_id TEXT,lease_until REAL,raw_available INTEGER NOT NULL DEFAULT 0,document TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS job_search_projection(job_id TEXT PRIMARY KEY,document TEXT NOT NULL,public_document TEXT NOT NULL DEFAULT '{}',revision INTEGER NOT NULL DEFAULT 1);
            CREATE INDEX IF NOT EXISTS queued_jobs ON jobs(status,project_id);
            CREATE INDEX IF NOT EXISTS jobs_status_kind_project ON jobs(status,kind,project_id,id);
            CREATE INDEX IF NOT EXISTS jobs_created_order ON jobs(json_extract(document,'$.created_at') DESC,id DESC);
            CREATE INDEX IF NOT EXISTS jobs_project_created_order ON jobs(project_id,json_extract(document,'$.created_at') DESC,id DESC);
            CREATE TABLE IF NOT EXISTS request_receipts(project_id TEXT NOT NULL,request_id TEXT NOT NULL,job_id TEXT NOT NULL UNIQUE,
              created_at REAL NOT NULL,PRIMARY KEY(project_id,request_id));
            CREATE TABLE IF NOT EXISTS revisions(project_id TEXT NOT NULL,version INTEGER NOT NULL,reason TEXT NOT NULL,snapshot TEXT NOT NULL,
              PRIMARY KEY(project_id,version));
            CREATE TABLE IF NOT EXISTS worker_owner(singleton INTEGER PRIMARY KEY CHECK(singleton=1),owner_id TEXT NOT NULL,pid INTEGER NOT NULL,
              started_at REAL NOT NULL,heartbeat REAL NOT NULL,lease_until REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS dispatches(job_id TEXT PRIMARY KEY,trace_id TEXT NOT NULL UNIQUE,owner_id TEXT NOT NULL,
              state TEXT NOT NULL,intent_at REAL NOT NULL,started_at REAL,physical INTEGER NOT NULL DEFAULT 0,identity TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS provider_events(event_id INTEGER PRIMARY KEY AUTOINCREMENT,job_id TEXT NOT NULL,trace_id TEXT,
              kind TEXT NOT NULL,payload TEXT NOT NULL,created_at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS events_job ON provider_events(job_id,event_id);
            CREATE TABLE IF NOT EXISTS provider_terminal(job_id TEXT PRIMARY KEY,kind TEXT NOT NULL,payload TEXT NOT NULL,created_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS job_stream_progress(job_id TEXT PRIMARY KEY,chars INTEGER NOT NULL DEFAULT 0,
              last_content_at TEXT,started_at TEXT);
            CREATE TABLE IF NOT EXISTS usage_ledger(job_id TEXT PRIMARY KEY,trace_id TEXT,provider_dispatch_count INTEGER NOT NULL DEFAULT 0,
              physical_dispatch_count INTEGER NOT NULL DEFAULT 0,fixture_dispatch_count INTEGER NOT NULL DEFAULT 0,
              usage TEXT NOT NULL DEFAULT '{}',usage_known INTEGER NOT NULL DEFAULT 0,cost TEXT,cost_known INTEGER NOT NULL DEFAULT 0,
              outcome TEXT NOT NULL DEFAULT 'NOT_SENT',updated_at REAL NOT NULL);
            CREATE TRIGGER IF NOT EXISTS provider_events_no_update BEFORE UPDATE ON provider_events BEGIN SELECT RAISE(ABORT,'Immutable provider event'); END;
            CREATE TRIGGER IF NOT EXISTS provider_events_no_delete BEFORE DELETE ON provider_events BEGIN SELECT RAISE(ABORT,'Immutable provider event'); END;
            CREATE TRIGGER IF NOT EXISTS revisions_no_update BEFORE UPDATE ON revisions BEGIN SELECT RAISE(ABORT,'Immutable project revision'); END;
            CREATE TRIGGER IF NOT EXISTS revisions_no_delete BEFORE DELETE ON revisions BEGIN SELECT RAISE(ABORT,'Immutable project revision'); END;
            ''')
            card_values = """id,json_extract(document,'$.name'),json_array_length(document,'$.episodes'),
              json_extract(document,'$.project_type'),json_extract(document,'$.source.dialogue_language'),
              json_extract(document,'$.deleted_at')"""
            trigger_values = card_values.replace('id,', 'NEW.id,', 1).replace('document,', 'NEW.document,')
            for change in ('INSERT', 'UPDATE OF document'):
                name = 'insert' if change == 'INSERT' else 'update'
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS project_cards_{name} AFTER {change} ON projects
                  BEGIN INSERT INTO project_cards VALUES ({trigger_values})
                    ON CONFLICT(project_id) DO UPDATE SET name=excluded.name,episode_count=excluded.episode_count,
                    project_type=excluded.project_type,dialogue_language=excluded.dialogue_language,
                    deleted_at=excluded.deleted_at; END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS project_cards_delete AFTER DELETE ON projects
              BEGIN DELETE FROM project_cards WHERE project_id=OLD.id; END""")
            db.execute(f"""INSERT OR IGNORE INTO project_cards SELECT {card_values} FROM projects
              WHERE id IN (SELECT id FROM projects EXCEPT SELECT project_id FROM project_cards)""")
            # Keep the progress read independent of the full project document.
            episode_totals = """(SELECT json_group_object(b.key,coalesce(
                json_extract(b.value,'$.summary.segments'),json_array_length(b.value,'$.technical.segments'),0))
                FROM json_each({document},'$.storyboards') b)"""
            for change, name in (('INSERT', 'insert'), ('UPDATE OF document', 'update')):
                totals = episode_totals.format(document='NEW.document')
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS project_video_counts_{name} AFTER {change} ON projects
                  BEGIN INSERT INTO project_video_counts(project_id,episode_totals) VALUES (NEW.id,{totals})
                    ON CONFLICT(project_id) DO UPDATE SET episode_totals=excluded.episode_totals
                    WHERE episode_totals IS NOT excluded.episode_totals; END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS project_video_counts_delete AFTER DELETE ON projects
              BEGIN DELETE FROM project_video_counts WHERE project_id=OLD.id; END""")
            db.execute(f"""INSERT INTO project_video_counts(project_id,episode_totals)
              SELECT p.id,{episode_totals.format(document='p.document')} FROM projects p
              WHERE p.id IN (SELECT id FROM projects EXCEPT SELECT project_id FROM project_video_counts)""")
            # Compact, rebuildable projection for exact list-search semantics.
            # Raw receipts and inputs remain solely in the original jobs table.
            fields=','.join("'"+k+"'" for k in SEARCH_FIELDS)
            def projection(document):
                return "(SELECT COALESCE(json_group_object(key,json(CASE WHEN type IN ('object','array') THEN value WHEN type='text' THEN json_quote(value) WHEN type IN ('true','false','null') THEN type ELSE CAST(value AS TEXT) END)),'{}') FROM json_each("+document+") WHERE key IN ("+fields+"))"
            db.execute('DROP TRIGGER IF EXISTS jobs_search_insert')
            db.execute('DROP TRIGGER IF EXISTS jobs_search_update')
            db.execute('DROP TRIGGER IF EXISTS jobs_search_insert_v2')
            db.execute('DROP TRIGGER IF EXISTS jobs_search_update_v2')
            db.execute('DROP TRIGGER IF EXISTS jobs_search_insert_v3')
            db.execute('DROP TRIGGER IF EXISTS jobs_search_update_v3')
            public=lambda doc: "json_remove("+doc+",'$.input_snapshot','$.request','$.raw','$.artifacts','$.technical','$.provider_result','$.repair_candidate_raw','$.assembled_raw')"
            columns={r['name'] for r in db.execute('PRAGMA table_info(job_search_projection)')}
            if 'public_document' not in columns:
                db.execute("ALTER TABLE job_search_projection ADD COLUMN public_document TEXT NOT NULL DEFAULT '{}'")
                db.execute('UPDATE job_search_projection SET public_document=(SELECT '+public('j.document')+' FROM jobs j WHERE j.id=job_search_projection.job_id)')
            if 'revision' not in columns:db.execute('ALTER TABLE job_search_projection ADD COLUMN revision INTEGER NOT NULL DEFAULT 1')
            insert="UPDATE job_search_projection SET document="+projection('NEW.document')+",public_document="+public('NEW.document')+",revision=revision+1 WHERE job_id=NEW.id; INSERT INTO job_search_projection(job_id,document,public_document) SELECT NEW.id,"+projection('NEW.document')+","+public('NEW.document')+" WHERE NOT EXISTS (SELECT 1 FROM job_search_projection WHERE job_id=NEW.id);"
            db.execute('CREATE TRIGGER IF NOT EXISTS jobs_search_insert_v4 AFTER INSERT ON jobs BEGIN '+insert+' END')
            db.execute('CREATE TRIGGER IF NOT EXISTS jobs_search_update_v4 AFTER UPDATE OF document ON jobs WHEN NEW.document IS NOT OLD.document BEGIN '+insert+' END')
            db.execute('CREATE TRIGGER IF NOT EXISTS jobs_search_delete AFTER DELETE ON jobs BEGIN DELETE FROM job_search_projection WHERE job_id=OLD.id; END')
            # Compare only the two covering ID indexes before reading any job
            # documents. A correlated probe on the outer jobs table forces a
            # scan of historical receipts on every web and worker cold start.
            db.execute('INSERT OR IGNORE INTO job_search_projection(job_id,document,public_document) SELECT j.id,'+projection('j.document')+','+public('j.document')+' FROM jobs j WHERE j.id IN (SELECT id FROM jobs EXCEPT SELECT job_id FROM job_search_projection)')
            # The progress panel and the per-episode list only need these fields.
            # SQLite maintains this index in the same transaction as the existing
            # projection triggers, including retries, late results and deletes.
            db.execute('''CREATE INDEX IF NOT EXISTS job_media_cards_v1 ON job_search_projection(job_id,
                json_extract(public_document,'$.episode_id'),json_extract(public_document,'$.segment_id'),
                json_extract(public_document,'$.media_target_kind'),json_extract(public_document,'$.media_mode'),
                json_extract(public_document,'$.created_at'),json_extract(public_document,'$.media_outputs[0].url'))''')
            db.execute("INSERT OR IGNORE INTO meta VALUES('schema','2')")
            # Reconcile legacy progress on demand; don't parse every historical
            # multi-megabyte job on each web/worker startup.
            db.commit()

    def _connect(self):
        db=sqlite3.connect(self.path,timeout=30,isolation_level='DEFERRED');db.row_factory=sqlite3.Row
        db.execute('PRAGMA busy_timeout=30000')
        # Never make an unlucky queue/event/heartbeat COMMIT copy an
        # accumulated WAL back onto the production HDD. A single owned
        # worker drives PASSIVE maintenance on a different connection.
        db.execute('PRAGMA wal_autocheckpoint=0')
        db.execute('PRAGMA synchronous=FULL')
        return db

    @contextmanager
    def status_reader(self):
        """One connection per wait, without pinning a WAL snapshot across sleeps."""
        with closing(self._connect()) as db:
            db.execute("PRAGMA query_only=ON")
            def read(job_id):
                with closing(db.execute("SELECT status FROM jobs WHERE id=?", (job_id,))) as cursor:
                    row = cursor.fetchone()
                if not row:
                    raise FlowError("NOT_FOUND","任务不存在。",404)
                return row[0]
            yield read

    def wal_keepalive(self):
        # Idle shared handle: initialized in WAL mode, but no active snapshot.
        db=sqlite3.connect(self.path,timeout=2,isolation_level=None,check_same_thread=False)
        try:db.execute('SELECT count(*) FROM sqlite_master').fetchone()
        except BaseException:
            db.close()
            raise
        return db

    def checkpoint_wal_passive(self, *, minimum_bytes=16*1024*1024):
        """Copy durable frames without an app mutex or a write transaction."""
        if getattr(self.lock.local,'depth',0):
            raise RuntimeError('WAL maintenance must run outside store transactions')
        wal=self.path.with_name(self.path.name+'-wal')
        try:
            if wal.stat().st_size < minimum_bytes:return None
        except FileNotFoundError:return None
        with closing(self._connect()) as db:
            db.execute('PRAGMA busy_timeout=0')
            return tuple(db.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone())
    @property
    def connection(self):
        if not getattr(self.lock.local,'depth',0):raise RuntimeError('Database access requires store.lock transaction')
        return self.lock.local.db
    @property
    def state(self):
        if getattr(self.lock.local,'depth',0):return self.lock.local.state
        with self.lock:return copy.deepcopy(self.lock.local.state)
    @staticmethod
    def _metadata(db):
        state={'schema':2,'projects':{},'jobs':{},'requests':{},'revisions':{},'active_project_id':None,'workbench':{},'controls':{}}
        state.update((r['key'], json.loads(r['value'])) for r in db.execute('SELECT * FROM meta'))
        return state

    def _load(self,db):
        state=self._metadata(db)
        for r in db.execute('SELECT * FROM projects'):state['projects'][r['id']]=json.loads(r['document'])
        for r in db.execute(self.JOB_SELECT):state['jobs'][r['id']]=self.decode_job(r)
        state['requests'] = RequestReceipts(db)
        for r in db.execute('SELECT project_id,version,reason FROM revisions ORDER BY project_id,version'):
            state['revisions'].setdefault(r['project_id'],[]).append({'version':r['version'],'reason':r['reason']})
        return state
    def save(self):
        db=self.connection;s=self.state
        for key in ('schema','active_project_id','workbench','controls'):
            db.execute('INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE value IS NOT excluded.value',(key,encode(s.get(key))))
        for p in s['projects'].values():
            db.execute('INSERT INTO projects VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET version=excluded.version,document=excluded.document WHERE version IS NOT excluded.version OR document IS NOT excluded.document',(p['id'],p['version'],encode(p)))
        for j in s['jobs'].values():
            if isinstance(j, _MediaSummary) or j['id'] in getattr(self.lock.local,'readonly_job_ids',()):continue
            db.execute('''INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,
              owner_id=excluded.owner_id,lease_until=excluded.lease_until,raw_available=excluded.raw_available,document=excluded.document
              WHERE status IS NOT excluded.status OR owner_id IS NOT excluded.owner_id OR lease_until IS NOT excluded.lease_until OR raw_available IS NOT excluded.raw_available OR document IS NOT excluded.document''',
              (j['id'],j['project_id'],j['kind'],j['status'],j.get('owner_id'),j.get('lease_until'),int(j.get('raw_available',False)),encode(j)))
        receipts = s['requests']
        if not isinstance(receipts, RequestReceipts):
            # Some historical callers replace the mapping with a filtered dict.
            tracked = RequestReceipts(db)
            tracked.update(receipts)
            receipts = tracked
        receipts.flush()
        for pid,rows in s['revisions'].items():
            for values in pending_revisions(pid, rows):
                db.execute('INSERT OR IGNORE INTO revisions VALUES(?,?,?,?)', values)
    def project(self,pid):
        try:
            project=self.state['projects'][pid]
            if project.get('deleted_at'):raise KeyError(pid)
            return project
        except KeyError:raise FlowError('NOT_FOUND','项目不存在。',404)
    def expected(self,p,body):
        if type(body.get('expected_version')) is not int or body['expected_version']!=p['version']:
            raise FlowError('VERSION_CONFLICT','项目已有新版本，请刷新后重新操作。',409,{'current_version':p['version']})
    def checkpoint(self,p,reason):
        # Freeze at the original revision boundary. The serialized document
        # already isolates later edits and can be written without another copy.
        row = {'version':p['version'], 'reason':reason, 'snapshot_json':encode(p)}
        self.state['revisions'].setdefault(p['id'],[]).append(row)
        p['version']+=1

    @staticmethod
    def advance_media_version(project):
        """Advance the shared version for changes recorded in media jobs and state."""
        project['version'] += 1
    def snapshot(self):
        with self.lock:
            result=copy.deepcopy(self.state)
            snapshots={(r['project_id'],r['version']):json.loads(r['snapshot']) for r in self.connection.execute('SELECT project_id,version,snapshot FROM revisions')}
            for pid,rows in result['revisions'].items():
                for row in rows:
                    if 'snapshot_json' in row:
                        row['snapshot']=json.loads(row.pop('snapshot_json'))
                    elif 'snapshot' not in row:
                        row['snapshot']=snapshots[(pid,row['version'])]
            return result
    def owner(self):
        with self.read_context():
            row=self.connection.execute('SELECT * FROM worker_owner WHERE singleton=1').fetchone()
            return dict(row) if row else None
    def set_owner(self,owner_id,pid,lease_seconds):
        with self._short_write() as db:
            at=time.time();db.execute('INSERT OR REPLACE INTO worker_owner VALUES(1,?,?,?,?,?)',(owner_id,pid,at,at,at+lease_seconds))
    def heartbeat(self,owner_id,lease_seconds):
        with self._short_write() as db:
            at=time.time();changed=db.execute('UPDATE worker_owner SET heartbeat=?,lease_until=? WHERE owner_id=?',(at,at+lease_seconds,owner_id)).rowcount
            if changed!=1:raise FlowError('WORKER_OWNERSHIP_LOST','后台身份已变化。',409)
            db.execute("UPDATE jobs SET lease_until=? WHERE owner_id=? AND status='RUNNING'",(at+lease_seconds,owner_id))
            if getattr(self.lock.local,'depth',0):
                for job in self.state.get('jobs',{}).values():
                    if job.get('owner_id')==owner_id and job.get('status')=='RUNNING':job['lease_until']=at+lease_seconds

    @contextmanager
    def _short_write(self):
        """Small SQL-only write, retaining the caller's transaction if nested."""
        if getattr(self.lock.local,'depth',0):
            yield self.connection
            return
        lock=self.lock;lock.mutex.acquire();db=None
        try:
            db=self._connect();db.execute('BEGIN IMMEDIATE')
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback();raise
        finally:
            if db is not None:db.close()
            lock.mutex.release()

    @contextmanager
    def project_write(self,pid):
        """Write one project and its media metadata without hydrating history."""
        if getattr(self.lock.local,'depth',0):
            with self.lock:yield
            return
        lock=self.lock;lock.mutex.acquire();db=None
        try:
            db=self._connect();db.execute('BEGIN IMMEDIATE')
            state=self._metadata(db)
            if pid is not None:
                row=db.execute('SELECT document FROM projects WHERE id=?',(pid,)).fetchone()
                if row:state['projects'][pid]=json.loads(row['document'])
                state['requests'] = RequestReceipts(db, pid)
            lock.local.db=db;lock.local.state=state;lock.local.depth=1;lock.local.project_scope=pid;lock.local.readonly_job_ids=set()
            try:
                yield
                db.commit()
            except BaseException:
                db.rollback();raise
        finally:
            lock.local.depth=0;lock.local.state=None;lock.local.db=None;lock.local.project_scope=None;lock.local.readonly_job_ids=set()
            if db is not None:db.close()
            lock.mutex.release()

    def load_text_jobs(self, project_id):
        """Admission only needs the episode/segment of queued and running media."""
        self.load_scoped_jobs(project_id=project_id, statuses=('QUEUED','RUNNING'), media_summary=True)

    def load_scoped_jobs(self, *, project_id=None, ids=None, statuses=None, media_summary=False):
        """Hydrate selected jobs into an existing scoped transaction only."""
        if not getattr(self.lock.local,'depth',0):raise RuntimeError('Scoped job loading requires a transaction')
        filters=[];args=[]
        if project_id is not None:filters.append('j.project_id=?');args.append(project_id)
        if ids is not None:
            ids=list(dict.fromkeys(ids))
            if not ids:return
            filters.append('j.id IN ('+','.join('?' for _ in ids)+')');args.extend(ids)
        if statuses is not None:
            statuses=list(statuses)
            if not statuses:return
            filters.append('j.status IN ('+','.join('?' for _ in statuses)+')');args.extend(statuses)
        query=(self.JOB_ADMISSION_SELECT if media_summary else self.JOB_SELECT)+(' WHERE '+' AND '.join(filters) if filters else '')
        jobs=self.state['jobs']
        for row in self.connection.execute(query,args):
            jid = row['id']
            if jid in jobs and (media_summary or not isinstance(jobs[jid], _MediaSummary)):
                continue
            job = self.decode_job(row)
            jobs[jid] = _MediaSummary(job) if media_summary and row['kind'].startswith('media_') else job

    def materialize_stream_progress_for_rollback(self):
        """Checkpoint progress into legacy documents before a stopped-worker rollback.

        This writes each affected document once; the append-only journal remains
        the authority for raw content, usage and terminal events.
        """
        with self._short_write() as db:
            db.execute('''UPDATE job_stream_progress SET chars=json_extract(j.document,'$.stream_progress.chars'),
                last_content_at=json_extract(j.document,'$.stream_progress.last_content_at'),
                started_at=json_extract(j.document,'$.stream_progress.started_at') FROM jobs j
                WHERE j.id=job_stream_progress.job_id AND json_type(j.document,'$.stream_progress.chars')='integer'
                AND json_extract(j.document,'$.stream_progress.chars')>job_stream_progress.chars''')
            return db.execute('''UPDATE jobs SET document=json_set(document,'$.stream_progress',json_object(
                'chars',sp.chars,'last_content_at',sp.last_content_at,'started_at',sp.started_at))
                FROM job_stream_progress sp WHERE sp.job_id=jobs.id''').rowcount
    @contextmanager
    def _event_transaction(self,jid):
        # Event writes touch one job and its append-only journal, not every
        # project and historical snapshot. Preserve nested transaction behavior.
        if getattr(self.lock.local,'depth',0):
            with self.lock:
                yield
            return
        lock = self.lock
        deadline = time.monotonic() + 75
        while True:
            lock.mutex.acquire()
            db = None
            try:
                db = self._connect()
                db.execute('PRAGMA busy_timeout=500')
                db.execute('BEGIN IMMEDIATE')
                break
            except BaseException as exc:
                if db is not None:
                    db.close()
                lock.mutex.release()
                if not sqlite_busy(exc) or time.monotonic() >= deadline:
                    raise
                # Do not hold the process mutex while SQLite is busy.
                time.sleep(.1)
        try:
            row=db.execute('SELECT status,owner_id,lease_until,raw_available FROM jobs WHERE id=?',(jid,)).fetchone()
            jobs={}
            if row:
                jobs[jid]=dict(row)
            lock.local.db=db;lock.local.state={'jobs':jobs};lock.local.depth=1;lock.local.dirty=False
            try:
                yield
                db.commit()
            except BaseException:
                db.rollback();raise
        finally:
            lock.local.depth=0;lock.local.state=None;lock.local.db=None
            if db is not None:db.close()
            lock.mutex.release()
    @contextmanager
    def read_context(self):
        """Consistent read snapshot for targeted queries; no writer reservation."""
        if getattr(self.lock.local,'depth',0):
            with self.lock:yield
            return
        lock=self.lock;db=None
        try:
            db=self._connect();db.execute('BEGIN')
            lock.local.db=db;lock.local.state={'jobs':{},'projects':{},'controls':{}};lock.local.depth=1
            try:yield
            finally:db.rollback()
        finally:
            lock.local.depth=0;lock.local.state=None;lock.local.db=None
            if db is not None:db.close()

    @staticmethod
    def decode_job(row):
        j=json.loads(row['document']);j.update(status=row['status'],owner_id=row['owner_id'],lease_until=row['lease_until'],raw_available=bool(row['raw_available']))
        j['send_state']=row['send_state'] or 'NOT_SENT'
        j['provider_dispatch_count']=row['provider_dispatch_count'] or 0;j['physical_dispatch_count']=row['physical_dispatch_count'] or 0
        j['fixture_dispatch_count']=row['fixture_dispatch_count'] or 0;j['dispatch_count']=j['physical_dispatch_count']
        if row['ledger_usage']:j['usage']=json.loads(row['ledger_usage'])
        j['usage_known']=bool(row['usage_known']);j['cost_known']=bool(row['cost_known'])
        if row['cost']:j['cost']=json.loads(row['cost'])
        if row['progress_job_id'] is not None:
            prior=j.get('stream_progress') or {}
            if type(prior.get('chars')) is not int or prior['chars']<=row['progress_chars']:
                j['stream_progress']={'chars':row['progress_chars'],'last_content_at':row['progress_last_content_at'],'started_at':row['progress_started_at']}
        return j

    JOB_SELECT = '''SELECT j.*,d.state send_state,l.provider_dispatch_count,l.physical_dispatch_count,l.fixture_dispatch_count,l.usage ledger_usage,
        l.usage_known,l.cost,l.cost_known,l.outcome,sp.job_id progress_job_id,sp.chars progress_chars,
        sp.last_content_at progress_last_content_at,sp.started_at progress_started_at FROM jobs j LEFT JOIN dispatches d ON d.job_id=j.id LEFT JOIN usage_ledger l ON l.job_id=j.id
        LEFT JOIN job_stream_progress sp ON sp.job_id=j.id'''
    JOB_ADMISSION_SELECT = JOB_SELECT.replace('j.*', '''j.id,j.project_id,j.kind,j.status,j.owner_id,
        j.lease_until,j.raw_available,CASE WHEN j.kind GLOB 'media_*' THEN coalesce(s0.document,j.document)
        ELSE j.document END AS document''')+' LEFT JOIN job_search_projection s0 ON s0.job_id=j.id'
    JOB_WORKSPACE_SUMMARY_SELECT = JOB_SELECT.replace('j.*', '''j.id,j.project_id,j.kind,j.status,j.owner_id,
        j.lease_until,j.raw_available,s0.public_document AS document''')+' JOIN job_search_projection s0 ON s0.job_id=j.id'
    # Only for project summaries: these successful media/expansion records never
    # inspect their raw inputs for local repair. Keep their original rows intact.
    _assembly_kinds = ','.join("'"+kind+"'" for kind in sorted(REASSEMBLY))
    JOB_DETAIL_SUMMARY_SELECT = JOB_SELECT.replace('j.*', f'''j.id,j.project_id,j.kind,j.status,j.owner_id,j.lease_until,j.raw_available,
        CASE WHEN (j.kind='storyboard' AND j.status IN ('SUCCEEDED','FAILED','UNKNOWN','NEEDS_USER_ACTION'))
          OR (j.kind IN ({_assembly_kinds})
          AND (j.status='UNKNOWN' OR (j.status='FAILED' AND (j.kind IN ('arrange','plan_rel_batch')
               OR json_extract(s0.document,'$.stage')='response_format'))
               OR (j.status='SUCCEEDED' AND json_extract(s0.document,'$.stage')='retained_historical')))
        THEN j.document ELSE s0.public_document END AS document''')+' JOIN job_search_projection s0 ON s0.job_id=j.id'
    def append_event(self,jid,owner_id,kind,payload):
        nested=bool(getattr(self.lock.local,'depth',0))
        with self._event_transaction(jid):
            db=self.connection;j=self.state['jobs'].get(jid)
            if not j or j['status']!='RUNNING' or j.get('owner_id')!=owner_id:raise FlowError('WORKER_OWNERSHIP_LOST','任务已不属于当前后台。',409)
            at=time.time();dispatch=db.execute('SELECT * FROM dispatches WHERE job_id=?',(jid,)).fetchone()
            if kind=='dispatch_intent':
                if dispatch:raise FlowError('DISPATCH_ALREADY_RESERVED','本任务已有发送身份，禁止再次发送。',409)
                trace='PTR_'+uuid.uuid4().hex
                db.execute('INSERT INTO dispatches VALUES(?,?,?,?,?,?,?,?)',(jid,trace,owner_id,'INTENT',at,None,0,encode(payload)))
                db.execute('INSERT INTO usage_ledger(job_id,trace_id,provider_dispatch_count,updated_at) VALUES(?,?,1,?)',(jid,trace,at))
            else:
                trace=dispatch['trace_id'] if dispatch else None
                if kind=='dispatch_intent_refresh':
                    if not dispatch or dispatch['state']!='INTENT' or dispatch['started_at'] is not None:
                        raise FlowError('DISPATCH_ALREADY_STARTED','原任务已有实际上游提交。',409)
                    db.execute("UPDATE dispatches SET owner_id=?,identity=? WHERE job_id=?",
                               (owner_id,encode(payload),jid))
                elif kind=='dispatch_started':
                    if not dispatch or dispatch['state']!='INTENT':raise FlowError('DISPATCH_ALREADY_STARTED','禁止第二次物理发送。',409)
                    physical=bool(payload.get('physical',True))
                    db.execute("UPDATE dispatches SET state='STARTED',started_at=?,physical=? WHERE job_id=?",(at,int(physical),jid))
                    db.execute("UPDATE usage_ledger SET physical_dispatch_count=?,fixture_dispatch_count=?,outcome='OUTCOME_UNKNOWN',updated_at=? WHERE job_id=?",(int(physical),int(not physical),at,jid))
                elif kind=='usage':
                    usage=payload.get('usage') or {};cost=payload.get('cost')
                    db.execute('UPDATE usage_ledger SET usage=?,usage_known=?,cost=?,cost_known=?,updated_at=? WHERE job_id=?',
                        (encode(usage),int(bool(usage)),encode(cost) if cost is not None else None,int(cost is not None),at,jid))
                elif kind in ('terminal','terminal_error'):
                    db.execute('INSERT INTO provider_terminal VALUES(?,?,?,?)',(jid,kind,encode(payload),at))
                    db.execute("UPDATE dispatches SET state='TERMINAL' WHERE job_id=?",(jid,))
                    db.execute('UPDATE usage_ledger SET outcome=?,updated_at=? WHERE job_id=?',('RESPONSE_RECEIVED' if kind=='terminal' else 'RESPONSE_FAILED',at,jid))
            db.execute('INSERT INTO provider_events(job_id,trace_id,kind,payload,created_at) VALUES(?,?,?,?,?)',(jid,trace,kind,encode(payload),at))
            if kind in ('stream_chunk','wire_chunk','content_chunk','terminal','terminal_error'):
                db.execute('UPDATE jobs SET raw_available=1 WHERE id=? AND raw_available=0',(jid,));j['raw_available']=True
            if kind in ('dispatch_started','stream_chunk','content_chunk'):
                stamp=datetime.fromtimestamp(at,timezone.utc).isoformat()
                text=payload.get('content','') if kind=='stream_chunk' else payload.get('text','') if kind=='content_chunk' else ''
                if not db.execute('SELECT 1 FROM job_stream_progress WHERE job_id=?',(jid,)).fetchone():
                    db.execute('''INSERT INTO job_stream_progress(job_id,chars,last_content_at,started_at)
                        SELECT id,coalesce(json_extract(document,'$.stream_progress.chars'),0),
                        json_extract(document,'$.stream_progress.last_content_at'),json_extract(document,'$.stream_progress.started_at') FROM jobs WHERE id=?''',(jid,))
                if nested or jid not in self._reconciled_jobs:
                    db.execute('''UPDATE job_stream_progress SET chars=json_extract(j.document,'$.stream_progress.chars'),
                        last_content_at=json_extract(j.document,'$.stream_progress.last_content_at'),
                        started_at=json_extract(j.document,'$.stream_progress.started_at') FROM jobs j
                        WHERE j.id=? AND job_stream_progress.job_id=j.id AND json_type(j.document,'$.stream_progress.chars')='integer'
                        AND json_extract(j.document,'$.stream_progress.chars')>job_stream_progress.chars''',(jid,))
                db.execute('''UPDATE job_stream_progress SET chars=chars+?,
                    last_content_at=CASE WHEN ? THEN ? ELSE last_content_at END,
                    started_at=CASE WHEN ? THEN ? ELSE started_at END WHERE job_id=?''',
                    (len(text),bool(text),stamp,kind=='dispatch_started',stamp,jid))
                if 'id' in j:
                    row=db.execute('SELECT chars,last_content_at,started_at FROM job_stream_progress WHERE job_id=?',(jid,)).fetchone()
                    j['stream_progress']=dict(row)
            if kind in ('terminal','terminal_error'):
                db.execute('''UPDATE jobs SET document=json_set(document,'$.stream_progress',json_object(
                    'chars',sp.chars,'last_content_at',sp.last_content_at,'started_at',sp.started_at))
                    FROM job_stream_progress sp WHERE jobs.id=? AND sp.job_id=jobs.id''',(jid,))
        if not nested and kind in ('dispatch_started','stream_chunk','content_chunk'):self._reconciled_jobs.add(jid)
        return trace
    def journal_snapshot(self,jid):
        with self.read_context():
            events=[dict(r) for r in self.connection.execute('SELECT * FROM provider_events WHERE job_id=? ORDER BY event_id',(jid,))]
            content=[];wire=[];usage={};terminal=None
            for e in events:
                p=json.loads(e['payload'])
                if e['kind']=='stream_chunk':content.append(p.get('content',''));wire.append(p.get('wire',''))
                elif e['kind']=='content_chunk':content.append(p.get('text',''))
                elif e['kind']=='wire_chunk':wire.append(p.get('text',''))
                elif e['kind']=='usage':usage=p.get('usage') or {}
                elif e['kind'] in ('terminal','terminal_error'):terminal={'kind':e['kind'],'payload':p}
                elif (e['kind']=='local_h3_prepared_resume' and terminal is not None
                      and terminal['kind']=='terminal_error'
                      and terminal['payload'].get('status')=='UNKNOWN'
                      and terminal['payload'].get('provider_request_id')==p.get('prepare_id')):
                    # The prior receipt remains in the append-only audit log.
                    terminal=None
                elif (e['kind']=='local_h3_memory_requeue' and terminal is not None
                      and terminal['kind']=='terminal_error'
                      and terminal['payload'].get('status')==p.get('original_status')
                      and terminal['payload'].get('provider_request_id')==p.get('provider_request_id')):
                    terminal=None
            result={'raw':''.join(content),'wire':''.join(wire),'usage':usage,'terminal':terminal,'event_count':len(events)}
            if terminal:
                result.update(raw=terminal['payload'].get('raw',result['raw']),usage=terminal['payload'].get('usage',usage))
            return result

    def evidence(self,jid,after=0,limit=100):
        with self.read_context():
            rows=self.connection.execute('SELECT * FROM provider_events WHERE job_id=? AND event_id>? ORDER BY event_id LIMIT ?',(jid,after,limit+1)).fetchall()
            events=[]
            for row in rows[:limit]:
                e=dict(row);e['payload']=json.loads(e['payload']);events.append(e)
            ledger=self.connection.execute('SELECT * FROM usage_ledger WHERE job_id=?',(jid,)).fetchone()
            ledger=dict(ledger) if ledger else {'provider_dispatch_count':0,'physical_dispatch_count':0,'fixture_dispatch_count':0,'usage_known':False,'cost_known':False,'outcome':'NOT_SENT'}
            if isinstance(ledger.get('usage'),str):ledger['usage']=json.loads(ledger['usage'])
            if isinstance(ledger.get('cost'),str):ledger['cost']=json.loads(ledger['cost'])
            return {'events':events,'after':after,'next_after':events[-1]['event_id'] if events else after,'has_more':len(rows)>limit,'ledger':ledger}
