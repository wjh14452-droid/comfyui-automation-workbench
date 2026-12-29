"""R52's optional, dedicated local ComfyUI process. No generation is started here."""
from pathlib import Path
import json, os, subprocess, time, urllib.error, urllib.request, uuid, threading

DEFAULT_PORT=59188
_runtime_lock=threading.RLock()

def config_path(root):return Path(root)/'workbench'/'local_runtime.json'

def read_config(root):
    try:
        value=json.loads(config_path(root).read_text('utf-8'))
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError):return {}

def save_config(root,body):
    from .store import FlowError
    allowed={'enabled','python','comfy_dir','model_config','port','unload_after_video'}
    if not isinstance(body,dict) or set(body)-allowed:raise FlowError('LOCAL_RUNTIME_INVALID','本地服务设置无效。',422)
    port=body.get('port',DEFAULT_PORT)
    if type(port) is not int or not 1024<=port<=65535 or port in (8288,59024):raise FlowError('LOCAL_RUNTIME_PORT','请选择 R52 专用端口。',422)
    values={k:body.get(k,'') for k in ('python','comfy_dir','model_config')}
    if any(not isinstance(v,str) or len(v)>1024 or '\x00' in v for v in values.values()):raise FlowError('LOCAL_RUNTIME_PATH','本地服务路径无效。',422)
    if any(type(body.get(k,False)) is not bool for k in ('enabled','unload_after_video')):raise FlowError('LOCAL_RUNTIME_INVALID','本地服务开关无效。',422)
    value={**values,'port':port,'enabled':body.get('enabled',False),'unload_after_video':body.get('unload_after_video',False)}
    previous=read_config(root)
    identity=('enabled','python','comfy_dir','model_config','port')
    if previous.get('enabled') and any(previous.get(k)!=value.get(k) for k in identity) and (_owner(root,previous) or _starting(root,previous)):
        raise FlowError('LOCAL_RUNTIME_BUSY','专属 GPU 服务仍在运行，请先在任务结束后停止该服务再修改启动配置。',409)
    if value['enabled'] and (not Path(value['python']).is_file() or not (Path(value['comfy_dir'])/'main.py').is_file() or (value['model_config'] and not Path(value['model_config']).is_file())):
        raise FlowError('LOCAL_RUNTIME_PATH','请填写有效的 Python、ComfyUI 目录及模型路径配置。',422)
    path=config_path(root);path.parent.mkdir(parents=True,exist_ok=True);tmp=path.with_name('.local-runtime-'+uuid.uuid4().hex+'.tmp')
    try:
        tmp.write_text(json.dumps(value,ensure_ascii=False),encoding='utf-8');os.replace(tmp,path)
    finally:tmp.unlink(missing_ok=True)
    return value

def command(root,c):
    directory=Path(root).resolve()/'workbench'/'comfy-owned'
    args=[str(Path(c['python']).resolve()),str((Path(c['comfy_dir'])/'main.py').resolve()),'--listen','127.0.0.1','--port',str(c['port'])]
    if c.get('model_config'):args+=['--extra-model-paths-config',str(Path(c['model_config']).resolve())]
    for name in ('input','output','temp','user'):
        args+=['--'+name+'-directory',str(directory/name)]
    args+=['--disable-pinned-memory']
    return args

def listener(root,c):
    """Bind evidence to the process accepting work, not the venv launcher."""
    import psutil
    expected=command(root,c);port=c['port'];owners=set()
    try:
        for row in psutil.net_connections(kind='tcp'):
            if row.status==psutil.CONN_LISTEN and row.laddr.port==port and row.laddr.ip in ('127.0.0.1','::1') and row.pid:
                owners.add(row.pid)
        if len(owners)!=1:return None
        p=psutil.Process(owners.pop());args=p.cmdline()
        if all(value in args for value in expected[1:]):
            return {'pid':p.pid,'born':p.create_time(),'port':port}
    except (psutil.Error,OSError,KeyError,ValueError):
        pass
    return None

def _owner(root,c):
    return listener(root,c) is not None


