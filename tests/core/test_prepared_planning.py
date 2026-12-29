import copy
import tempfile
import unittest
from contextlib import ExitStack, nullcontext
from unittest.mock import patch

from backend import native, planning, planning_batches, prepared_planning, text_dispatch
from backend.auto_workflow import AutoWorkflow
from backend.catalog_wardrobe import FINAL_MODE
from backend.engine import Engine
from backend.flow_planning import planning_sources
import formal_scene_relationships


class PreparedPlanningTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory(dir='tests/work')
        self.addCleanup(self.home.cleanup)
        self.engine = Engine(self.home.name, seed=False)
        self.auto = AutoWorkflow(self.engine)
        self.create_project()

    def create_project(self, episodes=1):
        source = ''.join(f'第{n}集\n{n}-1 客厅 日 内\n甲：你好。\n第{n}集结束。\n'
                         for n in range(1, episodes + 1))
        project = self.engine.create({'name': '试算合成样本', 'source_kind': 'production_draft',
                                      'source_text': source})
        self.pid = project['id']

    def configure(self, kind, *, incomplete_catalog=False):
        store = self.engine.store
        p = store.project(self.pid)
        capacity = {'input_tokens': 100000}
        store.state['workbench']['text_interfaces'] = {
            'active_id': 'fixture', 'items': {'fixture': {'capacity': capacity}},
        }
        if kind == 'plan_rel_batch':
            frozen = planning_batches.freeze_catalog([], planning_sources(p))
            if incomplete_catalog:
                frozen.update(daily_wardrobe_policy=FINAL_MODE, source_versions={})
            p['planning_staging'] = {'frozen': frozen, 'batches': [],
                                     'draft_version': p['draft']['confirmed_version']}
        return p, capacity

    def schedule(self, kind, use_prepared, *, incomplete_catalog=False):
        flow = {'id': 'fixture', 'project_id': self.pid, 'status': 'ACTIVE', 'stage': 'plan'}
        module = text_dispatch._schedule_catalog if kind == 'plan_catalog' else text_dispatch._schedule_relationships
        builder = 'catalog_request' if kind == 'plan_catalog' else 'relationships_request'
        with self.engine.store.project_write(self.pid):
            p, _ = self.configure(kind, incomplete_catalog=incomplete_catalog)
            body = {'expected_version': p['version'], 'request_id': 'auto:fixture:plan:0'}
            with ExitStack() as stack:
                calls = [stack.enter_context(patch.object(owner, name, wraps=getattr(owner, name)))
                         for owner, name in ((native, 'rows_for'), (formal_scene_relationships, 'planning_request'),
                                             (planning, 'compact_sources'), (planning_batches, builder))]
                if not use_prepared:
                    stack.enter_context(patch.object(prepared_planning, 'offer', return_value=nullcontext()))
                module(self.auto, flow, p, body)
            stored = self.engine.store.state['jobs'].get(flow.get('job_id'))
            return copy.deepcopy(stored), tuple(call.call_count for call in calls), flow

    def compare_with_reassembly(self, kind):
        reused, counts, flow = self.schedule(kind, True)
        self.assertEqual(flow['status'], 'ACTIVE', flow.get('error'))
        self.assertEqual(counts, (1, 1, 1, 1))
        self.assertEqual(reused['status'], 'QUEUED')
        self.create_project()
        rebuilt, counts, flow = self.schedule(kind, False)
        self.assertEqual(flow['status'], 'ACTIVE', flow.get('error'))
        self.assertEqual(counts, (2, 2, 2, 2))
        self.assertEqual(reused['request'], rebuilt['request'])

    def test_catalog_uses_the_same_wire_with_one_projection_and_build(self):
        self.compare_with_reassembly('plan_catalog')

    def test_relationships_uses_the_same_wire_with_one_projection_and_build(self):
        self.compare_with_reassembly('plan_rel_batch')

    def test_relationship_wardrobe_preflight_still_rejects(self):
        stored, counts, flow = self.schedule('plan_rel_batch', True, incomplete_catalog=True)
        self.assertEqual(counts, (1, 1, 1, 1))
        self.assertIsNone(stored)
        self.assertEqual(flow['status'], 'PAUSED')
        self.assertIn('尚未合齐', flow['error'])

    def test_partial_prefix_preserves_the_exact_candidate_that_fitted(self):
        self.create_project(3)

        def estimated_cost(request, _):
            return 100000 if len(request['payload']['confirmed_sources']) <= 2 else 100001

        with patch.object(planning_batches, 'request_cost', side_effect=estimated_cost):
            stored, counts, flow = self.schedule('plan_catalog', True)
        self.assertEqual(flow['status'], 'ACTIVE', flow.get('error'))
        self.assertEqual(stored['batch_episode_ids'], ['EP001', 'EP002'])
        self.assertTrue(stored['catalog_scope_only'])
        self.assertEqual(counts, (1, 1, 1, 3))

    def test_request_in_client_body_cannot_supply_a_prepared_batch(self):
        with self.engine.store.project_write(self.pid):
            p, _ = self.configure('plan_catalog')
            prepared = {'system': 'changed by caller', 'payload': {}, 'response_format': {}}
            result = self.engine.start_job(self.pid, {
                'kind': 'plan_catalog', 'batch_episode_ids': ['EP001'], 'expected_version': p['version'],
                'request_id': 'manual', 'prepared_request': prepared, 'request': prepared,
                '_compact_result': True,
            })
            stored = self.engine.store.state['jobs'][result['job']['id']]
            self.assertEqual(stored['request']['payload']['task'], 'plan_catalog')
            self.assertNotIn('changed by caller', stored['request']['system'])

    def test_prepared_entry_matches_live_state_and_can_only_be_consumed_once(self):
        with self.engine.store.project_write(self.pid):
            p, cap = self.configure('plan_catalog')
            kind, ids = 'plan_catalog', ['EP001']
            sources, request = planning_sources(p), {'system': 'prepared'}
            state = prepared_planning.stamp(self.engine, p)
            with prepared_planning.offer(self.engine, p, kind, ids, False, sources, request, state):
                self.assertIsNone(prepared_planning.take(self.engine, copy.deepcopy(p), kind, ids, False))
                self.assertIsNone(prepared_planning.take(self.engine, p, 'plan_rel_batch', ids, False))
                self.assertIsNone(prepared_planning.take(self.engine, p, kind, ['EP002'], False))
                self.assertIsNone(prepared_planning.take(self.engine, p, kind, ids, True))
                p['version'] += 1
                self.assertIsNone(prepared_planning.take(self.engine, p, kind, ids, False))
                p['version'] -= 1
                p['assets'].append({'asset_id': 'A'})
                self.assertIsNone(prepared_planning.take(self.engine, p, kind, ids, False))
                p['assets'].pop()
                with patch.object(self.engine.provider, 'profile', return_value={'mode': 'real'}):
                    self.assertIsNone(prepared_planning.take(self.engine, p, kind, ids, False))
                cap['input_tokens'] += 1
                self.assertIsNone(prepared_planning.take(self.engine, p, kind, ids, False))
                cap['input_tokens'] -= 1
                self.assertIs(prepared_planning.take(self.engine, p, kind, ids, False)[1], request)
                self.assertIsNone(prepared_planning.take(self.engine, p, kind, ids, False))
            self.assertIsNone(prepared_planning.take(self.engine, p, kind, ids, False))
