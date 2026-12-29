"""Local-only contracts for stale leases, independent worker and lost GPU stages."""
import copy
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace

from backend import local_runtime, queue_controls
from backend.engine import Engine
from backend.domains import DomainService
from backend.provider import FixtureProvider
from backend.worker import Worker
from backend.worker_supervisor import WorkerWatch
from backend.h3_staged import local_recovery as lr
from backend.h3_staged.reconciliation import preparation_matches
from backend.h3_staged.policy import UpstreamPending
from backend.media import MediaService
from backend.store import encode


class LocalCase(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory(dir='tests/work')
        self.addCleanup(folder.cleanup)
        self.path=Path(folder.name).resolve()


class Leases(LocalCase):
    def setUp(self):
        super().setUp()
        self.eng=Engine(self.path,provider=FixtureProvider(),seed=False)
        self.store=self.eng.store
        self.store.set_owner('a', 78, 20)
        self.svc=DomainService(self.eng)
        self.job=dict(id='J',kind='media_video',project_id='P',episode_id='EP001',
                      segment_id='SEG0001',status='RUNNING',media_mode='fixture',
                      created_at=time.time(),request={'kind':'video'},started_at=time.time(),
                      owner_id='a',lease_until=time.time()+20)
        with self.store._short_write() as db:
            db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?)',
                       ('J','P','media_video','RUNNING','a',self.job['lease_until'],0,encode(self.job)))

    def test_lease_is_single_source(self):
        self.assertEqual(self.eng.queue_state('P')['running'],1)
        self.assertEqual(self.eng.queue_state()['disconnected'],0)
        with self.store._short_write() as db:
            db.execute('UPDATE worker_owner SET lease_until=?',(time.time()-1,))
        for pid in (None,'P'):
            read=self.svc.queue_state(pid)
            self.assertTrue(read['available'])
            self.assertFalse(read['worker_available'])
            self.assertEqual((read['running'],read['disconnected']),(0,1))
            page=self.svc._list_jobs_sql(1,10,None,None,pid)
            self.assertEqual(page['stats']['running'],0)
            self.assertEqual(page['stats']['disconnected'],1)
            self.assertTrue(page['items'][0]['worker_disconnected'])
        self.assertEqual(self.eng.queue_state('elsewhere')['disconnected'],0)
        self.store.set_owner('b',89,30)
        self.assertTrue(self.eng.queue_state()['worker_available'])
        self.assertEqual(self.eng.queue_state()['running'],0)
        with self.store._short_write() as db:
            db.execute("UPDATE jobs SET owner_id='b',lease_until=0")
        self.assertEqual(self.eng.queue_state()['disconnected'],1)
        self.store.heartbeat('b',15)
        self.assertEqual(self.eng.queue_state()['running'],1)

    def test_unsent_cold_start_defers_same_job(self):
        svc=MediaService(self.eng)
        with self.store._short_write() as db:
            db.execute("INSERT INTO projects VALUES(?,?,?)",('P',1,encode(dict(id='P',version=1))))
        self.store.append_event('J','a','dispatch_intent',{'provider_identity':{},'request_sha256':'x'})
        svc._defer_h3_memory(self.job,'a',{'status':'WAITING_LOCAL_SERVICE','error':'cold'})
        with self.store.read_context():
            db=self.store.connection
            row=db.execute("select status,document from jobs where id='J'").fetchone()
            self.assertEqual(row[0],'QUEUED')
            self.assertEqual(json.loads(row[1])['stage'],'waiting_local_runtime')
            self.assertIsNone(db.execute("select started_at from dispatches where job_id='J'").fetchone()[0])

    def test_lost_service_preserves_receipt(self):
        svc=MediaService(self.eng)
        with self.store._short_write() as db:
            db.execute("INSERT INTO projects VALUES(?,?,?)",('P',1,encode(dict(id='P',version=1))))
        self.store.append_event('J','a','dispatch_intent',{'provider_identity':{},'request_sha256':'x'})
        self.store.append_event('J','a','dispatch_started',{'provider':'comfyui_h3_two_stage','physical':True})
        self.store.append_event('J','a','provider_submitted',{'provider_request_id':'S','protocol':'comfyui_h3_two_stage',
            'stage':'sample','av_checkpoint':True,'listener':{'port':1,'pid':99,'born':time.time()-8}})
        svc._defer_h3_memory(self.job,'a',dict(status='WAITING_LOCAL_SERVICE',provider_request_id='S',error='lost'))
        with self.store.read_context():
            db=self.store.connection
            j=json.loads(db.execute("select document from jobs where id='J'").fetchone()[0])
            self.assertTrue(j['recover_provider_result'] and j['resume_h3_memory']['from_checkpoint'])
            self.assertEqual(j['resume_local_receipt']['provider_request_id'],'S')
            self.assertEqual(j['resume_local_receipt']['listener']['pid'],99)
            self.assertEqual(db.execute("select physical_dispatch_count from usage_ledger where job_id='J'").fetchone()[0],1)


