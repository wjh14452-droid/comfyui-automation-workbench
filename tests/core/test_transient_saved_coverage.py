import copy
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.storyboard_expansion import PLAN_CONTRACT, segment_fingerprint
from backend.transient_retry import retry_flow_jobs


class TransientSavedCoverageTests(unittest.TestCase):
    ids = ['SEG0001', 'SEG0002']

    def setUp(self):
        self.project = {'id': 'project', 'version': 3, 'storyboards': {'EP001': {
            'contract': PLAN_CONTRACT,
            'technical': {'segments': [{'segment_id': sid, 'shots': [{'director_plan': 'The door opens.'}]} for sid in self.ids]},
            'prompt_expansion': {},
        }}}
        self.addCleanup(patch.stopall)
        patch('backend.visual_style.storyboard_current', return_value=True).start()
        patch('backend.storyboard_expansion.validation_payload', return_value={}).start()
        patch('backend.maintenance.require_writable').start()
        self.fingerprints = {sid: segment_fingerprint(self.project, 'EP001', sid) for sid in self.ids}
        self.source = {'id': 'original', 'project_id': 'project', 'episode_id': 'EP001',
                       'base_version': 2, 'kind': 'video_prompts', 'status': 'UNKNOWN', 'raw': '',
                       'segment_ids': self.ids, 'expansion_input_sha256': self.fingerprints,
                       'request': {}, 'artifacts': {'diagnostic': {
                           'category': 'incomplete_stream', 'http_status': 200, 'request_sent': True,
                       }}}
        self.flow = {'job_id': None, 'job_ids': ['original'], 'stage': 'video_prompts',
                     'service_retry_deadlines': {'original': 0}}
        self.state = {'jobs': {'original': self.source}, 'requests': {}}
        self.store = SimpleNamespace(root=None, state=self.state, save=Mock())
        self.auto = SimpleNamespace(store=self.store, engine=SimpleNamespace(
            provider=SimpleNamespace(profile=lambda: {'mode': 'fixture'})), _start_job=Mock())

    def save_other_receipts(self, ids):
        expanded = self.project['storyboards']['EP001']['prompt_expansion']
        for sid in ids:
            expanded[sid] = {'input_sha256': self.fingerprints[sid],
                             'source_job_id': 'other-published-receipt', 'result': {
                                 'segment_id': sid, 'summary': 'Doorway', 'overall_soundscape': 'Room tone.',
                                 'retention_analysis': 'The door opens.',
                                 'shots': [{'shot_index': 1, 'video_direction': 'The door opens.'}]}}

    def test_hash_without_saved_directions_cannot_finish_retry(self):
        self.save_other_receipts(self.ids)
        for row in self.project['storyboards']['EP001']['prompt_expansion'].values():
            row['result']['shots'] = []
        self.assertFalse(retry_flow_jobs(self.auto, self.flow, self.project))
        retry = self.state['jobs'][self.source['service_retry_job_id']]
        self.assertEqual(retry['segment_ids'], self.ids)
        self.assertEqual(self.source['status'], 'UNKNOWN')

    def test_all_targets_already_saved_by_a_different_receipt(self):
        self.save_other_receipts(self.ids)
        original = copy.deepcopy(self.source)
        for _ in range(2):
            self.assertFalse(retry_flow_jobs(self.auto, self.flow, self.project))
        self.assertEqual(self.state['jobs'], {'original': original})
        self.assertEqual(self.state['requests'], {})
        self.assertEqual(self.flow['service_retry_deadlines'], {})
        self.assertNotIn('retry_authorizations', self.flow)
        self.auto._start_job.assert_not_called()

    def rebuild_with_checkpoint(self, version):
        self.save_other_receipts(self.ids[:1])
        self.flow['version']=version
        def start_job(project_id,body):
            self.project['version']+=1
            job={'id':'retry','status':'QUEUED','base_version':self.project['version']}
            self.state['jobs']['retry']=job
            return {'job':job,'project':self.project}
        self.auto._start_job.side_effect=start_job
        self.assertFalse(retry_flow_jobs(self.auto,self.flow,self.project))
        self.assertEqual(self.project['version'],4)
        self.assertEqual(self.flow['job_ids'],['retry'])

    def test_missing_scope_retry_acknowledges_its_own_checkpoint(self):
        self.rebuild_with_checkpoint(3)
        self.assertEqual(self.flow['version'],4)

    def test_missing_scope_retry_never_acknowledges_a_previous_edit(self):
        self.rebuild_with_checkpoint(2)
        self.assertEqual(self.flow['version'],2)

    def test_partial_coverage_rebuilds_only_missing_scope(self):
        self.save_other_receipts(self.ids[:1])
        self.state['jobs']['retry'] = {'id': 'retry', 'status': 'QUEUED'}
        self.auto._start_job.return_value = {'job': {'id': 'retry'}}
        self.assertFalse(retry_flow_jobs(self.auto, self.flow, self.project))
        self.auto._start_job.assert_called_once_with('project', {
            'kind': 'video_prompts', 'episode_id': 'EP001', 'segment_ids': ['SEG0002'],
            'expected_version': 3, 'request_id': 'service-retry:original:1',
            'expected_provider_mode': 'fixture', 'auto_repair_of_job_id': 'original',
        })
        self.assertEqual(self.source['status'], 'UNKNOWN')
        self.assertEqual(self.source['service_retry_job_id'], 'retry')
        self.assertEqual(self.flow['job_ids'], ['retry'])
        self.assertTrue(self.state['jobs']['retry']['accepted_duplicate_charge'])
        self.assertEqual(len(self.flow['retry_authorizations']), 1)

    def test_no_current_coverage_preserves_original_retry_scope(self):
        self.assertFalse(retry_flow_jobs(self.auto, self.flow, self.project))
        retry = self.state['jobs'][self.source['service_retry_job_id']]
        self.assertEqual(retry['segment_ids'], self.ids)
        self.assertEqual(retry['status'], 'QUEUED')
        self.assertEqual(retry['service_retry_of_job_id'], 'original')

    def test_partial_coverage_never_widens_a_retained_shot_scope(self):
        self.save_other_receipts(self.ids[:1])
        self.source['request'] = {'payload': {'segments': [
            {'segment_id': 'SEG0001'}, {'segment_id': 'SEG0002', 'repair_shot_keys': ['2']},
        ]}}
        for _ in range(2):
            self.assertFalse(retry_flow_jobs(self.auto, self.flow, self.project))
        self.assertEqual(self.source['status'], 'UNKNOWN')
        self.assertIn('限定的镜头范围', self.source['retry_blocked_reason'])
        self.assertEqual(self.flow['job_ids'], ['original'])
        self.assertEqual(self.state['requests'], {})
        self.assertNotIn('retry_authorizations', self.flow)
        self.auto._start_job.assert_not_called()

    def test_stale_saved_plan_cannot_resolve_unknown(self):
        self.save_other_receipts(self.ids)
        with patch('backend.visual_style.storyboard_current', return_value=False):
            self.assertFalse(retry_flow_jobs(self.auto, self.flow, self.project))
        self.assertEqual(self.source['status'], 'UNKNOWN')
        self.assertEqual(self.flow['job_ids'], ['original'])
        self.assertEqual(self.state['requests'], {})

    def test_new_plan_without_original_target_cannot_resolve_unknown(self):
        self.save_other_receipts(self.ids)
        self.project['storyboards']['EP001']['technical']['segments'].pop()
        self.assertFalse(retry_flow_jobs(self.auto, self.flow, self.project))
        self.assertEqual(self.source['status'], 'UNKNOWN')
        self.assertEqual(self.flow['job_ids'], ['original'])
        self.assertEqual(self.state['requests'], {})

    def test_other_project_coverage_cannot_resolve_unknown(self):
        self.save_other_receipts(self.ids)
        self.project['id'] = 'other-project'
        self.assertFalse(retry_flow_jobs(self.auto, self.flow, self.project))
        self.assertEqual(self.source['status'], 'UNKNOWN')
        self.assertEqual(self.flow['job_ids'], ['original'])
        self.assertEqual(self.state['requests'], {})
