"""Visual scope is separate from speech, historical continuity and asset ownership."""
import copy
import unittest

from backend import scene_cast_facts as facts
from backend import scene_reference_integrity as places
from backend import shot_identity, storyboard_expansion as expansion
from backend import storyboard_scene_scope as scopes
from backend import storyboard_reply_shape as shape


class CastProjection(unittest.TestCase):
    def setUp(self):
        self.scene=dict(scene_id='1-1',source_paragraph_ids=['P001','P002'],location_refs=['L1','L2'],
            prop_refs=[],location_evidence=[dict(location_ref='L2',source_evidence_ids=['P001'])],
            people=[dict(person_ref=ref,location_refs=[loc],presence_type=mode,look_refs=[ref+'_A'])
                    for ref,loc,mode in [('A','L1','visible'),('B','L2','visible'),
                                         ('C','L1','offscreen'),('D','L2','mentioned')]])
        self.payload=dict(locked_scene_cast_ids=['1-1'],
            source_scene_roster=[dict(scene_ref=loc,location_asset_ids=['L1','L2'],
                source_paragraph_ids=['P001','P002']) for loc in ['L1','L2']],
            source_units=[dict(paragraph_id='P001',kind='action',text='监控室的主屏幕正在回放门口的监控录像。'),
                          dict(paragraph_id='P002',kind='action',text='她坐在监视器前。')],
            visual_binding_directory=[dict(binding_ref='BIND_'+i,person_ref=i,look_ref=i+'_A') for i in 'ABCD'],
            issued_scene_evidence=dict(locations={'P001':'L1'},times=[]),
            formal_scene_relationships=dict(episode=dict(scenes=[self.scene])))
        self.req={scopes.KEY:scopes.CONTRACT,'payload':self.payload,'scene_reference_contract':places.CONTRACT}

    def test_explicit_empty_cast_cannot_fall_back_to_the_whole_series(self):
        self.scene['people']=[]
        self.payload.update(person_roster=[dict(person_ref='A')],asset_roster=[
            dict(asset_type='CHARACTER',asset_id='A'),dict(asset_type='LOOK',asset_id='A_A'),
            dict(asset_type='LOCATION',asset_id='L1')])
        self.assertEqual(scopes.project_cast(self.payload,set(),set()),set())
        self.assertEqual(self.payload['person_roster'],[])
        self.assertEqual([r['asset_id'] for r in self.payload['asset_roster']],['L1'])

    def test_partial_pair_in_a_continuous_detail_shot(self):
        self.scene['people'][1]['location_refs']=['L1','L2']
        self.payload.update(shot_identity_policy=shot_identity.POLICY,
            person_roster=[dict(person_ref=r,name='角色'+r) for r in 'ABC'])
        def direction(text,prev='AB',loc='L1',current='AB'):
            def shot(ids,plan,paragraph,location):
                return dict(visible_characters=[dict(binding_ref='BIND_'+x) for x in ids],
                       scene_ref=location,source_paragraph_ids=[paragraph],director_plan=plan,dialogue=[])
            first=shot(prev,'与'.join('PERSON('+x+')' for x in prev)+'相拥。','P001','L1')
            second=shot(current,text,'P002',loc)
            obj=dict(segments=[dict(shots=[first]),dict(shots=[second])])
            shot_identity.compile_plan(obj,self.req)
            self.assertEqual([a['binding_ref'] for a in second['visible_characters']],
                             ['BIND_'+x for x in current])
            return second['director_plan']
        framed='衣摆特写，画面上缘保留相拥身体一部分，明确两人没有分开。'
        self.assertIn('BIND_A与BIND_B相拥的身体',direction(framed))
        self.assertNotIn('BIND_',direction(framed,prev='A'))
        self.assertNotIn('BIND_',direction(framed,loc='L2'))
        self.assertNotIn('BIND_',direction(framed,current='AC'))
        self.assertNotIn('BIND_',direction('画面只保留两人的衣角，身体不入画。'))

    def test_only_the_visible_people_at_this_place(self):
        a,b=scopes.scopes(self.req)
        self.assertEqual((a['binding_refs'],b['binding_refs']),(['BIND_A'],['BIND_B']))
        self.assertEqual(b['source_paragraph_ids'],['P001'])
        self.assertIsNone(scopes.choose_scope(dict(scene_ref='L2',source_paragraph_ids=['P002']),[a,b]))
        self.assertEqual(scopes.state_people(self.payload,a['binding_refs']+b['binding_refs']),{'A','B'})
        self.assertIsNone(scopes.state_people(self.payload,['MISSING']))

    def test_screen_room_and_recording_have_independent_evidence(self):
        shot=dict(scene_ref='L1',source_paragraph_ids=['P001'],director_plan='拍到监控室里的屏幕边框。')
        obj=dict(segments=[dict(shots=[shot])])
        places.check(obj,self.req)
        shot['scene_ref']='L2'
        with self.assertRaisesRegex(ValueError,'明确位置'):places.check(obj,self.req)
        shot['director_plan']='直接切入主屏正在播的录像内容。'
        places.check(obj,self.req)
        self.scene['location_evidence']=[]
        with self.assertRaisesRegex(ValueError,'明确位置'):places.check(obj,self.req)
        self.scene.update(location_refs=['L1','L2','L3'],location_evidence=[
            dict(location_ref=loc,source_evidence_ids=['P001']) for loc in ('L2','L3')])
        with self.assertRaisesRegex(ValueError,'明确位置'):places.check(obj,self.req)

    def test_repair_uses_the_camera_of_the_recorded_subject_only(self):
        for p in self.scene['people']:
            p['binding_refs']=['BIND_'+p['person_ref']]
        shot=dict(scene_ref='L2',source_paragraph_ids=['P001'],description='回放里，来客离开。',
                  director_plan='呈现主屏上的监控回放内容，从走廊探头向下拍。',
                  visible_characters=[dict(binding_ref='BIND_B')])
        obj=dict(segments=[dict(shots=[shot])])
        places.check(obj,self.req)
        shot['description']='背影穿过走廊。'
        places.check(obj,self.req)
        shot['scene_ref']='L1'
        with self.assertRaisesRegex(ValueError,'明确位置'):places.check(obj,self.req)
        shot['scene_ref']='L2'
        for refs in ([],['A'],['A','B'],['C'],['D']):
            shot['visible_characters']=[dict(binding_ref='BIND_'+r) for r in refs]
            with self.assertRaisesRegex(ValueError,'明确位置'):places.check(obj,self.req)
        shot['visible_characters']=[dict(binding_ref='BIND_B')]
        shot['director_plan']='现场控制台旁的人抬头看向回放。'
        with self.assertRaisesRegex(ValueError,'明确位置'):places.check(obj,self.req)

    def test_frozen_roster_excludes_unrelated_homonyms_but_keeps_voices(self):
        pl=self.payload
        pl.update(person_roster=[dict(person_ref=i,name='来客',owned_look_refs=[i+'_A']) for i in 'ABCDEFX'],
                  asset_roster=[dict(asset_type=k,asset_id=i+suffix)
                                for k,suffix in [('CHARACTER',''),('LOOK','_A')] for i in 'ABCDEFX'],
                  fixed_group_visual_references=[dict(character_id='X',look_id='X_A',members=[])],
                  required_dialogue=[dict(speaker_ref='E',source_listener={'person_ref':'F'},text='来客')],
                  locked_appearance_descriptions=[dict(binding_ref='BIND_A'),dict(binding_ref='BIND_X')])
        payload=copy.deepcopy(pl)
        ids=scopes.project_cast(payload,{'BIND_A','BIND_B'},{'A','B'})
        self.assertEqual(ids,set('ABCDEF'))
        self.assertEqual({s['person_ref'] for s in payload['person_roster']},ids)
        self.assertEqual({s['asset_id'] for s in payload['asset_roster']},ids|{'A_A','B_A'})
        self.assertEqual(payload['fixed_group_visual_references'],[])
        self.assertEqual(payload['locked_appearance_descriptions'],[dict(binding_ref='BIND_A')])
        self.assertEqual(payload['required_dialogue'],pl['required_dialogue'])
        self.assertEqual(len(pl['asset_roster']),14)
        pl['locked_scene_cast_ids']=[]
        before=copy.deepcopy(pl)
        self.assertIsNone(scopes.project_cast(pl,set(),set()))
        self.assertEqual(before,pl)

    def test_state_schema_narrows_but_does_not_add_a_character(self):
        array={'items':{'properties':{'person_ref':{'type':'string','enum':['A','D']}}}}
        fields={'person_states':array}
        scopes.restrict_state_schema(fields,{'A','B'})
        self.assertEqual(array['items']['properties']['person_ref']['enum'],['A'])
        scopes.restrict_state_schema(fields,set())
        self.assertEqual(array['maxItems'],0)

    def test_shot_repair_keeps_offscreen_voice_and_removes_other_shots_pictures(self):
        shared=self.payload['visual_binding_directory']+[dict(turn_ref='T',speaker_ref='C')]
        saved=dict(person_states=[dict(person_ref=i) for i in 'ABC'])
        seg=dict(plan=dict(end_state=saved),previous_end_state=saved,dialogue_refs=[4],
                 bindings_refs=[0,1],appearance_candidates_refs=[0,1],
                 locked_appearance_descriptions_refs=[0,1],repair_shot_keys=['1'],asset_ids=['A_A','B_A','L'])
        item=copy.deepcopy(seg)
        expansion._scope_visual_context(item,dict(shared_context_entries=shared),[dict(visible_characters=[dict(binding_ref='BIND_A')])])
        self.assertEqual(item['previous_end_state']['person_states'],[dict(person_ref='A')])
        self.assertEqual(item['plan']['end_state']['person_states'],[dict(person_ref='A')])
        self.assertEqual(item['bindings_refs'],[0])
        self.assertEqual(item['appearance_candidates_refs'],[0])
        self.assertEqual(item['locked_appearance_descriptions_refs'],[0])
        self.assertEqual(item['asset_ids'],['A_A','L'])
        self.assertEqual(shared[item['dialogue_refs'][0]]['speaker_ref'],'C')
        self.assertEqual(len(saved['person_states']),3)

    def test_qualified_group_order_does_not_require_adding_a_face(self):
        payload=dict(person_roster=[dict(person_ref=ref,name=name,names_and_aliases=[name,'保镖'])
            for ref,name in [('G','随行保镖群像'),('P','保镖（站在门口）'),('Q','保镖（站在窗边）')]],
            asset_roster=[dict(asset_id='G',asset_type='CHARACTER',definition={'crowd_reference':True})])
        visible={'T'}
        def norm(text):
            return shot_identity.normalize_roster_names(text,payload,scene_scope={'G','P','Q','T'},
                                                        visible=visible,speaking_people={'T'})
        self.assertIn('PERSON(G)',norm('对随行保镖下令。'))
        self.assertEqual(visible,{'T'})
        for ambiguous in ('对保镖下令。','对其中一名保镖下令。','随行保镖从窗边走来。'):
            with self.assertRaises(ValueError):norm(ambiguous)

    def test_counted_label_cannot_import_another_scenes_crowd(self):
        p=dict(person_roster=[dict(person_ref=i,name=i,names_and_aliases=aliases)
                 for i,aliases in [('A',['保镖']),('B',['两名保镖']),('C',['两名保镖'])]],
               asset_roster=[dict(asset_id='A',asset_type='CHARACTER',definition={'crowd_reference':True})])
        def norm(s,visible):
            return shot_identity.normalize_roster_names(s,p,scene_scope={'A'},visible=visible,
                location_people={'A'},source_actions=['门口两名保镖站在她两边。'])
        self.assertEqual(norm('两名保镖站定。两名PERSON(A)分列左右。',{'A'}),'两名PERSON(A)站定。两名PERSON(A)分列左右。')
        self.assertEqual(norm('两名保镖站定。PERSON(A)中的两位分列左右。',{'A'}),'两名PERSON(A)站定。PERSON(A)中的两位分列左右。')
        with self.assertRaises(ValueError):norm('两名保镖站定。',set())

    def test_off_camera_order_needs_same_recipient_in_source_and_plan(self):
        p=dict(person_roster=[dict(person_ref=i,name=i,names_and_aliases=['手下']) for i in ('B','C')]+[
            dict(person_ref='A',name='场地安保',names_and_aliases=['安保'])])
        source='他冲门外待命的手下发出低沉的怒吼。'
        shot=source+'他冲门外待命的PERSON(A)低吼发令。'
        def norm(text,visible):
            return shot_identity.normalize_roster_names(text,p,scene_scope={'A'},visible=visible,
                                                        source_actions=[source])
        self.assertEqual(norm(shot,set()).count('PERSON(A)'),2)
        for text,cast in ((source,set()),(shot,{'A'}),(shot.replace('门外待命的PERSON','窗外待命的PERSON'),set())):
            with self.assertRaises(ValueError):norm(text,cast)

    def test_group_and_single_rendering_follow_current_image_role(self):
        from backend.video_six_fields import look_subject,segment_constraints
        from backend.video_model_prompt import _picture_cast
        portraits=[dict(asset_type='LOOK',cast_mode='single'),dict(asset_type='LOOK',cast_mode='crowd'),
                   dict(asset_type='LOOK',shared_group_image=True,cast_mode='fixed',group_size=2)]
        wire=dict(segment=dict(shots=[]),image_directory=portraits)
        self.assertIn('one character',_picture_cast(wire,'1'))
        self.assertIn('crowd style',_picture_cast(wire,'2'))
        self.assertIn('2 distinct members',_picture_cast(wire,'3'))
        self.assertNotIn('one character',look_subject({'shared_group_image':True,'cast_mode':'single'}))
        rules=' '.join(segment_constraints(wire))
        self.assertIn('scripted number',rules)
        self.assertIn('within that group only once',rules)
        self.assertIn('计入总数',scopes.CAST_SCOPE_RULE)
        self.assertIn('in the stated total',expansion.current_continuity_instructions(''))
        wire['image_directory']=portraits[:1]
        self.assertNotIn('within that group', ' '.join(segment_constraints(wire)))
        self.assertIn('Multiple views',rules)
        wire['image_directory']=[]
        self.assertNotIn('Multiple views',' '.join(segment_constraints(wire)))

    def test_closing_pose_retains_details_without_additional_people(self):
        state=dict(people=[dict(person_ref='A',position='门前',posture='站立',state='拿着信',gaze='窗外')],
                   lighting='day',props=[])
        seg=dict(end_state=state,first_shot=dict(shot_scale='中广景',description='门前'),following_shots=[])
        root=dict(episode_id='EP001',done=True,segments=[dict(segment=seg)],appearance_candidates=[])
        shape.normalize(root,{'storyboard_inline_cuts':True,'payload':{}})
        self.assertEqual(state['person_states'][0]['pose'],'站立。拿着信')
        self.assertEqual(seg['first_shot']['shot_scale'],'wide')

    def test_reveal_requires_single_independent_positive_action(self):
        def test(kind='action',text='迎面走来的男人——陈文。',desc='沿用陈文身份',other_speaks=False):
            assets={ref:dict(asset_type='CHARACTER',name=name,evidence=['EP001:P001','EP002:P001'],
                            definition=dict(visual_form='adult',description=detail))
                    for ref,name,detail in [('X','男人',desc),('Y','陈文','')]}
            blocks={'EP001':{'P001':dict(id='P001',kind='action',text='男人站在门口。'),
                             'P002':dict(id='P002',kind='dialogue',speaker='男人')},
                    'EP002':{'P001':dict(id='P001',kind=kind,text=text)}}
            scene=copy.deepcopy(self.scene)
            scene['people']=[dict(person_ref=i,presence_type='visible',presence_rule='visible',
                                  location_refs=['L1'],look_refs=[i+'_A']) for i in 'XY']
            b=dict(asset_ids=['X'],resolution='visual_person',source_name='男人',source_paragraph_ids=['P002'])
            scene['catalog_review_bindings']=[b]
            if other_speaks:scene['catalog_review_bindings'].append(dict(asset_ids=['Y']))
            rel={'episodes':{'EP001':dict(scenes=[scene])}}
            audit=facts.consolidate_revealed_roles(rel,assets,blocks)
            self.assertFalse(facts.consolidate_revealed_roles(rel,assets,blocks))
            return len(audit),len(scene['people']),b['asset_ids']
        self.assertEqual(test(),(1,1,['Y']))
        for case in (dict(kind='dialogue'),dict(text='她以为那个男人就是陈文。'),dict(other_speaks=True),dict(desc='不沿用陈文身份')):
            self.assertEqual(test(**case),(0,2,['X']))
