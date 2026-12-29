import copy
import unittest
from backend import assets,native,verbatim_draft,source_content as content
from backend.video_reference_binding import require_shot_images

class SourceContentTests(unittest.TestCase):
    def test_shared_voice_source_through_catalog_relationships_and_repair(self):
        from backend.catalog_repair import _current_coverage_issues
        from backend.missing_look import catalog_identity_review_hints
        from backend.planning import compact_sources
        from backend.planning_batches import catalog_request
        from production_source_projection import MARKED_DIALOGUE_POLICY

        text = ('第1集\n1-1 客厅 日 内\n财务（电话声）：核对过了。\n'
                '手机提示音（画外音）：转账到账。\n安娜（OS）：糟了。\n')
        draft = native.structure(text, source_projection=MARKED_DIALOGUE_POLICY)
        sources = compact_sources([{'episode_id': 'EP001', 'locked_version': 'v1', 'draft': draft}])
        blocks = sources[0]['draft']['blocks']
        phone, device, thought = [row for row in blocks if row['kind'] == 'dialogue']
        self.assertEqual([row['voice_source'] for row in (phone, device, thought)],
                         ['off_camera_person', 'device_voice', 'off_camera_person'])
        self.assertIn('转账到账。', device['text'])
        catalog = [{'asset_id': aid, 'asset_type': 'CHARACTER', 'name': name,
                    'definition': {'role_tier': 'ORDINARY', 'visual_reference_required': False}}
                   for aid, name in (('CHR_001', '财务'), ('CHR_002', '安娜'))]
        catalog.append({'asset_id': 'LOC_001', 'asset_type': 'LOCATION', 'name': '客厅',
                        'definition': {'usage_rules': {'episode_ids': ['EP001']}}})
        catalog[0]['evidence']=['EP001:'+phone['id']]
        request = catalog_request(sources, [])
        self.assertNotIn(device['speaker'], request['payload']['speaker_source_index'])
        self.assertIn(phone['speaker'], request['payload']['speaker_source_index'])
        for row in blocks:
            row.pop('voice_source', None)  # A pre-update persisted receipt.
        self.assertFalse(content.catalog_gaps(catalog, sources))
        self.assertFalse(content.wardrobe_candidates(catalog, set(), sources)[2])
        self.assertFalse(catalog_identity_review_hints(catalog, sources))
        old_gap = {'kind': 'MISSING_CHARACTER', 'source_evidence_ids': [device['id']]}
        scene = {'scene_id': 'EP001_S01', 'source_paragraph_ids': [row['id'] for row in blocks],
                 'location_refs': ['LOC_001'], 'people': []}
        entry = {'scenes': [scene], 'unresolved': [old_gap]}
        content.source_speaker_bindings({'episodes': {'EP001': entry}}, sources, catalog)
        self.assertEqual([(p['person_ref'], p['presence_type'], p['look_refs']) for p in scene['people']],
                         [('CHR_001', 'offscreen', []), ('CHR_002', 'offscreen', [])])
        self.assertEqual([r['resolution'] for r in scene['catalog_review_bindings']], ['voice_only', 'voice_only'])
        self.assertEqual(entry['unresolved'], [])
        later_scene = {'scene_id': 'EP001_S02', 'source_paragraph_ids': [phone['id']],
                       'people': [{'person_ref': 'CHR_001', 'presence_type': 'visible',
                                   'look_refs': ['LOOK_001_A']}]}
        content.source_speaker_bindings({'episodes': {'EP001': {'scenes': [later_scene]}}}, sources, catalog)
        self.assertEqual(later_scene['people'][0]['look_refs'], ['LOOK_001_A'])
        self.assertEqual(later_scene['catalog_review_bindings'][0]['resolution'], 'voice_only')
        phone_gap = {'code': 'MISSING_LOOK', 'asset_id': 'CHR_001',
                     'source_evidence_ids': ['EP001:' + phone['id']]}
        device_gap = {'code': 'UNLINKED_SOURCE_SPEAKER', 'source_evidence_ids': ['EP001:' + device['id']]}
        real_gap = {'code': 'MISSING_LOCATION_SCOPE', 'source_evidence_ids': []}
        candidate = {'new_assets': catalog}
        self.assertEqual(_current_coverage_issues([phone_gap, device_gap, real_gap], candidate, sources), [real_gap])
        catalog[0]['definition']['visual_reference_required'] = True
        self.assertEqual(_current_coverage_issues([phone_gap], candidate, sources), [phone_gap])

    def test_prose_and_production_paths_preserve_content(self):
        original='第一集\r\n1-1 餐厅 夜 内\r\n小林说：“等等我。”\r\n阿乔回答：“好！”'
        source,prepared=verbatim_draft.prepare({'source_kind':'raw','text':original})
        self.assertEqual(source,original)
        words=[(u['speaker'],u['spoken_text']) for b in native.structure(prepared['draft_text'])['blocks'] for u in b.get('source_utterances',())]
        self.assertEqual(words,[('小林','等等我。'),('阿乔','好！')])
        draft=prepared['draft_text']
        self.assertEqual(verbatim_draft.prepare({'source_kind':'production_draft','text':draft})[1]['draft_text'],draft)

    def test_costume_counts(self):
        sources=[{'episode_id':'EP001','draft':{'blocks':[
            {'id':'P'+str(i),'speaker':str(i),'kind':'dialogue','text':str(i)+'：好。'} for i in range(3)]}}]
        rows=[]
        for i,(role,count) in enumerate((('LEAD',3),('IMPORTANT',3),('ORDINARY',2))):
            rows.append({'asset_id':'C'+str(i),'name':str(i),'asset_type':'CHARACTER','definition':{'role_tier':role,'visual_reference_required':True}})
            if role=='LEAD':rows[-1]['definition']['lead_role']='female_lead'
            rows.extend({'asset_type':'LOOK','asset_id':f'L{i}{j}','parent_asset_id':'C'+str(i),'definition':{'look_slot':str(j)}} for j in range(count))
        selected,audit,gaps=content.wardrobe_candidates(rows,{'L21'},sources)
        self.assertFalse(gaps)
        self.assertEqual([sum(a.get('parent_asset_id')=='C'+str(i) for a in selected) for i in range(3)],[3,3,2])
        self.assertIn('L21',{a['asset_id'] for a in selected})
        self.assertFalse(audit)
        _,_,gaps=content.wardrobe_candidates([a for a in selected if a['asset_id']!='L02'],set(),sources)
        self.assertEqual(gaps[0]['asset_id'],'C0')

    def test_same_room_different_time_and_structural_change(self):
        source=[{'episode_id':'EP001','draft':{'blocks':[{'id':'P1','kind':'scene','text':'1-1 餐厅 日 内'}]}}]
        def loc(aid,name):
            return {'asset_id':aid,'asset_type':'LOCATION','name':name,'definition':{'source_name':'餐厅','usage_rules':{'episode_ids':['EP001']}}}
        old=loc('L1','餐厅');catalog=[old,loc('L2','餐厅（夜景）'),loc('L3','火灾后坍塌的餐厅')]
        result,reused=content.consolidate_locations(catalog,{'L1'},source)
        self.assertEqual(reused,{'L2':'L1'})
        self.assertEqual([r['asset_id'] for r in result],['L1','L3'])
        self.assertEqual(content.physical_key('邮轮·餐厅·长桌区（内）'),content.physical_key('邮轮·餐厅'))
        self.assertNotEqual(content.physical_key('甲家·客厅'),content.physical_key('乙家·客厅'))
        recipe=assets.render_rules(old).lower();self.assertIn('bright, even',recipe);self.assertIn('no people',recipe)

    def test_scoped_unnamed_speaker_is_relayed_to_catalog_repair(self):
        from backend.planning_batches import relationship_reconcile_hints
        speakers=[{'asset_id':f'CHR_{i}','asset_type':'CHARACTER','name':f'旧场渔民{i}',
                   'definition':{'source_name':'渔民','usage_rules':{'episode_ids':[f'EP00{i}']}}}
                  for i in (1,2)]
        sources=[{'episode_id':'EP003','locked_version':'v1','draft':{'blocks':[
            {'id':'P000001','kind':'dialogue','speaker':'渔民','text':'渔民：第三道缝也透了！'}]}}]
        issues=content.catalog_gaps(speakers,sources)
        self.assertEqual([(issue['code'],issue['source_evidence_ids']) for issue in issues],
                         [('UNLINKED_SOURCE_SPEAKER',['EP003:P000001'])])
        scene={'scene_id':'S1','people':[],'source_paragraph_ids':['P000001']}
        relations={'episodes':{'EP003':{'scenes':[scene],'unresolved':[]}}}
        content.source_speaker_bindings(relations,sources,speakers)
        content.source_speaker_bindings(relations,sources,speakers)
        entry=relations['episodes']['EP003']
        self.assertEqual(scene['people'],[])
        self.assertEqual([(hint['kind'],hint['source_evidence_ids']) for hint in entry['unresolved']],
                         [('MISSING_CHARACTER',['P000001'])])
        hints=relationship_reconcile_hints({'frozen':{'catalog':speakers},
                'batches':[{'relationships':relations,'source_versions':{'EP003':'v1'}}]},['EP003'])
        self.assertEqual(hints[0]['source_linked_scenes'][0]['scene_id'],'S1')
        new={'asset_id':'CHR_3','asset_type':'CHARACTER','name':'凿船渔民','evidence':['EP003:P000001'],
             'definition':{'source_name':'渔民'}}
        look={'asset_id':'LOOK_3','asset_type':'LOOK','name':'凿船渔民造型','parent_asset_id':'CHR_3'}
        self.assertEqual(content.catalog_gaps([*speakers,new,look],sources),[])
        entry['unresolved']=[]
        content.source_speaker_bindings(relations,sources,[*speakers,new,look])
        self.assertEqual(scene['people'][0]['person_ref'],'CHR_3')

    def test_visible_dialogue_does_not_inherit_an_unconfirmed_phone_identity(self):
        sources=[{'episode_id':'EP002','draft':{'blocks':[
            {'id':'P000001','kind':'dialogue','speaker':'经办人员','text':'经办人员：记录核实了。'},
            {'id':'P000002','kind':'dialogue','speaker':'安娜','text':'安娜：我知道了。'},
        ]}}]
        phone={'asset_id':'CHR_025','asset_type':'CHARACTER','name':'经办人员',
               'definition':{'visual_reference_required':False},'evidence':['EP001:P000001']}
        official={'asset_id':'CHR_028','asset_type':'CHARACTER','name':'核查人员'}
        anna={'asset_id':'CHR_003','asset_type':'CHARACTER','name':'安娜'}
        existing={'person_ref':official['asset_id'],'presence_type':'visible','look_refs':['LOOK_028']}
        look={'asset_id':'LOOK_028','asset_type':'LOOK','parent_asset_id':official['asset_id']}
        catalog=[phone,official,anna,look]
        scene={'scene_id':'S1','people':[existing.copy()],'source_paragraph_ids':['P000001','P000002']}
        entry={'scenes':[scene],'unresolved':[]}
        relations={'episodes':{'EP002':entry}}
        self.assertEqual([row['source_name'] for row in content.catalog_gaps(catalog,sources)],['经办人员'])
        content.source_speaker_bindings(relations,sources,catalog)
        self.assertEqual(scene['people'],[existing])
        self.assertEqual([(row['kind'],row['source_evidence_ids']) for row in entry['unresolved']],
                         [('MISSING_CHARACTER',['P000001']),('MISSING_LOOK',['P000002'])])
        phone['evidence'].append('EP002:P000001')
        entry['unresolved']=[]
        content.source_speaker_bindings(relations,sources,catalog)
        self.assertEqual([row['kind'] for row in entry['unresolved']],['MISSING_LOOK','MISSING_LOOK'])
        self.assertIn('CHR_025',entry['unresolved'][0]['description'])

    def test_relationship_prop_repeat_is_a_lossless_normalization(self):
        from backend.planning import normalize_relationship_entries,validate_scene_prop_refs
        scene={'scene_id':'S1','people':[],'prop_refs':['PROP_1','PROP_1','PROP_2']}
        rel={'episodes':{'EP001':{'scenes':[scene],'unresolved':[]}}}
        result,audit=normalize_relationship_entries(rel)
        actual=result['episodes']['EP001']['scenes'][0]
        self.assertEqual(actual['prop_refs'],['PROP_1','PROP_2'])
        self.assertEqual(audit[0]['operation'],'deduplicate_prop_refs')
        self.assertEqual(scene['prop_refs'],['PROP_1','PROP_1','PROP_2'])
        with self.assertRaises(ValueError):
            validate_scene_prop_refs(actual,'EP001',{'PROP_1'},required=True)

    def test_scene_heading_preserves_anchored_secondary_actor_locations(self):
        def asset(aid,name,usage=None):
            return {'asset_id':aid,'asset_type':'LOCATION','name':name,
                    'definition':{'usage_rules':usage or {}}}
        catalog=[asset('LOC_HILL','东岛·坡顶'),asset('LOC_SEA','东岛·礁岸近海'),
                 asset('LOC_BOAT','东岛·随驾官船',{'episode_ids':['EP045'],'start_event':'官船到达'})]
        sources=[{'episode_id':'EP028','draft':{'blocks':[
            {'id':'P1','kind':'scene','location':'东岛·坡顶','text':'东岛·坡顶'},
            {'id':'P2','kind':'action','text':'渔民浮出水面。'},
            {'id':'P3','kind':'action','text':'哨兵扒着匪船船舷。'}]}}]
        scene={'scene_id':'S1','place':'东岛·坡顶和水面','source_paragraph_ids':['P1','P2','P3'],
               'location_refs':['LOC_HILL','LOC_SEA','LOC_BOAT'],
               'location_evidence':[{'location_ref':'LOC_SEA','source_evidence_ids':['P2']},
                                    {'location_ref':'LOC_BOAT','source_evidence_ids':['P3']}],
               'people':[{'person_ref':'CHR_1','location_refs':['LOC_SEA']},
                         {'person_ref':'CHR_2','location_refs':['LOC_BOAT']}]}
        rel={'episodes':{'EP028':{'scenes':[scene],'unresolved':[]}}}
        repairs=content.bind_source_places(rel,sources,catalog)
        self.assertEqual(scene['location_refs'],['LOC_HILL','LOC_SEA'])
        self.assertEqual(scene['people'][0]['location_refs'],['LOC_SEA'])
        self.assertEqual(scene['people'][1]['location_refs'],[])
        self.assertEqual(scene['location_evidence'],[{'location_ref':'LOC_SEA','source_evidence_ids':['P2']}])
        self.assertEqual(rel['episodes']['EP028']['unresolved'][0]['source_evidence_ids'],['P3'])
        self.assertEqual(repairs[0]['unconfirmed_location_refs'],['LOC_BOAT'])

    def test_explicit_listener_and_final_physical_image(self):
        payload={'person_roster':[{'person_ref':'B','name':'小蓝'}],'source_units':[{'paragraph_id':'P','text':'小青（对小蓝）：等等。'}],
                 'required_dialogue':[{'turn_ref':'T','source_paragraph_id':'P','text':'等等。'}]}
        content.prepare_listeners(payload);self.assertEqual(payload['required_dialogue'][0]['source_listener'],{'person_ref':'B'})
        shot={'dialogue':[{'turn_ref':'T','addressee_ref':'X'}],'visible_characters':[{'binding_ref':'b'}]}
        self.assertEqual(len(content.bind_listeners({'segments':[{'shots':[shot]}]},payload)),1)
        self.assertEqual(shot['dialogue'][0]['addressee_ref'],'B')
        with self.assertRaisesRegex(ValueError,'L'):
            require_shot_images({'shots':[shot]},[],[{'binding_ref':'b','person_ref':'A','look_ref':'L'}],
                {'A':{'asset_type':'CHARACTER','definition':{'role_tier':'ORDINARY'}}})
