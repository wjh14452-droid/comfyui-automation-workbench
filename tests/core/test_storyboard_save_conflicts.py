import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import scoped_storyboard_edit
from backend.data_home import initialize_home
from backend.job_capacity import storyboard_save_conflict
from backend.media import MediaService
from backend.server import build_engine
from backend.store import FlowError
from backend.storyboard_expansion import segment_rows
from backend.text_results import TextResults
from backend.worker import Worker


class StoryboardSaveConflicts(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        initialize_home(root)
        self.engine, _ = build_engine(root, 'fixture')
        script = ('第1集\n1-1 客厅 日 内\n▲门被风吹开。\n▲窗帘晃动。\n'
                  '第2集\n2-1 客厅 日 内\n▲阳光照进客厅。\n▲窗帘落下。\n'
                  '第3集\n3-1 街边 日 外\n▲树枝晃动。')
        self.pid = self.engine.create({'source_text':script})['id']
        for kind in ('arrange','plan','storyboard'):
            options = {'episode_id':'EP001'} if kind == 'storyboard' else {}
            job = self.engine.start_job(self.pid, {'kind':kind, 'request_id':kind,
                                         'expected_version':self.project()['version'], **options})['job']
            with Worker(self.engine) as worker:
                worker.run_once()
            finished = self.engine.get_job(job['id'])['job']
            self.assertEqual(finished['status'], 'SUCCEEDED', (kind, finished.get('error')))
        self.source = self.get_job(job['id'])

    def project(self):
        return self.engine.detail(self.pid)

    def get_job(self, jid):
        with self.engine.store.read_context():
            self.engine.store.load_scoped_jobs(project_id=self.pid, ids=[jid])
            return self.engine.store.state['jobs'][jid]

    def pending(self, kind, **scope):
        job = {'id':'active', 'project_id':self.pid, 'status':'RUNNING', 'kind':kind,
               'request':{'prompt':'the frozen request'}, **scope}
        with self.engine.store.project_write(self.pid):
            self.engine.store.state['jobs']['active'] = job
            self.engine.store.save()
        return self.get_job('active')

    def body(self, rid):
        p = self.project()
        return {'source_job_id':self.source['id'], 'content':self.source['raw'], 'request_id':rid,
                'expected_version':p['version'], 'expected_result_sha256':p['storyboards']['EP001']['result_sha256']}

    def test_full_save_and_replay_during_sibling_video(self):
        peer = self.pending('media_video', episode_id='EP002', segment_id='SEG0001')
        body = self.body('save')
        candidate = json.loads(body['content'])
        candidate['segments'][0]['segment']['shots'][0]['director_plan'] += ' 稳定机位。'
        body['content'] = json.dumps(candidate, ensure_ascii=False)
        results = TextResults(self.engine)
        first = results.save(self.pid, 'EP001', body, compact=True)
        repeat = results.save(self.pid, 'EP001', body, compact=True)
        self.assertTrue(first['job']['published'])
        self.assertIn('稳定机位', segment_rows(self.project()['storyboards']['EP001'])[0][1]['shots'][0]['director_plan'])
        self.assertTrue(repeat['replayed'])
        self.assertEqual(first['job']['id'], repeat['job']['id'])
        self.assertEqual(self.get_job('active'), peer)
        self.assertEqual(self.get_job(self.source['id'])['raw'], self.source['raw'])
        for change, code in [({'request_id':'stale-version'}, 'VERSION_CONFLICT'),
                             ({'request_id':'stale-board', 'expected_version':self.project()['version']}, 'STORYBOARD_VERSION_CONFLICT')]:
            with self.subTest(code=code), self.assertRaises(FlowError) as raised:
                results.save(self.pid, 'EP001', {**body, **change}, compact=True)
            self.assertEqual(raised.exception.code, code)

    def test_full_save_and_recovery_block_same_episode_unknown_and_shared(self):
        raw = self.source['raw']
        revision = self.engine.start_job(self.pid, {'kind':'storyboard','episode_id':'EP001',
                     'request_id':'retained-board','expected_version':self.project()['version']})['job']
        with self.engine.store.project_write(self.pid):
            self.engine.store.load_scoped_jobs(ids=[revision['id']])
            self.engine.store.state['jobs'][revision['id']].update(status='FAILED',stage='response_format',raw=raw)
            self.engine.store.save()
        initial_board = self.project()['storyboards']['EP001']['summary']['job_id']
        self.source = self.get_job(revision['id'])
        for kind, scope in [('media_video', {'episode_id':'EP001','segment_id':'SEG0001'}),
                            ('media_video', {'episode_id':None,'segment_id':'SEG0002'}),
                            ('media_export', {'episode_id':'EP001'}),
                            ('plan_catalog', {'batch_episode_ids':['EP002']})]:
            self.pending(kind, **scope)
            for recover in (False, True):
                with self.subTest(kind=kind, scope=scope, recover=recover), self.assertRaises(FlowError) as raised:
                    TextResults(self.engine).save(self.pid, 'EP001', self.body('blocked'), recover=recover, compact=True)
                self.assertEqual(raised.exception.code, 'JOB_IN_PROGRESS')
                self.assertEqual(raised.exception.details['id'], 'active')
        self.assertEqual(self.project()['storyboards']['EP001']['summary']['job_id'], initial_board)
        self.pending('media_video', episode_id='EP002', segment_id='SEG0001')
        restored = TextResults(self.engine).save(self.pid,'EP001',self.body('recover-in-scope'),recover=True,compact=True)
        self.assertEqual(restored['job']['kind'], 'storyboard_recovery')
        self.assertEqual(self.get_job(self.source['id'])['status'], 'FAILED')

    def test_full_save_rejects_current_version_after_script_changed(self):
        self.pending('media_video', episode_id='EP002', segment_id='SEG0001')
        with self.engine.store.project_write(self.pid):
            project = self.engine.store.project(self.pid)
            project['source']['text'] += '\n▲新增动作。'
            self.engine.store.checkpoint(project, 'fixture-script-change')
            self.engine.store.save()
        with self.assertRaises(FlowError) as raised:
            TextResults(self.engine).save(self.pid, 'EP001', self.body('stale-source'), compact=True)
        self.assertEqual(raised.exception.code, 'INPUT_CHANGED')

    def test_distant_relationship_change_requires_frozen_evidence_and_same_shared_inputs(self):
        self.pending('media_video', episode_id='EP002', segment_id='SEG0001')
        original = self.source['input_snapshot']['relationships']
        for eid, extra in [('EP001', {}), ('EP002', {}), ('EP003', {'character_accents':{'speaker':'changed'}}),
                           ('EP003', {'restricted_effective_episodes':{'EP001':{'revision_job_id':'changed'}}})]:
            with self.engine.store.project_write(self.pid):
                p = self.engine.store.project(self.pid)
                p.pop('character_accents', None)
                p.pop('restricted_effective_episodes', None)
                p['relationships'] = copy.deepcopy(original)
                p['relationships']['episodes'][eid]['unresolved'] = ['fixture follow-up']
                p.update(extra)
                self.engine.store.checkpoint(p, 'fixture-scope-change')
                self.engine.store.save()
            with self.subTest(eid=eid, extra=extra), self.assertRaises(FlowError) as raised:
                TextResults(self.engine).save(self.pid, 'EP001', self.body('source-mismatch'), compact=True)
            self.assertEqual(raised.exception.code, 'INPUT_CHANGED')
        with self.engine.store.project_write(self.pid):
            p = self.engine.store.project(self.pid)
            p.pop('restricted_effective_episodes')
            self.engine.store.save()
            missing = {**self.source,'request':copy.deepcopy(self.source['request'])}
            missing['request']['payload'].pop('visual_binding_directory')
            self.assertFalse(TextResults._same_episode_request(p, missing))
        saved = TextResults(self.engine).save(self.pid, 'EP001', self.body('distant-episode'), compact=True)
        self.assertTrue(saved['job']['published'])

    def test_scoped_save_preserves_sibling_request_and_checks_tail_dependencies(self):
        board = self.project()['storyboards']['EP001']
        (edited_id, segment), (next_id, sibling) = segment_rows(board)[:2]
        patch_body = {**self.body('save-segment'), 'replacement':[copy.deepcopy(segment)]}
        patch_body['replacement'][0]['shots'][0]['director_plan'] += ' 固定构图。'
        self.pending('media_video', episode_id='EP001', segment_id=next_id, automatic_tail_frame=True)
        with self.assertRaises(FlowError) as raised:
            scoped_storyboard_edit.save(self.engine, self.pid, 'EP001', edited_id, patch_body)
        self.assertEqual(raised.exception.code, 'JOB_IN_PROGRESS')
        peer = self.pending('media_video', episode_id='EP001', segment_id=next_id)
        reply = scoped_storyboard_edit.save(self.engine, self.pid, 'EP001', edited_id, patch_body)
        self.assertEqual(reply['segment_ids'], [edited_id])
        self.assertIn('固定构图', dict(segment_rows(self.project()['storyboards']['EP001']))[edited_id]['shots'][0]['director_plan'])
        self.assertEqual(dict(segment_rows(self.project()['storyboards']['EP001']))[next_id], sibling)
        self.assertEqual(self.get_job('active'), peer)

    def test_known_and_unknown_scopes(self):
        for job, conflict in [
            ({'kind':'video_prompts', 'episode_id':'EP001', 'segment_ids':['SEG0002']}, False),
            ({'kind':'video_prompts', 'episode_id':'EP001'}, True),
            ({'kind':'video_prompts', 'episode_id':'EP001', 'segment_ids':[None]}, True),
            ({'kind':'video_prompts', 'episode_id':'EP001', 'segment_ids':['SEG0001']}, True),
            ({'kind':'media_video', 'episode_id':'unknown', 'segment_id':'SEG0002'}, True),
            ({'kind':'media_video', 'episode_id':'EP001', 'segment_id':'SEG0001'}, True),
            ({'kind':'plan_rel_batch','episode_id':'EP002'}, True),
        ]:
            with self.subTest(job=job):
                self.assertIs(storyboard_save_conflict(self.pid, 'EP001', {**job,'project_id':self.pid},
                                                       segment_id='SEG0001'), conflict)

    def test_queued_video_keeps_dispatch_fingerprint_after_other_episode_edit(self):
        for kind in ('storyboard','video_prompts'):
            job = self.engine.start_job(self.pid, {'kind':kind, 'request_id':kind+'-EP002',
                       'episode_id':'EP002','expected_version':self.project()['version']})['job']
            with Worker(self.engine) as worker:
                worker.run_once()
            finished = self.get_job(job['id'])
            self.assertEqual(finished['status'], 'SUCCEEDED', finished.get('error'))
        media = MediaService(self.engine)
        project = self.project()
        sid = segment_rows(project['storyboards']['EP002'])[0][0]
        def selected(project, aid, mode):
            return {'asset_id':aid, 'id':'img-'+aid, 'relative_path':'fixture.png',
                    'sha256':'0'*64, 'provider_mode':'fixture'}, None
        with patch.object(media, '_selected', side_effect=selected):
            queued = media.start_video(self.pid, {'request_id':'video-EP002', 'episode_id':'EP002','segment_ids':[sid],
                       'expected_provider_mode':'fixture','expected_version':project['version']})['jobs'][0]
            frozen = self.get_job(queued['id'])
            results = TextResults(self.engine)
            results.save(self.pid, 'EP001', self.body('save-with-frozen-video'), compact=True)
            self.assertEqual(self.get_job(queued['id'])['request'], frozen['request'])
            with self.engine.store.project_write(self.pid):
                current = self.engine.store.project(self.pid)
                self.assertEqual(media._current_job_input(current, frozen), frozen['media_fingerprint'])
