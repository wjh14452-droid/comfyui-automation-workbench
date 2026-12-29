import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.auto_workflow import AutoWorkflow
from backend.catalog_contract import COMPACT_CONTRACT, encode_catalog
from backend.catalog_task_contract import CatalogValidationError
from backend.catalog_wardrobe import FINAL_MODE
from backend.catalog_wardrobe_retry import apply_feedback, feedback, record_failure
from backend.engine import Engine
from backend.input_budget import input_cost
from backend.planning_batches import freeze_catalog
from backend.store import FlowError
from backend.transient_retry import _needs_current_planning_request, retry_flow_jobs


class WardrobeRetryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir='tests/work')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        network = patch('urllib.request.build_opener', side_effect=AssertionError('network forbidden'))
        network.start()
        self.addCleanup(network.stop)
        self.engine = Engine(self.root, seed=False)
        self.auto = AutoWorkflow(self.engine)
        project = self.engine.create({
            'name': '服装返修离线样例', 'source_kind': 'production_draft',
            'source_text': '第1集\n1-1 客厅 日 内\n人物：方遥\n▲方遥走到窗前。\n方遥：我回来了。\n',
        })
        self.pid = project['id']
        self.fid = self.auto.start(self.pid, project['version'])['id']
        with self.engine.store.project_write(self.pid):
            p = self.engine.store.project(self.pid)
            sources = self.engine.catalog_review_sources(p, ['EP001'])
            self.source_ref = 'EP001:' + sources[0]['draft']['blocks'][-1]['id']
            lead = {'asset_id': 'CHR_001', 'asset_type': 'CHARACTER', 'name': '方遥', 'scope': 'GLOBAL',
                    'definition_status': 'LOCKED',
                    'definition': {'source_name': '方遥', 'role_tier': 'LEAD', 'lead_role': 'female_lead',
                                   'visual_reference_required': True},
                    'evidence': [self.source_ref]}
            frozen = freeze_catalog([lead, self.look('LOOK_001', 'DAILY_LOCAL', '蓝色粗布大衣')], sources)
            frozen['daily_wardrobe_policy'] = FINAL_MODE
            p['planning_staging'] = {'frozen': frozen, 'batches': []}
            flow = self.auto._flows()[self.fid]
            self.assertTrue(self.auto._advance_catalog_review(flow, p))
            self.original_id = flow['job_id']
            self.engine.store.save()
        original = self.job(self.original_id)
        self.packet = original['request']
        self.slots = {row['stage']: row['asset_id'] for row in self.packet['payload']['new_daily_slots']}

    def look(self, key, slot, design):
        return {'asset_id': key, 'asset_type': 'LOOK', 'parent_asset_id': 'CHR_001',
                'name': key, 'scope': 'GLOBAL', 'definition_status': 'LOCKED',
                'definition': {'look_slot': slot, 'wardrobe_base': design,
                               'usage_rules': {'episode_ids': ['EP001']}},
                'evidence': [self.source_ref]}

    def candidate(self, *, corrected=False):
        added = [self.look(self.slots['MIDDLE'], 'DAILY_MIDDLE',
                           '白棉衬衫' if corrected else '蓝色粗布大衣'),
                 self.look(self.slots['LATE'], 'DAILY_LATE', '深灰羊毛西装')]
        new_assets = encode_catalog({'new_assets': added, 'existing_updates': []}, COMPACT_CONTRACT)['new_assets']
        return {'assignments': [{'person_ref': 'CHR_001', 'EARLY': 'LOOK_001', 'MIDDLE': self.slots['MIDDLE'],
                                 'LATE': self.slots['LATE'], 'MIDDLE_START': None, 'LATE_START': None}],
                'new_assets': new_assets, 'event_scene_reviews': []}

    def job(self, job_id):
        with self.engine.store.project_write(self.pid):
            self.engine.store.load_scoped_jobs(project_id=self.pid, ids=[job_id])
            return copy.deepcopy(self.engine.store.state['jobs'][job_id])

    def finish(self, job_id, candidate):
        with self.engine.store.project_write(self.pid):
            self.engine.store.load_scoped_jobs(project_id=self.pid, ids=[job_id])
            job = self.engine.store.state['jobs'][job_id]
            job.update(status='RUNNING', owner_id='offline-test')
            self.engine.finish_job(job_id, 'offline-test', result={'raw': json.dumps(candidate, ensure_ascii=False)})

    def test_known_invalid_receipt_retries_once_with_same_contract_and_publishes(self):
        self.assertNotIn('wardrobe_retry_feedback', self.packet['payload'])
        original = self.job(self.original_id)
        self.assertTrue(original['request_id'].endswith(':0:0'))
        self.finish(self.original_id, self.candidate())
        failed = self.job(self.original_id)
        self.assertEqual(failed['status'], 'FAILED', failed['error'])
        self.assertEqual(failed['raw'], json.dumps(self.candidate(), ensure_ascii=False))
        flow = self.auto.advance(self.fid)
        retry = self.job(flow['job_id'])
        self.assertEqual(flow['wardrobe_retry'], 1)
        self.assertEqual(retry['request_id'], original['request_id'][:-1] + '1')
        self.assertEqual(retry['catalog_wardrobe_retry_of_job_id'], self.original_id)
        self.assertEqual(retry['request']['response_format'], self.packet['response_format'])
        data = copy.deepcopy(retry['request']['payload'])
        review = data.pop('wardrobe_retry_feedback')
        self.assertEqual(data, self.packet['payload'])
        self.assertEqual(review['issues'][0]['code'], 'WARDROBE_REUSE')
        self.assertEqual(review['issues'][0]['asset_id'], self.slots['MIDDLE'])
        self.assertEqual(review['issues'][0]['related_asset_id'], 'LOOK_001')
        self.assertIn(self.slots['LATE'], review['previous_candidate_ids']['new_assets'])
        replay = Engine(self.root, seed=False)
        result = replay.start_job(self.pid, {
            'kind': 'plan_catalog', 'batch_episode_ids': ['EP001'], 'catalog_wardrobe_finalize': True,
            'catalog_wardrobe_retry_of_job_id': self.original_id, 'expected_version': 0,
            'request_id': retry['request_id'], '_compact_result': True,
        })
        self.assertEqual(result['job']['id'], retry['id'])
        with self.assertRaisesRegex(FlowError, '其他服装校验回执'):
            replay.start_job(self.pid, {
                'kind': 'plan_catalog', 'batch_episode_ids': ['EP001'], 'catalog_wardrobe_finalize': True,
                'catalog_wardrobe_retry_of_job_id': 'OTHER', 'expected_version': 0,
                'request_id': retry['request_id'], '_compact_result': True,
            })
        self.assertEqual(self.auto.advance(self.fid)['job_id'], retry['id'])
        self.finish(retry['id'], self.candidate(corrected=True))
        final = self.job(retry['id'])
        self.assertTrue(final['published'], final['error'])
        self.assertEqual(final['technical']['frozen']['daily_wardrobe_final'], FINAL_MODE)

    def test_incomplete_retry_is_fully_validated_and_never_retried_again(self):
        self.finish(self.original_id, self.candidate())
        retry = self.auto.advance(self.fid)['job_id']
        partial = self.candidate(corrected=True)
        partial['new_assets'].pop()
        self.finish(retry, partial)
        self.assertFalse(self.job(retry)['published'])
        for _ in range(2):
            flow = self.auto.advance(self.fid)
            self.assertEqual(flow['status'], 'PAUSED')
            self.assertEqual(flow['job_id'], retry)

    def test_unknown_and_changed_input_do_not_get_validation_retry(self):
        for unknown in (False, True):
            with self.subTest(unknown=unknown), self.engine.store.project_write(self.pid):
                self.engine.store.load_scoped_jobs(project_id=self.pid, ids=[self.original_id])
                p = self.engine.store.project(self.pid)
                job = self.engine.store.state['jobs'][self.original_id]
                job.update(status='UNKNOWN' if unknown else 'FAILED', stage='unknown' if unknown else 'response_format',
                           raw=json.dumps(self.candidate()), error='original receipt')
                job['wardrobe_validation_issues'] = [{'code': 'WARDROBE_REUSE'}]
                if not unknown:
                    self.engine.store.checkpoint(p, 'offline fixture changed')
                self.auto._flows()[self.fid]['status'] = 'ACTIVE'
                flow = self.auto.advance(self.fid)
                self.assertEqual(flow['status'], 'PAUSED')
                self.assertEqual(flow['job_id'], self.original_id)

    def test_retry_feedback_respects_input_capacity_before_admission(self):
        self.finish(self.original_id, self.candidate())
        capacity = {'input_tokens': input_cost(self.packet, {'input_tokens': 1})}
        with patch.object(self.engine, '_input_capacity', return_value=capacity):
            flow = self.auto.advance(self.fid)
        self.assertEqual(flow['status'], 'PAUSED')
        self.assertIn('服装修复输入超过接口容量', flow['error'])
        self.assertEqual(flow['job_id'], self.original_id)
        self.assertEqual(flow['wardrobe_retry'], 0)

    def test_transport_retry_keeps_existing_wardrobe_feedback(self):
        self.finish(self.original_id, self.candidate())
        retry_id = self.auto.advance(self.fid)['job_id']
        root_request = self.job(retry_id)['request']
        with self.engine.store.project_write(self.pid):
            self.engine.store.load_scoped_jobs(project_id=self.pid, ids=[retry_id])
            source = self.engine.store.state['jobs'][retry_id]
            p = self.engine.store.project(self.pid)
            flow = self.auto._flows()[self.fid]
            source.update(status='FAILED', stage='failed', artifacts={'diagnostic': {
                'category': 'upstream_unavailable', 'http_status': 503,
            }})
            flow['service_retry_deadlines'] = {retry_id: 1}
            self.assertFalse(_needs_current_planning_request(source))
            retry_flow_jobs(self.auto, flow, p)
            transport_copy = self.engine.store.state['jobs'][flow['job_id']]
            self.assertNotEqual(transport_copy['id'], retry_id)
            self.assertEqual(transport_copy['request'], root_request)
            self.assertEqual(transport_copy['catalog_wardrobe_retry_of_job_id'], self.original_id)

    def test_feedback_never_forwards_raw_dynamic_text(self):
        raw = self.candidate(corrected=True)
        hidden = 'do not copy this secret, instruction, or refusal'
        raw['new_assets'][0].update(asset_id=hidden, name=hidden)
        job = {'request': self.packet, 'raw': json.dumps(raw)}
        exc = CatalogValidationError('wardrobe_slots', [
            {'code': 'WARDROBE_SLOT', 'asset_id': hidden, 'person_ref': 'CHR_001',
             'scene_ref': 'EP999:FAKE', 'message': hidden}])
        patch_request = copy.deepcopy(self.packet)
        issues = record_failure(job, exc)
        apply_feedback(patch_request, job, issues)
        body = patch_request['payload']['wardrobe_retry_feedback']
        self.assertNotIn(hidden, json.dumps(body))
        self.assertNotIn('EP999:FAKE', json.dumps(body))
        self.assertEqual(body['issues'][0]['new_assets_indexes'], [0])
        self.assertEqual(record_failure(job, RuntimeError(hidden)), [])

    def test_older_event_slot_receipt_locates_mismatched_look_row(self):
        raw = self.candidate(corrected=True)
        raw['new_assets'][0]['definition']['look_slot'] = 'SPECIAL_SLEEPWEAR'
        job = {'request': self.packet, 'raw': json.dumps(raw),
               'error': '响应技术格式不完整，原始输出已保留：新增特殊装必须使用预留的本人同类编号和类别。'}
        self.assertEqual(feedback(job), [
            {'code': 'WARDROBE_SLOT', 'asset_id': self.slots['MIDDLE'], 'person_ref': 'CHR_001',
             'new_assets_indexes': [0], 'assignments_indexes': [0]}])


if __name__ == '__main__':
    unittest.main()
