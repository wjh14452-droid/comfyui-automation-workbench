import copy,unittest
from backend.engine import Engine
from backend.scene_look_integrity import check,issues,resolve_locked_looks
from backend.shot_identity import POLICY

class SceneLookIntegrity(unittest.TestCase):
 def setUp(self):
  self.req={'payload':{'visual_binding_directory':[{'binding_ref':'BIND_A','person_ref':'CHR_1','look_ref':'LOOK_A'},{'binding_ref':'BIND_B','person_ref':'CHR_1','look_ref':'LOOK_B'}],
    'formal_scene_relationships':{'episode':{'scenes':[{'scene_id':'S1','source_paragraph_ids':['P1','P2'],'people':[{'person_ref':'CHR_1','look_refs':['LOOK_B']}]},
    {'scene_id':'S2','source_paragraph_ids':['P3'],'people':[{'person_ref':'CHR_1','look_refs':['LOOK_A']}] }]}}}}
  self.obj={'segments':[{'segment':{'shots':[{'source_paragraph_ids':['P1','P2'],'visible_characters':[{'binding_ref':'BIND_A'}]}]}}]}
 def test_locked_scene_mismatch_is_reported(self):
  x=issues(self.obj,self.req);self.assertEqual(len(x),1);self.assertEqual(x[0]['locked_look_refs'],['LOOK_B'])
  with self.assertRaisesRegex(ValueError,'场次造型绑定冲突'):check(self.obj,self.req)
 def test_matching_scene_is_valid(self):
  self.obj['segments'][0]['segment']['shots'][0]['visible_characters'][0]['binding_ref']='BIND_B';check(self.obj,self.req)
 def test_acceptance_uses_existing_scene_look_before_compiling_shot_identity(self):
  p=self.req['payload'];p['shot_identity_policy']=POLICY
  p['formal_scene_relationships']['episode']['scenes'][0]['people'][0]['binding_refs']=['BIND_B']
  p['required_dialogue']=[{'turn_ref':'D1','char_length':3,'text':'你好。','speaker_ref':'CHR_1','voice_mode':'spoken'}]
  dialogue=[{'turn_ref':'D1','part_start':0,'part_end':3,'delivery':'source','start':0.5,'end':2}]
  shot=self.obj['segments'][0]['segment']['shots'][0]
  shot.update(start=0,end=10,dialogue=copy.deepcopy(dialogue),director_plan='PERSON(CHR_1)走进门。')
  job={'request':self.req};before=copy.deepcopy(self.req)
  Engine.__new__(Engine)._reference_check(self.obj,job)
  self.assertEqual(shot['director_plan'],'BIND_B走进门。')
  self.assertEqual(shot['visible_characters'],[{'binding_ref':'BIND_B'}])
  self.assertEqual(shot['dialogue'],dialogue)
  self.assertEqual(self.req,before)
  self.assertEqual(job['artifacts']['scene_look_normalizations'][0]['scene_id'],'S1')

 def test_look_resolution_never_changes_uncertain_or_different_identities(self):
  p=self.req['payload'];p.update(shot_identity_policy=POLICY,locked_scene_cast_ids=['S1','S2'])
  person=p['formal_scene_relationships']['episode']['scenes'][0]['people'][0]
  person['binding_refs']=['BIND_B']
  shot=self.obj['segments'][0]['segment']['shots'][0]
  shot['source_paragraph_ids']=['P1','P3']
  self.assertEqual(resolve_locked_looks(self.obj,self.req),[])
  shot['source_paragraph_ids']=['P1']
  p['visual_binding_directory'][1]['person_ref']='OTHER_PERSON'
  self.assertEqual(resolve_locked_looks(self.obj,self.req),[])
  p['visual_binding_directory'][1]['person_ref']='CHR_1'
  person['look_refs'].append('LOOK_C')
  self.assertEqual(resolve_locked_looks(self.obj,self.req),[])
  shot['source_paragraph_ids']=['P3']
  p['formal_scene_relationships']['episode']['scenes'][1]['people']=[]
  self.assertEqual(resolve_locked_looks(self.obj,self.req),[])
  self.assertTrue(issues(self.obj,self.req)[0]['outside_scene_cast'])
 def test_ambiguous_and_unlocked_cases_are_not_guessed(self):
  shot=self.obj['segments'][0]['segment']['shots'][0]
  for ids in (['P2','P3'],['unknown'],[]):
   shot['source_paragraph_ids']=ids;self.assertEqual(issues(self.obj,self.req),[])
  shot['source_paragraph_ids']=['P1'];r=copy.deepcopy(self.req);r['payload']['formal_scene_relationships']['episode']['scenes'][0]['people'][0]['look_refs']=[]
  self.assertEqual(issues(self.obj,r),[])
 def test_multiple_locked_looks_and_legacy_are_allowed(self):
  self.req['payload']['formal_scene_relationships']['episode']['scenes'][0]['people'][0]['look_refs'].append('LOOK_A');check(self.obj,self.req)
  self.assertEqual(issues(self.obj,{'payload':{}}),[])
 def test_name_in_dialogue_cannot_select_a_person_outside_the_current_cast(self):
  p=self.req['payload']
  p.update(respect_nonvisual_presence=True,locked_scene_cast_ids=['S1','S2'])
  p['visual_binding_directory'].append({'binding_ref':'BIND_C','person_ref':'CHR_2','look_ref':'LOOK_C'})
  p['formal_scene_relationships']['episode']['scenes'][1]['people'].append({'person_ref':'CHR_2','look_refs':['LOOK_C']})
  p['nonvisual_scene_people']=[{'scene_id':'S1','people':[{'person_ref':'CHR_2','presence_type':'mentioned'}]}]
  shot=self.obj['segments'][0]['segment']['shots'][0]
  shot['visible_characters']=[{'binding_ref':'BIND_C'}]
  with self.assertRaisesRegex(ValueError,'仅被提及'):check(self.obj,self.req)
  p['nonvisual_scene_people']=[]
  with self.assertRaisesRegex(ValueError,'不在场次'):check(self.obj,self.req)
  shot['source_paragraph_ids']=['P3']
  check(self.obj,self.req)

 def test_selected_location_resolves_cast_and_look_across_adjacent_source_spans(self):
  p=self.req['payload']
  scenes=p['formal_scene_relationships']['episode']['scenes']
  scenes[0]['location_refs']=['LOC_A']
  scenes[1]['location_refs']=['LOC_B']
  shot=self.obj['segments'][0]['segment']['shots'][0]
  shot.update(source_paragraph_ids=['P2','P3'],scene_ref='LOC_A')
  with self.assertRaisesRegex(ValueError,'场次造型绑定冲突'):check(self.obj,self.req)
  shot['scene_ref']='LOC_B'
  check(self.obj,self.req)
  scenes[0]['location_refs'].append('LOC_B')
  self.assertEqual(issues(self.obj,self.req),[])

 def test_same_location_requires_crowd_to_be_locked_in_the_current_scene(self):
  payload=self.req['payload']
  payload.update(locked_scene_cast_ids=['S1','S2'],respect_nonvisual_presence=True)
  payload['visual_binding_directory'].append({'binding_ref':'BIND_GROUP','person_ref':'CHR_GROUP','look_ref':'LOOK_GROUP'})
  first,second=payload['formal_scene_relationships']['episode']['scenes']
  first.update(location_refs=['LOC_A'])
  second.update(location_refs=['LOC_A'])
  crowd={'person_ref':'CHR_GROUP','look_refs':['LOOK_GROUP'],'presence_type':'visible'}
  first['people'].append(crowd)
  shot=self.obj['segments'][0]['segment']['shots'][0]
  shot.update(source_paragraph_ids=['P3'],scene_ref='LOC_A',visible_characters=[{'binding_ref':'BIND_GROUP'}])
  with self.assertRaisesRegex(ValueError,'不在场次S2的出镜表.*先在场次关系') as error:
   check(self.obj,self.req)
  self.assertNotIn('对白提名',str(error.exception))
  second['people'].append({**crowd,'presence_type':'mentioned','look_refs':[]})
  with self.assertRaisesRegex(ValueError,'仅被提及或画外发声'):check(self.obj,self.req)
  second['people'][-1]=crowd.copy()
  check(self.obj,self.req)

 def test_structured_nonvisual_people_cannot_bind_a_body_image(self):
  p=self.req['payload']
  p['respect_nonvisual_presence']=True
  person=p['formal_scene_relationships']['episode']['scenes'][0]['people'][0]
  person['look_refs']=[]
  for presence in ('mentioned','offscreen'):
   with self.subTest(presence=presence):
    person['presence_type']=presence
    with self.assertRaisesRegex(ValueError,'仅被提及或画外发声'):check(self.obj,self.req)

 def test_title_context_does_not_bypass_locked_look(self):
  self.req['payload']['source_units']=[{'paragraph_id':'TITLE','kind':'episode'}]
  self.obj['segments'][0]['segment']['shots'][0]['source_paragraph_ids'].append('TITLE')
  with self.assertRaisesRegex(ValueError,'场次造型绑定冲突'):check(self.obj,self.req)

 def test_character_id_fallback_does_not_bypass_locked_group_member_look(self):
  self.req['payload']['visual_binding_directory'][0].update(person_ref='MEMBER_1',character_id='CHR_1')
  with self.assertRaisesRegex(ValueError,'场次造型绑定冲突'):check(self.obj,self.req)

 def test_storyboard_acceptance_rejects_only_out_of_scene_props_when_scene_is_known(self):
  scenes=self.req['payload']['formal_scene_relationships']['episode']['scenes']
  scenes[0].update(location_refs=['LOC_A'],prop_refs=['PROP_A','PROP_SPARE'])
  scenes[1].update(location_refs=['LOC_B'],prop_refs=['PROP_B'])
  shot=self.obj['segments'][0]['segment']['shots'][0]
  shot.update(start=0,end=10,scene_ref='LOC_A',dialogue=[],visible_characters=[],prop_refs=['PROP_B'])
  engine=Engine.__new__(Engine)
  with self.assertRaisesRegex(ValueError,'场次道具绑定冲突.*PROP_B.*S1'):
   engine._reference_check(self.obj,{'request':self.req})
  shot['prop_refs']=['PROP_A']
  engine._reference_check(self.obj,{'request':self.req})
  shot['prop_refs']=[]
  engine._reference_check(self.obj,{'request':self.req})

  shot['prop_refs']=['PROP_B']
  scenes[0]['prop_refs']=[]
  with self.assertRaisesRegex(ValueError,'无道具图'):check(self.obj,self.req)
  shot['source_paragraph_ids']=['P2','unknown']
  check(self.obj,self.req)
  shot['source_paragraph_ids']=['P2','P3']
  scenes[1]['location_refs'].append('LOC_A')
  check(self.obj,self.req)
  shot['source_paragraph_ids']=['P2']
  scenes[0].pop('prop_refs')
  check(self.obj,self.req)

if __name__=='__main__':unittest.main()
