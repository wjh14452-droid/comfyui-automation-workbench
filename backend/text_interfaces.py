"""R52 text endpoint registry. All network operations require an explicit manual route."""
import copy,json,time,uuid,urllib.request,urllib.error,ssl,os
from pathlib import Path
from .store import FlowError
from .provider import FixtureProvider,RealProvider,ProviderFailure,NoRedirect,redact
from .production_policy import production,require_real
from . import text_provider_identity as identity_contract

CHECKS=('connection','text','structure','streaming')
CAPACITY_KEYS=('context_tokens','input_tokens','output_tokens')

def _process_alive(pid):
    if type(pid) is not int or pid<=0:return True
    if pid==os.getpid():return True
    if os.name=='nt':
        import ctypes
        kernel=ctypes.WinDLL('kernel32',use_last_error=True);kernel.OpenProcess.restype=ctypes.c_void_p
        handle=kernel.OpenProcess(0x1000,False,pid)
        if not handle:return ctypes.get_last_error()==5
        try:
            code=ctypes.c_ulong();ok=kernel.GetExitCodeProcess(ctypes.c_void_p(handle),ctypes.byref(code));return not ok or code.value==259
        finally:kernel.CloseHandle(ctypes.c_void_p(handle))
    try:os.kill(pid,0);return True
    except ProcessLookupError:return False
    except PermissionError:return True

