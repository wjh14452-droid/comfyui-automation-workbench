import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.auto_workflow import AutoWorkflow


def storyboard_job(episode, *, raw='', state='TERMINAL', diagnostic=None, status='FAILED'):
    return {
        'id': episode, 'episode_id': episode, 'project_id': 'P', 'kind': 'storyboard',
        'status': status, 'send_state': state, 'raw': raw, 'finished_at': 990,
        'artifacts': {'diagnostic': diagnostic or {'category': 'output_truncated'}},
    }


class StoryboardGatewayFailure(unittest.TestCase):
    def setup_workflow(self, jobs, *, flow_status='ACTIVE'):
        project = {'id': 'P', 'version': 1,
                   'episodes': [{'id': episode} for episode in (*jobs, 'EP004')]}
        flow = {'id': 'F', 'project_id': 'P', 'stage': 'storyboard',
                'status': flow_status, 'version': 1, 'job_ids': list(jobs),
                'storyboard_input_sha256': 'frozen'}
        store = SimpleNamespace(state={'jobs': jobs, 'workbench': {'auto_flows': {'F': flow}}},
                                lock=nullcontext(), save=Mock(),
                                project=lambda _: project, expected=Mock())
        engine = SimpleNamespace(store=store, validation=lambda *_: {'ready': True},
                                 storyboard_input_fingerprint=lambda _: 'frozen',
                                 storyboard_parallel_limit=lambda: 3)
        auto = AutoWorkflow(engine)
        auto._start_job = Mock()
        auto._recover_storyboard_chain = Mock(return_value=False)
        return auto, flow, project

    def test_schema_400_stops_new_episodes_without_treating_receipt_as_storyboard(self):
        bad = storyboard_job('EP001', raw='{"error":{"message":"Invalid schema for text.format.schema"}}',
                             diagnostic={'http_status': 400})
        auto, flow, project = self.setup_workflow({'EP001': bad})
        auto._storyboard_advance(flow, project)
        self.assertEqual(flow['status'], 'PAUSED')
        self.assertIn('格式被接口拒绝', flow['error'])
        self.assertEqual(flow['job_ids'], ['EP001'])
        auto._start_job.assert_not_called()
        auto._recover_storyboard_chain.assert_not_called()

    def test_repeated_blank_terminal_outputs_wait_for_active_episode_then_pause(self):
        jobs = {episode: storyboard_job(episode, raw='  ') for episode in ('EP001', 'EP002')}
        jobs['EP003'] = storyboard_job('EP003', status='RUNNING', state='SENT')
        auto, flow, project = self.setup_workflow(jobs)
        with patch('backend.auto_workflow.time.time', return_value=1000):
            auto._storyboard_advance(flow, project)
        self.assertEqual(flow['status'], 'ACTIVE')
        jobs['EP003'].update(status='CANCELLED')
        with patch('backend.auto_workflow.time.time', return_value=2000):
            auto._storyboard_advance(flow, project)
        self.assertEqual(flow['status'], 'PAUSED')
        self.assertIn('连续返回空内容', flow['error'])
        self.assertEqual(set(flow['job_ids']), set(jobs))
        auto._start_job.assert_not_called()

    def test_resume_reopens_only_terminal_initial_failures_and_preserves_unknown(self):
        bad = storyboard_job('EP001', raw=' ', diagnostic={'category': 'output_truncated'})
        unknown = storyboard_job('EP002', state='UNKNOWN', status='UNKNOWN')
        repair = storyboard_job('EP003', raw=' ')
        repair['auto_repair_of_job_id'] = 'RETAINED'
        jobs = {job['id']: job for job in (bad, unknown, repair)}
        auto, flow, project = self.setup_workflow(jobs, flow_status='PAUSED')
        flow['storyboard_interface_block'] = 'previous pause'
        flow['auto_storyboard_sources']={'EP001':bad['id'],'EP003':'RETAINED'}
        resumed = auto.resume('F', project['version'], retry_failed=True)
        self.assertEqual(resumed['status'], 'ACTIVE')
        self.assertEqual(resumed['retry_job_ids'], ['EP001'])
        self.assertEqual(resumed['job_ids'], ['EP002', 'EP003'])
        self.assertEqual(resumed['auto_storyboard_sources'],{'EP003':'RETAINED'})
        self.assertNotIn('storyboard_interface_block', resumed)
        self.assertEqual(set(jobs), {'EP001', 'EP002', 'EP003'})
        auto._start_job.assert_not_called()

    def test_failed_retry_cannot_discard_unresolved_original_episode(self):
        bad = storyboard_job('EP001', raw=' ')
        replacement = storyboard_job('EP002', raw=' ')
        original = storyboard_job('EP002', state='UNKNOWN', status='UNKNOWN')
        original['id'] = 'PARENT'
        replacement['service_retry_of_job_id'] = original['id']
        auto, flow, project = self.setup_workflow({'EP001': bad, 'EP002': replacement}, flow_status='PAUSED')
        store = auto.store

        def load(*, project_id, ids):
            self.assertEqual((project_id, ids), ('P', {'PARENT'}))
            store.state['jobs']['PARENT'] = original

        store.load_scoped_jobs = load
        flow['auto_storyboard_sources']={'EP001':'EARLIER_VALID_CANDIDATE','EP002':replacement['id']}
        resumed = auto.resume('F', project['version'], retry_failed=True)
        self.assertEqual(resumed['status'], 'ACTIVE')
        self.assertEqual(resumed['retry_job_ids'], ['EP001'])
        self.assertEqual(resumed['job_ids'], ['EP002'])
        self.assertEqual(original['status'], 'UNKNOWN')
        self.assertEqual(resumed['auto_storyboard_sources'],{'EP001':'EARLIER_VALID_CANDIDATE','EP002':replacement['id']})
