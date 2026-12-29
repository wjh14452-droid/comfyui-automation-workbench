import unittest
from unittest.mock import Mock

from backend.auto_workflow import AutoWorkflow


class RelationshipTruncationContinuation(unittest.TestCase):
    def setUp(self):
        self.engine = Mock()
        self.engine._reassembly_matches.return_value = True
        self.auto = AutoWorkflow(self.engine)
        self.project = {'id': 'P', 'version': 7}
        self.flow = {'id': 'F', 'stage': 'plan', 'plan_phase': 'relationships', 'status': 'PAUSED',
                     'job_id': 'J', 'relationship_repair_pending_ids': ['EP001', 'EP005']}
        self.job = {'kind': 'plan_rel_batch', 'id': 'J', 'status': 'FAILED', 'send_state': 'TERMINAL',
                    'raw': ' ', 'batch_episode_ids': ['EP001', 'EP002', 'EP003', 'EP004'],
                    'artifacts': {'diagnostic': {'category': 'output_truncated', 'finish_reason': 'length'}}}

    def test_empty_terminal_receipt_halves_batch_and_preserves_other_pending_episodes(self):
        self.assertTrue(self.auto._continue_truncated_relationship(self.flow, self.project, self.job))
        self.assertEqual(self.flow['relationship_batch_size'], 2)
        self.assertEqual(set(self.flow['relationship_repair_pending_ids']),
                         {'EP001', 'EP002', 'EP003', 'EP004', 'EP005'})
        self.assertEqual(self.flow['status'], 'ACTIVE')
        self.assertIsNone(self.flow['job_id'])
        self.engine.reassemble_plan.assert_not_called()

    def test_valid_already_returned_result_is_tried_before_resizing(self):
        self.job['raw'] = '{"relationships":{}}'
        self.assertTrue(self.auto._continue_truncated_relationship(self.flow, self.project, self.job))
        self.engine.reassemble_plan.assert_called_once_with('P', {
            'expected_version': 7, 'source_job_id': 'J', '_compact_result': True,
        })
        self.assertNotIn('relationship_batch_size', self.flow)

    def test_unknown_outcome_and_single_episode_are_not_repeated_automatically(self):
        for override in ({'send_state': 'NOT_SENT'}, {'status': 'UNKNOWN'},
                         {'batch_episode_ids': ['EP001']}):
            with self.subTest(override=override):
                self.assertFalse(self.auto._continue_truncated_relationship(
                    self.flow, self.project, {**self.job, **override}))
        self.assertEqual(self.flow['status'], 'PAUSED')
        self.assertEqual(self.flow['job_id'], 'J')
