"""Offline HTTP acceptance of the full R52 production path; no provider network."""
from pathlib import Path
import argparse,json,os,subprocess,sys,time,urllib.request,urllib.error,hashlib
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))


def call(base,path,body=None,method=None,headers=None):
    data=json.dumps(body,ensure_ascii=False).encode() if body is not None else None
    req=urllib.request.Request(base+path,data=data,method=method or ('POST' if data is not None else 'GET'),headers={'Content-Type':'application/json',**(headers or {})})
    try:
        with urllib.request.urlopen(req,timeout=40) as response:return json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(str(error.code)+' '+error.read().decode('utf-8')) from error


def wait_jobs(base,jobs):
    end=time.monotonic()+100
    result={}
    while time.monotonic()<end:
        for job in jobs:
            value=call(base,'/api/workbench/jobs/'+job['id']);result[job['id']]=value
        if all(v['job']['status'] not in ('QUEUED','RUNNING') for v in result.values()):break
        time.sleep(.12)
    for item in result.values():
        assert item['job']['status']=='SUCCEEDED',item
        assert item['job']['physical_dispatch_count']==0,item
    return list(result.values())


def run_flow(base,output):
    settings=call(base,'/api/workbench/media/settings');assert settings['mode']=='fixture'
    boot=call(base,'/api/workbench/bootstrap');assert boot['profile']['offline_fake']
    p=call(base,'/api/flow/projects',{'name':'R52.3 离线剧本到视频验收（模拟素材）','source_text':'第1集\n1-1 客厅 日 内\n▲小安打开纸盒。\n小安：地图在这里。\n小北：先核对路线。\n'})
    pid=p['id'];prefix='/api/workbench/media/projects/'+pid;steps=[]
    def current():return call(base,'/api/flow/projects/'+pid)
    def body(request,**extra):return {'expected_version':current()['version'],'request_id':request,'expected_provider_mode':'fixture',**extra}
    for kind in ('arrange','plan','asset_prompts','storyboard'):
        p=current();extra={}
        if kind=='asset_prompts':extra['asset_ids']=[aid for aid,row in p['asset_prompts'].items() if row['available']]
        if kind=='storyboard':extra['episode_id']='EP001'
        result=call(base,'/api/flow/projects/'+pid+'/jobs',body('R523_text_'+kind,kind=kind,**extra));wait_jobs(base,[result['job']]);steps.append(kind)
    check=call(base,prefix+'/preflight?episode_id=EP001');assert not check['ready'] and check['missing']
    rounds=0;image_jobs=[];reviews=[]
    while rounds<5:
        library=call(base,prefix+'/library');eligible=[a for a in library['assets'] if a['available'] and a['prompt_status']=='current' and not a['missing'] and a['image_status']!='APPROVED']
        if not eligible:break
        ids=[a['asset_id'] for a in eligible];payload=body('R523_images_'+str(rounds),asset_ids=ids,candidate_count=2)
        submission=call(base,prefix+'/images',payload)
        replay=call(base,prefix+'/images',payload);assert replay['replayed'] and [j['id']for j in replay['jobs']]==[j['id']for j in submission['jobs']]
        image_jobs+=submission['jobs'];wait_jobs(base,submission['jobs']);library=call(base,prefix+'/library')
        for row in library['assets']:
            if row['asset_id'] not in ids:continue
            candidates=[c for c in row['candidates'] if c['current'] and c['status']=='PENDING_REVIEW'];assert len(candidates)>=2
            # Synthetic fixtures only: exercise a rejected alternative and one explicitly selected image.
            rejected=candidates[1];call(base,prefix+'/assets/'+row['asset_id']+'/candidates/'+rejected['id']+'/review',body('R523_reject_'+rejected['id'],action='reject',note='离线流程：测试拒绝候选，非真实美术审核'))
            chosen=candidates[0];assert chosen['width']==2048 and chosen['height']==1152 and chosen.get('thumbnail_url')
            call(base,prefix+'/assets/'+row['asset_id']+'/candidates/'+chosen['id']+'/review',body('R523_approve_'+chosen['id'],action='approve',note='离线模拟素材：仅验证人工审批保存链路'))
            reviews.append({'asset_id':row['asset_id'],'approved_candidate':chosen['id'],'rejected_candidate':rejected['id']})
        rounds+=1
    check=call(base,prefix+'/preflight?episode_id=EP001');assert check['ready'],check
    video=call(base,prefix+'/videos',body('R523_video',episode_id='EP001',segment_ids=[r['segment_id']for r in check['segments']]))
    wait_jobs(base,video['jobs']);rows=call(base,prefix+'/videos?episode_id=EP001');assert rows['export_preflight']['ready'],rows
    exported=call(base,prefix+'/exports',body('R523_export',episode_id='EP001'));wait_jobs(base,exported['jobs']);rows=call(base,prefix+'/videos?episode_id=EP001')
    complete=next(v for v in rows['exports'] if v['status']=='SUCCEEDED' and not v['stale']);expected=10*len(check['segments']);assert abs(complete['duration']-expected)<.1
    req=urllib.request.Request(base+complete['url'],headers={'Range':'bytes=0-127'})
    with urllib.request.urlopen(req,timeout=20) as response:
        assert response.status==206 and response.headers['Content-Type'].startswith('video/mp4');chunk=response.read();assert len(chunk)==128 and b'ftyp' in chunk[:32]
    library=call(base,prefix+'/library');candidate=next(c for a in library['assets'] for c in a['candidates'] if c['status']=='APPROVED')
    with urllib.request.urlopen(base+candidate['url'],timeout=10) as response:
        assert response.headers['Content-Type'].startswith('image/png');image=response.read();assert image[:8]==b'\x89PNG\r\n\x1a\n'
    jobs=call(base,'/api/workbench/jobs?project_id='+pid+'&page_size=100');assert all(j['physical_dispatch_count']==0 for j in jobs['items'])
    receipt={'url':base,'project_id':pid,'text_stages':steps,'image_jobs':len(image_jobs),'reviewed_assets':reviews,'all_generated_images_require_manual_review':True,'video_jobs':len(video['jobs']),'episode_duration_seconds':complete['duration'],'expected_duration_seconds':expected,'export':complete,'http_range_status':206,'png_magic_valid':True,'duplicate_image_submit_replayed':True,'physical_api_calls':0,'fixture':True,'build_id':boot['build_id']}
    output.parent.mkdir(parents=True,exist_ok=True);output.write_text(json.dumps(receipt,ensure_ascii=False,indent=2),'utf-8');print(json.dumps(receipt,ensure_ascii=False,indent=2),flush=True)
    return receipt


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--url');parser.add_argument('--output',required=True);parser.add_argument('--keep',action='store_true');args=parser.parse_args()
    if args.url:run_flow(args.url,Path(args.output));raise SystemExit(0)
    qa=ROOT/'tests/work/http-media-v1';qa.mkdir(parents=True,exist_ok=False);processes=[];streams=[]
    try:
        for role in ('web','worker'):
            out=(qa/(role+'.out')).open('wb');err=(qa/(role+'.err')).open('wb');streams.extend((out,err))
            if role=='web':command=[sys.executable,'-B','-m','backend.server','--port','0','--data-dir',str(qa/'data'),'--meta-dir',str(qa/'runtime'),'--provider','fixture']
            else:command=[sys.executable,'-B','-m','backend.worker','--data-dir',str(qa/'data'),'--provider','fixture','--shutdown-file',str(qa/'worker-stop')]
            process=subprocess.Popen(command,cwd=ROOT,stdout=out,stderr=err,stdin=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0));processes.append(process)
            if role=='web':
                for _ in range(100):
                    record=qa/'runtime/runtime_web.json'
                    if record.exists():base=json.loads(record.read_text('utf-8'))['url'];break
                    if process.poll() is not None:raise RuntimeError((qa/'web.err').read_text('utf-8',errors='replace'))
                    time.sleep(.1)
                else:raise RuntimeError('Web did not start')
        for _ in range(100):
            if call(base,'/api/workbench/bootstrap')['worker']['available']:break
            time.sleep(.1)
        run_flow(base,Path(args.output))
        if args.keep:
            print('BROWSER_READY '+base,flush=True)
            while not (qa/'stop').exists():time.sleep(.2)
    finally:
        (qa/'worker-stop').write_text('stop','utf-8')
        for process in reversed(processes):
            if process.poll() is None:
                try:process.wait(timeout=2)
                except subprocess.TimeoutExpired:process.terminate();process.wait(timeout=8)
        for stream in streams:stream.close()
