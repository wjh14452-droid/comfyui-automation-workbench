"""R52-only media profiles. Saving or switching mode never dispatches a task."""
from pathlib import Path
import copy,hashlib,json,re,uuid
from .store import FlowError
from .provider import redact
from .production_policy import production,require_real

PROTOCOLS={'image':('openai-images','comfyui'),'video':('minimax-h3','comfyui')}
PROFILE_FIELDS={'id','name','kind','protocol','base_url','model','api_key','image_size','quality','resolution','workflow','bindings','poll_timeout','poll_interval','mask_python','mask_model_dir'}

def digest(value):return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

class MediaSettings:
    def __init__(self,engine):
        self.engine,self.store=engine,engine.store
        self.credentials=Path(self.store.root)/'workbench/credentials'
        if self._nested_registry() is not None:return
        if self._can_read():
            with self.store.read_context():
                exists=self.store.connection.execute(
                    "SELECT 1 FROM meta WHERE key='workbench' AND json_type(value,'$.media_settings')='object'"
                ).fetchone()
            if exists:return
        with self._write():
            wb=self.store.state['workbench']
            wb.setdefault('revision',0)
            if 'media_settings' not in wb:
                wb['media_settings']={'mode':'real' if production(self.engine) else 'fixture','active':{'image':None,'video':None},'items':{}}
                self.store.save()
    def _registry(self):return self.store.state['workbench']['media_settings']
    def _nested_registry(self):
        if getattr(getattr(self.store.lock,'local',None),'depth',0):
            return self.store.state.get('workbench',{}).get('media_settings')
    def _can_read(self):
        return hasattr(self.store,'read_context') and not getattr(getattr(self.store.lock,'local',None),'depth',0)
    def _write(self):
        return self.store.project_write(None) if hasattr(self.store,'project_write') else self.store.lock
    def _key_path(self,p):
        ref=p.get('credential_ref','')
        return self.credentials/(ref+'.dpapi') if re.fullmatch(r'media-[a-f0-9]{32}',ref) else None
    def _configured(self,p):
        if not p or not p.get('base_url'):return False
        if p.get('protocol')=='comfyui':return bool(p.get('workflow') and p.get('bindings',{}).get('prompt'))
        path=self._key_path(p)
        return bool(p.get('model') and path and path.is_file())
    def _identity(self,p):
        fields={k:v for k,v in p.items() if k not in ('api_key_configured',)}
        from .comfy_legacy import is_h3_reference
        return {'mode':'real','provider_id':p['id'],'profile_id':p['id'],'protocol':p['protocol'],'kind':p['kind'],
                'configured':self._configured(p),'configuration_sha256':digest(fields),'config_revision':p['config_revision'],
                'model':p.get('model',''),'endpoint':p['base_url'],
                'supports_outfit_inpaint':p['protocol']=='comfyui' and p['kind']=='image' and p.get('bindings',{}).get('strategy')=='legacy_flux' and Path(p.get('mask_python') or '').is_file() and all((Path(p.get('mask_model_dir') or '')/name).is_file() for name in ('config.json','preprocessor_config.json','model.safetensors','face_detector.onnx')),
                'supports_outfit_reference':p['protocol']=='comfyui' and p['kind']=='image' and p.get('bindings',{}).get('strategy')=='qwen_image_21',
                'supports_audio_references':p['protocol']=='minimax-h3' or (p['protocol']=='comfyui' and p.get('bindings',{}).get('strategy')=='legacy_h3' and is_h3_reference(p.get('workflow',{})))}
    def _public(self,p):
        output=redact(copy.deepcopy(p));output.pop('credential_ref',None)
        path=self._key_path(p);has_key=bool(path and path.is_file())
        output.update(configured=self._configured(p),api_key_configured=has_key,api_key_masked='••••••••' if has_key else '')
        return output
    def list(self):
        nested=self._nested_registry()
        if nested is not None:
            revision=self.store.state['workbench']['revision']
            reg=copy.deepcopy(nested)
        elif self._can_read():
            with self.store.read_context():
                row=self.store.connection.execute("SELECT json_extract(value,'$.revision'),json_extract(value,'$.media_settings') FROM meta WHERE key='workbench'").fetchone()
            reg=json.loads(row[1]) if row and row[1] else {'mode':'real' if production(self.engine) else 'fixture','active':{'image':None,'video':None},'items':{}}
            revision=(row[0] or 0) if row else 0
        else:
            with self.store.lock:
                revision=self.store.state['workbench']['revision']
                reg=copy.deepcopy(self._registry())
        return {'revision':revision,'mode':'real' if production(self.engine) else reg['mode'],'active':reg['active'],
                'items':[self._public(p) for p in reg['items'].values()],
                'protocols':copy.deepcopy(PROTOCOLS),'notes':'保存接口配置不会生成图片或视频。'}
    def public(self):
        result=self.list()
        result['fixture_locked']=getattr(self.engine.provider,'execution_policy','fixture')=='fixture'
        result['effective_mode']='fixture' if result['fixture_locked'] else result['mode']
        for kind,protocol in [('image','openai-images'),('video','minimax-h3')]:
            row=next((p for p in result['items'] if p['id']==result['active'].get(kind)),None)
            result[kind]={**(row or {'base_url':'','model':'','api_key_configured':False}),
                          'kind':row['protocol'] if row else protocol,'media_kind':kind}
        result['capabilities']={'image_protocols':list(PROTOCOLS['image']),'video_protocols':list(PROTOCOLS['video']),
                                'real_calls_tested':False,'fixture_only_by_default':not production(self.engine)}
        return result
    def configure(self,body):
        if isinstance(body,dict) and 'mode' in body:require_real(self.engine,body['mode'])
        if not isinstance(body,dict) or set(body)-{'expected_revision','mode','image','video'}:
            raise FlowError('MEDIA_SETTINGS_INVALID','媒体设置字段无效。',422)
        with self._write():
            revision=self.store.state['workbench']['revision']
            if type(body.get('expected_revision')) is not int or body['expected_revision']!=revision:
                raise FlowError('REVISION_CONFLICT','媒体设置已变化，请刷新后重试。',409,{'current_revision':revision})
            for kind in PROTOCOLS:
                if kind not in body:continue
                fields=body[kind]
                if not isinstance(fields,dict):raise FlowError('MEDIA_PROFILE_INVALID','图片/视频设置需要对象。',422)
                active=self._registry()['active'].get(kind)
                if not active and not any(fields.get(k) for k in ('base_url','model','api_key','workflow','bindings')):continue
                profile={k:copy.deepcopy(v) for k,v in fields.items() if k in PROFILE_FIELDS and k not in ('kind',)}
                profile.update(kind=kind,protocol=fields.get('kind',fields.get('protocol',PROTOCOLS[kind][0])),
                               name=fields.get('name','图片接口' if kind=='image' else '视频接口'))
                if active:profile['id']=active
                self.save({'expected_revision':self.store.state['workbench']['revision'],'profile':profile})
            if 'mode' in body:self.save({'expected_revision':self.store.state['workbench']['revision'],'mode':body['mode']})
            return self.public()
    def enqueue_profile(self,kind):
        if kind not in PROTOCOLS:raise FlowError('MEDIA_KIND_INVALID','媒体类型无效。',422)
        nested=self._nested_registry()
        if nested is not None:
            mode=nested['mode']
            p=nested['items'].get(nested['active'].get(kind))
        elif self._can_read():
            with self.store.read_context():
                row=self.store.connection.execute(
                    "SELECT json_extract(value,'$.media_settings.mode'), "
                    "json_extract(value,'$.media_settings.items.' || json_quote(json_extract(value,?))) "
                    "FROM meta WHERE key='workbench'",('$.media_settings.active.'+kind,)
                ).fetchone()
            mode=row[0] if row else 'fixture'
            p=json.loads(row[1]) if row and row[1] else None
        else:
            with self.store.lock:
                reg=self._registry();mode=reg['mode']
                p=copy.deepcopy(reg['items'].get(reg['active'].get(kind)))
        if mode=='fixture' and not production(self.engine):
            return {'mode':'fixture','provider_id':'r52-media-fixture','profile_id':'r52-media-fixture','kind':kind,
                    'protocol':'fixture','configured':True,'configuration_sha256':'r52-media-fixture-v1','offline_fake':True}
        return self._identity(p) if p else {'mode':'real','kind':kind,'configured':False,'provider_id':None}
    def load_configuration(self,identity):
        from .domains import _windows_unprotect
        profile_id=identity.get('provider_id',identity.get('profile_id'))
        nested=self._nested_registry()
        if nested is not None:
            p=copy.deepcopy(nested['items'].get(profile_id))
        elif self._can_read():
            with self.store.read_context():
                row=self.store.connection.execute(
                    "SELECT item.value FROM meta, json_each(meta.value,'$.media_settings.items') item "
                    "WHERE meta.key='workbench' AND item.key=?",(profile_id,)
                ).fetchone()
            p=json.loads(row[0]) if row else None
        else:
            with self.store.lock:
                p=copy.deepcopy(self._registry()['items'].get(profile_id))
        if not p:return {'configured':False,'configuration_mismatch':True}
        current=self._identity(p)
        if any(current.get(k)!=identity.get(k) for k in ('configuration_sha256','config_revision','protocol','kind','endpoint','model')):
            return {'configured':False,'configuration_mismatch':True}
        config={**p,**current}
        if not current['configured']:return config
        path=self._key_path(p)
        if path and path.is_file():config['api_key']=_windows_unprotect(path.read_bytes()).decode('utf-8')
        return config
    def save(self,body):
        if isinstance(body,dict) and 'mode' in body:require_real(self.engine,body['mode'])
        from .domains import _valid_base_url,_windows_protect
        from .maintenance import require_writable
        if not isinstance(body,dict) or set(body)-{'expected_revision','profile','mode','active'}:
            raise FlowError('MEDIA_SETTINGS_INVALID','媒体设置字段无效。',422)
        data=body.get('profile')
        protected=None;credential_ref=None
        if data is not None:
            if not isinstance(data,dict) or set(data)-PROFILE_FIELDS:raise FlowError('MEDIA_PROFILE_INVALID','媒体接口字段无效。',422)
            if 'api_key' in data:
                if not isinstance(data['api_key'],str):raise FlowError('MEDIA_PROFILE_INVALID','密钥必须是文本。',422)
                key=data['api_key'].strip()
                if any(ord(c)<32 or ord(c)==127 for c in key):raise FlowError('MEDIA_PROFILE_INVALID','密钥不能包含控制字符。',422)
                if key:
                    protected=_windows_protect(key.encode());credential_ref='media-'+uuid.uuid4().hex
        with self._write():
            require_writable(self.store.root)
            revision=self.store.state['workbench']['revision']
            if type(body.get('expected_revision')) is not int or body['expected_revision']!=revision:
                raise FlowError('REVISION_CONFLICT','媒体设置已变化，请刷新后重试。',409,{'current_revision':revision})
            reg=self._registry();profile=None
            if data is not None:
                pid=data.get('id') or 'media-'+uuid.uuid4().hex
                if not isinstance(pid,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}',pid):raise FlowError('MEDIA_PROFILE_INVALID','媒体接口编号无效。',422)
                previous=reg['items'].get(pid,{})
                profile={**copy.deepcopy(previous),**{k:copy.deepcopy(v) for k,v in data.items() if k not in ('api_key','id')},'id':pid}
                kind=profile.get('kind');protocol=profile.get('protocol')
                if kind not in PROTOCOLS or protocol not in PROTOCOLS[kind]:raise FlowError('MEDIA_PROTOCOL_INVALID','请选择对应的图片或视频协议。',422)
                for key in ('name','base_url','model'):
                    if key in profile and not isinstance(profile[key],str):raise FlowError('MEDIA_PROFILE_INVALID',key+'必须是文本。',422)
                    profile[key]=profile.get(key,'').strip()
                if not profile['name'] or not profile['base_url'] or not _valid_base_url(profile['base_url']):raise FlowError('MEDIA_PROFILE_INVALID','请填写名称与合法服务地址。',422)
                for key,default,maximum in [('poll_timeout',300,3600),('poll_interval',1,60)]:
                    value=profile.get(key,default)
                    if type(value) not in (int,float) or not .01<=value<=maximum:raise FlowError('MEDIA_PROFILE_INVALID',key+'范围无效。',422)
                    profile[key]=value
                if protocol=='comfyui':
                    if not isinstance(profile.get('workflow',{}),dict) or not isinstance(profile.get('bindings',{}),dict):raise FlowError('MEDIA_WORKFLOW_INVALID','需要API格式workflow对象与bindings对象。',422)
                    # API keys belong to DPAPI storage, never embedded in graph JSON.
                    def private_keys(value):
                        if isinstance(value,dict):return any(re.search(r'(?i)api.?key|authorization|password|secret|access_token|control_token|^token$|^key$',str(k)) or private_keys(v) for k,v in value.items())
                        if isinstance(value,list):return any(private_keys(v) for v in value)
                        return False
                    if private_keys(profile.get('workflow',{})):raise FlowError('MEDIA_WORKFLOW_SECRET','请移除workflow中的接口密钥，密钥只能填独立密钥框。',422)
                profile['config_revision']=int(previous.get('config_revision',0))+1
                if credential_ref:profile['credential_ref']=credential_ref
                reg['items'][pid]=profile
                if not reg['active'].get(kind):reg['active'][kind]=pid
            active=body.get('active')
            if active is not None:
                if not isinstance(active,dict) or set(active)-set(PROTOCOLS):raise FlowError('MEDIA_ACTIVE_INVALID','active只支持image/video。',422)
                for kind,pid in active.items():
                    p=reg['items'].get(pid)
                    if not p or p['kind']!=kind:raise FlowError('MEDIA_ACTIVE_INVALID','所选媒体接口类型不匹配。',422)
                    reg['active'][kind]=pid
            if 'mode' in body:
                if body['mode'] not in ('fixture','real'):raise FlowError('MEDIA_MODE_INVALID','媒体模式只支持fixture/real。',422)
                jobs=self.store.state.get('jobs',{}).values()
                pending=any(str(j.get('kind','')).startswith('media_') and j.get('status') in ('QUEUED','RUNNING') for j in jobs)
                if hasattr(self.store,'connection'):
                    pending=pending or self.store.connection.execute(
                        "SELECT 1 FROM jobs WHERE status IN ('QUEUED','RUNNING') AND kind GLOB 'media_*' LIMIT 1"
                    ).fetchone()
                if pending:
                    raise FlowError('MEDIA_QUEUE_BUSY','媒体任务尚未结束，不能切换模式。',409)
                reg['mode']=body['mode']
            if credential_ref:
                self.credentials.mkdir(parents=True,exist_ok=True)
                with (self.credentials/(credential_ref+'.dpapi')).open('xb') as stream:stream.write(protected)
            self.store.state['workbench']['revision']+=1;self.store.save()
            return self.list()
