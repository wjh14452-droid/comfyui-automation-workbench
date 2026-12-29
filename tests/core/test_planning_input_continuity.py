import copy
import json
import tempfile
import unittest

from backend import native
from backend.assets import fingerprint, unchanged_prompt_targets
from backend.agent_recovery import resolve
from backend.auto_workflow import AutoWorkflow
from backend.engine import Engine
from backend.flow_planning import planning_sources
from backend.planning_batches import freeze_catalog
from backend.prop_ranking_input import ranking_key
from backend.store import FlowError
from storyboard_v4_wire import _check


class PlanningInputContinuityTests(unittest.TestCase):
    script = '第1集\n1-1 客厅 日 内\n甲：你好。\n第1集结束。\n'

    def setUp(self):
        self.home = tempfile.TemporaryDirectory(dir='tests/work')
        self.addCleanup(self.home.cleanup)
        self.engine = Engine(self.home.name, seed=False)
        project = self.engine.create({'name': '本地规划样本', 'source_kind': 'production_draft',
                                      'source_text': self.script})
        self.pid = project['id']

    def stage_catalog(self):
        with self.engine.store.project_write(self.pid):
            p = self.engine.store.project(self.pid)
            p['planning_staging'] = {'draft_version': p['draft']['confirmed_version'], 'batches': [],
                                     'frozen': freeze_catalog(p['assets'], planning_sources(p))}
            self.engine.store.save()
            return p['version'], copy.deepcopy(p['planning_staging'])

    def test_reconfirmation_releases_changed_episode_from_old_catalog_staging(self):
        version, _ = self.stage_catalog()
        changed = self.script.replace('你好。', '明早搬去新家。')
        edited = self.engine.patch(self.pid, {'expected_version': version, 'draft_text': changed})
        self.assertFalse(edited['draft']['confirmed'])
        self.engine.confirm(self.pid, {'expected_version': edited['version']})
        with self.engine.store.project_write(self.pid):
            p = self.engine.store.project(self.pid)
            self.assertNotIn('planning_staging', p)
            request = self.engine.request_for(p, 'plan_catalog', batch_episode_ids=['EP001'])
            self.assertEqual(request['payload']['confirmed_sources'][0]['locked_version'],
                             native.rows_for(p)[0]['locked_version'])

    def test_same_confirmed_content_preserves_the_staged_catalog(self):
        version, before = self.stage_catalog()
        self.engine.confirm(self.pid, {'expected_version': version})
        with self.engine.store.project_write(self.pid):
            self.assertEqual(self.engine.store.project(self.pid)['planning_staging'], before)

    def test_invalid_confirmation_preserves_the_staged_catalog(self):
        version, before = self.stage_catalog()
        invalid = self.engine.patch(self.pid, {'expected_version': version, 'draft_text': ''})
        with self.assertRaises(FlowError):
            self.engine.confirm(self.pid, {'expected_version': invalid['version']})
        with self.engine.store.project_write(self.pid):
            self.assertEqual(self.engine.store.project(self.pid)['planning_staging'], before)

    def test_publishing_changed_analysis_releases_old_catalog_staging_even_with_same_body(self):
        version, before = self.stage_catalog()
        with self.engine.store.project_write(self.pid):
            p = self.engine.store.project(self.pid)
            self.engine.store.checkpoint(p, 'job_result:arrange')
            self.engine._publish(p, {'kind': 'arrange', 'request': {'_translation_finalized': True}},
                                 {'draft_text': p['draft']['text'], 'analysis_materials': '服装场景均为民国。'})
            self.assertEqual(p['draft']['confirmed_version'], before['draft_version'])
            self.assertNotIn('planning_staging', p)
            self.assertNotIn('planning_staging_history', p)
            receipt = self.engine.store.state['revisions'][self.pid][-1]
            self.assertEqual(receipt['version'], version)
            self.assertEqual(json.loads(receipt['snapshot_json'])['planning_staging'], before)

    def test_planning_start_recovers_preexisting_stale_staging_without_requesting_relationships(self):
        version, _ = self.stage_catalog()
        with self.engine.store.project_write(self.pid):
            p = self.engine.store.project(self.pid)
            p['planning_staging']['draft_version'] = 'previous'
            self.engine.store.save()
        started = AutoWorkflow(self.engine).start_manual_planning(self.pid, {
            'expected_version': version, 'request_id': 'manual-planning',
        })
        self.assertEqual(started['job']['kind'], 'plan_catalog')
        self.assertEqual(started['job']['batch_episode_ids'], ['EP001'])

    def stage_prop_evidence(self, *, complete):
        store = self.engine.store
        with store.project_write(self.pid):
            p = store.project(self.pid)
            p['assets'] = [{'asset_type': 'PROP', 'asset_id': aid, 'name': aid, 'definition': {}}
                           for aid in ('PROP_A', 'PROP_B')]
            facts = {'episode_ids': ['EP001'], 'facts': [{'asset_id': 'PROP_A', 'facts': '怀表是辨认凭证。'}]}
            if complete:
                facts['facts'].append({'asset_id': 'PROP_B', 'facts': '钥匙打开仓库。'})
            p['prop_evidence_staging'] = {'input_key': ranking_key(p['assets'], p['episodes']),
                                          'batches': [facts] if complete else []}
            if not complete:
                p['prop_evidence_staging']['pending'] = facts
            store.save()
            return p['version']

    def test_already_saved_fact_scope_is_rejected_before_queueing(self):
        version = self.stage_prop_evidence(complete=True)
        with self.assertRaisesRegex(FlowError, '已有'):
            self.engine.start_job(self.pid, {'kind': 'plan_prop_evidence', 'batch_episode_ids': ['EP001'],
                                             'request_id': 'repeat', 'expected_version': version,
                                             '_compact_result': True})
        with self.engine.store.project_write(self.pid):
            self.engine.store.load_scoped_jobs(project_id=self.pid)
            self.assertEqual(self.engine.store.state['jobs'], {})

    def test_partial_facts_resume_without_reissuing_the_saved_asset(self):
        version = self.stage_prop_evidence(complete=False)
        result = self.engine.start_job(self.pid, {'kind': 'plan_prop_evidence', 'batch_episode_ids': ['EP001'],
                                                  'request_id': 'continue', 'expected_version': version,
                                                  '_compact_result': True})
        jid = result['job']['id']
        with self.engine.store.project_write(self.pid):
            self.engine.store.load_scoped_jobs(ids=[jid])
            job = self.engine.store.state['jobs'][jid]
            candidates = job['request']['payload']['candidates']
            self.assertEqual([item['asset_id'] for item in candidates], ['PROP_B'])
            job.update(status='RUNNING', owner_id='offline')
            raw = json.dumps({'facts': [{'asset_id': 'PROP_B', 'facts': '钥匙打开仓库。'}]})
            self.engine.finish_job(jid, 'offline', result={'raw': raw})
            self.assertTrue(job['published'])
            stage = self.engine.store.project(self.pid)['prop_evidence_staging']
            self.assertEqual([item['asset_id'] for item in stage['batches'][0]['facts']],
                             ['PROP_A', 'PROP_B'])
            self.assertNotIn('pending', stage)

    def test_local_fact_recovery_reports_remaining_scope(self):
        version = self.stage_prop_evidence(complete=False)
        with self.engine.store.project_write(self.pid):
            self.engine.store.project(self.pid).pop('prop_evidence_staging')
            self.engine.store.save()
        job = self.engine.start_job(self.pid, {'kind': 'plan_prop_evidence', 'batch_episode_ids': ['EP001'],
                                               'request_id': 'partial', 'expected_version': version,
                                               '_compact_result': True})['job']
        with self.engine.store.project_write(self.pid):
            self.engine.store.load_scoped_jobs(ids=[job['id']])
            source = self.engine.store.state['jobs'][job['id']]
            source.update(status='RUNNING', owner_id='offline')
            raw = json.dumps({'facts': [{'asset_id': 'PROP_A', 'facts': '怀表是辨认凭证。'}]})
            self.engine.finish_job(job['id'], 'offline', result={'raw': raw})
            self.assertEqual(source['status'], 'FAILED')
            version = self.engine.store.project(self.pid)['version']
        outcome = resolve(self.engine, self.pid, {'job_id': job['id'], 'request_id': 'f' * 32,
                                                   'expected_version': version})
        self.assertEqual(outcome['status'], 'partial')
        self.assertEqual(outcome['remaining'], {'missing_asset_ids': ['PROP_B']})
        with self.engine.store.project_write(self.pid):
            self.engine.store.load_scoped_jobs(ids=[outcome['receipt_job_id']])
            local = self.engine.store.state['jobs'][outcome['receipt_job_id']]
            self.assertEqual(local['stage'], 'planning_partial')
            self.assertEqual(local['dispatch_count'], 0)

    def test_local_prompt_reassembly_preserves_hand_edited_target_and_saves_its_peer(self):
        version = self.stage_prop_evidence(complete=False)
        queued = self.engine.start_job(self.pid, {'kind': 'asset_prompts', 'asset_ids': ['PROP_A', 'PROP_B'],
                                                  'request_id': 'asset-prompts', 'expected_version': version,
                                                  '_compact_result': True})
        jid = queued['job']['id']
        with self.engine.store.project_write(self.pid):
            p = self.engine.store.project(self.pid)
            prompt_input = fingerprint(p, 'PROP_B')
        edited = self.engine.patch(self.pid, {'expected_version': queued['project']['version'], 'asset_prompts': {
            'PROP_B': {'text': 'Manually approved prompt', 'expected_input_sha256': prompt_input},
        }})
        with self.engine.store.project_write(self.pid):
            self.engine.store.load_scoped_jobs(ids=[jid])
            source = self.engine.store.state['jobs'][jid]
            source.update(status='RUNNING', owner_id='offline')
            reply = {'prompts': [{'asset_id': 'PROP_A', 'image_prompt': 'A watch'},
                                 {'asset_id': 'PROP_B', 'image_prompt': 'An older prompt'}]}
            self.engine.finish_job(jid, 'offline', result={'raw': json.dumps(reply)})
            self.assertEqual(source['stage'], 'retained_historical')
            changed_design = copy.deepcopy(self.engine.store.project(self.pid))
            changed_design['assets'][1]['definition']['color'] = 'blue'
            self.assertEqual(unchanged_prompt_targets(changed_design, source), [])
        self.assertTrue(self.engine.get_job(jid)['job']['reassemblable'])
        local = self.engine.reassemble_plan(self.pid, {'source_job_id': jid,
            'expected_version': edited['version'], '_compact_result': True})['job']
        self.assertEqual(local['stage'], 'planning_partial')
        self.assertEqual(local['prompt_coverage']['preserved_asset_ids'], ['PROP_B'])
        self.assertEqual(local['dispatch_count'], 0)
        with self.engine.store.project_write(self.pid):
            saved = self.engine.store.project(self.pid)['asset_prompts']
            self.assertEqual(saved['PROP_A']['text'], 'A watch')
            self.assertEqual(saved['PROP_B']['text'], 'Manually approved prompt')

    def test_actual_image_prompt_schema_requires_the_full_requested_count(self):
        self.stage_prop_evidence(complete=False)
        with self.engine.store.project_write(self.pid):
            p = self.engine.store.project(self.pid)
            request = self.engine.request_for(p, 'asset_prompts', asset_ids=['PROP_A', 'PROP_B'])
            schema = request['response_format']['json_schema']['schema']
            rows = [{'asset_id': 'PROP_A', 'image_prompt': 'Watch'},
                    {'asset_id': 'PROP_B', 'image_prompt': 'Key'}]
            _check({'prompts': rows}, schema)
            for invalid in ([], rows[:1], [*rows, rows[0]], [rows[0], {**rows[1], 'image_prompt': ''}]):
                with self.assertRaises(ValueError):
                    _check({'prompts': invalid}, schema)
