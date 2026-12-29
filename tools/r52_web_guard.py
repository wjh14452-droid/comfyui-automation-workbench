"""App process monitor. No task mutation, provider calls or queue control."""
from pathlib import Path
import argparse, datetime, json, msvcrt, os, socket, sqlite3, subprocess, sys, time, urllib.request, uuid
from contextlib import closing
import psutil, threading

ROOT=Path(__file__).resolve().parents[1]
SERVER=ROOT/'backend'/'server.py'
sys.path.insert(0,str(ROOT))
from backend.build_info import BUILD_ID
HTTP=urllib.request.build_opener(urllib.request.ProxyHandler({}))

def read(p):
    try:
        value=json.loads(p.read_text('utf-8-sig'))
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError):return {}

def save(p,value):
    tmp=p.with_name('web-record-'+uuid.uuid4().hex+'.tmp')
    try:
        tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2),'utf-8-sig')
        os.replace(tmp,p)
    finally:tmp.unlink(missing_ok=True)

def option(args,key):
    return args[args.index(key)+1] if key in args and args.index(key)+1<len(args) else ''

def matches(p,data,port,provider,role):
    try:
        cmd=p.cmdline()
        if Path(option(cmd,'--data-dir'))!=data or option(cmd,'--provider')!=provider:return False
        if role=='worker':return option(cmd,'-m')=='backend.worker'
        return (str(SERVER).lower() in (x.lower() for x in cmd)
                and option(cmd,'--port')==str(port) and Path(option(cmd,'--web-dir'))==ROOT/'web')
    except (psutil.Error,OSError,ValueError):return False

