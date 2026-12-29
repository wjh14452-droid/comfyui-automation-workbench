import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from backend.media import MediaService
from backend.media_providers import MediaProvider
from backend.server import build_engine
from backend.worker import Worker


class MediaRestartRecoveryTests(unittest.TestCase):
    def test_restart_fetches_the_same_comfyui_task_until_complete(self):
        for submitted in (True, False):
            with self.subTest(saved_original_id=submitted), tempfile.TemporaryDirectory(dir='tests/work') as home:
                engine, _ = build_engine(Path(home),'fixture')
                media = MediaService(engine)
                pid = engine.create({'source_kind':'production_draft','source_text':'第1集\n1-1 房间 日 内\n甲：好。'})['id']
                asset_id = 'LOC_028'
                profile = {'mode':'real','protocol':'comfyui','profile_id':'local','configuration_sha256':'frozen'}
                with engine.store.project_write(pid):
                    p = engine.store.project(pid)
                    receipt = media._enqueue(p, {'request_id':'old','compact_result':True}, pid+':old', 'proof', profile,
                                             [({'asset_id':asset_id}, {'kind':'image','candidate_count':1}, 'image-fingerprint')])
                    jid = receipt['job']['id']
                    owner = 'gone-worker'
                    engine.store.state['jobs'][jid].update(status='RUNNING', owner_id=owner, started_at=123., stage='provider')
                    engine.store.save()
                    engine.store.append_event(jid, owner, 'dispatch_intent', {'physical':True})
                    engine.store.append_event(jid, owner, 'dispatch_started', {'physical':True})
                    if submitted:
                        engine.store.append_event(jid, owner, 'provider_submitted', {'provider_request_id':'comfy-original'})

                buf = io.BytesIO()
                Image.new('RGB',(40,25),'white').save(buf,format='PNG')
                http_calls = []
                def get_only(instance, url, config, method='GET', **kwargs):
                    self.assertEqual(method, 'GET')
                    http_calls.append(url)
                    if url.endswith('/history/comfy-original'):
                        if len(http_calls) == 1:
                            return b'{}'
                        return json.dumps({'comfy-original':{'status':{'completed':True},'outputs':{
                            'image':{'images':[{'filename':'original.png','type':'output'}]}}}}).encode()
                    self.assertIn('/view?',url)
                    return buf.getvalue()

                settings = {'protocol':'comfyui','configured':True,'base_url':'http://127.0.0.1:8989','poll_interval':0}
                with patch('backend.media_settings.MediaSettings.load_configuration',return_value=settings), \
                     patch.object(MediaProvider,'_http',get_only), \
                     patch.object(MediaProvider,'dispatch',side_effect=AssertionError('Generation must not restart')) as dispatch:
                    with Worker(engine) as worker:
                        self.assertEqual(worker.run_once(),submitted)
                    with Worker(engine) as worker:
                        self.assertFalse(worker.run_once())
                    dispatch.assert_not_called()
                with engine.store.project_write(pid):
                    engine.store.load_scoped_jobs(ids=[jid])
                    result = engine.store.state['jobs'][jid]
                    self.assertEqual(result['status'],'SUCCEEDED' if submitted else 'UNKNOWN')
                    self.assertEqual(result['started_at'],123.)
                    self.assertEqual(engine.store.connection.execute('SELECT COUNT(*) FROM dispatches WHERE job_id=?',(jid,)).fetchone()[0],1)
                    state = media._project_media(pid)['assets']
                    if submitted:
                        self.assertEqual(result['provider_request_id'],'comfy-original')
                        self.assertEqual(len(http_calls),3)
                        self.assertEqual([c['id'] for c in state[asset_id]['candidates']],[jid+'_1'])
                        self.assertEqual(state[asset_id]['candidates'][0]['status'],'PENDING_REVIEW')
                    else:
                        self.assertEqual(http_calls,[])
                        self.assertEqual(state,{})
