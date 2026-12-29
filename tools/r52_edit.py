"""R52 CLI client. Communicates only with the local workbench, never reads the project database."""
import argparse
import json
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

ROOT=Path(__file__).resolve().parents[1]


def server_port(selected):
    if selected is not None:
        if not 1<=selected<=65535:raise ValueError('端口无效。')
        return selected
    data=ROOT/'data'
    meta=data/'runtime'/'runtime_web.json'
    if meta.is_file():
        info=json.loads(meta.read_text('utf-8-sig'))
        if Path(info['data_dir']).resolve()==data.resolve() and info['role']=='R52-web':
            return int(info['port'])
    if (ROOT/'runtime/workbench/python.exe').is_file():
        raise ValueError('请先启动同目录的comfyui自动化工作台，或显式指定 --port。')
    return 59024


class LocalAPI:
    def __init__(self,port):
        self.origin=f'http://127.0.0.1:{port}'
        self.open=urllib.request.build_opener(urllib.request.ProxyHandler({})).open

    def __call__(self,route,body=None):
        endpoint=self.origin+'/api/workbench/auto-edit/'+route
        payload=json.dumps(body,ensure_ascii=False).encode('utf8') if body is not None else None
        req=urllib.request.Request(endpoint,data=payload,headers={'Content-Type':'application/json','Origin':self.origin})
        try:
            with self.open(req,timeout=180) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            try:msg=json.load(exc)['error']['message']
            except (ValueError,KeyError,TypeError):msg='此工作台不支持自动剪辑，或当前项目不可用。'
            raise ValueError(msg) from exc
        except OSError as exc:
            raise ValueError('工作台连接失败，请先启动工作台并确认本地端口。') from exc


def episodes(text):
    if not text or text.lower()=='all':return []
    result=[]
    for token in re.split('[,，]',text.upper().replace('EP','').replace(' ','')):
        if not re.fullmatch(r'\d{1,6}(-\d{1,6})?',token):raise ValueError('集数请使用 1,3,6-10 或 EP001。')
        first,last=int(token.split('-')[0]),int(token.split('-')[-1])
        if not 1<=first<=last or last-first>=500:raise ValueError('集数范围无效。')
        for n in range(first,last+1):
            eid=f'EP{n:03d}'
            if eid not in result:result.append(eid)
        if len(result)>500:raise ValueError('每批最多选择 500 集。')
    return result


def project(api,key):
    records=api('projects')['projects']
    matches=[r for r in records if r['id']==key or r['name']==key]
    if len(matches)!=1:raise ValueError('项目不存在或同名，请用 projects 查找项目编号。')
    return matches[0]['id']


