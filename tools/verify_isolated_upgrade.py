"""Reproducible offline acceptance of the complete packaged R52, never a production data source."""
from pathlib import Path
import argparse,hashlib,json,os,sqlite3,subprocess,sys,time,urllib.request,urllib.error,zipfile
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def read(path):return json.loads(Path(path).read_text('utf-8'))
def write(path,value):Path(path).write_text(json.dumps(value,ensure_ascii=False,indent=2),'utf-8')
def call(url,path,body=None,method=None):
    data=json.dumps(body,ensure_ascii=False).encode() if body is not None else None
    request=urllib.request.Request(url+path,data=data,headers={'Content-Type':'application/json'},method=method or ('POST' if body is not None else 'GET'))
    with urllib.request.urlopen(request,timeout=30) as response:return json.load(response)


def evidence(home,pid):
    with sqlite3.connect('file:'+str(home/'r52.sqlite3').replace('\\','/')+'?mode=ro',uri=True) as db:
        project=db.execute('SELECT document FROM projects WHERE id=?',(pid,)).fetchone()[0]
        jobs=list(db.execute('SELECT id,document FROM jobs ORDER BY id'))
        ledgers=[list(row) for row in db.execute('SELECT job_id,physical_dispatch_count,fixture_dispatch_count FROM usage_ledger ORDER BY job_id')]
        revisions=list(db.execute('SELECT project_id,version,reason,snapshot FROM revisions ORDER BY project_id,version'))
        requests=list(db.execute('SELECT project_id,request_id,job_id FROM request_receipts ORDER BY project_id,request_id'))
        integrity=db.execute('PRAGMA quick_check').fetchone()[0]
    assert integrity=='ok' and all(row[1]==0 for row in ledgers)
    h=lambda value:hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    return {'project_sha256':h(project),'job_documents_sha256':h(jobs),'revision_sha256':h(revisions),
            'request_ids_sha256':h(requests),'ledgers':ledgers,'physical_api_calls':0,'sqlite_check':integrity,
            'media_sha256':digest(home/'media/sentinel.bin'),'credential_sha256':digest(home/'workbench/credentials/dummy.dpapi')}


def await_host(home,version=None,timeout=70):
    end=time.monotonic()+timeout;last=None
    while time.monotonic()<end:
        try:
            host=read(home/'updates/host.json')
            if time.time()-host['heartbeat']<8 and (not version or host['current_version']==version):
                url='http://127.0.0.1:'+str(host['port']);boot=call(url,'/api/workbench/bootstrap')
                if boot['worker']['available'] and boot['worker']['pid']==host['children']['worker'] and not (home/'updates/maintenance.json').exists():return host,url
        except (OSError,ValueError,KeyError) as exc:last=str(exc)
        time.sleep(.2)
    raise AssertionError('Isolated host not healthy: '+str(last))


def await_operation(home,operation_id,statuses,timeout=100):
    end=time.monotonic()+timeout;last=None
    while time.monotonic()<end:
        path=home/'updates/operations'/(operation_id+'.json')
        if path.exists():
            last=read(path)
            if last['status'] in statuses:return last
            if last['status'] in ('FAILED','RECOVERY_REQUIRED'):raise AssertionError(last)
        time.sleep(.2)
    raise AssertionError('Operation timed out: '+str(last))


