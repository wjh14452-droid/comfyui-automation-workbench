"""Only evidence of filtered output can issue one separate action version."""
import json
from pathlib import Path
import tempfile
import unittest

from backend.auto_workflow import AutoWorkflow
from backend.engine import Engine
from backend.provider import FixtureProvider,ProviderFailure
from backend.worker import Worker
from test_text_pipeline_contract import production_draft


class RefusalProvider(FixtureProvider):
    def __init__(self,case):
        super().__init__()
        self.case=case
        self.calls_by_episode=[]
        self.blocked=False
        self.depleted=False
        self.issued=None

    def dispatch(self,request,event_sink=None):
        p=request['payload']
        task='storyboard' if request.get('plan_contract') else p.get('task')
        eid=p.get('episode_id')
        if eid:
            self.calls_by_episode.append((eid,task))
        first='video_prompts' if self.case=='prompts' else 'storyboard'
        if eid=='EP002' and task=='storyboard' and self.case=='quota' and not self.depleted:
            self.depleted=True
            raise ProviderFailure('额度不足',artifacts={'diagnostic':{'category':'quota_exhausted','http_status':403}})
        if eid=='EP001' and task==first and (not self.blocked or self.case=='repeated'):
            self.blocked=True
            stage='input' if self.case=='input' else 'output'
            raise ProviderFailure('内容受限',artifacts={'diagnostic':{'category':'content_restriction',
                'finish_reason':'content_filter','http_status':200,
                'filter_hits':[{'stage':stage,'category':'violence','severity':'medium'}]}})
        if task=='restricted_rewrite':
            self.issued=request
            row=p['source_units'][0]
            content=row['text'].rstrip('\r\n')+'镜头留在旁观者的反应上。'
            if self.case=='invalid':
                content=content.replace('方遥','其他人')
            data={'edits':[{'paragraph_id':row['paragraph_id'],'replacement':content,'reason':'安全距离呈现'}]}
            return dict(raw=json.dumps(data,ensure_ascii=False),usage={},artifacts={})
        return super().dispatch(request,event_sink=event_sink)


class SafeDirections(unittest.TestCase):
    def run_case(self,case):
        provider=RefusalProvider(case)
        source=production_draft()
        with tempfile.TemporaryDirectory(dir='tests/work') as tmp:
            e=Engine(Path(tmp),provider=provider,seed=False)
            pid=e.create(dict(name='档案室',source_kind='production_draft',source_text=source,start_text_analysis=True))['id']
            auto=AutoWorkflow(e)
            resumed=False
            for _ in range(50):
                with Worker(e,provider=provider) as w:
                    for j in w._claim_jobs():w._execute_job(j)
                flow=auto.for_project(pid)
                if flow['status']=='PAUSED' and case=='quota' and not resumed:
                    self.assertIsNone(provider.issued)
                    self.assertIn('额度',flow['error'])
                    e=Engine(Path(tmp),provider=provider,seed=False)
                    auto=AutoWorkflow(e)
                    with e.store.read_context():
                        ver=e.store.connection.execute('SELECT version FROM projects WHERE id=?',(pid,)).fetchone()[0]
                    auto.resume(flow['id'],ver,retry_failed=True)
                    resumed=True
                    continue
                if flow['status']!='ACTIVE':break
            with e.store.read_context():
                db=e.store.connection
                jobs=[json.loads(r[0]) for r in db.execute('select document from jobs order by rowid')]
                project=json.loads(db.execute('select document from projects where id=?',(pid,)).fetchone()[0])
                self.assertEqual(db.execute('select count(*) from dispatches where physical>0').fetchone()[0],0)
            self.assertNotIn('旁观者',project['episodes'][0]['text'])
            self.assertNotIn('旁观者',project['source']['text'])
            self.assertEqual(resumed,case=='quota')
            return provider,flow,project,[(j['kind'],j['status'],str(j.get('error'))[:130]) for j in jobs[-10:]]

    def test_safe_action_only_and_episode_resume_after_quota(self):
        for case in ('normal','quota','prompts'):
            with self.subTest(case=case):
                pr,f,p,log=self.run_case(case)
                self.assertEqual(f['status'],'COMPLETED',(f.get('error'),log))
                self.assertEqual(len(p['storyboards']),3)
                self.assertEqual(pr.calls_by_episode.count(('EP001','restricted_rewrite')),1)
                self.assertTrue(all(r['kind']=='action' for r in pr.issued['payload']['source_units']))
                self.assertIn('旁观者',p['restricted_effective_episodes']['EP001']['effective_text'])
                for eid in ('EP002','EP003'):
                    self.assertEqual(pr.calls_by_episode.count((eid,'video_prompts')),1)

    def test_refused_input_or_second_refusal_is_isolated(self):
        for case in ('input','repeated'):
            with self.subTest(case=case):
                pr,f,p,log=self.run_case(case)
                self.assertEqual(f['status'],'PAUSED',log)
                self.assertEqual(set(p['storyboards']),{'EP002','EP003'},log)
                self.assertEqual(pr.calls_by_episode.count(('EP001','restricted_rewrite')),int(case=='repeated'))
                self.assertEqual(pr.calls_by_episode.count(('EP001','storyboard')),1+int(case=='repeated'))

    def test_action_cannot_change_people_or_speech(self):
        from backend.restricted_rewrite import apply,action_request
        from backend.native import structure
        original='第1集\n1-1 仓库 日 内\n人物：宋宁\n▲宋宁收回双手。\n宋宁：小心。\n'
        block=next(b for b in structure(original)['blocks'] if '收回' in b['text'])
        req=action_request({'payload':{'episode_id':'EP001','source_units':[dict(kind='action',text=block['text'],paragraph_id=block['id'])],
                               'asset_roster':[{'name':'宋宁'}]}})
        for repl in ('▲别人收回双手。','宋宁：小心。','▲宋宁站住。\n宋宁：别动。'):
            with self.assertRaises(ValueError):
                apply(original,req,{'edits':[dict(paragraph_id=block['id'],replacement=repl,reason='调整')]})
