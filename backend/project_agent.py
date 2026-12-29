"""Supervise the installed Agent and STTN for one local R52 workspace."""
import hashlib,json,os,socket,subprocess,threading,time,urllib.request
from pathlib import Path
from .store import FlowError
from .build_info import BUILD_ID

INTEGRATION_BUILD=BUILD_ID
ROOT=Path(__file__).resolve().parents[1]
NO_CONSOLE=getattr(subprocess,'CREATE_NO_WINDOW',0)
def instance_id(home, workbench_port):
    identity=f'{os.path.normcase(str(home.resolve()))}:{workbench_port}'
    return hashlib.sha256(identity.encode()).hexdigest()

def configuration(home,workbench_port):
    home=Path(home).resolve()
    cfg=home/'workbench'/'project-agent'/'runtime.json'
    # A preview page must never attach to the production services or project.
    if workbench_port != 59024 and not cfg.is_file():return None
    port=workbench_port+3
    if cfg.is_file():
        try:
            values=json.loads(cfg.read_text('utf-8-sig'))
            if values.get('workbench_port')!=workbench_port and workbench_port!=59024:return None
            configured=values.get('ui_port')
            if type(configured) is int and 1024<=configured<65536:port=configured
        except (ValueError,AttributeError,OSError):pass
    obj=Services(home,workbench_port)
    obj.agent_port=port
    return obj

def available(preferred,excluded):
    with socket.socket() as s:
        if os.name=='nt':s.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        if 1024<=preferred<=65535 and preferred not in excluded:
            try:
                s.bind(('127.0.0.1',preferred))
                return preferred
            except OSError:pass
        s.bind(('127.0.0.1',0))
        return s.getsockname()[1]

class _DrainingService:
    """Observe a previous web process's busy STTN child until its own queue drains."""
    def __init__(self, process):
        self.process = process

    def poll(self):
        return None if self.process.is_running() else 0


def _draining_subtitle(data, workbench_port, opener):
    # local_sidecar waits for pending work on parent exit. Keep this exact instance
    # reachable during web recovery instead of competing for its subtitle-owner lock.
    import psutil
    entry = str(ROOT/'backend'/'local_sidecar.py')
    data = Path(data).resolve()
    for proc in psutil.process_iter(['name']):
        if (proc.info.get('name') or '').lower() not in ('python.exe','pythonw.exe','python','python3'):
            continue
        try:
            args = proc.cmdline()
            if entry not in args or 'subtitle' not in args:
                continue
            def option(key):
                return args[args.index(key)+1]
            if int(option('--workbench-port')) != workbench_port or Path(option('--data-dir')).resolve() != data:
                continue
            port = int(option('--port'))
            if not 1024 <= port <= 65535 or port == workbench_port or int(option('--owner')) == os.getpid():
                continue
            if not any(c.status==psutil.CONN_LISTEN and c.laddr.ip=='127.0.0.1' and c.laddr.port==port
                       for c in proc.net_connections(kind='tcp')):
                continue
            with opener(f'http://127.0.0.1:{port}/health', timeout=1.5) as response:
                h = json.loads(response.read(8192))
            if (isinstance(h,dict) and h.get('busy') is True and h.get('pid')==proc.pid and
                    h.get('service')=='r52-subtitle-v1' and h.get('build_id')==BUILD_ID and
                    h.get('instance_id')==instance_id(data,workbench_port) and h.get('scope')==str(data)):
                return port, _DrainingService(proc)
        except (psutil.Error, OSError, ValueError, TypeError, IndexError, AttributeError):
            continue
    return None


