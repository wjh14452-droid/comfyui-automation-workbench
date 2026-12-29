import copy
import json
import tempfile
import unittest

from backend.engine import Engine
from backend import native
from backend.catalog_contract import decode_catalog
from backend.catalog_scope_evidence import constrain_catalog_updates, initial_location_authority
from backend.planning import compact_sources
from backend.planning_batches import apply_catalog_delta, catalog_request
from backend.provider import FixtureProvider
from backend.worker import Worker
from storyboard_v4_wire import _check


class LocationUpdateFixtureTests(unittest.TestCase):
    def setUp(self):
        places = ('客厅', '仓库', '柜台', '院子', '走廊', '办公室', '值班室', '餐厅',
                  '楼梯', '书房', '工坊', '会议室', '休息室', '培训室', '门厅', '仓储室')
        text = ''.join(f'第{number}集\n{number}-1 {places[(number-1) % len(places)]} 日 内\n甲：你好。\n'
                       for number in range(1, 19))
        home = tempfile.TemporaryDirectory(dir='tests/work')
        self.addCleanup(home.cleanup)
        self.provider = FixtureProvider()
        self.engine = Engine(home.name, seed=False, provider=self.provider)
        project = self.engine.create({'name': '既有地点复用离线样本', 'source_kind': 'production_draft',
                                      'source_text': text})
        self.pid = project['id']
        self.version = project['version']
        self.worker = Worker(self.engine, provider=self.provider)
        self.addCleanup(self.worker.close)
        for start, stop in ((1, 9), (9, 17)):
            jid = self.start_batch(start, stop)
            self.assertTrue(self.worker.run_once())
            with self.engine.store.project_write(self.pid):
                store = self.engine.store
                store.load_scoped_jobs(ids=[jid])
                job = store.state['jobs'][jid]
                self.assertTrue(job.get('published'), job.get('error'))
                self.version = store.project(self.pid)['version']
        self.job_id = self.start_batch(17, 19)
        with self.engine.store.project_write(self.pid):
            store = self.engine.store
            store.load_scoped_jobs(ids=[self.job_id])
            self.request = copy.deepcopy(store.state['jobs'][self.job_id]['request'])
        self.authority = self.request['payload']['location_write_evidence']
        self.ids = {refs[0].split(':', 1)[0]: aid for aid, refs in self.authority.items()}
        self.assertEqual(set(self.ids), {'EP017', 'EP018'})

    def start_batch(self, first, end):
        return self.engine.start_job(self.pid, {'kind': 'plan_catalog', 'request_id': f'catalog-{first}',
            'batch_episode_ids': [f'EP{i:03d}' for i in range(first, end)], 'catalog_scope_only': True,
            'expected_version': self.version, '_compact_result': True})['job']['id']

    def fixture_reply(self):
        return json.loads(self.provider.dispatch(self.request)['raw'])

    def finish_tampered_reply(self, ref):
        reply = self.fixture_reply()
        aid = self.ids['EP017']
        reply['existing_updates'] = [({'asset_id': aid, 'source_evidence_ids': [ref]}
                                     if row['asset_id'] == aid else row) for row in reply['existing_updates']]
        with self.engine.store.project_write(self.pid):
            store = self.engine.store
            store.load_scoped_jobs(ids=[self.job_id])
            job = store.state['jobs'][self.job_id]
            job.update(status='RUNNING', owner_id='injected-offline-reply')
            self.engine.finish_job(self.job_id, 'injected-offline-reply', result={'raw': json.dumps(reply)})
            self.assertEqual(job['status'], 'FAILED')
            frozen = store.project(self.pid)['planning_staging']['frozen']
            self.assertEqual(len(frozen['source_versions']), 16)
            location = next(row for row in frozen['catalog'] if row['asset_id'] == aid)
            self.assertEqual(location['definition']['usage_rules']['episode_ids'], ['EP001'])
            return job['catalog_validation']['issues']

    def test_offline_fixture_reuses_episode_17_and_18_with_the_official_fields(self):
        self.assertTrue(self.worker.run_once())
        with self.engine.store.project_write(self.pid):
            store = self.engine.store
            store.load_scoped_jobs(ids=[self.job_id])
            job = store.state['jobs'][self.job_id]
            self.assertTrue(job.get('published'), job.get('error'))
            raw = json.loads(job['raw'])
            rows = [row for row in raw['existing_updates'] if row['asset_id'] in self.authority]
            schema = self.request['response_format']['json_schema']['schema']['properties']['existing_updates']['items']
            for row in rows:
                _check(row, schema)
            self.assertEqual({row['asset_id']: row['source_evidence_ids'] for row in rows}, self.authority)
            frozen = store.project(self.pid)['planning_staging']['frozen']
            locations = {row['asset_id']: row for row in frozen['catalog'] if row['asset_type'] == 'LOCATION'}
            self.assertEqual(len(locations), 16)
            self.assertEqual(len(frozen['source_versions']), 18)
            room = locations[self.ids['EP017']]
            self.assertEqual(room['evidence'], ['EP001:P000002'])
            self.assertEqual(room['definition']['usage_rules']['episode_ids'], ['EP001', 'EP017'])
            self.assertEqual(room['definition']['usage_rules']['evidence_paragraph_ids'], ['EP017:P000002'])
            self.assertEqual(store.connection.execute('SELECT count(*) FROM dispatches WHERE physical>0').fetchone()[0], 0)

    def test_a_different_location_in_the_same_batch_does_not_bind(self):
        issues = self.finish_tampered_reply(self.authority[self.ids['EP018']][0])
        missing = [issue for issue in issues if issue['code'] == 'MISSING_LOCATION_SCOPE']
        self.assertEqual([issue['episode_ids'] for issue in missing], [['EP017']])

    def test_evidence_from_a_previous_batch_does_not_extend_scope(self):
        issues = self.finish_tampered_reply('EP001:P000002')
        self.assertEqual([issue['code'] for issue in issues], ['EVIDENCE_OUTSIDE_BATCH'])

    def test_fixture_does_not_use_unoffered_scope_or_another_locations_evidence(self):
        aid = self.ids['EP017']
        del self.authority[aid]
        self.assertNotIn(aid, {row['asset_id'] for row in self.fixture_reply()['existing_updates']})
        self.authority[aid] = self.authority[self.ids['EP018']]
        self.assertNotIn(aid, {row['asset_id'] for row in self.fixture_reply()['existing_updates']})