def previous_listener_gone(root, config, before, current, accepted_at):
    """A new verified listener alone cannot settle an ambiguous POST."""
    import psutil
    if (not current or not isinstance(accepted_at,(float,int)) or accepted_at<=0
            or current['born'] <= accepted_at or current['port']!=config['port']):
        return False
    if before is not None:
        if (not isinstance(before,dict) or before.get('port')!=config['port']
                or type(before.get('pid')) is not int or before['pid']<=0
                or not isinstance(before.get('born'),(float,int)) or before['born']>accepted_at):
            return False
        try:
            if abs(psutil.Process(before['pid']).create_time()-before['born'])<.01:return False
        except psutil.NoSuchProcess:pass
        except (OSError,psutil.Error):return False
    else:
        # Older journals have a signed request, local ticket and submit time,
        # but no PID. Exclude a surviving instance on the same private folders.
        expected=command(root,config)[1:]
        try:
            for p in psutil.process_iter(['name']):
                if p.pid==current['pid'] or (p.info.get('name') or '').lower() not in ('python.exe','pythonw.exe'):continue
                try:
                    if p.create_time()>accepted_at:continue
                    args=p.cmdline()
                    if all(word in args for word in expected):return False
                except psutil.NoSuchProcess:continue
                except (psutil.Error,OSError):return False
        except (psutil.Error,OSError):return False
    return True


def direct_python(exe,env):
    """Use the same verified CPython venv without its wait-and-kill launcher."""
    env.pop('__PYVENV_LAUNCHER__',None)
    path=Path(exe)
    if os.name!='nt' or path.name.lower()!='python.exe' or path.parent.name.lower()!='scripts':return exe
    try:
        options=dict(line.split('=',1) for line in (path.parent.parent/'pyvenv.cfg').read_text('utf-8-sig').splitlines() if '=' in line)
        options={k.strip():v.strip() for k,v in options.items()}
        home=Path(options.get('home',''))
        base=home/'python.exe'
        version=(options.get('version') or options.get('version_info') or '').split('.')
        if (not home.is_absolute() or len(version)<2 or version[0]!='3' or
                not (home/('python'+''.join(version[:2])+'.dll')).is_file()
                or not base.is_file() or not (path.parent.parent/'Lib/site-packages').is_dir()):
            return exe
        env['__PYVENV_LAUNCHER__']=str(path)
        return str(base)
    except (OSError,ValueError,UnicodeError):
        return exe


def _starting(root,c):
    import psutil
    expected=command(root,c)[1:]
    for process in psutil.process_iter(['cmdline']):
        try:
            args=process.info['cmdline'] or []
            if all(item in args for item in expected):return True
        except (psutil.Error,OSError):continue
    return False

def _json(url,body=None):
    raw=None if body is None else json.dumps(body).encode('utf-8')
    request=urllib.request.Request(url,data=raw,headers={'Content-Type':'application/json'},method='GET' if raw is None else 'POST')
    with urllib.request.urlopen(request,timeout=2) as response:
        if response.status!=200:raise OSError('local service unavailable')
        data=response.read(1024*1024)
        return json.loads(data) if data else {}

def _other_comfy_busy(root,c):
    """Read queues of local ComfyUI listeners, including old private ports."""
    import psutil
    ports={8288}
    try:
        for row in psutil.net_connections(kind='tcp'):
            if row.status!=psutil.CONN_LISTEN or not row.pid or row.laddr.port==c['port']:continue
            try:
                proc=psutil.Process(row.pid);args=proc.cmdline();cwd=proc.cwd()
                if any(Path(v).name.lower()=='main.py' for v in args) and 'comfyui' in (' '.join(args)+' '+cwd).lower():ports.add(row.laddr.port)
            except (psutil.Error,OSError,ValueError):continue
    except (psutil.Error,OSError):return True
    for port in ports:
        try:
            value=_json('http://127.0.0.1:'+str(port)+'/queue')
            if not isinstance(value.get('queue_running'),list) or not isinstance(value.get('queue_pending'),list) or value['queue_running'] or value['queue_pending']:return True
        except (OSError,ValueError,urllib.error.URLError):
            if port!=8288:return True
    return False

def _port_occupied(port):
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind(('127.0.0.1', int(port)))
            return False
        except OSError:
            return True

