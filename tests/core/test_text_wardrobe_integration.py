"""Keep the source-specific wardrobe changes compatible with the text pipeline."""
from copy import deepcopy
import unittest

from backend import native, catalog_gap_closure as gaps, relationship_gap_projection
from backend.catalog_task_contract import CatalogValidationError, _asset_variant
from backend.catalog_wardrobe import check_wardrobe, _historical_scope_refs
from backend.missing_look import _source_blocks
from backend.planning_batches import catalog_request, freeze_catalog, relationships_request
from backend.planning_followup import catalog_followups, followup_context
from backend.source_flashbacks import boundary_hints
from test_catalog_wardrobe_final import toon, attire


def source():
    return dict(episode_id='EP001', locked_version='locked', draft={'blocks': [
        dict(id='P000001', kind='scene', text='1-1 车站 日 内'),
        dict(id='P000002', kind='dialogue', text='方遥：还记得吗？',speaker='方遥'),
        dict(id='P000003', kind='action', text='▲插入回忆。'),
        dict(id='P000004', kind='action', text='▲方遥在站台上挥手。'),
        dict(id='P000005', kind='action', text='▲回忆结束。'),
        dict(id='P000006', kind='action', text='▲方遥转身离开。'),
    ]})


def stage_for(src, catalog, hints, people):
    entry = {'scenes':[{'scene_id':'S1', 'source_end_id':'P000006',
                         'source_paragraph_ids':[b['id'] for b in src['draft']['blocks']],
                         'location_refs':[], 'people':people}], 'unresolved':hints}
    return {'frozen': freeze_catalog(catalog, [src]), 'batches':[{
        'source_versions':{'EP001':'locked'}, 'relationships':{'episodes':{'EP001':entry}}}]}


def look_fields(request):
    properties=request['response_format']['json_schema']['schema']['properties']
    for item in properties['new_assets']['items']['anyOf']:
        if _asset_variant(item,'LOOK'):
            definitions=item['properties']['definition']
            for fields in definitions.get('anyOf',[definitions]):
                if 'look_slot' in fields.get('properties',{}):
                    yield fields['properties']['look_slot']