def prepare(qa,feed_a):
    from backend.engine import Engine
    from backend.domains import DomainService
    from backend.provider import FixtureProvider
    from backend.worker import Worker
    from backend.text_results import TextResults
    from backend.data_home import migrate_home
    qa.mkdir(parents=True,exist_ok=False)
    source=qa/'source-data';engine=Engine(source,provider=FixtureProvider(),seed=False);DomainService(engine)
    project=engine.create({'name':'R52.2 Velopack完整工作台隔离验收','source_text':'第1集\n1-1 客厅 日 内\n▲小安打开纸盒。\n小安：地图在这里。\n小北：先核对路线。\n'})
    jobs=[]
    with Worker(engine) as worker:
        for kind in ('arrange','plan','asset_prompts','storyboard'):
            project=engine.detail(project['id']);extra={}
            if kind=='asset_prompts':extra['asset_ids']=[key for key,val in project['asset_prompts'].items() if val['available']][:2]
            if kind=='storyboard':extra['episode_id']='EP001'
            job=engine.start_job(project['id'],{'kind':kind,'expected_version':project['version'],'request_id':'upgrade_fixture_'+kind,'expected_provider_mode':'fixture',**extra})['job']
            worker.run_once();detail=engine.get_job(job['id'])
            assert detail['job']['status']=='SUCCEEDED' and detail['job']['published'] and detail['job']['physical_dispatch_count']==0
            jobs.append(job['id'])
    project=engine.detail(project['id']);source_job=jobs[-1];board=project['storyboards']['EP001'];content=json.loads(board['raw'])
    content['segments'][0]['segment']['shots'][0]['description']='升级前人工保存：小安打开纸盒，查看地图。'
    TextResults(engine).save(project['id'],'EP001',{'expected_version':project['version'],'expected_result_sha256':board['result_sha256'],'source_job_id':source_job,'request_id':'upgrade_local_edit','content':json.dumps(content,ensure_ascii=False)})
    # Persist the same ledger-derived default view used by every existing Store transaction,
    # before taking the immutable migration/upgrade comparison baseline.
    with engine.store.lock:engine.store.save()
    (source/'media').mkdir();(source/'media/sentinel.bin').write_bytes(b'R52-OPAQUE-USER-MEDIA-'+bytes(range(256))*100)
    (source/'workbench/credentials').mkdir(parents=True,exist_ok=True);(source/'workbench/credentials/dummy.dpapi').write_bytes(b'FAKE-ENCRYPTED-ONLY-NOT-A-REAL-KEY')
    before=evidence(source,project['id']);home=qa/'user-data';migration=migrate_home(source,home)
    assert evidence(home,project['id'])==before
    archive=next(Path(feed_a).glob('*Portable.zip'))
    with zipfile.ZipFile(archive) as z:z.extractall(qa/'install')
    out=(qa/'host.out').open('wb');err=(qa/'host.err').open('wb')
    command=[str(qa/'install/current/NailongR52.exe'),'--data-dir',str(home),'--provider','fixture','--allow-unsigned-test','--app-id','Nailong.R52.Isolation','--no-browser','--port','0']
    process=subprocess.Popen(command,stdout=out,stderr=err,stdin=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW,close_fds=True)
    receipt={'qa':str(qa),'home':str(home),'project_id':project['id'],'source_job_id':source_job,'source_jobs':jobs,'initial_host_pid':process.pid,'before':before,'migration':migration}
    write(qa/'acceptance.json',receipt)
    host,url=await_host(home,'1.2.0');receipt.update(initial_host=host,url=url,source_unchanged=evidence(source,project['id'])==before)
    assert evidence(home,project['id'])==before
    write(qa/'acceptance.json',receipt);print(json.dumps({'prepared':True,'url':url,'project_id':project['id'],'home':str(home)},ensure_ascii=False))


def imported(url,source,rid):return call(url,'/api/workbench/update/import',{'source':str(Path(source).resolve()),'request_id':rid,'allow_unsigned_test':True})


def transition(qa,action,feed,version,rid,rollback_feed=None):
    receipt=read(qa/'acceptance.json');home=Path(receipt['home']);host,url=await_host(home)
    selected=imported(url,feed,rid+'-feed');body={'request_id':rid,'feed_id':selected['id'],'target_version':version,'expected_version':host['current_version']}
    if rollback_feed:body['rollback_feed_id']=imported(url,rollback_feed,rid+'-rollback-feed')['id']
    check=call(url,'/api/workbench/update/check',{**body,'request_id':rid+'-check'})
    checked=await_operation(home,check['operation_id'],{'UPDATE_AVAILABLE','NO_UPDATE'})
    call(url,'/api/workbench/update/'+action,body)
    result=await_operation(home,rid,{'INSTALLED','ROLLED_BACK'},timeout=150)
    expected=version if result['status']=='INSTALLED' or action=='rollback' else host['current_version']
    after_host,after_url=await_host(home,expected)
    after=evidence(home,receipt['project_id']);assert after==receipt['before'],(after,receipt['before'])
    assert after_host['children']['worker']!=host['children']['worker'] and after_host['children']['web']!=host['children']['web']
    detail=call(after_url,'/api/flow/projects/'+receipt['project_id']);assert detail['storyboards']['EP001']['raw']
    receipt.setdefault('transitions',[]).append({'action':action,'from':host['current_version'],'requested':version,'result':result,'after_version':after_host['current_version'],'before_children':host['children'],'after_children':after_host['children'],'database_and_files_equal':True,'data_readback':True,'physical_api_calls':0})
    receipt['url']=after_url;write(qa/'acceptance.json',receipt)
    print(json.dumps(receipt['transitions'][-1],ensure_ascii=False,indent=2))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('phase',choices=('prepare','upgrade','rollback','failed-upgrade'));p.add_argument('--qa',required=True);p.add_argument('--feed',required=True);p.add_argument('--rollback-feed');args=p.parse_args()
    qa=Path(args.qa).resolve();feed=Path(args.feed).resolve()
    if not qa.is_relative_to(ROOT/'tests/work'):raise SystemExit('Only fresh isolated test workspace is allowed')
    if args.phase=='prepare':prepare(qa,feed)
    elif args.phase=='upgrade':transition(qa,'apply',feed,'1.2.1','official-upgrade-1',args.rollback_feed)
    elif args.phase=='rollback':transition(qa,'rollback',feed,'1.2.0','official-rollback-1')
    else:transition(qa,'apply',feed,'1.2.2','official-bad-upgrade-1',args.rollback_feed)