class TextInterfaceService:
    def __init__(self,domains):
        self.domains=domains;self.engine=domains.engine;self.store=domains.store
        with (self.store.project_write(None) if hasattr(self.store,'project_write') else self.store.lock):
            wb=self.store.state['workbench'];registry=wb.setdefault('text_interfaces',{'items':{},'active_id':None,'mode':'real' if production(self.engine) else 'fixture'})
            old=wb.get('settings',{})
            if not registry['items'] and any(old.get(k) for k in ('name','base_url','model','api_key_configured')):
                pid='r52-'+str(old.get('config_revision',0));registry['items'][pid]={**copy.deepcopy(old),'id':pid,'max_concurrency':1,'capacity':{},'capacity_source':{},'status':'UNTESTED','last_tested':None,'protocol_sample':None,'legacy_identity':True};registry['active_id']=pid
            for statement in (
              'CREATE TABLE IF NOT EXISTS text_interface_requests(profile_id TEXT NOT NULL,request_id TEXT NOT NULL,document TEXT NOT NULL,PRIMARY KEY(profile_id,request_id))',
              'CREATE TABLE IF NOT EXISTS text_interface_events(event_id INTEGER PRIMARY KEY AUTOINCREMENT,profile_id TEXT NOT NULL,request_id TEXT NOT NULL,kind TEXT NOT NULL,payload TEXT NOT NULL,created_at REAL NOT NULL)',
              "CREATE TRIGGER IF NOT EXISTS interface_events_immutable_update BEFORE UPDATE ON text_interface_events BEGIN SELECT RAISE(ABORT,'Immutable interface receipt'); END",
              "CREATE TRIGGER IF NOT EXISTS interface_events_immutable_delete BEFORE DELETE ON text_interface_events BEGIN SELECT RAISE(ABORT,'Immutable interface receipt'); END"):
                self.store.connection.execute(statement)
            for row in self.store.connection.execute('SELECT * FROM text_interface_requests').fetchall():
                record=json.loads(row['document'])
                if record['status']!='RUNNING' or _process_alive(record.get('owner_pid')):continue
                events=self.store.connection.execute('SELECT kind,payload FROM text_interface_events WHERE profile_id=? AND request_id=? ORDER BY event_id',(row['profile_id'],row['request_id'])).fetchall()
                result=record['result'];result.update(status='UNKNOWN',finished_at=time.time(),physical_dispatch_count=int(any(e['kind']=='dispatch_started' for e in events)),error='执行测试的网页进程已退出；结果未决，未自动重发。')
                result['sample']=''.join((json.loads(e['payload']).get('content','') if e['kind']=='stream_chunk' else json.loads(e['payload']).get('text','')) for e in events if e['kind'] in ('content_chunk','stream_chunk'))[:8192]
                if any(e['kind'] in ('wire_chunk','stream_chunk') for e in events):result['checks']['connection']='PASSED'
                record['status']='UNKNOWN';self.store.connection.execute('UPDATE text_interface_requests SET document=? WHERE profile_id=? AND request_id=?',(json.dumps(record,ensure_ascii=False),row['profile_id'],row['request_id']))
                p=registry['items'].get(row['profile_id'])
                if p and not p.get('deleted') and identity_contract.matching_version(p,record['identity']):p.update(status='UNKNOWN',last_tested=result['finished_at'],protocol_sample=copy.deepcopy(result))
                wb['revision']+=1
            self.store.save()
    def _registry(self):return self.store.state['workbench']['text_interfaces']
    def _expected(self,body):
        value=body.get('expected_revision');actual=self.store.state['workbench']['revision']
        if type(value) is not int or value<0:raise FlowError('EXPECTED_REVISION_REQUIRED','需要非负整数expected_revision。',422)
        if value!=actual:raise FlowError('REVISION_CONFLICT','设置已更新，请刷新后重试。',409,{'current_revision':actual})
    def _changed(self):
        self.store.state['workbench']['revision']+=1;self.store.save()
    def _find(self,pid):
        p=self._registry()['items'].get(pid)
        if not p or p.get('deleted'):raise FlowError('TEXT_INTERFACE_NOT_FOUND','文本接口不存在。',404)
        return p
    def _configured(self,p):return bool(p and not p.get('deleted') and self.domains._has_credential(p) and p.get('base_url') and p.get('model'))
    def _public(self,p):
        return {**{k:copy.deepcopy(p.get(k)) for k in ('id','name','base_url','model','config_revision','max_concurrency','capacity','capacity_source','status','last_tested','protocol_sample')},'api_key_configured':self.domains._has_credential(p),'api_key_masked':'••••••••' if self.domains._has_credential(p) else ''}
    def identity(self,p):
        return identity_contract.advertised(p,self._configured(p))
    def active_profile(self):
        if hasattr(self.store,'read_context') and not getattr(self.store.lock.local,'depth',0):
            reg=self.domains._snapshot().get('text_interfaces',{});p=reg.get('items',{}).get(reg.get('active_id'))
            return self.identity(p) if p and not p.get('deleted') else {'mode':'unconfigured','configured':False,'profile_id':None,'model':'','endpoint':''}
        with self.store.lock:
            reg=self._registry();p=reg['items'].get(reg['active_id']);return self.identity(p) if p and not p.get('deleted') else {'mode':'unconfigured','configured':False,'profile_id':None,'model':'','endpoint':''}
    def enqueue_profile(self):
        if hasattr(self.store,'read_context') and not getattr(self.store.lock.local,'depth',0):
            reg=self.domains._snapshot().get('text_interfaces',{})
            if reg.get('mode')=='fixture' and not production(self.engine):return FixtureProvider().profile()
            p=reg.get('items',{}).get(reg.get('active_id'))
            return self.identity(p) if p and not p.get('deleted') else {'mode':'unconfigured','configured':False,'profile_id':None,'model':'','endpoint':''}
        with self.store.lock:
            if self._registry()['mode']=='fixture' and not production(self.engine):return FixtureProvider().profile()
            return self.active_profile()
    def load_configuration(self,identity):
        from .domains import _windows_unprotect
        scoped=hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0)
        with (self.store.project_write(None) if scoped else self.store.lock):
            p=self._registry()['items'].get(identity.get('profile_id')) if isinstance(identity,dict) else None
            if not p or p.get('deleted'):return {'configured':False,'configuration_mismatch':True}
            current=self.identity(p)
            version=identity_contract.matching_version(p,identity)
            if not version:return {**current,'configured':False,'configuration_mismatch':True}
            current=identity_contract.execution_identity(p,current,identity,version)
            if not current['configured']:return current
            key=_windows_unprotect(self.domains._credential_path(p['credential_ref']).read_bytes()).decode('utf-8')
            return {**current,'api_key':key,'capacity':copy.deepcopy(p.get('capacity',{})),'capacity_source':copy.deepcopy(p.get('capacity_source',{}))}
    def list(self):
        scoped=hasattr(self.store,'read_context') and not getattr(self.store.lock.local,'depth',0)
        with (self.store.read_context() if scoped else self.store.lock):
            if scoped:
                row=self.store.connection.execute("SELECT value FROM meta WHERE key='workbench'").fetchone()
                self.store.state['workbench']=json.loads(row['value']) if row else {}
            reg=self._registry();p=reg['items'].get(reg['active_id']);configured=self._configured(p);mode=reg['mode'];available=self.domains._worker_summary()['available']
            if production(self.engine):mode='real'
            provider=getattr(self.engine,'provider',None);runtime=getattr(provider,'execution_policy','fixture' if isinstance(provider,FixtureProvider) else 'configured')
            owner=self.store.owner() or {};worker_meta=self.store.state['workbench'].get('worker_runtime',{})
            worker_policy=worker_meta.get('policy') if available and worker_meta.get('owner_id')==owner.get('owner_id') else None
            confirmed=bool(available and worker_policy==runtime)
            effective=(mode if runtime=='managed' else 'fixture' if runtime=='fixture' else 'real') if confirmed else 'unknown'
            parallel_fn=getattr(self.engine,'storyboard_parallel_limit',None)
            parallelism=parallel_fn() if callable(parallel_fn) else 1
            message=f'分镜和视频提示词各阶段最多并行处理 {parallelism} 集。目录和场次按依赖顺序执行。'
            if runtime!='managed':message+=' 当前启动模式固定为'+runtime+'，网页模式设置需managed入口生效。'
            if not confirmed:message+=' 后台未连接、启动策略未核实或与网页不一致；当前执行模式尚未确认。'
            if effective=='real' and not configured:message+=' 当前真实接口尚未配置完整，不能发送任务。'
            return {'revision':self.store.state['workbench']['revision'],'items':[self._public(x) for x in reg['items'].values() if not x.get('deleted')],'active_id':reg['active_id'],'execution':{'mode':mode,'effective_mode':effective,'configured':configured,'active_id':reg['active_id'],'worker_available':available,'message':message,'actual_parallelism':parallelism,'max_concurrency':p.get('max_concurrency',1) if p else 1,'runtime_policy':runtime,'worker_runtime_policy':worker_policy,'mode_confirmed':confirmed}}
    def _capacity(self,value):
        if not isinstance(value,dict) or set(value)-set(CAPACITY_KEYS):raise FlowError('INVALID_CAPACITY','容量只支持context_tokens/input_tokens/output_tokens。',422)
        for k,v in value.items():
            if type(v) is not int or not 1<=v<=10000000:raise FlowError('INVALID_CAPACITY','已知容量必须为1到10000000的整数；未知请留空。',422)
        return copy.deepcopy(value)
    def _sync_settings(self,p):
        if self._registry()['active_id']==p['id']:self.store.state['workbench']['settings']={k:copy.deepcopy(p[k]) for k in ('name','base_url','model','api_key_configured','credential_ref','config_revision') if k in p}
    def _metadata_write(self):
        return self.store.project_write(None) if hasattr(self.store,'project_write') and not getattr(self.store.lock.local,'depth',0) else self.store.lock
    def save(self,body,pid=None):
        from .domains import _valid_base_url,_windows_protect
        data=body.get('profile')
        if not isinstance(data,dict) or set(data)-{'name','base_url','model','api_key','max_concurrency','capacity','capacity_origin'}:raise FlowError('INVALID_TEXT_INTERFACE','profile字段无效。',422)
        clean={}
        for k in ('name','base_url','model'):
            if k in data:
                if not isinstance(data[k],str):raise FlowError('INVALID_TEXT_INTERFACE',k+'必须是文本。',422)
                clean[k]=data[k].strip()
        if 'base_url' in clean and not _valid_base_url(clean['base_url']):raise FlowError('INVALID_TEXT_INTERFACE','接口地址必须是HTTPS或本机HTTP，不能含凭据、查询或片段。',422)
        key=data.get('api_key')
        if key is not None and not isinstance(key,str):raise FlowError('INVALID_TEXT_INTERFACE','api_key必须是文本。',422)
        if 'max_concurrency' in data:
            if type(data['max_concurrency']) is not int or not 1<=data['max_concurrency']<=64:raise FlowError('INVALID_CONCURRENCY','max_concurrency必须为1到64。',422)
            clean['max_concurrency']=data['max_concurrency']
        if 'capacity' in data:
            clean['capacity']=self._capacity(data['capacity']);origin=data.get('capacity_origin',{})
            if not isinstance(origin,dict) or set(origin)-set(clean['capacity']) or any(v not in ('manual','models_reported') for v in origin.values()):raise FlowError('INVALID_CAPACITY','容量来源无效。',422)
            clean['capacity_source']={k:{'source':origin.get(k,'manual'),'updated_at':time.time()} for k in clean['capacity']}
        with self._metadata_write():
            self._expected(body);reg=self._registry()
            p=self._find(pid) if pid else {'id':'TIF_'+uuid.uuid4().hex,'name':'','base_url':'','model':'','config_revision':0,'api_key_configured':False,'max_concurrency':1,'capacity':{},'capacity_source':{},'status':'UNTESTED','last_tested':None,'protocol_sample':None,'legacy_queued_identity':None}
            routing_changed=not pid or bool(key) or any(k in clean and clean[k]!=p.get(k) for k in ('base_url','model'))
            if not routing_changed:identity_contract.freeze_legacy_alias(p)
            if key:
                ref='cred_'+uuid.uuid4().hex
                try:protected=_windows_protect(key.encode())
                except Exception:raise FlowError('CREDENTIAL_PROTECTION_UNAVAILABLE','本机凭据保护不可用；配置未保存。',503) from None
                path=self.domains._credential_path(ref)
                try:
                    with path.open('xb') as f:f.write(protected);f.flush();__import__('os').fsync(f.fileno())
                except OSError:raise FlowError('CREDENTIAL_PERSIST_FAILED','加密凭据保存失败；原配置保持不变。',503) from None
                p.update(credential_ref=ref,api_key_configured=True)
            p.update(clean)
            # Name, capacity and concurrency edits do not invalidate a frozen
            # route. Queued requests retain their original output policy.
            if routing_changed:
                p['config_revision']+=1;p['legacy_identity']=False;p['legacy_queued_identity']=None
                p['status']='UNTESTED';p['protocol_sample']=None;p['last_tested']=None
            reg['items'][p['id']]=p
            if reg['active_id'] is None:reg['active_id']=p['id']
            self._sync_settings(p);self._changed();return self.list()
    def activate(self,pid,body):
        with self._metadata_write():
            self._expected(body);p=self._find(pid);self._registry()['active_id']=pid;self._sync_settings(p);self._changed();return self.list()
    def delete(self,pid,body):
        with self._metadata_write():
            self._expected(body);p=self._find(pid)
            if self.store.connection.execute("SELECT 1 FROM jobs WHERE status IN ('QUEUED','RUNNING') AND json_extract(document,'$.provider_identity.profile_id')=? LIMIT 1",(pid,)).fetchone():raise FlowError('TEXT_INTERFACE_IN_USE','尚有排队或执行任务引用该接口，不能移除。',409)
            if self.store.connection.execute("SELECT 1 FROM text_interface_requests WHERE profile_id=? AND json_extract(document,'$.status')='RUNNING' LIMIT 1",(pid,)).fetchone():raise FlowError('TEXT_INTERFACE_IN_USE','该接口有未决手动测试，不能移除。',409)
            p['deleted']=True;p['removed_at']=time.time()
            if self._registry()['active_id']==pid:self._registry()['active_id']=None;self.store.state['workbench']['settings']={'name':'','base_url':'','model':'','api_key_configured':False,'config_revision':0}
            self._changed();return self.list()
    def execution(self,body):
        require_real(self.engine,body.get('mode'))
        with self._metadata_write():
            self._expected(body);mode=body.get('mode')
            if mode not in ('fixture','real'):raise FlowError('INVALID_EXECUTION_MODE','mode必须是fixture或real。',422)
            if self.store.connection.execute("SELECT 1 FROM jobs WHERE status IN ('QUEUED','RUNNING') LIMIT 1").fetchone():raise FlowError('TEXT_QUEUE_BUSY','队列有未完成任务，不能切换执行模式。',409)
            if self.store.connection.execute("SELECT 1 FROM text_interface_requests WHERE json_extract(document,'$.status')='RUNNING' LIMIT 1").fetchone():raise FlowError('TEXT_QUEUE_BUSY','手动接口测试尚未完成。',409)
            reg=self._registry()
            if mode=='real' and not self._configured(reg['items'].get(reg['active_id'])):raise FlowError('TEXT_INTERFACE_UNCONFIGURED','请选择完整配置的真实接口。',422)
            reg['mode']=mode;self._changed();return self.list()
    def capacity(self,pid,body):
        cap=self._capacity(body.get('capacity'))
        with self._metadata_write():
            self._expected(body);p=self._find(pid);identity_contract.freeze_legacy_alias(p)
            p['capacity']=cap;p['capacity_source']={k:{'source':'manual','updated_at':time.time()} for k in cap}
            self._sync_settings(p);self._changed();return self.list()
    def _models_credentials(self,base_url,api_key=None,profile_id=None):
        from .domains import _valid_base_url,_windows_unprotect
        if not isinstance(base_url,str) or not base_url.strip():raise FlowError('TEXT_MODELS_ADDRESS_REQUIRED','请先填写接口地址。',422)
        base=base_url.strip()
        if not _valid_base_url(base):raise FlowError('INVALID_TEXT_INTERFACE','接口地址必须是HTTPS或本机HTTP，不能含凭据、查询或片段。',422)
        if api_key is not None and not isinstance(api_key,str):raise FlowError('INVALID_TEXT_INTERFACE','api_key必须是文本。',422)
        if profile_id is not None and (not isinstance(profile_id,str) or not profile_id):raise FlowError('INVALID_TEXT_INTERFACE','profile_id必须是已保存接口ID。',422)
        key=api_key or ''
        scoped=hasattr(self.store,'read_context') and not getattr(self.store.lock.local,'depth',0)
        with (self.store.read_context() if scoped else self.store.lock):
            if scoped:
                row=self.store.connection.execute("SELECT value FROM meta WHERE key='workbench'").fetchone()
                self.store.state['workbench']=json.loads(row['value']) if row else {}
            p=self._find(profile_id) if profile_id else None
            if not key and p:
                def normalized(value):
                    value=(value or '').strip().rstrip('/')
                    return value[:-len('/chat/completions')] if value.endswith('/chat/completions') else value
                if normalized(base)!=normalized(p.get('base_url')):raise FlowError('TEXT_MODELS_KEY_ADDRESS_MISMATCH','接口地址已改变，请为新地址重新输入密钥；不会转发原接口保存的密钥。',422)
            if not key and p and self.domains._has_credential(p):
                try:key=_windows_unprotect(self.domains._credential_path(p['credential_ref']).read_bytes()).decode('utf-8')
                except Exception:raise FlowError('TEXT_MODELS_KEY_UNAVAILABLE','已保存密钥当前无法解密，请重新输入密钥。',503) from None
        if not key:raise FlowError('TEXT_MODELS_KEY_REQUIRED','请先输入密钥，或选择已有密钥的已保存接口。',422)
        if any(ord(c)<32 or ord(c)==127 for c in key):raise FlowError('INVALID_TEXT_INTERFACE','密钥包含无效控制字符，请重新输入。',422)
        return base,key

    def _fetch_models(self,base,key,selected_model=''):
        base=base.rstrip('/');base=base[:-len('/chat/completions')] if base.endswith('/chat/completions') else base
        url=base if base.endswith('/models') else base+'/models'
        req=urllib.request.Request(url,headers={'Authorization':'Bearer '+key,'Accept':'application/json'},method='GET')
        try:
            with urllib.request.build_opener(NoRedirect()).open(req,timeout=30) as response:
                raw=response.read(2*1024*1024+1)
                if len(raw)>2*1024*1024:raise FlowError('TEXT_MODELS_RESPONSE_TOO_LARGE','模型列表响应超过2MiB限制；未重试。',502)
                obj=json.loads(raw.decode('utf-8'))
            def clean(value):
                if isinstance(value,str):return value.replace(key,'[REDACTED]')
                if isinstance(value,list):return [clean(x) for x in value]
                if isinstance(value,dict):return {clean(k):clean(v) for k,v in value.items()}
                return value
            obj=clean(obj)
            if not isinstance(obj,dict) or not ('data' in obj or 'items' in obj):raise ValueError('shape')
            rows=obj.get('data',obj.get('items'));items=[];capacity={}
            if not isinstance(rows,list):raise ValueError('shape')
            for row in rows:
                if not isinstance(row,dict) or not isinstance(row.get('id'),str):continue
                item={'id':row['id']}
                for field in ('owned_by','name'):
                    if isinstance(row.get(field),str):item[field]=row[field]
                known={};model_capacity=row.get('capacity') if isinstance(row.get('capacity'),dict) else {}
                aliases={'context_tokens':('context_tokens','context_length','context_window'),'input_tokens':('input_tokens','max_input_tokens'),'output_tokens':('output_tokens','max_output_tokens','max_completion_tokens')}
                for field,names in aliases.items():
                    for candidate in (model_capacity.get(field),*(row.get(name) for name in names)):
                        if type(candidate) is int and 1<=candidate<=10000000:known[field]=candidate;break
                if known:item['capacity']=known
                if row['id']==selected_model:capacity=known
                items.append(item)
            if rows and not items:raise ValueError('missing model identifiers')
        except FlowError:raise
        except urllib.error.HTTPError as exc:
            code=exc.code
            error_body=b''
            if code==403:
                try:error_body=exc.read(8192)
                except (OSError,ValueError):pass
            exc.close()
            errors={401:('TEXT_MODELS_UNAUTHORIZED','接口拒绝密钥（401），请检查密钥。',401),403:('TEXT_MODELS_FORBIDDEN','模型列表请求被拒绝（403）；可能是密钥权限或服务商安全策略，请联系服务商核对。',403),404:('TEXT_MODELS_NOT_FOUND','接口未提供该模型列表地址（404），请检查服务地址；仍可手动填写模型。',404),429:('TEXT_MODELS_RATE_LIMITED','模型列表读取受限（429），请稍后手动重试。',429)}
            if code==403 and error_body:
                try:
                    data=json.loads(error_body.decode('utf-8','replace'))
                    if isinstance(data,dict) and data.get('cloudflare_error') is True and str(data.get('error_code'))=='1010':
                        import re
                        ray=data.get('ray_id')
                        ray=('，Ray ID '+ray) if isinstance(ray,str) and re.fullmatch(r'[a-fA-F0-9]{8,32}',ray) and key not in ray else ''
                        errors[403]=('TEXT_MODELS_SECURITY_BLOCKED','模型列表请求被服务商安全策略拦截（Cloudflare 1010'+ray+'）；请联系服务商放行 API 客户端。可手动输入模型，但仍需验证生成接口。',403)
                except (ValueError,TypeError):pass
            if 300<=code<400:error=('TEXT_MODELS_REDIRECT_REJECTED','接口返回重定向，已拒绝转发密钥；请填写最终服务地址。',502)
            else:error=errors.get(code,('TEXT_MODELS_UPSTREAM_ERROR','服务商读取模型列表返回错误；未调用chat、未重试。',502))
            raise FlowError(error[0],error[1],error[2]) from None
        except urllib.error.URLError as exc:
            reason=exc.reason
            if isinstance(reason,ssl.SSLError):raise FlowError('TEXT_MODELS_TLS_FAILED','TLS或证书校验失败；未发送chat请求。',502) from None
            if isinstance(reason,TimeoutError):raise FlowError('TEXT_MODELS_TIMEOUT','读取模型列表超时；未自动重试。',504) from None
            raise FlowError('TEXT_MODELS_NETWORK_FAILED','无法连接模型列表服务，请检查网络和地址；未自动重试。',502) from None
        except ssl.SSLError:raise FlowError('TEXT_MODELS_TLS_FAILED','TLS或证书校验失败；未发送chat请求。',502) from None
        except TimeoutError:raise FlowError('TEXT_MODELS_TIMEOUT','读取模型列表超时；未自动重试。',504) from None
        except OSError:raise FlowError('TEXT_MODELS_NETWORK_FAILED','无法连接模型列表服务，请检查网络和地址；未自动重试。',502) from None
        except Exception:raise FlowError('TEXT_MODELS_INVALID_RESPONSE','模型列表响应格式不受支持；仍可手动填写模型，未调用chat。',502) from None
        return {'items':items,'capacity':capacity or None,'capacity_source':'models' if capacity else 'unknown','message':'只读取模型列表；容量字段缺失时保持未知，不代表生产可用。'}

    def models_preview(self,body):
        base,key=self._models_credentials(body.get('base_url'),body.get('api_key'),body.get('profile_id'))
        return self._fetch_models(base,key)

    def models(self,pid,body):
        scoped=hasattr(self.store,'read_context') and not getattr(self.store.lock.local,'depth',0)
        with (self.store.read_context() if scoped else self.store.lock):
            if scoped:
                row=self.store.connection.execute("SELECT value FROM meta WHERE key='workbench'").fetchone()
                self.store.state['workbench']=json.loads(row['value']) if row else {}
            self._expected(body);p=copy.deepcopy(self._find(pid));base,key=self._models_credentials(p.get('base_url'),profile_id=pid)
        result=self._fetch_models(base,key,p.get('model',''))
        with (self.store.project_write(None) if scoped else self.store.lock):
            self._expected(body);current=self._find(pid)
            if current['config_revision']!=p['config_revision']:raise FlowError('REVISION_CONFLICT','接口配置已修改。',409)
            current['model_catalog']={'items':result['items'],'capacity':result['capacity'],'queried_at':time.time()};self._changed()
            return {'revision':self.store.state['workbench']['revision'],**result}
    def _record_event(self,pid,rid,kind,payload):
        # A streamed event is an append-only row; loading and rewriting the whole
        # workbench on every flush blocks unrelated project and worker updates.
        with self.store._short_write() as db:
            db.execute('INSERT INTO text_interface_events(profile_id,request_id,kind,payload,created_at) VALUES(?,?,?,?,?)',(pid,rid,kind,json.dumps(redact(payload),ensure_ascii=False),time.time()))
    def test(self,pid,body):
        if production(self.engine) and body.get('confirm_paid') is not True:
            raise FlowError('TEST_CONFIRM_REQUIRED','请确认本次真实接口测试可能产生少量费用。',422)
        mode=body.get('test_mode');rid=body.get('request_id')
        if mode not in ('basic_text','schema','schema_stream'):raise FlowError('INVALID_TEST_MODE','不支持的测试模式。',422)
        if not isinstance(rid,str) or not rid.strip() or len(rid)>200:raise FlowError('REQUEST_ID_REQUIRED','需要唯一request_id。',422)
        with (self.store.project_write(None) if not getattr(self.store.lock.local,'depth',0) else self.store.lock):
            p=self._find(pid);row=self.store.connection.execute('SELECT document FROM text_interface_requests WHERE profile_id=? AND request_id=?',(pid,rid)).fetchone()
            if row:
                record=json.loads(row['document'])
                if record['test_mode']!=mode:raise FlowError('REQUEST_ID_CONFLICT','该request_id已用于不同测试。',409)
                result=copy.deepcopy(record['result'])
                if record['status']=='RUNNING':
                    events=self.store.connection.execute('SELECT kind,payload FROM text_interface_events WHERE profile_id=? AND request_id=? ORDER BY event_id',(pid,rid)).fetchall()
                    result.update(status='UNKNOWN',error='原测试仍在执行或中断后未决；同编号不会再次发送。',physical_dispatch_count=int(any(e['kind']=='dispatch_started' for e in events)))
                return {'revision':self.store.state['workbench']['revision'],'result':result,'interfaces':self.list()}
            from .maintenance import require_writable
            require_writable(self.store.root)
            self._expected(body)
            if not self._configured(p):raise FlowError('TEXT_INTERFACE_UNCONFIGURED','接口尚未配置完整。',422)
            identity=self.identity(p);at=time.time();result={'profile_id':pid,'config_revision':p['config_revision'],'test_mode':mode,'request_id':rid,'status':'UNKNOWN','checks':{k:'UNKNOWN' for k in CHECKS},'sample':'','usage':{},'physical_dispatch_count':0,'started_at':at,'finished_at':None,'error':None,'production_acceptance':False,'elapsed_seconds':None,'first_content_seconds':None}
            record={'test_mode':mode,'identity':identity,'owner_pid':os.getpid(),'status':'RUNNING','result':result}
            self.store.connection.execute('INSERT INTO text_interface_requests VALUES(?,?,?)',(pid,rid,json.dumps(record,ensure_ascii=False)));self._changed()
        schema={'type':'object','properties':{'ok':{'type':'boolean'}},'required':['ok'],'additionalProperties':False}
        request={'system':'Reply with exactly {"ok":true}. This is a tiny connectivity capability sample only.','payload':{'sample':'ok'},'_provider_identity':identity,'_transport_options':{'stream':mode=='schema_stream','max_tokens':128,'frozen_output_limit':identity['transport_output_limit']},'response_format':{'type':'json_schema','json_schema':{'name':'r52_interface_sample','strict':True,'schema':schema}} if mode!='basic_text' else None}
        received=False;began=time.monotonic()
        def sink(kind,payload):
            nonlocal received
            self._record_event(pid,rid,kind,payload)
            if kind=='dispatch_started':result['physical_dispatch_count']=1
            if kind in ('wire_chunk','stream_chunk'):received=True;result['checks']['connection']='PASSED'
            if kind=='stream_chunk' and result['first_content_seconds'] is None:result['first_content_seconds']=round(time.monotonic()-began,3)
        try:
            output=RealProvider(self.load_configuration).dispatch(request,event_sink=sink);result['sample']=output['raw'][:8192];result['usage']=output.get('usage',{});result['first_content_seconds']=(output.get('artifacts',{}).get('stream_metrics') or {}).get('first_content_seconds',result['first_content_seconds']);result['checks']['connection']='PASSED';result['checks']['text']='PASSED' if output['raw'].strip() else 'FAILED'
            if mode!='basic_text':
                try:value=json.loads(output['raw']);valid=isinstance(value,dict) and set(value)=={'ok'} and value['ok'] is True
                except Exception:valid=False
                result['checks']['structure']='PASSED' if valid else 'FAILED'
            if mode=='schema_stream':result['checks']['streaming']='PASSED' if output.get('artifacts',{}).get('streamed') else 'FAILED'
            result['status']='FAILED' if 'FAILED' in result['checks'].values() else 'PASSED'
        except ProviderFailure as exc:
            result['sample']=exc.raw[:8192];result['usage']=exc.usage;result['error']=str(exc);result['status']='UNKNOWN' if exc.unknown else 'FAILED'
            if not received:result['checks']['connection']='UNKNOWN' if exc.unknown else 'FAILED'
            if mode=='schema_stream':result['checks']['streaming']='UNKNOWN' if exc.unknown else 'FAILED'
            self._record_event(pid,rid,'terminal_error',{'raw':exc.raw,'usage':exc.usage,'artifacts':exc.artifacts,'unknown':exc.unknown})
        result['finished_at']=time.time();result['elapsed_seconds']=round(time.monotonic()-began,3)
        with (self.store.project_write(None) if not getattr(self.store.lock.local,'depth',0) else self.store.lock):
            record.update(status=result['status'],result=result);self.store.connection.execute('UPDATE text_interface_requests SET document=? WHERE profile_id=? AND request_id=?',(json.dumps(record,ensure_ascii=False),pid,rid))
            p=self._registry()['items'][pid]
            if not p.get('deleted') and identity_contract.matching_version(p,identity):p.update(status=result['status'],last_tested=result['finished_at'],protocol_sample=copy.deepcopy(result))
            self._changed();return {'revision':self.store.state['workbench']['revision'],'result':result,'interfaces':self.list()}

