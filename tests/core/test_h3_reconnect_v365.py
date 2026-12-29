"""Exercise lost status responses, not a live ComfyUI."""
from io import BytesIO
import json
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock

from backend.h3_staged.generators import ComfyUIClient
from backend.h3_staged.comfy_reads import ComfyReadInterrupted, retry_read
from backend.h3_staged.reconciliation import preparation_matches, verified_movie, recover_stage
from backend.h3_staged.v2_h3_two_stage import H3TwoStageVideoGenerator
from backend.h3_staged.policy import UpstreamPending
from backend.media import MediaService
from backend.store import Store
from backend.data_home import initialize_home


def answer(data, size=None):
    obj = BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode())
    obj.headers = {} if size is None else {'Content-Length': str(size)}
    return obj


def error(code):
    return urllib.error.HTTPError('http://localhost/history/p', code, 'TEST', {}, BytesIO())


class ComfyReadTests(unittest.TestCase):
    def setUp(self):
        self.client = ComfyUIClient('http://localhost')
        patcher = patch('time.sleep')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ready = {'p':{'status':{'status_str':'success'}, 'outputs':{}}}

    def test_interrupted_history_keeps_same_id_through_502_and_truncated_json(self):
        with patch.object(urllib.request, 'urlopen', side_effect=[
                urllib.error.URLError(TimeoutError('timed out')),error(502),answer(b'{"p":'),answer(self.ready)]) as http:
            self.assertEqual(self.ready['p'], self.client.wait('p'))
        self.assertEqual([c.args[0] for c in http.call_args_list], ['http://localhost/history/p']*4)

    def test_http_400_not_retried(self):
        with patch.object(urllib.request,'urlopen',side_effect=error(400)) as http:
            with self.assertRaises(urllib.error.HTTPError):
                self.client.wait('p')
        self.assertEqual(http.call_count,1)

    def test_body_is_never_resubmitted(self):
        with patch.object(urllib.request, 'urlopen',side_effect=TimeoutError()) as http:
            with self.assertRaises(TimeoutError):
                self.client.submit({'1': {}})
        self.assertEqual(http.call_count,1)
        self.assertEqual(http.call_args.args[0].method,'POST')

    def test_real_node_error_preserved(self):
        msg=[['execution_error',{'prompt_id':'p','node_id':'9'}]]
        with patch.object(urllib.request,'urlopen',return_value=answer({'p':{'status':{'status_str':'error','messages':msg}}})) as http:
            with self.assertRaises(RuntimeError) as err:
                self.client.wait('p')
        self.assertEqual(http.call_count,1)
        self.assertEqual(err.exception.comfy_messages,msg)

    def test_bounded_outage(self):
        read=Mock(side_effect=ConnectionResetError())
        with self.assertRaises(ComfyReadInterrupted):
            retry_read(read)
        self.assertEqual(read.call_count,7)

    def test_stale_history_empty_after_restart_is_bounded(self):
        clock=[0.]
        def sleep(n):clock[0]+=n
        def read(url,timeout):
            return answer({'queue_running':[],'queue_pending':[]} if url.endswith('queue') else {})
        with patch('time.sleep',sleep),patch('time.monotonic',lambda:clock[0]),patch.object(urllib.request,'urlopen',read):
            with self.assertRaises(ComfyReadInterrupted):
                self.client.wait('p')
        self.assertEqual(clock[0],40.)

    def test_pending_queue_does_not_count_as_lost(self):
        clock=[0.]
        def sleep(n):clock[0]+=n
        def read(url,timeout):
            if url.endswith('/queue'):return answer({'queue_pending':[[2,'p']],'queue_running':[]})
            return answer(self.ready if clock[0]>60 else {})
        with patch('time.sleep',sleep),patch('time.monotonic',lambda:clock[0]),patch.object(urllib.request,'urlopen',read):
            self.assertEqual(self.ready['p'],self.client.wait('p'))

    def test_queue_read_backoff(self):
        with patch.object(urllib.request, 'urlopen',side_effect=[answer({}),error(503),
                answer({'queue_pending':[], 'queue_running':[[10,'p']]})]):
            self.assertEqual(self.client.prompt_state('p'),('running',None))

    def test_partial_download_replaced_only_when_complete(self):
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/'result.mp4'
            target.write_bytes(b'old')
            with patch.object(urllib.request,'urlopen',side_effect=[answer(b'a',3),answer(b'abc',3)]):
                self.client.download({'filename':'x.mp4'},target)
            self.assertEqual(target.read_bytes(),b'abc')
            with patch.object(urllib.request,'urlopen',side_effect=TimeoutError()):
                with self.assertRaises(ComfyReadInterrupted):
                    self.client.download({'filename':'x.mp4'},target)
            self.assertEqual(target.read_bytes(),b'abc')
            self.assertEqual(list(target.parent.iterdir()),[target])

    def test_one_submit_before_history_timeout(self):
        gen=object.__new__(H3TwoStageVideoGenerator)
        gen._guard=None;gen.client=self.client
        with tempfile.TemporaryDirectory() as folder, patch.object(urllib.request,'urlopen',side_effect=[
                answer({'prompt_id':'p'}), TimeoutError(), answer(self.ready)]) as http:
            path=Path(folder)/'checkpoint.json'
            self.assertEqual(gen._prompt({},'prepare_prompt_id',{},path),('p',self.ready['p']))
            self.assertEqual(json.loads(path.read_bytes()),{'prepare_prompt_id':'p'})
        self.assertEqual([c.args[0].method if isinstance(c.args[0],urllib.request.Request) else 'GET'
                          for c in http.call_args_list],['POST','GET','GET'])


class DurableTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        self.cp={'fingerprint':'a'*64,'schema':'v2-h3-checkpoint-v1','prepare_prompt_id':'prep',
                 'sample_submission_state':'NOT_STARTED'}
        self.path=self.root/('a'*64+'.json')

    def test_preparation_requires_exact_unsubmitted(self):
        self.assertTrue(preparation_matches(self.cp,'prep'))
        self.assertFalse(preparation_matches(self.cp,'other'))
        for k,v in [('sample_prompt_id','sample'),('memory_sample_prompt_id','m'),('decode_prompt_id','d'),
                    ('sample_prompt_id_submission_pending',True),('sample_submission_state','UNKNOWN_ORPHAN'),
                    ('av_ticket','anything'),('video_result',{})]:
            self.assertFalse(preparation_matches({**self.cp,k:v},'prep'),k)

    def test_mismatched_checkpoint_not_recovered(self):
        gen=Mock()
        self.assertFalse(recover_stage(gen,self.cp,'prepare_prompt_id',self.path,'other'))
        self.assertFalse(recover_stage(gen,{**self.cp,'sample_prompt_id':'s'},'prepare_prompt_id',self.path,'prep'))
        gen._prepared_bundle.assert_not_called()

    def test_late_preparation_only_after_verified_artifact(self):
        gen=object.__new__(H3TwoStageVideoGenerator)
        gen._guard=None;gen.client=Mock()
        gen.client.prompt_state.return_value=('running',None)
        gen.client.wait.side_effect=ComfyReadInterrupted()
        with self.assertRaises(ComfyReadInterrupted):
            gen._prompt(self.cp,'prepare_prompt_id',{},self.path)
        self.path.with_suffix('.pt').write_bytes(b'not validated')
        with patch('backend.h3_staged.v2_h3_two_stage.verify_prepared_bundle',side_effect=ValueError()):
            with self.assertRaises(ValueError):
                gen._prompt(self.cp,'prepare_prompt_id',{},self.path)
        with patch('backend.h3_staged.v2_h3_two_stage.verify_prepared_bundle') as verify:
            self.assertEqual(gen._prompt(self.cp,'prepare_prompt_id',{},self.path),('prep',None))
        verify.assert_called_once()
        gen.client.submit.assert_not_called()

    def test_verified_movie_rejects_silent_mismatches_and_duplicate_versions(self):
        folder=self.root/'workbench'/'comfy-owned'/'output'/'drama_workbench'
        folder.mkdir(parents=True)
        cp=dict(self.cp,av_ticket='a'*64+'-'+'c'*16,av_sha256='b'*64,decode_prompt_id='d')
        req={'episode_id':'EP007','segment_id':'SEG0003','aspect':'9:16','duration':10}
        label='EP007-003-aaaaaaaa'
        path=folder/(label+'_00001-audio.mp4')
        path.write_bytes(b'example')
        graph={'1':{'class_type':'VHS_VideoCombine','inputs':{'filename_prefix':'drama_workbench/'+label}},
               '2':{'class_type':'R52LoadH3Sample','inputs':{'ticket':cp['av_ticket'],'sha256':cp['av_sha256']}}}
        facts={'width':736,'height':1280,'duration':10,'streams':[{'codec_type':'video'}],
               'tags':{'comment':json.dumps({'prompt':json.dumps(graph)})}}
        with patch('backend.media_providers.probe_video',return_value=facts):
            self.assertIsNone(verified_movie(self.root,cp,'d',req))
            facts['streams'].append({'codec_type':'audio'})
            self.assertEqual(verified_movie(self.root,cp,'d',req),path)
            self.assertIsNone(verified_movie(self.root,cp,'x',req))
            self.assertIsNone(verified_movie(self.root,{**cp,'av_sha256':'c'*64},'d',req))
            (folder/(label+'_00002-audio.mp4')).write_bytes(b'unknown')
            self.assertIsNone(verified_movie(self.root,cp,'d',req))

    def test_pending_detail_for_latest_attempt_only(self):
        initialize_home(str(self.root))
        store=Store(str(self.root))
        svc=MediaService(SimpleNamespace(store=store,provider=SimpleNamespace(execution_policy='managed')))
        with store.project_write('P'):
            db=store.connection
            db.execute("INSERT INTO projects VALUES('P',1,?)",(json.dumps({'id':'P','episodes':[{'id':'EP025'}]}),))
            db.execute("UPDATE project_video_counts SET episode_totals=? WHERE project_id='P'", ('{"EP025":1}',))
            doc=dict(episode_id='EP025',segment_id='SEG0006',media_mode='real',created_at=1,error='<urlopen error timed out>')
            db.execute("INSERT INTO jobs(id,project_id,kind,status,document) VALUES('J','P','media_video','UNKNOWN',?)",(json.dumps(doc),))
            db.execute("INSERT INTO provider_events(job_id,kind,payload,created_at) VALUES('J','provider_submitted',?,1)",(json.dumps({'stage':'prepare'}),))
        summary=svc.video_status('P','EP025')['queue_summary']
        self.assertEqual(summary['unknown'],1)
        self.assertEqual(summary['unknown_details'],[{'episode_id':'EP025','segment_id':'SEG0006','reason':'素材准备阶段查询超时'}])
        with store.project_write('P'):
            doc.update(created_at=2)
            store.connection.execute("INSERT INTO jobs(id,project_id,kind,status,document) VALUES('J2','P','media_video','SUCCEEDED',?)",(json.dumps(doc),))
        summary=svc.video_status('P','EP025')['queue_summary']
        self.assertEqual(summary['unknown'],0)
        self.assertNotIn('unknown_details',summary)
