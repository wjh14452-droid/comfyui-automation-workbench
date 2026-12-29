import json
import tempfile
import unittest

from backend.agent_recovery import resolve
from backend.auto_workflow import AutoWorkflow
from backend.engine import Engine
from backend.receipt_coverage import remaining


class ReceiptCoverageTests(unittest.TestCase):
    def rejected_prompt_receipt(self, engine, rows, *, paused=False):
        project = engine._base('local', 'confirmed', 'test.txt')
        project['draft'].update(confirmed=True, confirmed_version='v1')
        ids = ['PROP_A', 'PROP_B']
        project['assets'] = [
            {'asset_type': 'PROP', 'asset_id': aid, 'name': aid, 'definition': {}}
            for aid in ids
        ]
        pid = project['id']
        with engine.store.project_write(pid):
            engine.store.state['projects'][pid] = project
            engine.store.save()
        job = engine.start_job(pid, {'kind': 'asset_prompts', 'asset_ids': ids,
                                   'request_id': 'assets', 'expected_version': 1,
                                   '_compact_result': True})['job']
        jid = job['id']
        with engine.store.project_write(pid):
            engine.store.load_scoped_jobs(ids=[jid])
            job = engine.store.state['jobs'][jid]
            job.update(status='RUNNING', owner_id='offline')
            engine.finish_job(jid, 'offline', result={'raw': json.dumps({'prompts': rows})})
            self.assertEqual(job['stage'], 'response_format')
            version = engine.store.project(pid)['version']
            if paused:
                engine.store.state['workbench']['auto_flows'] = {'flow': {
                    'id': 'flow', 'project_id': pid, 'version': version, 'status': 'PAUSED',
                    'stage': 'asset_prompts', 'job_id': jid, 'job_ids': [], 'text_mode': 'fixture', 'index': 0,
                    'error': job['error'],
                }}
                engine.store.save()
        return pid, jid, version

    def test_partial_results_are_read_back_and_the_flow_can_continue(self):
        with tempfile.TemporaryDirectory(dir='tests/work') as directory:
            engine = Engine(directory, seed=False)
            pid, jid, version = self.rejected_prompt_receipt(
                engine, [{'asset_id': 'PROP_A', 'image_prompt': 'a watch'}], paused=True)
            body = {'job_id': jid, 'flow_id': 'flow', 'request_id': 'a' * 32,
                    'expected_version': version}
            outcome = resolve(engine, pid, body)
            self.assertEqual(outcome['status'], 'partial')
            self.assertTrue(outcome['verified'])
            self.assertTrue(outcome['resumed'])
            self.assertEqual(outcome['remaining'], {'missing_asset_ids': ['PROP_B']})
            self.assertIn('PROP_B', outcome['message'])
            self.assertEqual(resolve(engine, pid, body), outcome)
            with engine.store.project_write(pid):
                engine.store.load_scoped_jobs(project_id=pid)
                jobs = engine.store.state['jobs']
                local = jobs[outcome['receipt_job_id']]
                self.assertEqual(local['stage'], 'planning_partial')
                self.assertEqual(local['asset_ids'], ['PROP_A'])
                self.assertEqual(local['prompt_coverage']['missing_asset_ids'], ['PROP_B'])
                self.assertEqual(local['dispatch_count'], 0)
                self.assertTrue(local['published'])
                self.assertEqual(set(jobs), {jid, local['id']})
                self.assertEqual(set(engine.store.project(pid)['asset_prompts']), {'PROP_A'})
                flow = engine.store.state['workbench']['auto_flows']['flow']
                self.assertEqual((flow['status'], flow['job_id']), ('ACTIVE', local['id']))
            auto = AutoWorkflow(engine)
            auto.advance('flow')
            flow = auto.advance('flow')
            with engine.store.project_write(pid):
                engine.store.load_scoped_jobs(ids=[flow['job_id']])
                continuation = engine.store.state['jobs'][flow['job_id']]
                self.assertEqual(continuation['status'], 'QUEUED')
                self.assertEqual(continuation['asset_ids'], ['PROP_B'])

    def test_full_local_recovery_still_reports_completion(self):
        with tempfile.TemporaryDirectory(dir='tests/work') as directory:
            engine = Engine(directory, seed=False)
            a = {'asset_id': 'PROP_A', 'image_prompt': 'a watch'}
            b = {'asset_id': 'PROP_B', 'image_prompt': 'a pen'}
            pid, jid, version = self.rejected_prompt_receipt(engine, [a, a, b])
            outcome = resolve(engine, pid, {'job_id': jid, 'request_id': 'b' * 32,
                                            'expected_version': version})
            self.assertEqual(outcome['status'], 'recovered')
            self.assertNotIn('remaining', outcome)
            with engine.store.project_write(pid):
                engine.store.load_scoped_jobs(ids=[outcome['receipt_job_id']])
                local = engine.store.state['jobs'][outcome['receipt_job_id']]
                self.assertEqual(local['stage'], 'completed')
                self.assertEqual(local['asset_ids'], ['PROP_A', 'PROP_B'])

    def test_existing_receipts_can_report_coverage_from_technical_fields(self):
        self.assertEqual(remaining({'published': True, 'technical': {
            'relationship_coverage': {'missing_episode_ids': ['EP002'], 'complete': False},
        }}), {'missing_episode_ids': ['EP002']})
        self.assertEqual(remaining({'published': False, 'technical': {
            'relationship_coverage': {'missing_episode_ids': ['EP002'], 'complete': False},
        }}), {})
