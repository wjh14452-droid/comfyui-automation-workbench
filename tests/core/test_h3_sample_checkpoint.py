"""Drive the production graph split with a local, fault-injectable Comfy client."""
import hashlib
import json
from pathlib import Path
import tempfile
from unittest import TestCase

from backend.h3_staged.v2_h3_two_stage import H3RuntimeGuard, H3TwoStageVideoGenerator
from backend.h3_staged.policy import MemoryUnavailable, UpstreamPending


def workflow():
    def node(kind, **inputs):
        return {'class_type': kind, 'inputs':inputs}
    return {
        '1':node('UNETLoader'), '8':node('VAELoader'), '9':node('VAELoader'),
        '10':node('MiniMaxH3ReferenceToVideo', vae=['8',0]),
        '11':node('ConditioningZeroOut', conditioning=['10',0]),
        '15':node('SelfLiftH3Sampler', model=['1',0], vae=['8',0], seed=1),
        '16':node('VAEDecodeTiled', vae=['8',0], samples=['15',0], tile_size=384),
        '17':node('VAEDecodeAudio', vae=['9',0], samples=['15',0]),
        '18':node('VHS_VideoCombine', images=['16',0], audio=['17',0], frame_rate=24)
    }


class LocalClient:
    def __init__(self, root):
        self.root = root
        self.graphs, self.history, self.log, self.errors = {}, {}, [], []

    def upload_image(self, image):
        return image.name

    def free_memory(self):
        self.log.append('free')

    def submit(self, graph):
        ident = str(len(self.graphs)+1)
        self.graphs[ident] = graph
        self.log.append('prepare' if '10' in graph else
                        'sample' if '1' in graph else 'decode')
        return ident

    def wait(self, ident, **kwargs):
        graph = self.graphs[ident]
        for node in graph.values():
            args = node['inputs']
            if node['class_type']=='ManjuV2SaveH3PreparedBundle':
                Path(args['bundle_path']).write_bytes(b'prepared')
            if node['class_type']=='R52SaveH3Sample':
                data = b'videoaudio'*16
                dest = self.root / args['folder'] / (args['ticket']+'-'+hashlib.sha256(data).hexdigest()+'.safetensors')
                dest.write_bytes(data)
        if '18' in graph and self.errors:
            failure = self.errors.pop(0)
            if failure == 'disconnect':
                raise TimeoutError()
            err = RuntimeError('decoder fault')
            err.comfy_messages = [['execution_error', {'node_type':failure, 'prompt_id':ident}]]
            self.history[ident] = ('error', {'status':{'messages':err.comfy_messages}})
            raise err
        self.history[ident] = ('success', {'id':ident})
        return self.history[ident][1]

    def prompt_state(self, ident):
        return self.history.get(ident, ('missing', None))

    def output_files(self, result):
        return [{'filename':'test.mp4'}] if '18' in self.graphs[result['id']] else []

    def download(self, entry, path):
        path.write_bytes(b'video')


class RecordingGenerator(H3TwoStageVideoGenerator):
    def _cache_root(self):
        return self.client.root

    def before_decode(self, *, retry):
        if getattr(self.client,'stop',False):
            self.client.stop = False
            raise MemoryUnavailable('low commit at decode')
        super().before_decode(retry=retry)