class RepeatedLocationEvidenceTests(unittest.TestCase):
    aid = 'LOC_LIVING'
    ref = 'EP002:P000002'

    def setUp(self):
        text = '第2集\n2-1 客厅 日 内\n甲：你好。\n'
        self.sources = compact_sources([{'episode_id': 'EP002', 'locked_version': 'v1',
                                         'draft': native.structure(text)}])
        self.location = {'asset_id': self.aid, 'asset_type': 'LOCATION', 'name': '客厅（内）',
                         'evidence': ['EP001:P000002', self.ref],
                         'definition': {'usage_rules': {'episode_ids': ['EP001', 'EP002']}}}

    def test_already_saved_location_proof_is_context_without_write_authority(self):
        request = catalog_request(self.sources, [self.location])
        payload = request['payload']
        self.assertEqual(payload['location_scope_targets'][0]['reusable_asset_ids'], [self.aid])
        self.assertNotIn(self.aid, payload['writable_existing_asset_ids'])
        self.assertNotIn(self.aid, payload['location_write_evidence'])

    def test_older_compact_reply_repeating_original_proof_does_not_mutate_location(self):
        raw = {'new_assets': [], 'existing_updates': [{'asset_id': self.aid, 'source_evidence_ids': [self.ref]}]}
        update, _ = decode_catalog(raw, 'R52_CATALOG_COMPACT_V2', location_ids={self.aid})
        request = catalog_request(self.sources, [self.location])
        request['catalog_location_authority_contract'] = 1
        payload = request['payload']
        payload['location_write_evidence'] = initial_location_authority(
            [self.location], self.sources, payload['location_scope_targets'])
        payload['writable_existing_asset_ids'].append(self.aid)
        update, _ = constrain_catalog_updates(request, update, [self.location], self.sources)
        self.assertEqual(len(update['existing_updates']), 1)
        merged = apply_catalog_delta([self.location], update, coverage_sources=self.sources)
        self.assertEqual(merged, [self.location])

    def test_saved_proof_can_restore_missing_episode_scope_without_a_duplicate(self):
        self.location['definition']['usage_rules']['episode_ids'].remove('EP002')
        request = catalog_request(self.sources, [self.location])
        self.assertEqual(request['payload']['location_write_evidence'][self.aid], [self.ref])
        raw = {'new_assets': [], 'existing_updates': [{'asset_id': self.aid, 'source_evidence_ids': [self.ref]}]}
        update, _ = decode_catalog(raw, 'R52_CATALOG_COMPACT_V2', location_ids={self.aid})
        merged = apply_catalog_delta([self.location], update, coverage_sources=self.sources)[0]
        self.assertEqual(merged['definition']['usage_rules'], {'episode_ids': ['EP001', 'EP002']})
        self.assertEqual(merged['evidence'], self.location['evidence'])

    def test_new_proof_in_an_already_covered_episode_is_still_writable(self):
        text = '第2集\n2-1 客厅 日 内\n甲：你好。\n2-2 客厅 夜 内\n甲：再见。\n'
        sources = compact_sources([{'episode_id': 'EP002', 'locked_version': 'v2',
                                    'draft': native.structure(text)}])
        request = catalog_request(sources, [self.location])
        offered = request['payload']['location_write_evidence'][self.aid]
        self.assertEqual(len(offered), 1)
        self.assertNotIn(self.ref, offered)
        raw = {'new_assets': [], 'existing_updates': [{'asset_id': self.aid, 'source_evidence_ids': offered}]}
        update, _ = decode_catalog(raw, 'R52_CATALOG_COMPACT_V2', location_ids={self.aid})
        update, _ = constrain_catalog_updates(request, update, [self.location], sources)
        result = apply_catalog_delta([self.location], update, coverage_sources=sources)[0]
        self.assertEqual(result['definition']['usage_rules']['evidence_paragraph_ids'], offered)
        self.assertEqual(result['evidence'], self.location['evidence'])
