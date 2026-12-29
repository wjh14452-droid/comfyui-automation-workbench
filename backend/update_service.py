"""Local publishing API and application-host mailbox; official Velopack applies packages."""
from pathlib import Path
import hashlib,json,os,re,shutil,subprocess,threading,time,uuid
from .store import FlowError
from .publisher_trust import verify_feed

ROOT=Path(__file__).resolve().parent.parent
ID=re.compile(r'[A-Za-z0-9_-]{1,96}\Z')
VERSION=re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-[0-9A-Za-z.-]+)?\Z')
TERMINAL={'SUCCEEDED','FAILED','COMPLETED','ROLLED_BACK','NO_UPDATE','UPDATE_AVAILABLE','INSTALLED','STOPPED','REJECTED','IDLE'}


def read(path,default=None):
    if not path.exists():return default
    try:
        if path.stat().st_size>1024*1024:raise ValueError('oversized')
        return json.loads(path.read_text('utf-8'))
    except (OSError,ValueError):raise FlowError('UPDATE_RECEIPT_INVALID','更新记录无法完整读取，已停止新的更新操作。',409)


def atomic(path,body):
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name('.t'+uuid.uuid4().hex[:16])
    with temporary.open('x',encoding='utf-8') as stream:
        json.dump(body,stream,ensure_ascii=False,sort_keys=True,indent=2)
        stream.flush();os.fsync(stream.fileno())
    os.replace(temporary,path)


def official_release(feed,pack_id,version,channel):
    """Bind a builder receipt to actual official full-package content, after trust verification."""
    index=read(Path(feed)/('releases.'+channel+'.json'),{})
    for asset in index.get('Assets',[]):
        if asset.get('PackageId')!=pack_id or str(asset.get('Version'))!=version or asset.get('Type')!='Full':continue
        name=asset.get('FileName','')
        if not name or Path(name).name!=name:raise FlowError('PACKAGE_IDENTITY_MISMATCH','官方发行文件名不安全。',422)
        target=Path(feed)/name
        if not target.is_file() or target.stat().st_size!=asset.get('Size'):raise FlowError('PACKAGE_IDENTITY_MISMATCH','官方完整包缺失或大小不匹配。',422)
        digest=hashlib.sha256()
        with target.open('rb') as stream:
            for block in iter(lambda:stream.read(1024*1024),b''):digest.update(block)
        if digest.hexdigest()!=str(asset.get('SHA256','')).lower():raise FlowError('PACKAGE_IDENTITY_MISMATCH','官方完整包与发行目录不一致。',422)
        return {'app_id':pack_id,'version':version,'channel':channel,'file':name,'sha256':digest.hexdigest(),'bytes':target.stat().st_size}
    raise FlowError('PACKAGE_IDENTITY_MISMATCH','已验证发行目录中没有本次应用、版本和渠道的完整包。',422)