def add_routes(router,service):
    from fastapi import Body
    @router.get('/text-interfaces')
    def listing():return service.list()
    @router.post('/text-interfaces')
    def create(body:dict=Body(...)):return service.save(body)
    @router.post('/text-interfaces/execution')
    def execution(body:dict=Body(...)):return service.execution(body)
    @router.post('/text-interfaces/models-preview')
    def models_preview(body:dict=Body(...)):return service.models_preview(body)
    @router.patch('/text-interfaces/{profile_id}')
    def update(profile_id:str,body:dict=Body(...)):return service.save(body,profile_id)
    @router.delete('/text-interfaces/{profile_id}')
    def delete(profile_id:str,body:dict=Body(...)):return service.delete(profile_id,body)
    @router.post('/text-interfaces/{profile_id}/activate')
    def activate(profile_id:str,body:dict=Body(...)):return service.activate(profile_id,body)
    @router.post('/text-interfaces/{profile_id}/models')
    def models(profile_id:str,body:dict=Body(...)):return service.models(profile_id,body)
    @router.post('/text-interfaces/{profile_id}/test')
    def test(profile_id:str,body:dict=Body(...)):return service.test(profile_id,body)
    @router.post('/text-interfaces/{profile_id}/capacity')
    def capacity(profile_id:str,body:dict=Body(...)):return service.capacity(profile_id,body)