def main():
    parser=argparse.ArgumentParser(description='comfyui自动化工作台自动剪辑。直接获取成片和 Skill，提交已确定的剪辑时间表。')
    parser.add_argument('--port',type=int,help='指定本机工作台端口，默认自动识别')
    commands=parser.add_subparsers(dest='command',required=True)
    for cmd,label in [('projects','列出项目'),('skills','列出剪辑方案'),('skill','读取已启用的剪辑 Skill'),
                      ('sources','获取可用成片的本机绝对路径'),('prepare','提供所选视频、Skill、片源标识和示例时间表'),
                      ('render','由工作台执行给定时间表，不再调用 Agent'),('status','读取剪辑进度和结果路径')]:
        sub=commands.add_parser(cmd,help=label)
        if cmd in ('sources','prepare','status'):sub.add_argument('--project',required=True,help='项目名或编号')
        if cmd in ('sources','prepare'):
            sub.add_argument('--episodes',default='all',help='例如 15,16,30-36。默认取全部可用集数')
            sub.add_argument('--include-no-subtitles',action='store_true',help='包含已检测但未检出字幕的原片')
        if cmd=='prepare':
            sub.add_argument('--save',type=Path,help='把工作清单写入一个新的 JSON 文件')
        if cmd=='render':
            sub.add_argument('--manifest',required=True,type=Path,help='prepare 生成的清单')
            sub.add_argument('--plan',required=True,type=Path,help='剪辑时间表 JSON')
            sub.add_argument('--request-id',help='指定批次号以便安全重试，默认使用清单的批次号')
            sub.add_argument('--wait',action='store_true',help='等到本批次完成')
        if cmd=='status':sub.add_argument('--job',help='不指定时读取最新批次')
    args=parser.parse_args()
    api=LocalAPI(server_port(args.port))
    if args.command=='projects':return api('projects')
    if args.command in ('skills','skill'):
        settings=api('settings')
        if args.command=='skill':
            return next(s for s in settings['skills'] if s['id']==settings['selected'])
        return dict(selected=settings['selected'],skills=[{k:v for k,v in s.items() if k!='content'} for s in settings['skills']])
    if args.command=='render':
        m=json.loads(args.manifest.read_text('utf-8-sig'))
        plan=json.loads(args.plan.read_text('utf-8-sig'))
        prefix='projects/'+project(api,m['project_id'])+'/'
        body=dict(mode='plan',request_id=args.request_id or m['request_id'],plan=plan,
                  episodes=[s['episode_id'] for s in m['episodes']],expected=m['expected'],
                  include_original=m.get('include_original',False),skill_sha256=m['skill']['sha256'])
        answer=api(prefix+'jobs',body)
        if args.wait:
            while answer['state'] in ('QUEUED','RUNNING'):
                time.sleep(1.5)
                answer=api(prefix+'jobs?job_id='+answer['id'])['job']
        return answer
    pid=project(api,args.project)
    prefix='projects/'+pid+'/'
    if args.command=='status':
        return api(prefix+'jobs'+('?'+urllib.parse.urlencode({'job_id':args.job}) if args.job else ''))
    ids=episodes(args.episodes)
    include=args.include_no_subtitles
    query='?episodes='+','.join(ids) if ids else ''
    inventory=api(prefix+'sources'+query)
    allowed=('clean','no_subtitles') if include else ('clean',)
    available=[r for r in inventory['episodes'] if r['source'] in allowed]
    omitted=[dict(episode_id=r['episode_id'],reason=r['label']) for r in inventory['episodes'] if r['source'] not in allowed]
    if args.command=='sources':
        return dict(project_id=pid,project_name=inventory['project_name'],directory=inventory['directory'],
                    count=len(available),episodes=available,skipped=omitted)
    if ids and omitted:
        raise ValueError('以下集数尚不可选。'+'，'.join(s['episode_id']+' '+s['reason'] for s in omitted))
    if not available:raise ValueError('没有可用的已去字幕成片。')
    data=api(prefix+'manifest',dict(episodes=[s['episode_id'] for s in available],include_original=include,
             expected={s['episode_id']:s['source_id'] for s in available},skill_sha256=inventory['skill']['sha256']))
    data['request_id']=uuid.uuid4().hex
    data['skipped']=omitted
    data['plan_template']={'episodes':[dict(episode_id=s['episode_id'],note='',clips=[dict(start=0,end=s['duration'],speed=1)])
                                      for s in available]}
    if args.save:
        with args.save.open('x',encoding='utf-8') as dest:
            json.dump(data,dest,ensure_ascii=False,indent=2)
        return dict(manifest=str(args.save.resolve()),count=len(available),skipped=omitted,skill=data['skill']['name'])
    return data


if __name__=='__main__':
    try:
        result=main()
        print(json.dumps(result,ensure_ascii=False,indent=2))
        if result and result.get('state') in ('FAILED','PARTIAL','INTERRUPTED'):sys.exit(2)
    except (ValueError,KeyError,TypeError,OSError,StopIteration) as exc:
        print(json.dumps(dict(error=str(exc) or '命令参数无效。'),ensure_ascii=False),file=sys.stderr)
        sys.exit(1)