class LocalProof(LocalCase):
    def setUp(self):
        super().setUp()
        self.fp='a'*64
        self.c=self.path/'h'/(self.fp+'.json')
        self.c.parent.mkdir()
        self.c.with_suffix('.pt').write_bytes(b'prepared')
        self.req={'episode_id':'EP001','segment_id':'SEG0014'}
        self.cp=dict(schema='v2-h3-checkpoint-v1',fingerprint=self.fp,
                     bundle_sha256=hashlib.sha256(b'prepared').hexdigest(),
                     prepare_prompt_id='P',sample_prompt_id='S',sample_submission_state='NOT_STARTED',
                     av_source_key='sample_prompt_id',av_ticket=self.fp+'-'+'b'*16)
        self.prev=dict(pid=30001,born=5.,port=59188)
        self.now=dict(pid=30002,born=25.,port=59188)
        self.rec=dict(protocol='comfyui_h3_two_stage',stage='sample',provider_request_id='S',
                      accepted_at=12.,av_checkpoint=True,listener=self.prev)
        self.emit=Mock()
        self.client=Mock()
        self.client.prompt_state.return_value=('missing',None)
        self.client.queue_snapshot.return_value={'queue_running':[],'queue_pending':[]}
        self.stack=ExitStack()
        self.addCleanup(self.stack.close)
        self.live=self.stack.enter_context(patch.object(local_runtime,'listener',return_value=self.now))
        self.ended=self.stack.enter_context(patch.object(local_runtime,'previous_listener_gone',return_value=True))
        self.valid=self.stack.enter_context(patch.object(lr,'verify_prepared_bundle',return_value=True))

    def attempt(self):
        return lr.reconcile(self.path,{'port':59188},self.req,self.rec,self.cp,self.c,self.client,self.emit)

    def pair(self):
        data=b'paired-sample'*10
        (self.c.parent/(self.cp['av_ticket']+'-'+hashlib.sha256(data).hexdigest()+'.safetensors')).write_bytes(data)

    def test_bounded_recover(self):
        self.assertTrue(self.attempt())
        self.assertNotIn('sample_prompt_id',self.cp)
        self.assertNotIn('av_ticket',self.cp)
        self.assertEqual(self.cp['local_stage_recoveries']['sample']['provider_request_id'],'S')
        self.assertEqual(json.loads(self.c.read_text('utf8')),self.cp)
        self.assertTrue(self.attempt())
        self.cp.update(sample_prompt_id='second',av_ticket=self.fp+'-'+'f'*16,av_source_key='sample_prompt_id')
        self.rec.update(provider_request_id='second')
        self.assertFalse(self.attempt())
        self.assertEqual(self.cp['sample_prompt_id'],'second')

    def test_same_listener_or_activity_no_resend(self):
        self.ended.return_value=False
        self.assertFalse(self.attempt())
        self.ended.return_value=True
        for case in ('running','pending','success','error'):
            self.client.prompt_state.return_value=(case,None)
            self.assertFalse(self.attempt())
        self.client.prompt_state.return_value=('missing',None)
        self.client.queue_snapshot.return_value={'queue_running':[['other']],'queue_pending':[]}
        with self.assertRaises(lr.LocalRuntimeBusy):self.attempt()
        self.assertFalse(self.c.exists())

    def test_preparation_only_with_evidence(self):
        self.cp={k:v for k,v in self.cp.items() if k not in ('sample_prompt_id','av_ticket','av_source_key','bundle_sha256')}
        self.rec.update(stage='prepare',provider_request_id='P',av_checkpoint=False)
        self.assertTrue(preparation_matches(self.cp,'P'))
        self.assertFalse(self.attempt())
        self.c.with_suffix('.pt').unlink()
        self.assertTrue(self.attempt())
        self.assertNotIn('prepare_prompt_id',self.cp)

    def test_stale_incomplete_or_conflicting_ids(self):
        base=copy.deepcopy(self.cp)
        for delta in ({'sample_prompt_id':'U'},{'sample_submission_state':'UNKNOWN_ORPHAN'},
                      {'sample_prompt_id_submission_pending':True},{'bundle_sha256':'wrong'},
                      {'video_result':{'relative_path':'file.mp4'}},{'decode_prompt_id':'already'}):
            self.cp={**base,**delta}
            self.assertFalse(self.attempt())
        self.cp=base
        self.rec['av_checkpoint']=False
        self.assertFalse(self.attempt())
        self.rec['protocol']='remote'
        self.assertFalse(self.attempt())
        self.assertFalse(self.c.exists())

    def test_saved_av_and_decoder(self):
        self.pair()
        self.assertFalse(self.attempt())
        self.rec.update(stage='decode',provider_request_id='D')
        self.cp.update(decode_prompt_id='D')
        self.assertTrue(self.attempt())
        self.assertEqual(self.cp['sample_prompt_id'],'S')
        self.assertNotIn('decode_prompt_id',self.cp)
        self.assertTrue(lr.av.cached_sample(self.cp,self.c.parent))

    def test_possible_saved_movie_is_never_overwritten(self):
        folder=self.path/'workbench/comfy-owned/output/drama_workbench'
        folder.mkdir(parents=True)
        (folder/'EP001-014-aaaaaaaa_01.mp4').write_bytes(b'pending inspection')
        self.assertFalse(self.attempt())

    def test_invalid_av_does_not_authorize_sample(self):
        (self.c.parent/(self.cp['av_ticket']+'-'+'0'*64+'.safetensors')).write_bytes(b'x'*200)
        with self.assertRaises(UpstreamPending):self.attempt()

    def test_listener_replacement_requires_old_process_exit(self):
        self.ended.return_value=False
        self.stack.close()
        cfg={'port':59188}
        self.assertFalse(local_runtime.previous_listener_gone(self.path,cfg,self.prev,self.prev,12.))
        with patch('psutil.Process',return_value=SimpleNamespace(create_time=lambda:5.)):
            self.assertFalse(local_runtime.previous_listener_gone(self.path,cfg,self.prev,self.now,12.))
        with patch('psutil.Process',return_value=SimpleNamespace(create_time=lambda:26.)):
            self.assertTrue(local_runtime.previous_listener_gone(self.path,cfg,self.prev,self.now,12.))
            self.assertFalse(local_runtime.previous_listener_gone(self.path,cfg,self.prev,self.now,27.))


