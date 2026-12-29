import tempfile
import unittest
from pathlib import Path
from backend.worker import Worker
from backend.engine import Engine
from backend.auto_workflow import AutoWorkflow
from backend.provider import FixtureProvider
from backend.text_atomic import POLICY
from backend.agent_recovery import paused_fault,attempt


class NoPartialRecovery(unittest.TestCase):
    def test_no_handback_after_strict_stop(self):
        flow=dict(status='PAUSED',stage='plan',batch_policy=POLICY,error='incomplete')
        self.assertFalse(paused_fault(flow,0))
        self.assertEqual(attempt(None,None,{},flow,dict(status='FAILED'),automatic=True)['status'],'blocked')
        self.assertEqual(attempt(None,None,{},None,dict(status='FAILED',batch_policy=POLICY))['status'],'blocked')
        del flow['batch_policy']
        self.assertTrue(paused_fault(flow,0))

    def test_retry_until_scene_publication_never_dispatches_prompts(self):
        class Fault(FixtureProvider):
            failures=2
            def dispatch(self,request,event_sink=None):
                response=super().dispatch(request,event_sink)
                if 'look_options_by_person' in request['payload'] and self.failures:
                    response['raw']='{}'
                    self.failures-=1
                return response
        with tempfile.TemporaryDirectory(dir='tests/work') as td:
            provider=Fault()
            engine=Engine(Path(td),seed=False,provider=provider)
            auto=AutoWorkflow(engine)
            draft='【正式剧情】\n第1集\n1-1 月台 日 外\n人物：小杰\n▲小杰回头。\n小杰：Come with me.'
            p=engine.create(dict(name='只做场次',project_type='overseas',dialogue_language='en',filename='a.txt',
                source_kind='production_draft',source_text=draft,complete_text_batches=True,start_text_analysis=True))
            with Worker(engine,provider=provider) as worker:
                for _ in range(40):
                    worker.run_once()
                    flow=auto.for_project(p['id'])
                    if flow['status']!='ACTIVE':break
                self.assertTrue(flow.get('batch_stopped_job_id'),flow.get('error'))
                project=engine._read_project(p['id'])
                resumed=auto.resume(flow['id'],project['version'],True,stop_after_plan=True)
                self.assertNotIn('batch_stopped_job_id',resumed)
                self.assertTrue(resumed.get('stop_after_plan'))
                for _ in range(15):worker.run_once()
                flow=auto.for_project(p['id'])
                self.assertEqual((flow['status'],flow['stage'],flow.get('error')),('PAUSED','asset_prompts',None))
                with engine.store.read_context():
                    rows=engine.store.connection.execute("SELECT kind FROM jobs WHERE project_id=?",(p['id'],))
                    self.assertFalse({r[0] for r in rows}&{'asset_prompts','storyboard','video_prompts'})

    def test_batch_parallelism_does_not_share_a_publication(self):
        with tempfile.TemporaryDirectory(dir='tests/work') as td:
            provider=FixtureProvider()
            engine=Engine(Path(td),seed=False,provider=provider)
            auto=AutoWorkflow(engine)
            draft='【正式剧情】\n'+'\n'.join(
                 '第%d集\n%d-1 月台 日 外\n人物：小杰\n▲小杰回头。\n小杰：Come with me.'%(i,i) for i in range(1,4))
            p=engine.create(dict(name='独立批次',project_type='overseas',dialogue_language='en',filename='a.txt',
                source_kind='production_draft',source_text=draft,complete_text_batches=True,start_text_analysis=True))
            peaks={}
            with Worker(engine,provider=provider) as worker:
                for _ in range(60):
                    worker.run_once()
                    flow=auto.for_project(p['id'])
                    peaks[flow['stage']]=max(peaks.get(flow['stage'],0),len(flow.get('job_ids') or []))
                    if flow['status']!='ACTIVE':break
            self.assertEqual(flow['status'],'COMPLETED',flow.get('error'))
            self.assertEqual([peaks['storyboard'],peaks['video_prompts']],[2,2])
            project=engine._read_project(p['id'])
            self.assertEqual(set(project['storyboards']),{'EP001','EP002','EP003'})
            with engine.store.read_context():
                rows=engine.store.connection.execute("SELECT kind,status,count(*) FROM jobs WHERE project_id=? AND kind IN ('storyboard','video_prompts') GROUP BY kind,status",(p['id'],))
                self.assertEqual(set(map(tuple,rows)),{('storyboard','SUCCEEDED',3),('video_prompts','SUCCEEDED',3)})