class MergedWardrobeTests(unittest.TestCase):
    def test_only_full_scenes_receive_inline_cut_hints(self):
        src=source()
        frozen=freeze_catalog([], [src])
        hints=relationships_request(frozen,[src])['payload']['inline_flashback_boundaries']
        self.assertEqual(hints, {'EP001':[dict(flashback_start='P000003', flashback_end='P000005',
                                             previous_scene_end='P000002', return_start='P000006')]})
        self.assertEqual(_historical_scope_refs(_source_blocks([src])),
                         {'EP001:P000003','EP001:P000004','EP001:P000005'})
        self.assertEqual(boundary_hints([{'episode_id':'EP001'}]),{})
        self.assertEqual(boundary_hints([{'episode_id':'EP001','draft':None}]),{})
        rows = [{'scene_id':sid, 'source_paragraph_ids':ids, 'source_end_id':ids[-1]}
                for sid, ids in [('S1',['P000001','P000002']),('S2',['P000003','P000004','P000005']),
                                 ('S3',['P000006'])]]
        follow={'episodes':{'EP001':dict(source_version='locked',target_scene_ids=['S2'],
                                       retained_entry={'scenes':rows})}}
        patched=relationships_request(frozen,[src],follow)
        self.assertNotIn('inline_flashback_boundaries',patched['payload'])
        self.assertEqual(patched['payload']['relationship_scene_patch']['EP001'],[rows[1]])
        self.assertEqual(len(src['draft']['blocks']),6)

    def test_interrupted_or_spoken_markers_never_start_a_memory(self):
        for field, value in [('kind','dialogue'),('analysis_only',True),('uncertain',True)]:
            src=source()
            src['draft']['blocks'][2][field]=value
            self.assertEqual(boundary_hints([src]),{})
        src=source()
        src['draft']['blocks'][3].update(kind='scene',text='1-2 车站 日 外')
        self.assertEqual(boundary_hints([src]),{})

    def test_base_design_and_scoped_flashback_costumes_have_distinct_scope(self):
        src=source()
        person=toon('CHR_001','方遥',False)
        basic=attire('LOOK_ONE','LOOK_A',design='值班服')
        basic['definition']['character_name']='方遥'
        prior=[person,basic]
        first=catalog_request([src],[])
        self.assertTrue(list(look_fields(first)))
        self.assertTrue(all(f.get('enum')==['LOOK_A'] for f in look_fields(first)))
        req=catalog_request([src],prior)
        hint={'kind':'MISSING_LOOK','target_ref':'CHR_001','source_evidence_ids':['P000004'],
              'description':'回忆中的形象'}
        stage=stage_for(src,prior,[hint],[dict(person_ref='CHR_001',presence_type='visible',look_refs=[])])
        gaps.attach(req,stage,['EP001'])
        self.assertTrue(list(look_fields(req)))
        self.assertTrue(all(f.get('type')=='string' and not f.get('enum')
                            for f in look_fields(req)))
        self.assertIn('SOURCE_SCENE',req['system'])
        special=attire('LOOK_MEMORY','SOURCE_SCENE', design='旧时校服')
        special['definition'].update(character_name='方遥',description_origin='design_suggestion')
        special['evidence']=['EP001:P000004']
        check_wardrobe(prior,[*prior,special],[src],scene_repair=True)
        self.assertEqual(special['definition']['usage_rules']['evidence_paragraph_ids'],['EP001:P000004'])
        after=attire('LOOK_AFTER','SOURCE_SCENE',design='旧时校服')
        after['definition']['character_name']='方遥'
        after['evidence']=['EP001:P000006']
        with self.assertRaises(CatalogValidationError):
            check_wardrobe(prior,[*prior,after],[src],scene_repair=True)
        self.assertTrue(all(f.get('enum')==['LOOK_A'] for f in look_fields(catalog_request([src],[]))))

    def _age_case(self):
        src=source()
        src['draft']['blocks'][1].update(kind='action',text='▲阳光照进窗户。',speaker='')
        src['draft']['blocks'][3].update(text='▲八岁的方遥在站台上挥手。')
        src['draft']['blocks'][4].update(kind='dialogue',speaker='方遥',text='方遥：妈妈！')
        src['draft']['blocks'][5].update(text='▲回忆结束。')
        old=toon('CHR_001','方遥',False)
        old['definition'].update(form_identity='child', usage_rules={'episode_ids':['EP002']})
        old['evidence']=['EP002:P000004']
        young=attire('LOOK_YOUNG','LOOK_A',ep=2,design='幼儿装')
        young['definition'].update(visual_age='五岁',character_name='方遥')
        new=toon('CHR_002','方遥',False)
        new['definition'].update(form_identity='child', source_character_ref='CHR_001',
                                  usage_rules={'episode_ids':['EP001']})
        school=attire('LOOK_SCHOOL','LOOK_A',parent='CHR_002',design='小学装')
        school['definition'].update(visual_age='8岁',character_name='方遥')
        new['evidence']=['EP001:P000004']
        school['evidence']=['EP001:P000004']
        prior=[old,young]
        hints=[{'kind':k,'target_ref':ref,'description':note,'source_evidence_ids':['P000004']}
               for k,ref,note in [('MISSING_LOOK','CHR_001','原造型年龄不符'),
                                  ('MISSING_CHARACTER','方遥','原稿八岁时的形态')]]
        st=stage_for(src,prior,hints,[dict(person_ref='CHR_001',presence_type='visible',look_refs=[])])
        req=catalog_request([src],prior)
        gaps.attach(req,st,['EP001'])
        rows=[]
        for t in req['payload']['gap_targets']:
            actual=t['kind']=='MISSING_CHARACTER'
            rows.append(dict(gap_id=t['gap_id'],outcome='added' if actual else 'not_required',
                             asset_ids=['CHR_002','LOOK_SCHOOL'] if actual else [],
                             reason='年龄必须符合原稿',evidence=[{'source_ref':'EP001:P000004'}]))
        return src,st,req,rows,prior,[new,school]

    def test_age_decision_survives_scene_followup_and_picks_the_verified_face_only(self):
        src,st,req,rows,prior,added=self._age_case()
        catalog=prior+added
        result=gaps.apply(req,rows,dict(existing_updates=[],new_assets=added),catalog,st)
        self.assertEqual(result['ready_scenes'],{'EP001':['S1']})
        frozen=freeze_catalog(catalog,[src])
        follow=catalog_followups(st,frozen,['EP001'], ready_scenes=result['ready_scenes'],
                                 scene_decisions=result['scene_decisions'])
        context=followup_context(frozen,[src],follow)
        decisions=context['episodes'][0]['verified_gap_results']
        replacement,=[r['verified_age_replacement'] for r in decisions if r.get('verified_age_replacement')]
        self.assertEqual(replacement,dict(retired_person_ref='CHR_001',visual_person_ref='CHR_002',
                                        visual_look_ref='LOOK_SCHOOL',visual_age_years=8))
        submitted=relationships_request(frozen,[src],follow)
        self.assertIn('verified_age_replacement',submitted['system'])
        self.assertNotIn('inline_flashback_boundaries',submitted['payload'])
        for look, expected in [('LOOK_SCHOOL',['CHR_002']),('LOOK_YOUNG',['CHR_001','CHR_002'])]:
            rel=deepcopy(st['batches'][0]['relationships'])
            entry=rel['episodes']['EP001']
            entry['unresolved']=[]
            scene=entry['scenes'][0]
            scene['people'].append(dict(person_ref='CHR_002',presence_type='visible',look_refs=[look]))
            relationship_gap_projection.apply(rel,[src],catalog,context)
            self.assertEqual([row['person_ref'] for row in scene['people']],expected)
            if look=='LOOK_SCHOOL':
                from backend.source_content import source_speaker_bindings
                source_speaker_bindings(rel,[src],catalog)
                self.assertFalse(entry['unresolved'])
                matches=[row for row in scene['catalog_review_bindings']
                         if 'P000005' in row.get('source_paragraph_ids',[])]
                # The speech lock records identity. Only the on-camera row selects the image.
                self.assertEqual([(row['asset_ids'],row['resolution']) for row in matches],
                                 [(['CHR_002'],'visual_person')])
                self.assertEqual([(p['person_ref'],p['look_refs']) for p in scene['people']],
                                 [('CHR_002',['LOOK_SCHOOL'])])

    def test_age_swap_needs_matching_parent_form_age_and_same_scene(self):
        src,st,req,rows,prior,added=self._age_case()
        wanted={t['gap_id']:t for t in req['payload']['gap_targets']}
        target,=[t for t in wanted.values() if t['kind']=='MISSING_LOOK']
        assets={a['asset_id']:a for a in prior+added}
        blocks=_source_blocks([src])
        for aid,key,value in [('CHR_002','source_character_ref','CHR_999'),
                              ('CHR_002','form_identity','chibi'),
                              ('LOOK_SCHOOL','visual_age','九岁'),
                              ('LOOK_SCHOOL','visual_age','5岁')]:
            incorrect=deepcopy(assets)
            incorrect[aid]['definition'][key]=value
            self.assertIsNone(gaps._outside_scene_age_form(target,rows,wanted,incorrect,blocks))
        self.assertIsNone(gaps._outside_scene_age_form({**target,'scene_id':'S2'},rows,wanted,assets,blocks))
        self.assertIsNone(gaps._outside_scene_age_form(target,[],wanted,assets,blocks))