class AVCheckpoint(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.client = LocalClient(self.root / 'h')
        (self.root/'ref.png').write_bytes(b'portrait')
        self.flow=self.root/'workflow.json'
        self.flow.write_text(json.dumps(workflow()), encoding='utf8')
        self.req = dict(episode_id='EP001', segment_order=1, prompt='Dialogue', job_id='j',
                        generation_config={'aspect':'9:16','seed':77},
                        duration=10, references=[{'relative_path':'ref.png'}])

    def render(self):
        return RecordingGenerator(self.client, self.flow, {'sample_checkpoint':True},
                  restart_worker=lambda:self.client.log.append('restart'),
                  host_memory_guard=False).generate_v2(self.root, self.req)

    def test_joint_streams_released_before_decode(self):
        result = self.render()
        self.assertEqual(self.client.log,['prepare','restart','sample','free','decode'])
        self.assertEqual(self.client.graphs['2']['15']['inputs']['seed'],77)
        decode = self.client.graphs['3']
        self.assertTrue({'1','10','11'}.isdisjoint(decode))
        self.assertEqual(decode['15']['class_type'],'R52LoadH3Sample')
        self.assertEqual(decode['16']['inputs']['samples'],decode['17']['inputs']['samples'])
        self.assertEqual(decode['16']['inputs']['tile_size'],384)
        self.assertFalse(list(self.root.rglob('*.safetensors')))
        self.assertEqual(result.metadata['sample_prompt_id'],'2')
        self.assertEqual(self.render().metadata,result.metadata)
        self.assertEqual(len(self.client.graphs),3)

    def test_retry_only_decode_once(self):
        self.client.errors=['VAEDecodeTiled']
        result = self.render()
        self.assertEqual(self.client.log,['prepare','restart','sample','free','decode','restart','decode'])
        self.assertEqual(self.client.graphs['3'],self.client.graphs['4'])
        self.assertTrue(result.metadata['decode_retried'])

    def test_restored_after_cleanup_boundary_does_not_resample(self):
        self.client.stop=True
        with self.assertRaises(MemoryUnavailable):
            self.render()
        self.client.history.clear()
        self.render()
        self.assertEqual(self.client.log.count('sample'),1)
        self.assertEqual(self.client.log.count('prepare'),1)

    def test_ambiguous_delivery_is_not_authority_to_resend(self):
        self.client.errors=['disconnect']
        with self.assertRaises(TimeoutError):
            self.render()
        with self.assertRaises(UpstreamPending):
            self.render()
        self.assertEqual(self.client.log.count('decode'),1)
        self.assertTrue(list(self.root.rglob('*.safetensors')))

    def test_repeat_failure_stops_and_keeps_pair(self):
        self.client.errors=['VAEDecodeAudio','VAEDecodeTiled']
        with self.assertRaises(RuntimeError):
            self.render()
        with self.assertRaises(UpstreamPending):
            self.render()
        self.assertEqual(self.client.log.count('decode'),2)
        self.assertEqual(self.client.log.count('sample'),1)
        self.assertTrue(list(self.root.rglob('*.safetensors')))

    def test_damaged_pair_cannot_be_substituted(self):
        self.client.stop=True
        with self.assertRaises(MemoryUnavailable):
            self.render()
        path, = self.root.rglob('*.safetensors')
        path.write_bytes(b'bad data'*30)
        with self.assertRaises(UpstreamPending):
            self.render()
        path.unlink()
        with self.assertRaises(UpstreamPending):
            self.render()
        self.assertEqual(self.client.log.count('sample'),1)
        self.assertNotIn('decode',self.client.log)

    def test_retest_before_guard_trip(self):
        log=[]
        samples=iter([(20,1,8.4),(20,1,10),(20,1,5.96),(20,1,7),(20,1,3.92),(20,1,3.90)])
        guard=H3RuntimeGuard(0, log.append, min_available_gib=8, metrics=lambda gpu:next(samples),
                             reclaim=lambda:log.append('clean'))
        guard.begin_prompt('owned')
        guard.probe()
        guard.probe()
        guard.check()
        self.assertEqual(log,['clean','clean'])
        guard.probe()
        self.assertEqual(log,['clean','clean','clean','owned'])
        with self.assertRaises(MemoryUnavailable):
            guard.check()


class MemoryAdmissionTests(TestCase):
    def new_guard(self):
        self.interrupted=[]
        g=H3RuntimeGuard(0,self.interrupted.append,min_available_gib=8)
        g.begin_prompt('owned')
        return g

    def test_confirmed_plateau_does_not_abort_with_spare_ram(self):
        from unittest.mock import patch
        g=self.new_guard()
        with patch('time.monotonic',return_value=0) as clock:
            for i,n in enumerate([5.92,5.90,5.77,5.83,5.60,5.78,5.59,5.93,5.23,5.60,5.73]):
                clock.return_value=i*10
                g.observe(22.5,.84,n)
                g.check()
        self.assertEqual(self.interrupted,[])

    def test_sustained_low_commit_and_reset(self):
        from unittest.mock import patch
        g=self.new_guard()
        with patch('time.monotonic',return_value=0) as clock:
            for ts,value in [(0,4.5),(1.7,4.25),(1.9,5.25),(2.1,4.6),(4,4.4)]:
                clock.return_value=ts
                g.observe(22,.9,value)
                g.check()
            clock.return_value=4.1+0.01
            g.observe(22,.9,4.5)
            g.observe(22,.9,4.25)
        self.assertEqual(self.interrupted,['owned'])
        with self.assertRaisesRegex(MemoryUnavailable,'连续'):
            g.check()

    def test_reduced_ram_or_page_pressure_retains_six_gib_boundary(self):
        from unittest.mock import patch
        for ram,page in [(13,1),(21,4)]:
            g=self.new_guard()
            with patch('time.monotonic',return_value=100) as clock:
                g.observe(ram,page,5.9)
                g.check()
                clock.return_value+=2
                g.observe(ram,page,5.9)
            self.assertEqual(self.interrupted,['owned'])

    def test_hard_limits_and_non_windows_metrics(self):
        for vals in [(7.9,.5,15),(30,8.1,15),(35,.1,3.99)]:
            g=self.new_guard()
            g.observe(*vals)
            self.assertEqual(self.interrupted,['owned'])
            with self.assertRaises(MemoryUnavailable):g.check()
        self.new_guard().observe(20,1,None)

    def test_no_cache_thrash(self):
        clears=[]
        g=self.new_guard()
        g.metrics=lambda gpu:(23,.8,5.75)
        g.reclaim=lambda:clears.append(1)
        for _ in range(10):
            g.probe()
        self.assertEqual(clears,[1])
        self.assertEqual(self.interrupted,[])

    def test_budget_and_card_cap(self):
        from backend.h3_staged.policy import h3_headroom_gib
        self.assertEqual(h3_headroom_gib(None,9,16),0)
        self.assertEqual(h3_headroom_gib(32,0,16),0)
        self.assertEqual(h3_headroom_gib(17,0,16),2.75)
        self.assertEqual(h3_headroom_gib(17,1,16),3.5)
        self.assertEqual(h3_headroom_gib(17,3,16),4.5)
        self.assertLessEqual(h3_headroom_gib(14,5,8),2.4)
        self.assertEqual(h3_headroom_gib(14,4,0),0)

    def test_workers_without_dynamic_vram_use_existing_arguments(self):
        from backend.local_runtime import h3_budget_args
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)
            self.assertEqual(h3_budget_args(td,4.5),[])
            (p/'comfy').mkdir()
            (p/'comfy/cli_args.py').write_text('--vram-headroom')
            (p/'main.py').write_text('no implementation')
            self.assertEqual(h3_budget_args(td,4.5),[])
            (p/'main.py').write_text('args.vram_headroom')
            self.assertEqual(h3_budget_args(td,4.5),['--vram-headroom','4.5'])
            self.assertEqual(h3_budget_args(td,0),[])

    def test_unchanged_admission_threshold(self):
        from unittest.mock import patch
        from backend.h3_staged import memory_queue as q
        with patch.object(q.os,'name','nt'), patch.object(q,'_system_memory_gib',return_value=(24,.9)), \
             patch.object(q,'_available_commit_gib',return_value=11.9) as commit:
            self.assertIn('12 GiB', q.memory_wait_reason())
            commit.return_value=12
            self.assertIsNone(q.memory_wait_reason())
