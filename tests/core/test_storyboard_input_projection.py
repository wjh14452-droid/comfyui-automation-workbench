import copy,unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from backend.storyboard_input_projection import (attach_scene_image_status, attach_scene_reference_plan,
    scene_reference_index, scope_bound_people, scope_bound_props)

class StoryboardInputProjection(unittest.TestCase):
 def setUp(self):
  self.p={'asset_roster':[{'asset_id':'CHR_1','asset_type':'CHARACTER'},{'asset_id':'CHR_2','asset_type':'CHARACTER'},
      {'asset_id':'LOOK_A','asset_type':'LOOK','parent_asset_id':'CHR_1'},{'asset_id':'LOOK_B','asset_type':'LOOK','parent_asset_id':'CHR_2'},
      {'asset_id':'PROP_X','asset_type':'PROP'}],
   'person_roster':[{'person_ref':'CHR_1','character_id':'CHR_1','name':'Alice','owned_look_refs':['LOOK_A']},
                    {'person_ref':'CHR_2','character_id':'CHR_2','name':'Bob','owned_look_refs':['LOOK_B']}],
   'visual_binding_directory':[{'binding_ref':'BIND_A','person_ref':'CHR_1','look_ref':'LOOK_A'}],
   'source_units':[{'text':'Alice picks up a phone.'}], 'required_dialogue':[{'speaker_ref':'CHR_1','text':'Hello.'}],
   'formal_scene_relationships':{'episode':{'scenes':[{'scene_id':'S','source_paragraph_ids':['P1'],
       'people':[{'person_ref':'CHR_1','look_refs':['LOOK_A']}]}], 'unresolved':[]}},'input_unresolved_hints':{'EP001':[]}}
 def test_bound_projection_keeps_source_dialogue_and_all_props(self):
  before=copy.deepcopy(self.p);out=scope_bound_people(self.p,'EP001')
  self.assertEqual(self.p,before);self.assertEqual([x['asset_id'] for x in out['asset_roster']],['CHR_1','LOOK_A','PROP_X'])
  for key in ('required_dialogue','source_units','visual_binding_directory','formal_scene_relationships'):
   self.assertEqual(out[key],before[key])
 def test_alias_or_offscreen_reference_preserves_identity(self):
  self.p['source_units'][0]['text']='Alice hears Bob from outside.'
  out=scope_bound_people(self.p,'EP001');self.assertEqual(len(out['person_roster']),2)
  self.assertIn('LOOK_B',{x['asset_id'] for x in out['asset_roster']})
  self.p['source_units'][0]['text']='Alice waits.';self.p['required_dialogue'].append({'speaker_ref':'CHR_2','text':'Hi'})
  self.assertEqual(len(scope_bound_people(self.p,'EP001')['person_roster']),2)
 def test_spoken_name_does_not_supply_cast_evidence(self):
  words='What did Bob do yesterday?'
  self.p['required_dialogue']=[{'speaker_ref':'CHR_1','source_paragraph_id':'P1','text':words}]
  for row in ({'kind':'dialogue','text':'Alice: '+words},
              {'kind':'action','text':'Alice lowers her phone. '+words}):
   self.p['source_units']=[{'paragraph_id':'P1',**row}]
   out=scope_bound_people(self.p,'EP001')
   self.assertEqual(out['source_units'],self.p['source_units'])
   self.assertEqual(out['required_dialogue'],self.p['required_dialogue'])
   self.assertNotIn('LOOK_B',{x['asset_id'] for x in out['asset_roster']})
 def test_uncertain_or_group_cases_are_not_pruned(self):
  for mutate in (lambda p:p['input_unresolved_hints'].update(EP001=['unknown']),
                 lambda p:p['asset_roster'].append({'asset_id':'GROUP_1','asset_type':'GROUP'}),
                 lambda p:p['formal_scene_relationships']['episode']['scenes'][0].update(source_paragraph_ids=[]),
                 lambda p:p.update(source_units=[]),
                 lambda p:p['visual_binding_directory'][0].update(look_ref='LOOK_MISSING')):
   case=copy.deepcopy(self.p);mutate(case);self.assertEqual(scope_bound_people(case,'EP001'),case)
 def test_all_scene_looks_are_retained(self):
  self.p['asset_roster'].append({'asset_id':'LOOK_C','asset_type':'LOOK','parent_asset_id':'CHR_1'})
  self.p['person_roster'][0]['owned_look_refs'].append('LOOK_C')
  self.p['formal_scene_relationships']['episode']['scenes'][0]['people'][0]['look_refs'].append('LOOK_C')
  out=scope_bound_people(self.p,'EP001');self.assertIn('LOOK_C',{a['asset_id'] for a in out['asset_roster']})
 def test_props_require_complete_scene_binding_and_keep_source_mentioned_objects(self):
  self.p['source_units'][0]['text']='Alice 拿起手机。'
  self.p['asset_roster'] += [
   {'asset_id':'PROP_PHONE','asset_type':'PROP','name':'卢卡斯的手机','definition':{'usage_rules':{'episode_ids':['EP002']}}},
   {'asset_id':'PROP_OLD','asset_type':'PROP','name':'酒杯','definition':{'usage_rules':{'episode_ids':['EP002']}}}]
  self.assertEqual(scope_bound_props(self.p,'EP001'),self.p)
  self.p['formal_scene_relationships']['episode']['scenes'][0]['prop_refs']=['PROP_X']
  out=scope_bound_props(self.p,'EP001');ids={x['asset_id'] for x in out['asset_roster']}
  self.assertIn('PROP_X',ids);self.assertIn('PROP_PHONE',ids);self.assertNotIn('PROP_OLD',ids)
  self.assertEqual(out['source_units'],self.p['source_units']);self.assertEqual(out['required_dialogue'],self.p['required_dialogue'])
 def test_invalid_or_unresolved_prop_binding_falls_back(self):
  self.p['formal_scene_relationships']['episode']['scenes'][0]['prop_refs']=['PROP_UNKNOWN']
  self.assertEqual(scope_bound_props(self.p,'EP001'),self.p)
  self.p['formal_scene_relationships']['episode']['scenes'][0]['prop_refs']=[];self.p['input_unresolved_hints']['EP001']=['待确认']
  self.assertEqual(scope_bound_props(self.p,'EP001'),self.p)


