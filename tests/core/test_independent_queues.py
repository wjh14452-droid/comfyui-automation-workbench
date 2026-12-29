import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from backend.data_home import initialize_home
from backend.server import build_engine
from backend.worker import Worker
from backend.job_capacity import independent_media

class SplitQueueTests(unittest.TestCase):
    def test_video_and_two_episodes_really_start_and_refill(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);initialize_home(root);engine,_=build_engine(root,'fixture')
            wife=engine.create({'source_kind':'production_draft','source_text':'第1集\n1-1 房间 日 内\n甲：好。'})['id']
            other=engine.create({'source_kind':'production_draft','source_text':'第1集\n1-1 港口 日 外\n乙：好。'})['id']
            events={k:threading.Event() for k in ['v1','v2','t1','t2','t3']}
            release={k:threading.Event() for k in events}
            def enqueue(keys,project):
                with engine.store.project_write(project):
                    for key in keys:
                        engine.store.state['jobs'][key]={'id':key,'project_id':project,'kind':'media_video' if key.startswith('v') else 'storyboard',
                            'status':'QUEUED','stage':'queued','episode_id':'EP00'+key[-1],'created_at':time.time(),'provider_identity':{'profile_id':'fixture'}}
                    engine.store.save()
            def execute(job):
                key=job['id'];events[key].set();release[key].wait(15)
                with engine.store.project_write(job['project_id']):
                    engine.store.load_scoped_jobs(ids=[key]);engine.store.state['jobs'][key]['status']='SUCCEEDED';engine.store.save()
            enqueue(['v1','v2'],other)
            worker=Worker(engine)
            with patch.object(worker,'_execute_job',side_effect=execute):
                thread=threading.Thread(target=worker.serve,args=(.03,));thread.start()
                try:
                    self.assertTrue(events['v1'].wait(6));enqueue(['t1','t2','t3'],wife)
                    for key in ('t1','t2'):self.assertTrue(events[key].wait(6),key)
                    self.assertFalse(events['v2'].is_set());self.assertFalse(events['t3'].is_set())
                    release['t1'].set();self.assertTrue(events['t3'].wait(6))
                    self.assertFalse(events['v2'].is_set());release['v1'].set()
                    self.assertTrue(events['v2'].wait(6))
                finally:
                    worker.stop.set()
                    for event in release.values():event.set()
                    thread.join(10);worker.close()
                self.assertFalse(thread.is_alive())

    def test_shared_episode_blocks_and_unrelated_episode_is_independent(self):
        txt={'kind':'storyboard','project_id':'one','episode_id':'EP001'}
        vid={'kind':'media_video','project_id':'one','episode_id':'EP002'}
        self.assertTrue(independent_media(txt,vid))
        self.assertFalse(independent_media(txt,{**vid,'episode_id':'EP001'}))
        self.assertFalse(independent_media({**txt,'kind':'plan_catalog'},vid))
        self.assertTrue(independent_media({**txt,'kind':'plan_catalog'},{**vid,'project_id':'other'}))

    def test_action_paraphrases_and_explicit_count_conflict(self):
        from backend.source_content import action_issues
        src={'required_action_clauses':{'P000005':['门铃连续响了两声。']}}
        def verify(words):
            result={}
            issues=action_issues({'segments':[{'shots':[{'source_paragraph_ids':['P000005'],'director_plan':words}]}]},src,assignment=result)
            return issues,result
        for text in ('玄关传来叮咚声。','镜头留在玄关，门铃连续响两声。'):
            issues,result=verify(text);self.assertEqual(issues,[])
            self.assertEqual(result,{'1':{'1':['门铃连续响了两声。']}})
        self.assertEqual(verify('门铃响了一声。')[0][0]['code'],'ACTION_COUNT_CONFLICT')