class Services:
    def __init__(self,data,port):
        self.data=data
        self.wb=port
        self.identity=instance_id(data,port)
        self.children={}
        self.ports={}
        self.last={}
        self.open=urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        self.stopping=threading.Event()
        self.thread=None
    def start(self):
        if self.thread is not None:return
        if not (self.data/'r52.sqlite3').is_file():raise OSError('工作台尚未初始化')
        (self.data/'runtime').mkdir(exist_ok=True)
        self.thread=threading.Thread(target=self.supervise,name='r52-modules',daemon=True)
        self.thread.start()
    def launch(self,role):
        if role=='subtitle':
            existing=_draining_subtitle(self.data,self.wb,self.open)
            if existing:
                self.ports[role],self.children[role]=existing
                return
        port=available(self.agent_port if role=='agent' else self.wb+10,{59024,self.wb,*self.ports.values()})
        from .local_companions import STTN, STTN_PYTHON
        program=self.data/'workbench/project-agent/python/Scripts/python.exe' if role=='agent' else STTN_PYTHON
        if not program.is_file():
            return
        if role == 'subtitle' and not (STTN/'models/sttn.pth').is_file():
            return
        entry=ROOT/'backend'/'local_sidecar.py'
        args=[str(program),'-I','-B','-X','utf8',str(entry),role,'--data-dir',str(self.data),'--port',str(port),
              '--workbench-port',str(self.wb),'--owner',str(os.getpid())]
        env={k:v for k,v in os.environ.items() if not k.upper().startswith(('PYTHON','R52_AGENT_','LANGSMITH_','LANGCHAIN_'))}
        env.update(LANGSMITH_TRACING='false',LANGCHAIN_TRACING_V2='false',HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',
                   LITELLM_LOCAL_MODEL_COST_MAP='True',LITELLM_TELEMETRY='False')
        with (self.data/'runtime'/('r376-'+role+'.log')).open('ab') as log:
            proc=subprocess.Popen(args,env=env,cwd=ROOT,stdin=subprocess.DEVNULL,stdout=log,stderr=log,creationflags=NO_CONSOLE)
        self.ports[role]=port
        self.children[role]=proc
    def supervise(self):
        while not self.stopping.is_set():
            for role in ('agent','subtitle'):
                p=self.children.get(role)
                if p and p.poll() is None:continue
                now=time.monotonic()
                if now-self.last.get(role,-1000)<12:continue
                self.last[role]=now
                try:self.launch(role)
                except OSError as exc:print('本地模块启动失败',role,type(exc).__name__,flush=True)
            self.stopping.wait(2.0)
    def submit_subtitle(self,pid,relative_path,device):
        """Refresh only a previously processed episode from the approved local file."""
        target=self.probe('subtitle')
        if not target:
            raise FlowError('SUBTITLE_OFFLINE','去字幕服务未就绪，请稍后重试。',503)
        url=target['url']+'/jobs'
        payload=dict(project_id=pid,source_url='/api/workbench/media/files/'+relative_path,device=device)
        request=urllib.request.Request(url,data=json.dumps(payload).encode('utf-8'),
            headers={'Origin':f'http://127.0.0.1:{self.wb}','Content-Type':'application/json'})
        try:
            with self.open(request,timeout=15) as response:
                return json.load(response)
        except (ValueError,OSError) as exc:
            raise FlowError('SUBTITLE_REFRESH_FAILED','未能提交当前成片去字幕，请检查去字幕服务。',503) from exc
    def probe(self,role):
        port=self.ports.get(role)
        process=self.children.get(role)
        if not port or process is None or process.poll() is not None:return None
        url=f'http://127.0.0.1:{port}'
        try:
            with self.open(url+('/api/health' if role=='agent' else '/health'),timeout=1.5) as response:
                status=json.loads(response.read(8192))
        except (OSError,ValueError):return None
        if not isinstance(status,dict) or status.get('build_id')!=BUILD_ID or status.get('instance_id')!=self.identity:return None
        if role=='agent':
            if status.get('status')!='ready':return None
            return dict(session_url=url+'/',settings_url=url+'/text-settings',build_id=BUILD_ID)
        if status.get('service')!='r52-subtitle-v1':return None
        return dict(url=url,devices=['cpu','cuda','auto'],build_id=BUILD_ID)

def start_service(settings,install_root):
    if settings:settings.start()

def descriptor(settings):
    return settings.probe('agent') if settings else None

def subtitles(settings):
    return settings.probe('subtitle') if settings else None

def stop_service(settings):
    if settings:settings.stopping.set()

def create_project(engine, body, settings):
    mode = body.get('text_workflow', 'auto')
    if mode == 'auto':
        return engine.create(body)
    if mode != 'agent':
        raise FlowError('INVALID_TEXT_ROUTE', '文本流程请选择自动或 Agent。', 422)
    raise FlowError('AGENT_REPAIR_ONLY', '请用工作台执行文本流程，遇到报错时可交给 Agent 处理。', 409)