class UpdateService:
    def __init__(self,store):self.store=store;self.root=Path(store.data_dir)/'updates'

    def status(self):
        host=read(self.root/'host.json',{}) or {}
        heartbeat=host.get('heartbeat',0)
        online=bool(host and isinstance(heartbeat,(int,float)) and 0<=time.time()-heartbeat<12 and host.get('entry_mode')=='VELOPACK')
        config=read(self.root/'publisher-tools.json',{}) or {}
        feeds=[]
        if (self.root/'feeds').is_dir():
            for file in sorted((self.root/'feeds').glob('*/import.json')):
                record=read(file,{})
                if record:feeds.append(record)
        source=Path(config.get('source_root',str(ROOT)))
        return {'engine':'Velopack','integration_status':'HOST_CONNECTED' if online else 'SOURCE_LAUNCHER',
                'capability':online,'status':'READY' if online else 'DESKTOP_HOST_REQUIRED',
                'install_allowed':online,'host':host if online else None,
                'maintenance':(self.root/'maintenance.json').exists(),
                'operation':read(self.root/'operation.json'), 'last_install':read(self.root/'last-install.json'), 'feeds':feeds,
                'publisher':{'configured':bool(config),'tools':config,
                             'available':bool(config) and (source/'tools/build_velopack.py').is_file(),
                             'production_signing_configured':bool(config.get('trusted_publisher_thumbprint'))},
                'release_catalog_available':True,
                'note':'程序文件由官方SDK更新；维护锁、数据迁移与worker协调由本应用管理。'}

    def configure(self,body):
        allowed={'python','dependency_site','vpk_dll','trusted_publisher_thumbprint','source_root'}
        if set(body)-allowed:raise FlowError('INVALID_PUBLISHER_CONFIG','打包工具配置字段无效。',422)
        result={k:str(body.get(k,'')).strip() for k in allowed}
        for key,expected in [('python','python.exe'),('vpk_dll','vpk.dll')]:
            path=Path(result[key])
            if not path.is_absolute() or path.name.lower()!=expected or not path.is_file():
                raise FlowError('PUBLISHER_TOOL_MISSING','请选择有效的本机'+expected+'。',422)
        site=Path(result['dependency_site'])
        if not site.is_absolute() or not site.is_dir():raise FlowError('PUBLISHER_TOOL_MISSING','依赖目录不存在。',422)
        source=Path(result['source_root'] or str(ROOT))
        if not source.is_absolute() or not (source/'tools/build_velopack.py').is_file() or not (source/'r52_desktop.py').is_file():
            raise FlowError('PUBLISHER_SOURCE_MISSING','请选择本机R52发布源码目录。',422)
        result['source_root']=str(source)
        pin=result['trusted_publisher_thumbprint'].replace(' ','').upper()
        if pin and not re.fullmatch('[0-9A-F]{40}',pin):raise FlowError('INVALID_SIGNER','证书指纹需为40位十六进制。',422)
        result['trusted_publisher_thumbprint']=pin
        with self.store.lock:
            self._idle();atomic(self.root/'publisher-tools.json',result)
        return self.status()

    def _idle(self):
        op=read(self.root/'operation.json',{}) or {}
        if (self.root/'command.json').exists() or (op and str(op.get('status','')).upper() not in TERMINAL):
            raise FlowError('UPDATE_IN_PROGRESS','已有发布或更新操作正在处理，请先查看回执。',409)

    def _request(self,body,action):
        rid=body.get('request_id','')
        if not isinstance(rid,str) or not ID.fullmatch(rid):raise FlowError('REQUEST_ID_REQUIRED','需要有效的更新请求编号。',422)
        digest=hashlib.sha256(json.dumps({'action':action,'body':body},sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        path=self.root/'requests'/(rid+'.json');old=read(path)
        if old and old['sha256']!=digest:raise FlowError('REQUEST_ID_CONFLICT','同一编号已用于其他更新内容。',409)
        return rid,digest,path,old

    def import_feed(self,body):
        with self.store.lock:
            rid,digest,path,old=self._request(body,'import')
            if old:return {**old['result'],'replayed':True}
            self._idle()
            source=Path(str(body.get('source','')))
            if not source.is_absolute() or str(source).startswith('\\\\'):
                raise FlowError('LOCAL_FEED_REQUIRED','请选择本机绝对路径，不支持网络共享目录。',422)
            feed=source/'artifacts' if (source/'artifacts').is_dir() else source
            config=read(self.root/'publisher-tools.json',{}) or {}
            host=self.status().get('host') or {}
            unsigned=body.get('allow_unsigned_test') is True
            if unsigned and not (host.get('allow_unsigned_test') is True and host.get('provider')=='fixture' and 'Isolation' in host.get('app_id','')):
                raise FlowError('UNSIGNED_TEST_FORBIDDEN','未签名包只允许在显式离线Isolation安装中导入。',422)
            trust=verify_feed(feed,host.get('trusted_publisher_thumbprint') or config.get('trusted_publisher_thumbprint'),unsigned)
            destination=self.root/'feeds'/rid
            if destination.exists():raise FlowError('FEED_IMPORT_CONFLICT','该导入目录已经存在，原文件保留。',409)
            destination.mkdir(parents=True)
            try:
                shutil.copytree(feed,destination/'artifacts')
                if not unsigned:shutil.copy2(feed.parent/'publisher.cat',destination/'publisher.cat')
                checked=verify_feed(destination/'artifacts',host.get('trusted_publisher_thumbprint') or config.get('trusted_publisher_thumbprint'),unsigned)
                result={'id':rid,'feed':str(destination/'artifacts'),'trust':checked['trust'],'customer_deliverable':checked['customer_deliverable'],'created_at':time.time()}
                atomic(destination/'import.json',result);atomic(path,{'sha256':digest,'result':result})
                return {**result,'replayed':False}
            except BaseException:
                # Keep an interrupted import visible, never reinterpret it as verified.
                atomic(destination/'failed.json',{'status':'IMPORT_FAILED','time':time.time()});raise

    def command(self,action,body):
        if action not in ('check','apply','rollback'):raise FlowError('FEATURE_RESERVED','此旧更新操作未接入，请使用明确的检查、升级或回滚入口。',501)
        with self.store.lock:
            rid,digest,path,old=self._request(body,action)
            if old:return {'operation_id':rid,'replayed':True,'operation':read(self.root/'operations'/(rid+'.json'))}
            self._idle();status=self.status();host=status['host']
            if not host:raise FlowError('DESKTOP_HOST_REQUIRED','当前由源码启动器运行，请使用Velopack桌面入口，未改变当前服务。',409)
            feed_id=body.get('feed_id','')
            if not isinstance(feed_id,str) or not ID.fullmatch(feed_id):raise FlowError('FEED_REQUIRED','请选择已验证导入的更新目录。',422)
            feed=read(self.root/'feeds'/feed_id/'import.json')
            if not feed:raise FlowError('FEED_REQUIRED','该更新目录没有有效导入回执。',422)
            expected=body.get('expected_version')
            if expected!=host.get('current_version'):raise FlowError('UPDATE_VERSION_CONFLICT','安装版本已变化，请刷新后重新检查。',409)
            target=body.get('target_version')
            if action!='check' and not target:raise FlowError('TARGET_VERSION_REQUIRED','升级或回滚前需要明确目标版本。',422)
            if target and (not isinstance(target,str) or not VERSION.fullmatch(target)):raise FlowError('INVALID_APP_VERSION','目标版本格式无效。',422)
            command={'id':rid,'action':action,'feed':feed['feed'],'expected_version':expected}
            if target:command['target_version']=target
            if body.get('rollback_feed_id'):
                back_id=body['rollback_feed_id']
                if not isinstance(back_id,str) or not ID.fullmatch(back_id):raise FlowError('FEED_REQUIRED','回退目录编号无效。',422)
                back=read(self.root/'feeds'/back_id/'import.json')
                if not back:raise FlowError('FEED_REQUIRED','请先导入可回退的旧版完整包。',422)
                command['rollback_feed']=back['feed']
            atomic(path,{'sha256':digest,'command':command});atomic(self.root/'command.json',command)
            return {'operation_id':rid,'replayed':False,'status':'SUBMITTED'}

    def build(self,body):
        with self.store.lock:
            rid,digest,path,old=self._request(body,'build')
            if old:return {'operation_id':rid,'replayed':True,'operation':read(self.root/'operations'/(rid+'.json'))}
            self._idle();config=read(self.root/'publisher-tools.json')
            source=Path(config.get('source_root',str(ROOT))) if config else ROOT
            if not config or not (source/'tools/build_velopack.py').is_file():raise FlowError('PUBLISHER_TOOL_MISSING','本机发布工具未配置，客户安装不自动安装开发依赖。',422)
            version=body.get('version','');pack_id=body.get('pack_id','');channel=body.get('channel','stable')
            if not isinstance(version,str) or not VERSION.fullmatch(version):raise FlowError('INVALID_APP_VERSION','需要明确的应用SemVer。',422)
            if not isinstance(pack_id,str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9.]{2,79}',pack_id):raise FlowError('INVALID_APP_ID','应用标识无效。',422)
            if channel not in ('stable','test','isolation'):raise FlowError('INVALID_CHANNEL','发行渠道无效。',422)
            unsigned=body.get('allow_unsigned_test') is True;host=self.status().get('host') or {}
            if unsigned and (channel!='isolation' or 'Isolation' not in pack_id or host.get('provider')!='fixture' or host.get('allow_unsigned_test') is not True):
                raise FlowError('UNSIGNED_TEST_FORBIDDEN','隔离包制作需要显式fixture/Isolation桌面环境。',422)
            if not unsigned and not config.get('trusted_publisher_thumbprint'):
                raise FlowError('PUBLISHER_NOT_CONFIGURED','客户包制作需先配置真实生产签名证书。',422)
            args=[config['python'],str(source/'tools/build_velopack.py'),'--version',version,'--pack-id',pack_id,'--channel',channel,'--output-dir',str(self.root/'builds'/rid),'--python',config['python'],'--dependency-site',config['dependency_site'],'--vpk-dll',config['vpk_dll']]
            if unsigned:args.append('--allow-unsigned-test')
            else:args+=['--trusted-publisher-thumbprint',config['trusted_publisher_thumbprint']]
            release_id=body.get('release_id')
            if release_id and (not isinstance(release_id,str) or not ID.fullmatch(release_id)):
                raise FlowError('INVALID_RELEASE_ID','发行记录编号无效。',422)
            if release_id:
                release=self.store.state['workbench'].get('release_catalog',{}).get('releases',{}).get(release_id)
                if not release or release.get('app_version')!=version:raise FlowError('RELEASE_VERSION_CONFLICT','发行草稿不存在或应用版本不一致。',409)
            operation={'operation_id':rid,'status':'RUNNING','phase':'BUILDING_OFFICIAL_PACKAGE','api_calls':0,'created_at':time.time(),'customer_deliverable':False,'requested_version':version,'pack_id':pack_id,'channel':channel,'release_id':release_id}
            atomic(path,{'sha256':digest});self._save_operation(operation)
        threading.Thread(target=self._build_process,args=(rid,args,operation,config.get('trusted_publisher_thumbprint'),unsigned),daemon=True).start()
        return {'operation_id':rid,'status':'SUBMITTED','replayed':False}

    def _save_operation(self,value):
        atomic(self.root/'operations'/(value['operation_id']+'.json'),value);atomic(self.root/'operation.json',value)

    def _build_process(self,rid,args,operation,pin=None,unsigned=False):
        directory=self.root/'builds'/rid;directory.mkdir(parents=True,exist_ok=True)
        try:
            with (directory/'build.log').open('w',encoding='utf-8') as log:
                run=subprocess.run(args,stdout=log,stderr=subprocess.STDOUT,timeout=900,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if run.returncode!=0:raise RuntimeError('Official builder exited unsuccessfully')
            trust=verify_feed(directory/'artifacts',pin,unsigned)
            artifact=official_release(directory/'artifacts',operation['pack_id'],operation['requested_version'],operation['channel'])
            operation.update(status='SUCCEEDED',phase='PACKAGE_BUILT',output_dir=str(directory),finished_at=time.time(),trust=trust['trust'],customer_deliverable=trust['customer_deliverable'],artifact=artifact)
            if operation.get('release_id'):
                with self.store.lock:
                    catalog=self.store.state['workbench'].get('release_catalog',{})
                    release=catalog.get('releases',{}).get(operation['release_id'])
                    if release and release.get('app_version')==operation['requested_version']:
                        release.update(package_status='SIGNED_CATALOG_VERIFIED' if trust['customer_deliverable'] else 'UNSIGNED_ISOLATION_ONLY',build_operation_id=rid,artifact_directory=str(directory/'artifacts'))
                        self.store.state['workbench']['revision']+=1;self.store.save()
        except Exception:operation.update(status='FAILED',phase='PACKAGE_BUILD_FAILED',error='官方打包进程未成功完成，保留本地日志；未安装更新。',finished_at=time.time())
        self._save_operation(operation)


def add_routes(router,store):
    from fastapi import Body
    service=UpdateService(store)
    @router.get('/update/status')
    def status():return service.status()
    @router.post('/update/publisher')
    def publisher(body:dict=Body(...)):return service.configure(body)
    @router.post('/update/import')
    def imported(body:dict=Body(...)):return service.import_feed(body)
    @router.post('/update/build')
    def build(body:dict=Body(...)):return service.build(body)
    @router.post('/update/{action}')
    def command(action:str,body:dict=Body(...)):return service.command(action,body)
