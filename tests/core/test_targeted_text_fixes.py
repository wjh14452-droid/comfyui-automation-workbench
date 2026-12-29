import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import assets
from backend.engine import Engine
from backend.planning import location_conflict_candidates, normalize_relationship_entries, expand_source_spans
from backend.video_six_fields import compile_fields
from backend.storyboard_input_projection import episode_unresolved_hints


class TargetedTextFixes(unittest.TestCase):
    def test_singing_policy_reaches_locked_storyboard_without_network(self):
        from backend.server import build_engine
        from backend.worker import Worker
        source='第1集\n1-1 舞台 日 内\n甲（唱）：我爱你。\n甲：我爱唱歌。\n'
        with tempfile.TemporaryDirectory(dir=Path('tests/work')) as temp,patch('urllib.request.build_opener',side_effect=AssertionError('network prohibited')):
            engine,_=build_engine(Path(temp),'fixture');p=engine.create({'name':'歌唱规则','source_text':source});pid=p['id']
            for kind in ('arrange','plan'):
                p=engine.detail(pid);job=engine.start_job(pid,{'kind':kind,'expected_version':p['version'],'request_id':kind})['job']
                with Worker(engine) as worker:worker.run_once()
                self.assertEqual(engine.get_job(job['id'])['job']['status'],'SUCCEEDED')
            p=engine.detail(pid);req=engine.request_for(p,'storyboard',episode_id='EP001')
            self.assertEqual([x['text'] for x in req['payload']['required_dialogue']],['我爱唱歌。'])
            self.assertIn('No music of any kind',req['system'])
            self.assertEqual([x['text'] for x in engine.request_for(p,'storyboard',episode_id='EP001')['payload']['required_dialogue']],['我爱唱歌。'])
            job=engine.start_job(pid,{'kind':'storyboard','episode_id':'EP001','expected_version':p['version'],'request_id':'story'})['job']
            with Worker(engine) as worker:worker.run_once()
            self.assertEqual(engine.get_job(job['id'])['job']['status'],'SUCCEEDED')
            self.assertEqual(engine.detail(pid)['source']['original_text'],source)

    def test_storyboard_only_receives_its_episode_unresolved_hints(self):
        table={'episodes':{'EP001':{'unresolved':[{'kind':'own'}]},'EP002':{'unresolved':[{'kind':'other'}]}}}
        hints=episode_unresolved_hints(table,'EP001')
        self.assertEqual(hints,{'EP001':[{'kind':'own'}]})
        hints['EP001'][0]['kind']='changed'
        self.assertEqual(table['episodes']['EP001']['unresolved'][0]['kind'],'own')

    def test_location_conflict_is_only_a_recheck_hint_not_a_semantic_fix(self):
        catalog=[{'asset_id':'LOC_1','asset_type':'LOCATION','evidence':['EP001:P000002']}]
        hint={'kind':'MISSING_LOCATION','description':'模型要求确认','source_evidence_ids':['P000002']}
        entry={'scenes':[{'scene_id':'S1','source_paragraph_ids':['P000002'],'location_refs':['LOC_1']}],'unresolved':[hint]}
        original=copy.deepcopy(entry)
        conflicts=location_conflict_candidates('EP001',entry,catalog)
        self.assertEqual(conflicts[0]['shared_source_ids'],['P000002'])
        self.assertEqual(entry,original)
        self.assertEqual(location_conflict_candidates('EP002',entry,catalog),[])
        catalog[0]['evidence']=['EP001:P000003']
        self.assertEqual(location_conflict_candidates('EP001',entry,catalog),[])

    def test_only_identical_duplicate_scene_is_removed(self):
        scene={'scene_id':'S1','source_end_id':'P1','location_refs':['L1'],'people':[]}
        original={'episodes':{'EP001':{'scenes':[scene,copy.deepcopy(scene)],'unresolved':[]}}}
        normalized,proof=normalize_relationship_entries(original)
        self.assertEqual(len(normalized['episodes']['EP001']['scenes']),1)
        self.assertEqual(len(original['episodes']['EP001']['scenes']),2)
        self.assertEqual(proof[0]['operation'],'remove_identical_scene_duplicate')
        different=copy.deepcopy(scene);different['scene_id']='S2'
        conflicting={'episodes':{'EP001':{'scenes':[scene,different],'unresolved':[]}}}
        normalized,_=normalize_relationship_entries(conflicting)
        with self.assertRaisesRegex(ValueError,'严格递增'):
            expand_source_spans(normalized,[{'episode_id':'EP001','locked_version':'v','draft':{'blocks':[{'id':'P1'}]}}])

    def test_successful_recheck_replaces_only_selected_staged_episode(self):
        old={'catalog_sha256':'hash','source_versions':{'EP001':'v1','EP002':'v2'},
             'relationships':{'episodes':{'EP001':{'scenes':['old']},'EP002':{'scenes':['keep']}}}}
        project={'draft':{'confirmed_version':'draft'},'planning_staging':{'draft_version':'draft',
                 'frozen':{'source_versions':{'EP001':'v1','EP002':'v2','EP003':'v3'}},'batches':[old]}}
        result={'catalog_sha256':'hash','source_versions':{'EP001':'v1'},
                'relationships':{'episodes':{'EP001':{'scenes':['new']}}}}
        Engine.__new__(Engine)._publish(project,{'kind':'plan_rel_batch','id':'new-job','relationship_recheck':True},result)
        rows={eid:v for b in project['planning_staging']['batches'] for eid,v in b['relationships']['episodes'].items()}
        self.assertEqual(rows,{'EP001':{'scenes':['new']},'EP002':{'scenes':['keep']}})
        self.assertEqual(old['relationships']['episodes']['EP001']['scenes'],['old'])

    def test_asset_prompt_context_uses_known_scope_and_falls_back_when_unknown(self):
        project={'episodes':[{'id':'EP001','text':'第一集'},{'id':'EP002','text':'第二集'},{'id':'EP003','text':'第三集'}]}
        by_id={'L1':{'asset_id':'L1','evidence':['EP001:P000001'],'definition':{'usage_rules':{'episode_ids':['EP002']}}},
               'L2':{'asset_id':'L2','evidence':[],'definition':{}},
               'L3':{'asset_id':'L3','evidence':['EP999:P000001'],'definition':{}}}
        self.assertEqual([x['id'] for x in assets._prompt_source_episodes(project,['L1'],by_id)],['EP001','EP002'])
        self.assertEqual(len(assets._prompt_source_episodes(project,['L1','L2'],by_id)),3)
        self.assertEqual(len(assets._prompt_source_episodes(project,['L3'],by_id)),3)

    def test_cartoon_prompt_does_not_force_photorealism_and_keeps_music_ban(self):
        wire={'visual_style':'2D hand-drawn animation','segment':{'shots':[]},'dialogue':[]}
        fields=compile_fields(wire)
        self.assertNotIn('photographic footage',fields['detailed_description'].lower())
        self.assertIn('No music of any kind',fields['overall_soundscape'])
        self.assertNotIn('singing',fields['overall_soundscape'])
        self.assertIn('Raw synchronized location recording',fields['overall_soundscape'])
        self.assertEqual(fields['overall_soundscape'].count('No music'),1)

    def test_same_speaker_continues_across_cut_to_listener_or_empty_scene(self):
        from backend.video_six_fields import compile_manual_prompt, render_fields
        first={'turn_ref':'turn1','part_start':0,'part_end':6,'speaker_ref':'speaker1','voice_mode':'spoken','delivery':'source','text':'Hello ','start':0,'end':2}
        second={'turn_ref':'turn1','part_start':6,'part_end':19,'speaker_ref':'speaker1','voice_mode':'spoken','delivery':'off_screen','text':'Xiaohua left.','start':2,'end':4}
        def shot(line, plan, visible):
            return {'start':line['start'], 'end':line['end'], 'director_plan':plan,
                    'visible_characters':[{'binding_ref': ref} for ref in visible],
                    'dialogue':[{'turn_ref':line['turn_ref'],'part_start':line['part_start'],'part_end':line['part_end']}]}
        for visible in (['B2'], []):
            with self.subTest(visible=visible):
                wire={'segment':{'shots':[shot(first, 'Speaker talks.', ['B1','B2']),
                                           shot(second, 'Reaction or empty room.', visible)]}, 'dialogue':[first,second],
                      'dialogue_language':'en',
                      'speaker_directory':[{'speaker_ref':'speaker1','name':'Speaker'}],
                      'dialogue_voice_directory':[{'speaker_ref':'speaker1','turn_ref':'turn1','stage_id':stage}
                                                  for stage in ('adult','unknown')],
                      'audio_directory':[{'speaker_ref':'speaker1','stage_id':'adult','tag':'Audio 1'}],
                      'visual_binding_directory':[{'binding_ref':'B1','person_ref':'speaker1'},
                                                  {'binding_ref':'B2','person_ref':'listener'}],
                      'image_directory':[{'asset_type':'LOOK','matching_binding_refs':['B1']},
                                         {'asset_type':'LOOK','matching_binding_refs':['B2']}]}
                speech={}
                fields=compile_fields(wire, speech)
                automatic=fields['detailed_description']
                edited=render_fields(fields).replace('Reaction or empty room.', 'Hold the existing framing.')
                edited=edited.replace('<Subject 1> (S1) says from off-screen', '<Subject 2> (S9) says')
                edited=edited.replace('<d>[English] Xiaohua left.</d>', '<d>[English] Xiaohua left.</d> The listener lowers the cup.')
                manual=compile_manual_prompt(edited, wire, fields, speech)
                for result in (automatic, manual):
                    shot_one, shot_two=result.split('\n[Shot 2]', 1)
                    delivery='using the accent and voice timbre referenced from <Audio 1>'
                    self.assertIn(f'<Subject 1> (S1) says, {delivery}: <d>[English] Hello </d>',shot_one)
                    self.assertIn(f'<Subject 1> (S1) says from off-screen, {delivery}: <d>[English] Xiaohua left.</d>',shot_two)
                    self.assertNotIn('<Subject 2> (S2) says',shot_two)
                    self.assertNotIn('<scenetrans>',result)
                    self.assertEqual(result.count(delivery),2)
                    self.assertIn('<Subject 1> lip-syncs this line while the mouth is in frame',shot_one)
                    self.assertIn('During this line, <Subject 2> react with lips closed; every other visible person also stays silent and never lip-syncs the speaker.',shot_one)
                    self.assertIn('During this voice-only line, every visible person keeps lips closed throughout the words; no visible lip-sync.',shot_two)
                    if visible:
                        self.assertIn('Including <Subject 2>.',shot_two)
                    else:
                        self.assertNotIn('Including <Subject 2>.',shot_two)
                    self.assertNotIn('lip-syncs this line while the mouth is in frame',shot_two)
                    self.assertNotIn('(S9)',result)
                self.assertIn('Hold the existing framing.',manual)
                self.assertIn('The listener lowers the cup.',manual)


if __name__=='__main__':unittest.main()
