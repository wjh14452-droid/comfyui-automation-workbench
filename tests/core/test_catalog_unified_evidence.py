"""Regression boundaries for first-pass planning and recovery of unchanged receipts."""
import copy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
from threading import RLock

from backend.auto_workflow import AutoWorkflow
from backend.catalog_scope_evidence import _heading_places, physical_key, place_mode
from backend.catalog_task_contract import rerun_feedback
from backend.catalog_wardrobe import staged_bases
from backend.outfit_policy import BASE_CONTEXT, event_slot, special
from backend.source_content import relationship_space_evidence
from backend.store import FlowError


class CatalogEvidenceTests(TestCase):
    def setUp(self):
        self.rows = [
            dict(id='P000001', kind='scene', text='1-1 EAST RIVER BRIDGE 夜 外'),
            dict(id='P000002', kind='scene', text='1-4 EAST RIVER BRIDGE（回忆） 夜 外'),
            dict(id='P000003', kind='action', text='孩子在病房里睡着了。')]
        self.sources = [dict(episode_id='EP001',locked_version='v1',draft=dict(blocks=self.rows))]
        self.person = dict(asset_type='CHARACTER',asset_id='C',name='孩子',
                           definition=dict(age_form='child',role_tier='IMPORTANT'))
        self.look = dict(asset_type='LOOK',asset_id='L',name='儿童病号服',parent_asset_id='C',
                         definition=dict(look_slot='LOOK_A',description_origin='design_suggestion',
                             usage_rules=dict(episode_ids=['EP001'])),evidence=['EP001:P000003'])

    def stage(self,*looks):
        return staged_bases(copy.deepcopy([self.person,*looks]),set(),self.sources)

    def test_sole_child_design_is_not_a_scripted_change(self):
        for name in ('儿童病号服','儿童病服','儿童睡衣','child hospital gown','child pajamas'):
            with self.subTest(name=name):
                look = dict(self.look,name=name)
                catalog,audit = self.stage(look)
                self.assertEqual([r['asset_id'] for r in catalog],['C','L'])
                self.assertEqual(catalog[-1]['name'],name)
                self.assertEqual(catalog[-1]['parent_asset_id'],'C')
                self.assertFalse(special(catalog[-1]))
                self.assertIsNone(event_slot(catalog[-1]))
                self.assertNotIn(BASE_CONTEXT,look['definition'])
                self.assertEqual(audit[0]['source_refs'],['EP001:P000003'])

    def test_cannot_inject_base_status_or_mask_a_change(self):
        self.look['definition'][BASE_CONTEXT]='SPECIAL_HOSPITAL'
        for change in (dict(look_slot='SPECIAL_HOSPITAL'),dict(description_origin='source_fact'),
                       dict(usage_rules=dict(special_trigger='换病号服')),dict(crowd_reference=True)):
            candidate=dict(self.look, definition={**self.look['definition'],**change})
            self.assertEqual(len(self.stage(candidate)[0]),1)
        self.assertEqual(len(self.stage(dict(self.look,evidence=[]))[0]),1)
        self.assertEqual(len(self.stage(dict(self.look,name='儿童婚纱'))[0]),1)
        self.assertEqual(len(self.stage(dict(self.look,name='儿童宴会装'))[0]),1)
        self.rows[-1]['text']='孩子换上病号服。'
        self.assertEqual(len(self.stage(self.look)[0]),1)
        self.rows[-1]['text']='孩子穿着睡衣。'
        self.assertEqual(len(self.stage(dict(self.look,name='儿童睡衣'))[0]),1)

    def test_existing_or_alternative_design_stays_the_base(self):
        other=dict(self.look,asset_id='L2',name='儿童日常装')
        catalog,_=self.stage(self.look,other)
        self.assertEqual([r['asset_id'] for r in catalog],['C','L2'])
        saved=copy.deepcopy(catalog)
        self.assertEqual(staged_bases(catalog+[self.look],{'C','L2'},self.sources)[0],saved)
        self.person['definition']['age_form']='adult'
        self.assertEqual(len(self.stage(self.look)[0]),1)

    def test_flashback_keeps_space_and_time_layer_separate(self):
        original=copy.deepcopy(self.rows)
        first=_heading_places(self.rows[0])
        self.assertEqual(first,_heading_places(self.rows[1]))
        self.assertEqual(first,_heading_places(dict(self.rows[1],location='EAST RIVER BRIDGE（回忆）')))
        self.assertEqual(place_mode(first[0]),'外')
        proof=relationship_space_evidence({r['id']:r for r in self.rows})
        self.assertEqual([(p['paragraph_id'],p['time_layer']) for p in proof],[('P000002','FLASHBACK')])
        self.assertEqual(self.rows,original)
        self.assertEqual(physical_key('庭院 (FLASHBACK)（外）'),physical_key('庭院（外）'))
        self.assertNotEqual(physical_key('庭院（废墟）'),physical_key('庭院'))
        self.assertNotEqual(physical_key('山（回忆）书店'),physical_key('山书店'))
        self.assertNotEqual(place_mode('庭院（内）'),place_mode('庭院（外）'))

    def test_retry_feedback_tracks_source_rather_than_reissued_numbers(self):
        refs=['EP001:P000003','EP002:P000001','EP001:P000003','EP001:P000099']
        issues=[dict(code='MISSING_LOOK',asset_id='CHR_003',source_evidence_ids=refs,
                     deferred_event_slots=['SPECIAL_HOSPITAL']),
                dict(code='MISSING_LOCATION_SCOPE',source_evidence_ids=['EP001:P000002'])]
        old=dict(project_id='P',kind='plan_catalog',batch_episode_ids=['EP001'],
                 catalog_validation=dict(issues=issues))
        payload=dict(confirmed_sources=self.sources)
        self.assertEqual(rerun_feedback(old,'P',['EP002'],payload),'')
        self.assertNotIn('catalog_scope_review',payload)
        self.assertIn('catalog_scope_review',rerun_feedback(old,'P',['EP001'],payload))
        person,place=payload['catalog_scope_review']
        self.assertEqual(person['previous_person_ref'],'CHR_003')
        self.assertEqual(person['source_refs'],['EP001:P000003'])
        self.assertEqual(person['deferred_event_slots'],['SPECIAL_HOSPITAL'])
        self.assertEqual(place['source_refs'],['EP001:P000002'])

    def test_unchanged_complete_receipt_is_checked_before_any_paid_retry(self):
        for retry in (False,True):
            flow=dict(id='F',status='PAUSED',job_id='J',stage='plan',plan_phase='catalog',project_id='P')
            job=dict(id='J',status='FAILED',kind='plan_catalog',project_id='P',raw='{}',stage='response_format',
                     request=dict(payload=dict(task='plan_catalog')),batch_episode_ids=['EP001'])
            project=dict(id='P',version=3)
            store=SimpleNamespace(lock=RLock(),expected=Mock(),save=Mock(),project=lambda pid:project,
                state=dict(workbench=dict(auto_flows={'F':flow}),jobs={'J':job}))
            def recover(pid,body):
                self.assertEqual((pid,body['source_job_id'],body['expected_version']),('P','J',3))
                flow['job_id']='RESTORED'
                project['version']+=1
            engine=SimpleNamespace(store=store,reassemble_plan=Mock(side_effect=recover),start_job=Mock())
            auto=AutoWorkflow(engine)
            state=auto.resume('F',3,retry_failed=retry)
            self.assertEqual((state['status'],state['job_id'],state['version']),('ACTIVE','RESTORED',4))
            engine.reassemble_plan.assert_called_once()
            flow.update(status='PAUSED',job_id='J')
            engine.reassemble_plan.side_effect=FlowError('INPUT_CHANGED','changed',409)
            with self.assertRaises(FlowError):
                auto.resume('F',4,retry_failed=retry)
            engine.start_job.assert_not_called()
