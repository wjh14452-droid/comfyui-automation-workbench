import json
import unittest

from jsonschema import Draft202012Validator

from backend.catalog_contract import matches
from backend.catalog_wardrobe import FINAL_MODE, accept, request
from backend.planning_batches import freeze_catalog
from backend.provider import FixtureProvider
from test_catalog_wardrobe_final import attire, source, toon


class FixtureWardrobeTests(unittest.TestCase):
    def finalize(self,catalog,sources):
        frozen=freeze_catalog(catalog,sources)
        frozen['daily_wardrobe_policy']=FINAL_MODE
        issued=request(frozen,sources)
        reply=FixtureProvider().dispatch(issued)
        self.assertEqual(reply['artifacts']['network_calls'],0)
        self.assertEqual(reply['artifacts']['fixture_task'],'wardrobe_review_fixture')
        answer=json.loads(reply['raw'])
        schema=issued['response_format']['json_schema']['schema']
        Draft202012Validator(schema).validate(answer)
        self.assertTrue(matches(answer,schema))
        result=accept(issued,frozen,answer)['frozen']
        self.assertEqual(result['daily_wardrobe_final'],FINAL_MODE)
        return issued['payload'],answer,{a['asset_id']:a for a in result['catalog']}

    def test_declared_lead_reuses_base_and_keeps_unproven_phases_empty(self):
        lead=toon('CHR_001','方遥')
        lead['definition']['lead_role']='female_lead'
        support=toon('CHR_002','周衡',False)
        support['definition']['role_tier']='IMPORTANT'
        catalog=[lead,support,attire('LOOK_BASE','DAILY_LOCAL'),attire('LOOK_OTHER','DAILY_LOCAL',parent='CHR_002'),
                 attire('LOOK_CHR_001_DAILY_MIDDLE','SPECIAL_WEDDING')]
        payload,answer,frozen=self.finalize(catalog,[source(1,'方遥'),source(2,'周衡')])
        row,=answer['assignments']
        self.assertEqual((row['person_ref'],row['EARLY']),('CHR_001','LOOK_BASE'))
        self.assertEqual({item['asset_id'] for item in answer['new_assets']},{row['MIDDLE'],row['LATE']})
        self.assertEqual(len({frozen[row[stage]]['definition']['wardrobe_base'] for stage in ('EARLY','MIDDLE','LATE')}),3)
        for stage in ('MIDDLE','LATE'):
            self.assertIn({'person_ref':'CHR_001','stage':stage,'asset_id':row[stage]},payload['new_daily_slots'])
            self.assertIsNone(row[stage+'_START'])
            look=frozen[row[stage]]
            self.assertEqual(look['definition']['usage_rules']['episode_ids'],[])
            self.assertEqual(look['evidence'],['EP001:P000001'])
        self.assertNotIn('daily_story_stage',frozen['LOOK_OTHER']['definition'])

    def test_lead_without_base_design_uses_three_issued_ids_and_a_real_speaker_anchor(self):
        lead=toon('CHR_001','方遥')
        lead['definition']['lead_role']='female_lead'
        lead['evidence']=[]
        payload,answer,saved=self.finalize([lead],[source(1,'方遥')])
        row,=answer['assignments']
        refs={s['stage']:s['asset_id'] for s in payload['new_daily_slots']}
        self.assertEqual(refs,{stage:row[stage] for stage in ('EARLY','MIDDLE','LATE')})
        self.assertEqual({s['asset_id'] for s in answer['new_assets']},set(refs.values()))
        for ref in refs.values():
            self.assertEqual(saved[ref]['evidence'],['EP001:P000001'])
            self.assertEqual(saved[ref]['definition']['usage_rules']['episode_ids'],[])

    def test_existing_stage_designs_keep_their_owner_slot_and_known_episode(self):
        lead=toon('CHR_001','林晓')
        lead['definition']['lead_role']='female_lead'
        catalog=[lead,attire('LOOK_L','DAILY_LATE',3),attire('LOOK_M','DAILY_MIDDLE',2),attire('LOOK_GENERIC','DAILY_LOCAL')]
        _,answer,_=self.finalize(catalog,[source(i,'林晓') for i in (1,2,3)])
        self.assertFalse(answer['new_assets'])
        row,=answer['assignments']
        self.assertEqual(row,dict(person_ref='CHR_001',EARLY='LOOK_GENERIC',MIDDLE='LOOK_M',LATE='LOOK_L',
                                  MIDDLE_START='EP002',LATE_START='EP003'))

    def test_candidate_without_declared_role_remains_unassigned(self):
        candidate=toon('CHR_001','林晓',False)
        candidate['definition']['role_tier']='IMPORTANT'
        sources=[source(i,'林晓') for i in (1,2,3)]
        for episode in sources:
            episode['draft']['blocks'].append(dict(id='P000002',kind='action',text='林晓站起身。'))
        _,answer,assets=self.finalize([candidate,attire('LOOK_BASE','DAILY_LOCAL')],sources)
        self.assertTrue(answer['lead_review'])
        self.assertTrue(all(row['person_ref'] is None for row in answer['lead_review'].values()))
        self.assertEqual(answer['assignments'],[])
        self.assertEqual(answer['new_assets'],[])
        self.assertEqual(assets['CHR_001']['definition']['role_tier'],'IMPORTANT')