class Guard:
    def __init__(self,data,port,provider,supervise_worker=False):
        self.supervise_worker=supervise_worker
        self.data=data.resolve(strict=True)
        self.logs=self.data/'runtime'
        self.port=port
        self.base='http://127.0.0.1:'+str(port)
        self.provider=provider
        self.record=self.logs/'runtime_web.json'
        self.info=self.logs/'运行状态.json'
        self.log=self.logs/'web-guard.jsonl'
        self.launcher=None
        self.build_mtime=(ROOT/'backend/build_info.py').stat().st_mtime_ns
        self.previous=None

    def event(self,event,**kw):
        row=dict(at=datetime.datetime.now().astimezone().isoformat(timespec='milliseconds'),event=event,
                 guard=os.getpid(),port=self.port,**kw)
        try:
            with self.log.open('a',encoding='utf8')as f:f.write(json.dumps(row,ensure_ascii=False)+'\n')
        except OSError:pass

    def valid(self,r):
        return (r.get('role')=='R52-web' and r.get('build_id')==BUILD_ID and r.get('port')==self.port
                and r.get('url')==self.base and r.get('provider')==self.provider and
                r.get('worker_owned_by_web') is False and Path(r.get('data_dir') or '')==self.data)

    def process(self,pid,role='web'):
        if type(pid)!=int or pid<=0:return None
        try:
            p=psutil.Process(pid)
            return p if matches(p,self.data,self.port,self.provider,role) else None
        except (psutil.Error,OSError):return None

    def worker(self):
        # Query only during an outage. Do not poll the production database in steady state.
        try:
            uri=(self.data/'r52.sqlite3').as_uri()+'?mode=ro'
            with closing(sqlite3.connect(uri,uri=True,timeout=3))as db:
                row=db.execute('SELECT pid,lease_until FROM worker_owner WHERE singleton=1').fetchone()
            if row and row[1]>time.time() and self.process(row[0],'worker'):return row[0]
        except (sqlite3.Error,OSError):pass
        return None

    def paused(self):
        return ((self.logs/'web-guard.pause').exists() or (self.data/'updates'/'maintenance.json').exists())

    def free(self):
        try:
            with socket.socket()as sock:
                sock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
                sock.bind(('127.0.0.1',self.port))
            return True
        except OSError:return False

    def request(self,path,timeout=5):
        with HTTP.open(self.base+path,timeout=timeout)as f:return json.load(f)

    def start(self):
        flags=subprocess.CREATE_NO_WINDOW
        args=[sys.executable,'-B','-X','utf8','-X','faulthandler',str(SERVER),
              '--port',str(self.port),'--data-dir',str(self.data),'--web-dir',str(ROOT/'web'),
              '--provider',self.provider,'--meta-dir',str(self.logs)]
        with (self.logs/'web-recovery.out').open('ab')as out,(self.logs/'web-recovery.err').open('ab')as err:
            self.launcher=subprocess.Popen(args,cwd=ROOT,stdin=subprocess.DEVNULL,stdout=out,stderr=err,
                creationflags=flags,env={**os.environ,'TEMP':str(self.logs/'tmp'),'TMP':str(self.logs/'tmp')})
        self.event('web_start',launcher=self.launcher.pid)

    def confirmed(self,p,record):
        health=self.request('/api/health')
        if health.get('build_id')!=BUILD_ID or health.get('status')!='ok':return False
        worker=self.request('/api/workbench/bootstrap',25).get('worker') or {}
        if not worker.get('available') or worker.get('pid')!=self.worker():return False
        if read(self.record).get('pid')!=p.pid or not p.is_running():return False
        stamp=datetime.datetime.fromtimestamp(p.create_time()).astimezone().isoformat()
        host=self.launcher.pid if self.launcher else p.pid
        summary={**record,'started_at':stamp,'launcher_pid':host,'worker':worker,'old_production_connected':False}
        save(self.info,summary)
        self.event('recovered',web=p.pid,worker=worker['pid'],elapsed=round(time.monotonic()-self.down,2))
        return True

    def recover(self):
        # Give a deliberate manual replacement time to take ownership first.
        self.down=time.monotonic()
        time.sleep(4)
        attempts=0
        last_reason=None
        while True:
            if (ROOT/'backend/build_info.py').stat().st_mtime_ns!=self.build_mtime:
                self.event('version_changed');return None
            current=read(self.record)
            if current and not self.valid(current):
                self.event('instance_changed');return None
            p=self.process(current.get('pid'))
            if p:
                try:parent=p.ppid()
                except psutil.Error:continue
                if self.launcher is None or self.launcher.pid not in (p.pid,parent):
                    self.event('manual_restart',web=p.pid)
                    return p
                try:
                    if self.confirmed(p,current):return p
                except (OSError,ValueError,psutil.Error):pass
                if time.monotonic()-self.down>180:
                    self.event('startup_slow',web=p.pid)
                    return p
                time.sleep(1);continue
            if self.paused():reason='maintenance_or_pause'
            elif not self.valid(current):reason='missing_metadata'
            elif self.launcher and self.launcher.poll() is None:reason='starting'
            elif not self.free():reason='port_busy'
            elif not self.worker():
                if not self.supervise_worker and time.monotonic()-self.down>75:
                    self.event('worker_stopped');return None
                reason='waiting_for_worker'
            elif any(matches(q,self.data,self.port,self.provider,'web') for q in psutil.process_iter(['name']) if (q.info['name'] or '').lower() in ('python.exe','pythonw.exe')):
                reason='manual_start_in_progress'
            else:
                if attempts>=3:
                    self.event('retry_limit',attempts=attempts)
                    if not self.supervise_worker:return None
                    time.sleep(90);attempts=0;continue
                if self.launcher:self.event('launch_failed',code=self.launcher.poll())
                if attempts:
                    time.sleep(5*attempts)
                    if self.paused() or not self.free() or not self.worker():continue
                attempts+=1
                try:self.start()
                except OSError as e:self.event('start_error',errno=e.errno)
                reason='starting'
            if last_reason!=reason:self.event(reason);last_reason=reason
            time.sleep(.6 if reason=='starting' else 3)

    def run(self):
        if self.logs.resolve()!=self.logs or not self.logs.is_dir():raise ValueError('Bad runtime')
        with (self.logs/'web-guard.lock').open('a+b') as lock:
            lock.seek(0)
            try:msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
            except OSError:return
            r=read(self.record)
            if not self.valid(r):return
            p=self.process(r.get('pid'))
            if not p:return
            monitor=None
            if self.supervise_worker:
                from backend.worker_supervisor import WorkerWatch
                def same_instance():
                    return ((ROOT/'backend/build_info.py').stat().st_mtime_ns==self.build_mtime
                            and self.valid(read(self.record)))
                def event(name,**details):
                    self.event(name,**details)
                    if name=='worker_online':
                        info=read(self.info)
                        prev=info.get('worker') or {}
                        if (self.valid(info) and info.get('pid')==read(self.record).get('pid')
                                and prev.get('owner_id')!=details['owner']):
                            info['worker']={'role':'R52-worker','pid':details['pid'],'owner_id':details['owner'],
                                            'build_id':BUILD_ID,'provider':self.provider,'data_dir':str(self.data)}
                            save(self.info,info)
                monitor=WorkerWatch(ROOT,self.data,self.provider,same_instance,event)
                threading.Thread(target=monitor.run,name='R52-worker-guard',daemon=True).start()
            self.event('armed',web=p.pid,build=BUILD_ID,supervise_worker=self.supervise_worker)
            while p:
                self.launcher=None
                start=time.monotonic()
                try:code=p.wait()
                except psutil.NoSuchProcess:code=None
                maintenance=self.paused()
                self.event('web_exit',web=p.pid,code=code,hex=hex(code&0xffffffff) if type(code)==int else None,
                           watched_seconds=round(time.monotonic()-start,2),paused=maintenance)
                if not maintenance and time.monotonic()-start<120 and self.previous and time.monotonic()-self.previous<120:
                    self.event('crash_backoff');time.sleep(45)
                self.previous=None if maintenance else time.monotonic()
                p=self.recover()
            if monitor:monitor.stop.set()
            self.event('stopped')

if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('--data-dir',required=True,type=Path)
    ap.add_argument('--port',required=True,type=int)
    ap.add_argument('--provider',required=True,choices=['managed','configured'])
    ap.add_argument('--supervise-worker',action='store_true')
    a=ap.parse_args()
    g=Guard(a.data_dir,a.port,a.provider,a.supervise_worker)
    try:g.run()
    except Exception as e:
        g.event('guard_error',kind=type(e).__name__,errno=getattr(e,'errno',None))
        raise
