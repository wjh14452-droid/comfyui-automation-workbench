import copy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from backend.engine import Engine
from backend.planning_batches import freeze_catalog, relationships_request
from backend.planning_followup import merge_scene_patch
from backend.response_schemas import relationships
from backend.transient_retry import (
    _legacy_relationship_schema_limit, record_relationship_split, relationship_retry_scope, retry_flow_jobs,
)


class RelationshipRequestScopeTests(unittest.TestCase):
    def test_explicit_scene_batch_and_output_limit_without_input_capacity(self):
        from backend.text_dispatch import _relationship_limit
        self.assertEqual(_relationship_limit({}, {}), 1)
        self.assertEqual(_relationship_limit({'relationship_batch_size': True}, {}), 1)
        self.assertEqual(_relationship_limit({'relationship_batch_size': 5}, {}), 5)
        self.assertEqual(_relationship_limit({'relationship_batch_size': 20}, {}), 5)
        self.assertEqual(_relationship_limit({'relationship_batch_size': 5}, {'output_tokens': 8192}), 2)
        self.assertEqual(_relationship_limit({}, {'context_tokens': 131072}), 8)
        flow = dict(relationship_batch_size=5, relationship_repair_pending_ids=['EP011'],
                    relationship_retry_batch_size=1)
        self.assertEqual(_relationship_limit(flow, {}), 1)
        flow.pop('relationship_repair_pending_ids')
        self.assertEqual(_relationship_limit(flow, {}), 5)

    def test_five_episode_batches_skip_accepted_ids_and_keep_short_final_batch(self):
        from backend.text_dispatch import _schedule_relationships
        sources = [{'episode_id': 'EP%03d' % i} for i in range(1, 13)]
        st = {'frozen': {'catalog': ['frozen']}, 'batches': []}
        project = {'planning_staging': st}
        host = SimpleNamespace(store=None, _unresolved_reference_batches=lambda p: [], _submit=Mock())
        flow = dict(relationship_batch_size=5)
        with patch('backend.flow_planning.planning_sources', return_value=sources):
            for i in (0, 5, 10):
                _schedule_relationships(host, flow, project, {'request_id': 'scope'})
                ids = host._submit.call_args.args[1]['batch_episode_ids']
                self.assertEqual(ids, [s['episode_id'] for s in sources[i:i+5]])
                st['batches'].append({'source_versions': dict.fromkeys(ids, 'verified')})
        self.assertEqual(host._submit.call_count, 3)

    def test_conflict_ranges_are_expanded_once_per_hint_and_per_location(self):
        from backend import source_evidence_refs
        from backend.planning import location_conflict_candidates

        hint = {'kind': 'MISSING_LOCATION', 'source_evidence_ids': ['P02-P04']}
        entry = {'unresolved': [hint], 'scenes': [
            {'scene_id': 'S1', 'source_paragraph_ids': ['P01', 'P02'], 'location_refs': ['L']},
            {'scene_id': 'S2', 'source_paragraph_ids': ['P03', 'P04'], 'location_refs': ['L']}]}
        catalog = [{'asset_type': 'LOCATION', 'asset_id': 'L', 'evidence': '["EP001:P01-P03"]'}]
        with patch.object(source_evidence_refs, 'expanded_refs', wraps=source_evidence_refs.expanded_refs) as expand:
            found = location_conflict_candidates('EP001', entry, catalog)
            self.assertEqual(expand.call_count, 2)
        self.assertEqual([item['shared_source_ids'] for item in found], [['P02'], ['P03']])
        found[0]['unresolved']['source_evidence_ids'].clear()
        self.assertEqual(found[1]['unresolved'], hint)
        catalog[0]['evidence'] = ['EP002:P01-P03']
        self.assertEqual(location_conflict_candidates('EP001', entry, catalog), [])

    def test_span_lookup_preserves_duplicate_id_and_bad_reference_errors(self):
        from backend.planning import expand_source_spans

        rows = [{'id': 'P1'}, {'id': 'P1'}, {'id': 'P2'}]
        sources = [{'episode_id': 'E', 'locked_version': 'v', 'draft': {'blocks': rows}}]
        scenes = [{'source_end_id': 'P1'}, {'source_end_id': 'P2'}]
        rel = {'episodes': {'E': {'scenes': scenes}}}
        expanded, _ = expand_source_spans(rel, sources)
        self.assertEqual(expanded['episodes']['E']['scenes'][0]['source_paragraph_ids'], ['P1'])
        self.assertNotIn('source_paragraph_ids', scenes[0])
        scenes[0]['source_end_id'] = []
        with self.assertRaisesRegex(ValueError, 'source_end_id不是本集原始段落'):
            expand_source_spans(rel, sources)

    def test_previous_context_reuses_only_the_current_frozen_projection(self):
        from backend import native
        from backend.planning import compact_sources
        from backend.relationship_look_continuity import previous_context
        from formal_scene_relationships import planning_request

        project = {'episodes': [{'id': 'EP001', 'text': '第1集\n1-1 客厅 日 内\n甲：你好。\n'},
                                {'id': 'EP002', 'text': '第2集\n2-1 客厅 日 内\n乙：你好。\n'}]}
        _, payload = planning_request(native.rows_for(project), ())
        sources = compact_sources(payload['confirmed_sources'])
        before = copy.deepcopy(sources)
        last = sources[0]['draft']['blocks'][-1]['id']
        scene = {'scene_id': 'S1', 'source_paragraph_ids': [last]}
        batch = {'catalog_sha256': 'v', 'source_versions': {'EP001': sources[0]['locked_version']},
                 'relationships': {'episodes': {'EP001': {'scenes': [scene]}}}}
        project['planning_staging'] = {'frozen': {'catalog_sha256': 'v'}, 'batches': [batch]}
        old = previous_context(project, sources[1:])
        with patch.object(native, 'rows_for', side_effect=AssertionError('redundant parse')):
            current = previous_context(project, sources[1:], sources)
            self.assertEqual(old, current)
            current['source']['draft']['blocks'][0]['text'] = 'edited'
            self.assertEqual(sources, before)
            self.assertIsNone(previous_context(project, sources, sources))
            batch['catalog_sha256'] = 'stale'
            self.assertIsNone(previous_context(project, sources[1:], sources))
            batch['catalog_sha256'] = 'v'
            batch['source_versions']['EP001'] = 'stale'
            self.assertIsNone(previous_context(project, sources[1:], sources))

    def test_large_catalog_uses_stable_shape_with_source_bound_candidates(self):
        catalog = [{'asset_id': f'LOC_{i:03d}', 'asset_type': 'LOCATION', 'name': f'Room {i}',
                    'definition': {'aliases': [f'Room alias {i}'], 'lighting_rules': 'art direction'}}
                   for i in range(200)]
        catalog += [{'asset_id': 'PROP_STORY', 'asset_type': 'PROP',
                     'definition': {'independent_image_required': False}}]
        sources = [{'episode_id': f'EP{i:03d}', 'locked_version': 'v1', 'draft': {'blocks': []}}
                   for i in range(1, 9)]
        frozen = freeze_catalog(catalog, sources)
        before = copy.deepcopy(frozen)
        request = relationships_request(frozen, sources)
        fmt = request['response_format']
        self.assertTrue(fmt['json_schema']['strict'])
        self.assertEqual(fmt['json_schema']['name'], 'r52_relationships_v2')
        index = request['payload']['catalog']
        self.assertEqual(len(index), 200)
        self.assertEqual(index[-1]['definition']['aliases'], ['Room alias 199'])
        self.assertNotIn('lighting_rules', index[-1]['definition'])
        self.assertEqual(frozen, before)
        rows = fmt['json_schema']['schema']['properties']['relationships']['properties']['episodes']
        self.assertEqual(set(rows['required']), {source['episode_id'] for source in sources})
        scene = rows['properties']['EP001']['properties']['scenes']['items']['properties']
        self.assertEqual(scene['location_refs']['items'], {'type': 'string'})
        self.assertEqual(scene['prop_refs']['maxItems'], 0)

    def test_patch_still_requires_the_frozen_scene_boundary(self):
        scene = {'scene_id': 'S1', 'source_end_id': 'P01', 'source_paragraph_ids': ['P01']}
        patch = {'EP001': {'scenes': [scene], 'retained_entry': {'scenes': [scene], 'unresolved': []}}}
        schema = relationships(['EP001'], scene_patch=patch)
        scenes = schema['properties']['relationships']['properties']['episodes']['properties']['EP001']['properties']['scenes']
        self.assertEqual((scenes['minItems'], scenes['maxItems']), (1, 1))
        self.assertEqual(scenes['items']['properties']['source_end_id']['const'], 'P01')
        changed = {'relationships': {'episodes': {'EP001': {
            'scenes': [{**scene, 'source_end_id': 'P02'}], 'unresolved': [],
        }}}}
        with self.assertRaisesRegex(ValueError, '不得更改'):
            merge_scene_patch(changed, patch)

    def test_only_an_empty_first_pass_connection_failure_resizes_the_batch(self):
        job = {'id': 'J', 'kind': 'plan_rel_batch', 'status': 'UNKNOWN',
               'batch_episode_ids': ['EP013', 'EP014', 'EP015', 'EP016']}
        flow = {'job_id': 'J', 'stage': 'plan', 'plan_phase': 'relationships', 'relationship_batch_size': 4}
        error = {'phase': 'connect_or_wait_headers', 'category': 'connection_error',
                 'request_sent': True, 'dispatch_started': True}
        scope = relationship_retry_scope(flow, job, error)
        self.assertEqual(scope, ['EP013', 'EP014'])
        record_relationship_split(flow, job, scope)
        self.assertEqual(flow['relationship_repair_pending_ids'], job['batch_episode_ids'])
        self.assertEqual(flow['relationship_retry_batch_size'], 2)
        self.assertEqual(flow['relationship_batch_size'], 4)
        self.assertFalse(relationship_retry_scope(flow, {**job, 'relationship_recheck': True}, error))
        self.assertFalse(relationship_retry_scope(flow, {**job, 'raw': 'retained'}, error))
        self.assertFalse(relationship_retry_scope(flow, job, {**error, 'phase': 'read_response'}))

    def test_schema_rejection_only_reopens_legacy_relationship_requests(self):
        error = {'http_status': 400, 'upstream_error': {
            'message': 'Invalid schema: Expected at most 1000 enum values in total.'}}
        job = {'kind': 'plan_rel_batch', 'request': {'relationship_scope_contract': 1}}
        self.assertTrue(_legacy_relationship_schema_limit(job, error))
        self.assertFalse(_legacy_relationship_schema_limit(job, {'http_status': 400}))
        job['request']['relationship_wire_contract'] = 2
        self.assertFalse(_legacy_relationship_schema_limit(job, error))

    def test_relationship_retry_child_can_narrow_again_once_to_one_episode(self):
        diagnostic = {'phase': 'connect_or_wait_headers', 'category': 'connection_error',
                      'request_sent': True, 'dispatch_started': True, 'partial_content_chars': 0}
        job = {'id': 'FIRST_RETRY', 'kind': 'plan_rel_batch', 'status': 'UNKNOWN',
               'project_id': 'P', 'base_version': 4, 'batch_episode_ids': ['EP001', 'EP002'],
               'service_retry_attempt': 1, 'service_retry_of_job_id': 'ORIGINAL',
               'artifacts': {'diagnostic': diagnostic}}
        flow = {'job_id': job['id'], 'stage': 'plan', 'plan_phase': 'relationships',
                'service_retry_deadlines': {job['id']: 0}}
        with tempfile.TemporaryDirectory() as directory:
            child = {**job, 'id': 'NARROW', 'batch_episode_ids': ['EP001']}
            jobs = {job['id']: job, child['id']: child}
            store = SimpleNamespace(root=Path(directory), state={'jobs': jobs, 'requests': {}}, save=Mock())
            auto = SimpleNamespace(store=store, engine=SimpleNamespace(provider=Mock()),
                                   _start_job=Mock(return_value={'job': child}))
            auto.engine.provider.profile.return_value = {'mode': 'fixture'}
            project = {'id': 'P', 'version': 4}
            retry_flow_jobs(auto, flow, project)
            self.assertEqual(flow['job_id'], child['id'])
            self.assertEqual(auto._start_job.call_args.args[1]['batch_episode_ids'], ['EP001'])
            self.assertEqual(child['service_retry_attempt'], 2)
            retry_flow_jobs(auto, flow, project)
            self.assertTrue(child['service_retry_exhausted'])
            self.assertEqual(auto._start_job.call_count, 1)