class SceneReferencePlanTests(unittest.TestCase):
 def setUp(self):
  self.project = {'id': 'P', 'assets': [
   {'asset_id': 'A', 'asset_type': 'CHARACTER'}, {'asset_id': 'B', 'asset_type': 'CHARACTER'},
   {'asset_id': 'G', 'asset_type': 'CHARACTER'}, {'asset_id': 'LOOK_A1', 'asset_type': 'LOOK', 'parent_asset_id': 'A'},
   {'asset_id': 'LOOK_A2', 'asset_type': 'LOOK', 'parent_asset_id': 'A'},
   {'asset_id': 'LOOK_B', 'asset_type': 'LOOK', 'parent_asset_id': 'B'},
   {'asset_id': 'LOOK_GROUP', 'asset_type': 'LOOK', 'parent_asset_id': 'G',
    'definition': {'group_vehicle_asset_policy': 'FIXED_GROUP_AND_VEHICLE_LOCATION_V1',
                   'group_visual_policy': {'policy': 'FIXED_GROUP_AND_VEHICLE_LOCATION_V1',
                                           'only_group_reference': True, 'member_count': 2,
                                           'members': [{'character_ref': 'A'}, {'character_ref': 'B'}]}}},
   {'asset_id': 'LOC_A', 'asset_type': 'LOCATION'}, {'asset_id': 'LOC_B', 'asset_type': 'LOCATION'},
   {'asset_id': 'PROP_A', 'asset_type': 'PROP'}, {'asset_id': 'PROP_UNBOUND', 'asset_type': 'PROP'}],
   'relationships': {'episodes': {
    'EP001': {'scenes': [
     {'scene_id': 'S1', 'source_paragraph_ids': ['P1'], 'location_refs': ['LOC_A'],
      'prop_refs': ['PROP_A', 'LOC_B'],
      'people': [{'person_ref': 'A', 'presence_type': 'visible', 'look_refs': ['LOOK_A1', 'LOOK_B']},
                 {'person_ref': 'B', 'presence_type': 'offscreen', 'look_refs': ['LOOK_B']}]},
     {'scene_id': 'S2', 'source_paragraph_ids': ['P2'], 'location_refs': ['LOC_B'],
      'people': [{'person_ref': 'A', 'look_refs': ['LOOK_A2', 'LOOK_GROUP']},
                 {'person_ref': 'B', 'presence_type': 'visible', 'look_refs': ['LOOK_GROUP']}]}]},
    'EP002': {'scenes': [{'scene_id': 'S1', 'location_refs': ['LOC_A'], 'people': []}]},
    'EP003': {'scenes': None}}}}

 def test_index_tracks_two_scene_looks_group_single_use_and_relation_edits(self):
  index = scene_reference_index(self.project)
  scene1, scene2 = index['episodes']['EP001']['scenes']
  self.assertEqual(scene1['people'], [{'person_ref': 'A', 'look_refs': ['LOOK_A1']}])
  self.assertEqual(scene1['prop_refs'], ['PROP_A'])
  self.assertEqual(scene1['voice_refs'], ['B'])
  self.assertEqual(scene2['people'], [{'person_ref': 'A', 'look_refs': ['LOOK_A2', 'LOOK_GROUP']},
                                    {'person_ref': 'B', 'look_refs': ['LOOK_GROUP']}])
  self.assertEqual(len(index['by_asset']['LOOK_GROUP']), 1)
  self.assertNotIn('LOOK_B', index['by_asset'])
  self.assertNotIn('PROP_UNBOUND', index['by_asset'])
  self.assertEqual([row['episode_id'] for row in scene_reference_index(self.project, asset_id='LOC_A')['by_asset']['LOC_A']],
                   ['EP001', 'EP002'])
  self.assertEqual(list(scene_reference_index(self.project, episode_id='EP002')['episodes']), ['EP002'])
  self.project['relationships']['episodes']['EP001']['scenes'][0]['people'][0]['look_refs'] = ['LOOK_A2']
  updated = scene_reference_index(self.project)
  self.assertNotIn('LOOK_A1', updated['by_asset'])
  self.assertEqual([row['scene_id'] for row in updated['by_asset']['LOOK_A2']], ['S1', 'S2'])

 def test_request_projection_reuses_rows_and_checks_only_current_approved_images(self):
  scenes = copy.deepcopy(self.project['relationships']['episodes']['EP001']['scenes'])
  scenes[0]['people'].pop()
  payload = {'asset_roster': copy.deepcopy(self.project['assets']),
             'formal_scene_relationships': {'episode': {'scenes': scenes}},
             'visual_binding_directory': [
              {'binding_ref': 'BIND_A1', 'person_ref': 'A', 'look_ref': 'LOOK_A1'},
              {'binding_ref': 'BIND_A2', 'person_ref': 'A', 'look_ref': 'LOOK_A2'},
              {'binding_ref': 'BIND_GROUP', 'person_ref': 'MEM_1', 'character_id': 'A', 'look_ref': 'LOOK_GROUP'}],
             'required_dialogue': [
              {'source_paragraph_id': 'P1', 'speaker_ref': 'A'},
              {'source_paragraph_id': 'P2', 'speaker_ref': 'B', 'ambiguous_visual': True}]}
  attach_scene_reference_plan(payload, self.project, 'EP001')
  first, second = scenes
  self.assertEqual(first['people'][0]['binding_refs'], ['BIND_A1'])
  self.assertEqual(second['people'][0]['binding_refs'], ['BIND_A2', 'BIND_GROUP'])
  self.assertEqual(first['voice_refs'], ['B', 'A'])
  self.assertEqual(second['voice_refs'], [])
  self.assertNotIn('prop_refs', second)
  self.assertEqual(first['prop_refs'], ['PROP_A'])
  fake_media = Mock()
  fake_media._profile.return_value = {'mode': 'fixture'}
  fake_media._project_media.return_value = {'assets': {
    'LOC_A': {'selected_candidate_id': 'selected', 'candidates': [{'id': 'selected', 'status': 'APPROVED'}]},
    'LOOK_A1': {'candidates': [{'id': 'cand', 'status': 'PENDING_REVIEW', 'relative_path': 'media/example.png'}]},
    'LOOK_B': {'selected_candidate_id': 'excluded', 'candidates': [{'id': 'excluded', 'status': 'APPROVED'}]}}}
  fake_media._selected.return_value = ({'relative_path': 'media/example.png'}, None)
  attach_scene_image_status(payload, fake_media, self.project, 'EP001')
  fake_media._selected.assert_called_once_with(self.project, 'LOC_A', 'fixture')
  status = {row['asset_id']: row.get('reference_status') for row in payload['asset_roster']}
  self.assertEqual(status['LOC_A'], 'approved')
  self.assertEqual(status['LOOK_A1'], 'pending_review')
  self.assertEqual(status['LOOK_A2'], 'not_uploaded')
  self.assertIsNone(status['LOOK_B'])
  self.assertNotIn('media/example.png', str(payload))
  fake_media._selected.return_value = (None, {'code': 'ASSET_IMAGE_STALE'})
  attach_scene_image_status(payload, fake_media, self.project, 'EP001')
  self.assertEqual(next(row['reference_status'] for row in payload['asset_roster'] if row['asset_id'] == 'LOC_A'),
                   'unavailable')

 def test_actual_storyboard_request_carries_locked_scene_bindings(self):
  from backend.engine import Engine
  from backend.provider import FixtureProvider
  from backend.worker import Worker

  with TemporaryDirectory(dir=Path('tests/work')) as tmp:
   engine = Engine(Path(tmp), provider=FixtureProvider(), seed=False)
   project = engine.create({'name': 'reference-plan fixture', 'source_text': '第1集\n1-1 客厅 日 内\n小安：你好。\n'})
   pid = project['id']
   for kind in ('arrange', 'plan'):
    project = engine.detail(pid)
    job = engine.start_job(pid, {'kind': kind, 'expected_version': project['version'], 'request_id': kind})['job']
    with Worker(engine) as worker: worker.run_once()
    self.assertEqual(engine.get_job(job['id'])['job']['status'], 'SUCCEEDED')
   project = engine.detail(pid)
   request = engine.request_for(project, 'storyboard', 'EP001')
   payload = request['payload']
   self.assertIn('determines their eligibility in each shot', request['system'])
   self.assertNotIn('issue the currently selectable visual identities', request['system'])
   scene = next(row for row in payload['formal_scene_relationships']['episode']['scenes'] if row['people'])
   self.assertTrue(scene['people'][0]['binding_refs'])
   self.assertEqual(scene['voice_refs'], [payload['required_dialogue'][0]['speaker_ref']])
   self.assertTrue(all(row['reference_status'] == 'not_uploaded' for row in payload['asset_roster']
                       if row['asset_id'] in scene['location_refs'] + scene['people'][0]['look_refs']))


if __name__=='__main__':unittest.main()
