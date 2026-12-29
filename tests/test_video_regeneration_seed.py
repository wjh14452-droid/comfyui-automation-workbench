import copy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.asgi import create_app
from backend.h3_staged import runner
from backend.media import MediaService
from backend.server import build_engine


LOCAL_PROFILE = {
    'mode': 'real', 'protocol': 'comfyui', 'configured': True,
    'profile_id': 'local', 'configuration_sha256': 'frozen',
}
VIDEO = {
    'kind': 'video', 'episode_id': 'EP001', 'segment_id': 'SEG0001',
    'prompt': 'Keep the same stage and cast.', 'aspect': '9:16', 'duration': 10,
    'references': [{'asset_id': 'LOC_021', 'relative_path': 'room.png'}],
    'audio_references': [],
}
FINGERPRINT = 'same-prompt-and-references'
SEGMENT = {'segment_id': 'SEG0001', 'input_sha256': FINGERPRINT, 'missing': [], 'ready': True}


class VideoSeedQueueTests(unittest.TestCase):
    def setUp(self):
        (Path(__file__).parent / 'work').mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent / 'work')
        self.addCleanup(temp.cleanup)
        self.engine, domains = build_engine(Path(temp.name), 'fixture')
        project = self.engine.create({
            'source_kind': 'production_draft', 'source_text': '第1集\n1-1 房间 日 内\n甲：好。',
        })
        self.pid = project['id']
        self.client = TestClient(create_app(self.engine, domain_service=domains), base_url='http://127.0.0.1:0')
        self.addCleanup(self.client.close)
        patches = (
            patch.object(MediaService, '_profile', return_value=LOCAL_PROFILE),
            patch.object(MediaService, '_segments', return_value=([SEGMENT], [])),
            patch.object(MediaService, '_video_inputs', side_effect=lambda *_, **__: [
                ({'episode_id': 'EP001', 'segment_id': 'SEG0001'}, copy.deepcopy(VIDEO), FINGERPRINT),
            ]),
        )
        for stub in patches:
            stub.start()
            self.addCleanup(stub.stop)

    def submit(self, request_id, **options):
        store = self.engine.store
        with store.project_write(self.pid):
            version = store.project(self.pid)['version']
        response = self.client.post(f'/api/workbench/media/projects/{self.pid}/videos', json={
            'request_id': request_id, 'expected_version': version, 'expected_provider_mode': 'real',
            'episode_id': 'EP001', 'segment_ids': ['SEG0001'], 'compact_result': True, **options,
        })
        self.assertEqual(response.status_code, 200, response.text)
        receipt = response.json()
        with store.project_write(self.pid):
            row = store.connection.execute('SELECT document FROM jobs WHERE id=?', (receipt['job']['id'],)).fetchone()
        return receipt, json.loads(row[0])

    def mark_finished(self, job_id, status, *, legacy=False):
        store = self.engine.store
        with store.project_write(self.pid):
            store.load_scoped_jobs(ids=[job_id])
            job = store.state['jobs'][job_id]
            job['status'] = status
            if legacy:
                job['request'].pop('seed')
            store.save()

    def test_a_new_click_changes_only_the_sampling_seed_in_the_video_inputs(self):
        _, original = self.submit('original')
        self.mark_finished(original['id'], 'SUCCEEDED')
        _, new = self.submit('regenerate')
        replay, repeated = self.submit('regenerate')
        self.assertTrue(replay['replayed'])
        self.assertEqual(repeated['id'], new['id'])
        self.assertNotEqual(new['id'], original['id'])
        self.assertEqual(new['media_fingerprint'], original['media_fingerprint'])
        self.assertNotEqual(new['request']['seed'], original['request']['seed'])
        self.assertEqual(repeated['request']['seed'], new['request']['seed'])
        for key in VIDEO:
            self.assertEqual(original['request'][key], new['request'][key])

    def test_authorized_retry_reuses_frozen_seed_or_keeps_the_legacy_seed_calculation(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                _, original = self.submit(f'original-{legacy}')
                self.mark_finished(original['id'], 'UNKNOWN', legacy=legacy)
                _, retry = self.submit(f'retry-{legacy}', retry_unknown_job_id=original['id'],
                                       accept_duplicate_charge=True)
                if legacy:
                    self.assertNotIn('seed', retry['request'])
                else:
                    self.assertEqual(retry['request']['seed'], original['request']['seed'])
                self.assertEqual(retry['retry_source_job_id'], original['id'])
                self.mark_finished(retry['id'], 'SUCCEEDED')


class H3SeedResumeTests(unittest.TestCase):
    def test_resume_uses_the_same_seed_and_accepts_preexisting_seedless_jobs(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent / 'work') as temp:
            root = Path(temp)
            (root / 'result.mp4').write_bytes(b'decoded by the test provider')
            submitted = []

            class RecordingGenerator:
                def __init__(self, *args, **kwargs):
                    pass

                def generate_v2(self, data_root, staged_request):
                    submitted.append(copy.deepcopy(staged_request))
                    return SimpleNamespace(relative_path='result.mp4', metadata={
                        'prompt_id': 'sample', 'prepare_prompt_id': 'prepare',
                    })

            provider = SimpleNamespace(root=root, _video=lambda *args: {})
            config = {'base_url': 'http://127.0.0.1:59188', 'workflow': {}}
            runtime = {'enabled': True, 'port': 59188, 'comfy_dir': str(root)}
            with patch.object(runner.local_runtime, 'read_config', return_value=runtime), \
                 patch.object(runner.local_runtime, '_owner', return_value=True), \
                 patch.object(runner, 'memory_wait_reason', return_value=None), \
                 patch.object(runner, 'H3TwoStageVideoGenerator', RecordingGenerator):
                for request in ({**VIDEO, 'request_id': 'with-seed', 'seed': 0},
                                {**VIDEO, 'request_id': 'legacy'}):
                    start = runner.run_staged_h3(provider, request, root, config, lambda *_: None)
                    self.assertEqual(start['status'], 'SUCCEEDED', start)
                    frozen = json.loads(json.dumps(request))
                    restart = runner.run_staged_h3(provider, frozen, root, config, lambda *_: None,
                                                   resumed=True, prepare_id='prepare')
                    self.assertEqual(restart['status'], 'SUCCEEDED', restart)
                    self.assertEqual(submitted[-1], submitted[-2])
                    self.assertEqual(submitted[-1]['generation_config'].get('seed'), request.get('seed'))
                    if 'seed' in request:
                        count = len(submitted)
                        changed = {**frozen, 'seed': 1}
                        refused = runner.run_staged_h3(provider, changed, root, config, lambda *_: None, resumed=True)
                        self.assertEqual(refused['status'], 'UNKNOWN', refused)
                        self.assertEqual(len(submitted), count)
