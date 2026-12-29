import copy,json,unittest
from backend import native  # Initialize the vendored storyboard modules for repair replay.
from backend.storyboard_repair import GENERAL_CONTRACT, build, independent_reference_issues, merge, repeated_scene_cast_conflict
from backend.scene_reference_integrity import CONTRACT
from storyboard_v4_wire import _arr, _obj

class RepairCollectionTests(unittest.TestCase):
 def test_all_shots_and_locked_looks_reported_without_mutation(self):
  request={'scene_reference_contract':CONTRACT,'payload':{
   'source_units':[{'paragraph_id':'P1','kind':'action','text':'甲进门。'}],
   'source_scene_roster':[{'scene_ref':'LOC1','location_asset_ids':['LOC1'],'source_paragraph_ids':['P1']}],
   'issued_scene_evidence':{'locations':{},'times':[{'from_ref':'P1','through_ref':'P1','time':'night'}]},
   'visual_binding_directory':[{'binding_ref':'BIND_A','person_ref':'CHR1','look_ref':'LOOK_BAD'}],
   'formal_scene_relationships':{'episode':{'scenes':[{'scene_id':'S1','source_paragraph_ids':['P1'],'people':[{'person_ref':'CHR1','look_refs':['LOOK_OK']}]}]}}}}
  shot={'scene_ref':'LOC1','source_paragraph_ids':['P1'],'director_plan':'白天，甲进门。','visible_characters':[{'binding_ref':'BIND_A'}]}
  candidate={'segments':[{'segment':{'shots':[copy.deepcopy(shot)]}},{'segment':{'shots':[copy.deepcopy(shot)]}}]}
  before=copy.deepcopy((candidate,request));rows=independent_reference_issues(candidate,request)
  self.assertEqual({x['segment_index'] for x in rows if x['code']=='SCENE_REFERENCE'},{0,1})
  self.assertEqual({x['segment_index'] for x in rows if x['code']=='SCENE_LOOK_REFERENCE'},{0,1})
  self.assertIn('第2段第1镜',next(x['detail'] for x in rows if x['code']=='SCENE_REFERENCE' and x['segment_index']==1))
  self.assertEqual((candidate,request),before)

 def test_repair_round_trip_for_nonvisual_outside_cast_and_outside_scene_prop(self):
  string={'type':'string'}
  number={'type':'number'}
  shot_schema=_obj({'start':number,'end':number,'source_paragraph_ids':_arr(string),
                    'dialogue':_arr(string),'visible_characters':_arr(_obj({'binding_ref':string})),
                    'prop_refs':_arr(string)})
  segment_schema=_obj({'segment':_obj({'duration':number,'shots':_arr(shot_schema)})})
  schema=_obj({'episode_id':string,'done':{'type':'boolean'},'segments':_arr(segment_schema)})
  request={'system':'fixture','payload':{
   'respect_nonvisual_presence':True,'locked_scene_cast_ids':['S1'],
   'source_units':[{'paragraph_id':'P1','kind':'action','text':'甲关上门。'}],
   'visual_binding_directory':[
    {'binding_ref':'BIND_A','person_ref':'CHR_A','look_ref':'LOOK_A'},
    {'binding_ref':'BIND_B','person_ref':'CHR_B','look_ref':'LOOK_B'}],
   'formal_scene_relationships':{'episode':{'scenes':[{
    'scene_id':'S1','source_paragraph_ids':['P1'],'prop_refs':['PROP_A'],
    'people':[{'person_ref':'CHR_A','presence_type':'offscreen','look_refs':[]}]},
    {'scene_id':'S2','source_paragraph_ids':['P2'],'prop_refs':['PROP_B'],'people':[]}]}}},
   'response_format':{'json_schema':{'schema':schema}}}
  root={'episode_id':'EP001','done':True}
  shot={'start':0,'end':10,'source_paragraph_ids':['P1'],'dialogue':[],'prop_refs':['PROP_B'],
        'visible_characters':[{'binding_ref':'BIND_A'},{'binding_ref':'BIND_B'}]}
  candidate={**root,'segments':[{'segment':{'duration':10,'shots':[shot]}}]}
  repair=build(request,json.dumps(candidate))
  self.assertEqual(repair['patch_contract'],GENERAL_CONTRACT)
  self.assertIn('binding_refs from that scene',repair['system'])
  original_person=request['payload']['formal_scene_relationships']['episode']['scenes'][0]['people'][0]
  repair_person=repair['payload']['formal_scene_relationships']['episode']['scenes'][0]['people'][0]
  self.assertEqual(repair_person,{**original_person,'binding_refs':[]})
  self.assertNotIn('binding_refs', original_person)
  issues=repair['payload']['technical_issues']
  self.assertTrue(any(row.get('nonvisual_presence') and '画外发声' in row['detail'] for row in issues))
  self.assertTrue(any(row.get('outside_scene_cast') and '不在场次' in row['detail'] for row in issues))
  prop_issue,=[row for row in issues if row['code']=='SCENE_PROP_REFERENCE']
  self.assertEqual((prop_issue['prop_ref'],prop_issue['locked_prop_refs']),('PROP_B',['PROP_A']))
  replacement={'segment':{'duration':10,'shots':[{**shot,'visible_characters':[],'prop_refs':[]}]}}
  repaired=merge(repair,json.dumps({'root_fields':root,'operations':[
   {'start_index':0,'delete_count':1,'replacement':[replacement]}]}))
  self.assertEqual(independent_reference_issues(repaired,request),[])
  shot['visible_characters']=[{'binding_ref':'BIND_B'}]
  shot['prop_refs']=[]
  cast_repair=build(request,json.dumps(candidate),'此前对白不完整')
  self.assertEqual(cast_repair['patch_contract'],GENERAL_CONTRACT)
  self.assertEqual([issue['code'] for issue in cast_repair['payload']['technical_issues']],['SCENE_CAST_REFERENCE'])

 def test_repeat_of_only_the_same_cast_conflict_points_to_scene_relationships(self):
  row={'outside_scene_cast':True,'scene_id':'S1','person_ref':'CHR_A','shot_index':0,'detail':'确认场次关系'}
  repair={'patch_contract':GENERAL_CONTRACT,'payload':{'technical_issues':[row]}}
  repeat={'payload':{'technical_issues':[{**row,'shot_index':2}]}}
  self.assertEqual(repeated_scene_cast_conflict(repair,repeat),'确认场次关系')
  repeat['payload']['technical_issues'].append({'code':'SOURCE_REFERENCE'})
  self.assertIsNone(repeated_scene_cast_conflict(repair,repeat))
  repeat['payload']['technical_issues']=[{**row,'scene_id':'S2'}]
  self.assertIsNone(repeated_scene_cast_conflict(repair,repeat))