def status(root):
    c=read_config(root)
    if not c.get('enabled'):return {'state':'disabled','message':'未启用专属 GPU 服务','config':c}
    try:
        if not _owner(root,c):
            if _starting(root,c):return {'state':'starting','message':'专属 GPU 服务启动中','config':c}
            if _port_occupied(c['port']):return {'state':'disconnected','message':f"端口 {c['port']} 已被其他服务占用，请选择未使用的专属端口。",'config':c}
            if _other_comfy_busy(root,c):return {'state':'waiting','message':'其他 ComfyUI 正在使用 GPU，请等待任务结束。','config':c}
            if not Path(c.get('python','')).is_file() or not (Path(c.get('comfy_dir',''))/'main.py').is_file() or (c.get('model_config') and not Path(c['model_config']).is_file()):
                return {'state':'disconnected','message':'Python、ComfyUI 或模型路径配置不可用，请在设置中检查。','config':c}
            return {'state':'disconnected','message':'专属 GPU 服务未连接','config':c}
        _json('http://127.0.0.1:'+str(c['port'])+'/system_stats')
        return {'state':'online','message':'专属 GPU 服务在线','config':c}
    except (OSError,ValueError,KeyError,urllib.error.URLError):
        return {'state':'starting','message':'专属 GPU 服务启动中或暂未响应','config':c}

def h3_budget_args(comfy_dir, headroom_gib):
    """Optional, launch-only budget. Keep the stable owner signature unchanged."""
    if not headroom_gib or headroom_gib <= 0:
        return []
    base=Path(comfy_dir)
    try:
        cli=(base/'comfy'/'cli_args.py').read_text(encoding='utf-8-sig')
        main=(base/'main.py').read_text(encoding='utf-8-sig')
    except (OSError, UnicodeError):
        return []
    if '--vram-headroom' not in cli or 'args.vram_headroom' not in main:
        return []
    return ['--vram-headroom',str(float(headroom_gib))]