class Watch(LocalCase):
    def test_new_or_locked_worker_never_duplicated(self):
        w=WorkerWatch(self.path,self.path,'managed',lambda:True,Mock())
        owner=dict(pid=999,owner_id='existing',lease_until=time.time()+3)
        with patch('backend.worker_supervisor._read_owner',return_value=owner), \
                patch('backend.worker_supervisor._worker_lock_free',return_value=False) as free, \
                patch('backend.worker_supervisor._process',return_value=None), \
                patch.object(w,'start_worker')as start,patch('psutil.process_iter',return_value=[]):
            w.tick();start.assert_not_called()
            owner['lease_until']=0
            w.tick();start.assert_not_called()
            free.return_value=True
            (self.path/'runtime').mkdir()
            flag=self.path/'runtime/worker-guard.pause';flag.touch()
            w.tick();start.assert_not_called()
            flag.unlink()
            w.tick();w.tick();start.assert_called_once()

class Startup(LocalCase):
    def test_memory_wait_does_not_create_marker_or_send(self):
        from backend.h3_staged import runner
        listener={'enabled':True,'port':59188}
        provider=SimpleNamespace(root=self.path)
        config={'base_url':'http://127.0.0.1:59188'}
        event=Mock()
        with patch.object(local_runtime,'read_config',return_value=listener), \
                patch.object(local_runtime,'_owner',return_value=True), \
                patch.object(runner,'memory_wait_reason',return_value='low commit'), \
                patch.object(runner,'H3TwoStageVideoGenerator') as generator:
            result=runner.run_staged_h3(provider,{'request_id':'R'},self.path,config,event)
        self.assertEqual(result['status'],'WAITING_MEMORY')
        event.assert_not_called()
        generator.assert_not_called()
        self.assertFalse((self.path/'h').exists())

    def test_cold_service_is_not_a_failed_video(self):
        from backend.h3_staged import runner
        service={'enabled':True,'port':59188}
        config={'base_url':'http://127.0.0.1:59188'}
        event=Mock()
        with patch.object(local_runtime,'read_config',return_value=service), \
                patch.object(local_runtime,'_owner',return_value=False), \
                patch.object(local_runtime,'status',return_value={'state':'starting'}), \
                patch.object(local_runtime.LocalRuntime,'ensure_started') as check:
            result=runner.run_staged_h3(SimpleNamespace(root=self.path),{'request_id':'R'},self.path,config,event)
        self.assertEqual(result['status'],'WAITING_LOCAL_SERVICE')
        check.assert_called_once()
        event.assert_not_called()
        self.assertFalse((self.path/'h').exists())

    def test_identity_checked_before_network_intent(self):
        from backend.h3_staged.v2_h3_two_stage import H3TwoStageVideoGenerator
        g=object.__new__(H3TwoStageVideoGenerator)
        g._guard=None
        g.client=Mock()
        g.client.check_local_stage.side_effect=lr.LocalRuntimeBusy()
        checkpoint={}
        with self.assertRaises(lr.LocalRuntimeBusy):
            g._prompt(checkpoint,'sample_prompt_id',{},self.path/'cp.json')
        self.assertFalse(checkpoint)
        g.client.submit.assert_not_called()

    def test_grace_period_does_not_reclaim_live_process(self):
        w=WorkerWatch(self.path,self.path,'managed',lambda:True,Mock())
        proc=Mock(pid=13)
        proc.cmdline.return_value=['-m','backend.worker']
        stale=dict(pid=13,owner_id='old',lease_until=0)
        with patch('backend.worker_supervisor._read_owner',return_value=stale), \
                patch('backend.worker_supervisor._process',return_value=proc), \
                patch.object(w,'start_worker')as start:
            w.tick()
            self.assertEqual(w.last_state[0],'worker_lease_expired')
            start.assert_not_called()