class LocalRuntime:
    def __init__(self,root):self.root=Path(root);self.child=None;self.last_attempt=0;self.idle_since=None;self.idle_released=False
    def ensure_started(self):
        with _runtime_lock:return self._ensure_started()
    def _ensure_started(self, *, h3_headroom_gib=0):
        c=read_config(self.root)
        if not c.get('enabled'):return
        if status(self.root)['state'] in ('online','starting','waiting'):return
        if self.child is not None and self.child.poll() is None:return
        if time.monotonic()-self.last_attempt<30:return
        self.last_attempt=time.monotonic()
        # Do not start a new CUDA process while the legacy local queue is busy.
        if _other_comfy_busy(self.root,c):return
        # Never attach to, stop or replace a listener on the requested port.
        if _port_occupied(c['port']):return
        args=command(self.root,c)
        args+=h3_budget_args(c['comfy_dir'],h3_headroom_gib)
        if not Path(args[0]).is_file() or not Path(args[1]).is_file():return
        for name in ('input','output','temp','user','prepared','cache'):(self.root/'workbench'/'comfy-owned'/name).mkdir(parents=True,exist_ok=True)
        (self.root/'h').mkdir(parents=True,exist_ok=True)
        logs=self.root/'workbench'/'comfy-owned';logs.mkdir(parents=True,exist_ok=True)
        extra_packages=Path(c['comfy_dir']).resolve()/'.r52-packages'
        runtime_env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1','PYTHONUTF8':'1','PYTHONIOENCODING':'utf-8','PYTHONUNBUFFERED':'1','MANJU_V2_BUNDLE_ROOT':str((self.root/'h').resolve()),'XDG_CACHE_HOME':str((logs/'cache').resolve()),'HF_HOME':str((logs/'cache'/'huggingface').resolve()),'TEMP':str((logs/'temp').resolve()),'TMP':str((logs/'temp').resolve())}
        if extra_packages.is_dir():
            runtime_env['PYTHONPATH']=str(extra_packages)
        # Load the AV checkpoint pair only in our private ComfyUI. Keep the
        # ownership signature stable across an upgrade from a running instance.
        args += ['--extra-model-paths-config', str(Path(__file__).resolve().parent/'h3_staged'/'nodes.yaml')]
        args[0]=direct_python(args[0],runtime_env)
        with (logs/'startup.log').open('ab') as out:
            self.child=subprocess.Popen(args,cwd=str(Path(c['comfy_dir']).resolve()),stdin=subprocess.DEVNULL,stdout=out,stderr=subprocess.STDOUT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),env=runtime_env)
    def restart_idle(self, *, h3_headroom_gib=0):
        """Restart only this data directory's idle, verified ComfyUI service."""
        import psutil
        with _runtime_lock:
            c=read_config(self.root)
            if not c.get('enabled') or not _owner(self.root,c):raise RuntimeError('R52 专属 ComfyUI 未连接，无法进行分阶段切换。')
            if _other_comfy_busy(self.root,c):raise RuntimeError('其他工作台正在使用 GPU，暂不切换本地服务。')
            queue=_json('http://127.0.0.1:'+str(c['port'])+'/queue')
            if queue.get('queue_running')!=[] or queue.get('queue_pending')!=[]:raise RuntimeError('专属 ComfyUI 仍有任务，暂不切换阶段。')
            owners=[row.pid for row in psutil.net_connections(kind='tcp') if row.status==psutil.CONN_LISTEN and row.laddr.port==c['port'] and row.pid]
            if len(set(owners))!=1 or not _owner(self.root,c):raise RuntimeError('专属服务归属已变化，未停止进程。')
            proc=psutil.Process(owners[0]);parent=proc.parent();expected=command(self.root,c)[1:]
            try:
                wrapper=parent if parent and all(x in parent.cmdline() for x in expected) else None
            except psutil.NoSuchProcess:
                # A venv launcher may exit while its child still owns the port.
                wrapper=None
            proc.terminate()
            try:proc.wait(timeout=25)
            except psutil.TimeoutExpired:raise RuntimeError('专属 ComfyUI 未能退出，未启动采样。')
            if wrapper:
                try:
                    if wrapper.is_running():
                        wrapper.terminate()
                        wrapper.wait(timeout=10)
                except psutil.NoSuchProcess:
                    # Windows venv launchers often exit as the child terminates.
                    pass
                except psutil.TimeoutExpired:raise RuntimeError('专属服务启动器未能退出。')
            self.child=None;self.last_attempt=0
            self._ensure_started(h3_headroom_gib=h3_headroom_gib)
            deadline=time.monotonic()+120
            while time.monotonic()<deadline:
                if status(self.root)['state']=='online':return
                if self.child is not None and self.child.poll() is not None:raise RuntimeError('专属 ComfyUI 重启失败。')
                time.sleep(.5)
            raise RuntimeError('专属 ComfyUI 重启超时。')
    def release_when_idle(self, media_active, idle_seconds=60):
        """Unload only this owned ComfyUI after a continuous idle interval."""
        c=read_config(self.root)
        if not c.get('unload_after_video') or not c.get('enabled'):
            self.idle_since=None;self.idle_released=False;return False
        try:
            if not _owner(self.root,c):
                self.idle_since=None;self.idle_released=False;return False
            url='http://127.0.0.1:'+str(c['port']);queue=_json(url+'/queue')
            running=queue.get('queue_running');pending=queue.get('queue_pending')
            if not isinstance(running,list) or not isinstance(pending,list):
                self.idle_since=None;return False
            if media_active or running or pending or _other_comfy_busy(self.root,c):
                self.idle_since=None;self.idle_released=False;return False
            now=time.monotonic()
            if self.idle_since is None:self.idle_since=now;return False
            if self.idle_released or now-self.idle_since<idle_seconds:return False
            if not _owner(self.root,c):return False
            queue=_json(url+'/queue')
            if queue.get('queue_running')!=[] or queue.get('queue_pending')!=[]:
                self.idle_since=None;self.idle_released=False;return False
            _json(url+'/free',{'unload_models':True,'free_memory':True})
            import logging
            logging.getLogger('r52.worker').warning('R52 dedicated ComfyUI models unloaded after %.0f seconds idle', now-self.idle_since)
            self.idle_released=True;return True
        except (OSError,ValueError,KeyError,urllib.error.URLError):
            self.idle_since=None;return False
